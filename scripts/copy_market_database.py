"""Copy public bp_* data into an isolated bp_next target database.

The source is always opened read-only. Transfers require --apply. The target
database name is restricted to bp_next or bp_next_<alnum>.
"""

from __future__ import annotations

import argparse
import hashlib
import heapq
import json
import math
import os
import platform
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence

import psycopg
from psycopg import sql

APP_NAME = "bp_market_copy"
TOOL_VERSION = "1"
METADATA_SCHEMA_VERSION = 1
MANIFEST_VERSION = 1
METADATA_SCHEMA = "_bp_market_copy"
RECEIPT_TABLE = "migration_receipt"
TABLE_PROGRESS_TABLE = "table_progress"
CHUNK_PROGRESS_TABLE = "chunk_progress"

ALLOWED_SOURCES = frozenset({"postgres", "bp_regular_rehearsal"})
TARGET_RE = re.compile(r"bp_next(?:_[A-Za-z0-9]+)?\Z")
BP_NAME_RE = re.compile(r"bp_[A-Za-z0-9_]+\Z")
MIN_FREE_GIB_FLOOR = 5.0
DEFAULT_MIN_FREE_GIB = 5.0
STREAM_FETCH_ROWS = 1000
COPY_COALESCE_BYTES = 64 * 1024

UTC = timezone.utc
TIMESCALE_EPOCH_DATE = date(1970, 1, 1)
TIMESCALE_EPOCH_DT = datetime(1970, 1, 1, tzinfo=UTC)
TIMESCALE_EPOCH_NAIVE = datetime(1970, 1, 1)


class MigrationError(RuntimeError):
    pass


class UnsafeTargetError(MigrationError):
    pass


class CopyMismatchError(MigrationError):
    pass


@dataclass(frozen=True)
class LargeTableSpec:
    name: str
    time_column: str
    interval_days: int


LARGE_TABLE_SPECS: dict[str, LargeTableSpec] = {
    spec.name: spec
    for spec in (
        LargeTableSpec("bp_stock_quote_daily", "trade_date", 180),
        LargeTableSpec("bp_fund_nav_daily", "trade_date", 180),
        LargeTableSpec("bp_etf_quote_daily", "trade_date", 180),
        LargeTableSpec("bp_index_quote_daily", "trade_date", 365),
        LargeTableSpec("bp_quote_clean", "trade_date", 365),
        LargeTableSpec("bp_cffex_contract_daily", "trade_date", 365),
        LargeTableSpec("bp_crypto_futures_snapshot_5m", "captured_at", 30),
    )
}


@dataclass(frozen=True)
class ColumnInfo:
    name: str
    type_schema: str
    type_name: str
    type_mod: int
    generated: bool
    identity: str
    nullable: bool
    has_default: bool

    @property
    def type_signature(self) -> tuple[str, str, int]:
        return (self.type_schema, self.type_name, self.type_mod)


@dataclass(frozen=True)
class TableInfo:
    name: str
    copy_columns: tuple[ColumnInfo, ...]
    time_column: str | None = None

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.copy_columns)


@dataclass(frozen=True)
class SequenceBinding:
    column: str
    source_schema: str
    source_name: str
    target_schema: str
    target_name: str


@dataclass(frozen=True)
class ServerIdentity:
    system_identifier: str
    database: str


@dataclass(frozen=True)
class Receipt:
    schema_version: int
    manifest_version: int
    manifest_sha256: str
    manifest_json: str
    source_database: str
    target_database: str
    source_system_identifier: str
    target_system_identifier: str
    tool_version: str
    completed_at: datetime | None


@dataclass(frozen=True)
class ProgressRow:
    table_name: str
    status: str
    copied_rows: int
    resume_at: str | None = None
    sequences_done: bool = False
    completed_at: datetime | None = None


def validate_target_name(raw: str) -> str:
    name = raw.strip()
    if not TARGET_RE.fullmatch(name):
        raise MigrationError("目标库名必须是 bp_next 或 bp_next_<字母数字>")
    return name


def validate_source_name(raw: str) -> str:
    name = raw.strip()
    if name not in ALLOWED_SOURCES:
        raise MigrationError("源库只能是 postgres 或 bp_regular_rehearsal")
    return name


def validate_endpoints(source_raw: str, target_raw: str) -> tuple[str, str]:
    source = validate_source_name(source_raw)
    target = validate_target_name(target_raw)
    if source == target:
        raise MigrationError("源库与目标库不能相同")
    return source, target


def validate_min_free_gib(value: float) -> float:
    if not math.isfinite(value) or value < MIN_FREE_GIB_FLOOR:
        raise MigrationError("--min-free-gib 不能低于 5")
    return float(value)


def parse_csv_names(raw: str | None, label: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    result: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        name = part.strip()
        if not name or not BP_NAME_RE.fullmatch(name):
            raise MigrationError(f"{label} 含有非法表名")
        if name not in seen:
            result.append(name)
            seen.add(name)
    return tuple(result)


def select_tables(
    discovered: Sequence[str],
    include: Sequence[str],
    exclude: Sequence[str],
) -> tuple[str, ...]:
    available = set(discovered)
    for name in include:
        if name not in available:
            raise MigrationError(f"源库不存在表：{name}")
    for name in exclude:
        if name not in available:
            raise MigrationError(f"源库不存在表：{name}")
    chosen = set(include) if include else set(available)
    chosen.difference_update(exclude)
    if not chosen:
        raise MigrationError("筛选后没有可迁移的 bp_* 表")
    return tuple(sorted(chosen))


def align_time(value: date | datetime, interval_days: int) -> tuple[Any, Any]:
    if interval_days <= 0:
        raise MigrationError("分块天数必须大于 0")
    if isinstance(value, datetime):
        span = timedelta(days=interval_days)
        if value.tzinfo is None:
            epoch = TIMESCALE_EPOCH_NAIVE
            v = value
        else:
            epoch = TIMESCALE_EPOCH_DT
            v = value.astimezone(UTC)
        index = (v - epoch) // span
        start = epoch + index * span
        return start, start + span
    if isinstance(value, date):
        index = (value - TIMESCALE_EPOCH_DATE).days // interval_days
        start = TIMESCALE_EPOCH_DATE + timedelta(days=index * interval_days)
        return start, start + timedelta(days=interval_days)
    raise MigrationError("时间列类型不受支持")


def add_time(value: date | datetime, days: int) -> date | datetime:
    return value + timedelta(days=days)


def format_time_value(value: date | datetime, kind: str) -> str:
    if kind == "date":
        if isinstance(value, datetime) or not isinstance(value, date):
            raise MigrationError("日期边界类型不匹配")
        return value.isoformat()
    if not isinstance(value, datetime):
        raise MigrationError("时间边界类型不匹配")
    if kind == "timestamptz":
        if value.tzinfo is None:
            raise MigrationError("timestamptz 边界缺少时区")
        return value.astimezone(UTC).isoformat(timespec="seconds")
    if kind == "timestamp":
        if value.tzinfo is not None:
            raise MigrationError("timestamp 边界不能带时区")
        return value.isoformat(timespec="seconds")
    raise MigrationError("时间列类型不受支持")


def parse_time_value(text: str, kind: str) -> date | datetime:
    if kind == "date":
        return date.fromisoformat(text)
    value = datetime.fromisoformat(text)
    if kind == "timestamptz":
        if value.tzinfo is None:
            raise MigrationError("timestamptz 恢复边界缺少时区")
        return value.astimezone(UTC)
    if kind == "timestamp":
        if value.tzinfo is not None:
            raise MigrationError("timestamp 恢复边界不能带时区")
        return value
    raise MigrationError("时间列类型不受支持")


def get_time_kind(info: TableInfo) -> str:
    if info.time_column is None:
        raise MigrationError(f"表未声明时间列：{info.name}")
    for column in info.copy_columns:
        if column.name == info.time_column:
            if (
                column.type_schema == "pg_catalog"
                and column.type_name in {"date", "timestamp", "timestamptz"}
            ):
                return column.type_name
            raise MigrationError(f"时间列类型不受支持：{info.name}.{info.time_column}")
    raise MigrationError(f"时间列不参与复制：{info.name}.{info.time_column}")


def topological_order(
    tables: Sequence[str],
    edges: Sequence[tuple[str, str]],
    large_names: Sequence[str],
) -> tuple[str, ...]:
    nodes = set(tables)
    large = set(large_names)
    adjacency: dict[str, set[str]] = {name: set() for name in nodes}
    indegree: dict[str, int] = {name: 0 for name in nodes}

    for parent, child in edges:
        if parent not in nodes or child not in nodes:
            continue
        if child not in adjacency[parent]:
            adjacency[parent].add(child)
            indegree[child] += 1

    ready: list[tuple[int, str]] = [
        (1 if name in large else 0, name)
        for name, degree in indegree.items()
        if degree == 0
    ]
    heapq.heapify(ready)
    ordered: list[str] = []

    while ready:
        _, name = heapq.heappop(ready)
        ordered.append(name)
        for child in sorted(adjacency[name]):
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(ready, (1 if child in large else 0, child))

    if len(ordered) != len(nodes):
        remaining = sorted(nodes.difference(ordered))
        raise MigrationError("外键依赖存在环：" + ", ".join(remaining))
    return tuple(ordered)


def check_free_space(
    path: str | None,
    min_free_gib: float,
    *,
    system_name: str | None = None,
    usage_fn: Callable[[str], Any] | None = None,
) -> None:
    current_platform = platform.system() if system_name is None else system_name
    if current_platform != "Linux":
        return
    if not path:
        raise MigrationError("Linux 上必须提供可读的 DATA 文件系统路径")
    fn = usage_fn or shutil.disk_usage
    try:
        usage = fn(path)
    except OSError as exc:
        raise MigrationError("无法检查 DATA 文件系统空间，请用 --data-dir 指定路径") from exc
    free = usage.free if hasattr(usage, "free") else usage[2]
    if free < min_free_gib * (1024**3):
        raise MigrationError("DATA 文件系统可用空间低于 --min-free-gib 要求")


def build_table_info(
    table: str,
    source_columns: Sequence[ColumnInfo],
    target_columns: Sequence[ColumnInfo],
) -> TableInfo:
    target_by_name = {c.name: c for c in target_columns}
    source_names = {c.name for c in source_columns}
    copy_columns: list[ColumnInfo] = []

    for source_column in source_columns:
        target_column = target_by_name.get(source_column.name)
        if target_column is None:
            raise MigrationError(f"目标表缺少列：{table}.{source_column.name}")
        if source_column.generated != target_column.generated:
            raise MigrationError(f"生成列状态不一致：{table}.{source_column.name}")
        if source_column.generated:
            continue
        if source_column.type_signature != target_column.type_signature:
            raise MigrationError(f"列类型不一致：{table}.{source_column.name}")
        copy_columns.append(source_column)

    for target_column in target_columns:
        if target_column.name in source_names or target_column.generated:
            continue
        if (
            not target_column.nullable
            and not target_column.has_default
            and not target_column.identity
        ):
            raise MigrationError(f"目标新增列没有默认值：{table}.{target_column.name}")

    if not copy_columns:
        raise MigrationError(f"表没有可复制列：{table}")
    return TableInfo(table, tuple(copy_columns))


def build_sequence_bindings(
    table: str,
    columns: Sequence[ColumnInfo],
    source_map: Mapping[str, tuple[str, str]],
    target_map: Mapping[str, tuple[str, str]],
) -> tuple[SequenceBinding, ...]:
    bindings: list[SequenceBinding] = []
    for column in columns:
        source_sequence = source_map.get(column.name)
        target_sequence = target_map.get(column.name)
        if (source_sequence is None) != (target_sequence is None):
            raise MigrationError(f"序列归属不一致：{table}.{column.name}")
        if source_sequence is None or target_sequence is None:
            continue
        bindings.append(
            SequenceBinding(
                column=column.name,
                source_schema=source_sequence[0],
                source_name=source_sequence[1],
                target_schema=target_sequence[0],
                target_name=target_sequence[1],
            )
        )
    return tuple(bindings)


def build_manifest(
    source_database: str,
    target_database: str,
    source_system_identifier: str,
    target_system_identifier: str,
    infos: Mapping[str, TableInfo],
    bindings: Mapping[str, Sequence[SequenceBinding]],
) -> tuple[str, str]:
    tables_payload: list[dict[str, Any]] = []
    for name in sorted(infos):
        info = infos[name]
        columns_payload = [
            {
                "name": c.name,
                "type_schema": c.type_schema,
                "type_name": c.type_name,
                "type_mod": c.type_mod,
                "identity": c.identity,
            }
            for c in info.copy_columns
        ]
        tables_payload.append(
            {
                "name": name,
                "columns": columns_payload,
                "time_column": info.time_column,
                "sequence_columns": sorted(b.column for b in bindings.get(name, ())),
            }
        )
    payload = {
        "manifest_version": MANIFEST_VERSION,
        "source_database": source_database,
        "target_database": target_database,
        "source_system_identifier": source_system_identifier,
        "target_system_identifier": target_system_identifier,
        "tables": tables_payload,
    }
    manifest_json = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(manifest_json.encode("utf-8")).hexdigest()
    return manifest_json, digest


def ensure_same_cluster(source: ServerIdentity, target: ServerIdentity) -> None:
    if source.system_identifier != target.system_identifier:
        raise MigrationError("源库与目标库不在同一数据库实例")


def write_direct_copy_sql(table: str, columns: Sequence[str], to_stdout: bool) -> sql.Composable:
    table_ref = _public_table(table)
    column_list = _ident_list(columns)
    if to_stdout:
        return sql.SQL("COPY {} ({}) TO STDOUT WITH (FORMAT BINARY)").format(
            table_ref, column_list
        )
    return sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT BINARY)").format(
        table_ref, column_list
    )


def _ident_list(names: Sequence[str]) -> sql.Composable:
    return sql.SQL(", ").join(sql.Identifier(name) for name in names)


def _public_table(table: str) -> sql.Composable:
    return sql.SQL("{}.{}").format(sql.Identifier("public"), sql.Identifier(table))


def pump_binary_copy(
    source_copy: Any,
    target_copy: Any,
    *,
    coalesce_bytes: int = COPY_COALESCE_BYTES,
) -> int:
    buffer = bytearray()
    total = 0
    for block in source_copy:
        if block is None:
            continue
        size = len(block)
        if size == 0:
            continue
        total += size
        if size >= coalesce_bytes:
            if buffer:
                target_copy.write(memoryview(buffer))
                buffer.clear()
            target_copy.write(block)
            continue
        if buffer and len(buffer) + size > coalesce_bytes:
            target_copy.write(memoryview(buffer))
            buffer.clear()
        buffer.extend(block)
    if buffer:
        target_copy.write(memoryview(buffer))
    return total


def copy_binary_between(
    source_conn: psycopg.Connection,
    target_conn: psycopg.Connection,
    source_sql: sql.Composable,
    target_sql: sql.Composable,
) -> int:
    with source_conn.cursor() as source_cursor:
        with source_cursor.copy(source_sql) as source_copy:
            with target_conn.cursor() as target_cursor:
                with target_cursor.copy(target_sql) as target_copy:
                    return pump_binary_copy(source_copy, target_copy)


class RowCopyWriter:
    def __init__(self, conn: psycopg.Connection, target_sql: sql.Composable) -> None:
        self._cursor = conn.cursor()
        self._context = self._cursor.copy(target_sql)
        self._copy = self._context.__enter__()
        self._closed = False

    def write_row(self, row: Sequence[Any]) -> None:
        self._copy.write_row(row)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._context.__exit__(None, None, None)
        finally:
            self._cursor.close()

    def abort(self, exc: BaseException) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._context.__exit__(type(exc), exc, exc.__traceback__)
        finally:
            self._cursor.close()


def connect_database(dbname: str) -> psycopg.Connection:
    try:
        return psycopg.connect(
            dbname=dbname,
            autocommit=False,
            application_name=APP_NAME,
        )
    except psycopg.Error as exc:
        raise MigrationError(
            f"无法连接数据库 {dbname}（SQLSTATE {exc.sqlstate or '未知'}）"
        ) from exc


def _run_session_sql(conn: psycopg.Connection, statements: Sequence[str]) -> None:
    try:
        with conn.cursor() as cursor:
            for statement in statements:
                cursor.execute(statement)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def configure_source(conn: psycopg.Connection) -> None:
    _run_session_sql(
        conn,
        (
            "SET TIME ZONE 'UTC'",
            "SET DateStyle = 'ISO, YMD'",
            "SET intervalstyle = 'postgres'",
            "SET bytea_output = 'hex'",
            "SET extra_float_digits = 3",
            "SET jit = off",
            "SET work_mem = '8MB'",
            "SET maintenance_work_mem = '64MB'",
            "SET temp_file_limit = '1024MB'",
            "SET max_parallel_workers = 0",
            "SET max_parallel_workers_per_gather = 0",
            "SET max_parallel_maintenance_workers = 0",
            "SET default_transaction_isolation = 'repeatable read'",
            "SET default_transaction_read_only = on",
        ),
    )


def configure_target(conn: psycopg.Connection) -> None:
    _run_session_sql(
        conn,
        (
            "SET TIME ZONE 'UTC'",
            "SET DateStyle = 'ISO, YMD'",
            "SET intervalstyle = 'postgres'",
            "SET bytea_output = 'hex'",
            "SET extra_float_digits = 3",
            "SET jit = off",
            "SET work_mem = '8MB'",
            "SET maintenance_work_mem = '64MB'",
            "SET temp_file_limit = '1024MB'",
            "SET max_parallel_workers = 0",
            "SET max_parallel_workers_per_gather = 0",
            "SET max_parallel_maintenance_workers = 0",
            "SET statement_timeout = 0",
            "SET lock_timeout = '5s'",
        ),
    )


def set_target_read_only(conn: psycopg.Connection) -> None:
    conn.commit()
    _run_session_sql(conn, ("SET default_transaction_read_only = on",))


def read_server_identity(
    conn: psycopg.Connection,
    expected_database: str,
) -> ServerIdentity:
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT current_database(), system_identifier::text FROM pg_control_system()"
        )
        row = cursor.fetchone()
    if row is None:
        raise MigrationError("无法读取数据库实例标识")
    database = str(row[0])
    system_identifier = str(row[1])
    if database != expected_database:
        raise MigrationError("实际连接的数据库与参数不一致")
    return ServerIdentity(system_identifier, database)


def list_public_tables(
    conn: psycopg.Connection,
    *,
    bp_only: bool,
) -> tuple[str, ...]:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT c.relname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relkind IN ('r', 'p')
              AND NOT c.relispartition
            ORDER BY c.relname
            """
        )
        names = [str(row[0]) for row in cursor.fetchall()]
    if bp_only:
        names = [name for name in names if name.startswith("bp_")]
    return tuple(names)


def list_nonempty_public_tables(
    conn: psycopg.Connection,
    tables: Sequence[str],
) -> tuple[str, ...]:
    nonempty: list[str] = []
    with conn.cursor() as cursor:
        for table in tables:
            cursor.execute(
                sql.SQL("SELECT EXISTS (SELECT 1 FROM {} LIMIT 1)").format(
                    _public_table(table)
                )
            )
            row = cursor.fetchone()
            if row and bool(row[0]):
                nonempty.append(table)
    return tuple(nonempty)


def introspect_columns(
    conn: psycopg.Connection,
    table: str,
) -> tuple[ColumnInfo, ...]:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT a.attname,
                   tn.nspname,
                   t.typname,
                   a.atttypmod,
                   (a.attgenerated::text <> ''),
                   a.attidentity::text,
                   NOT a.attnotnull,
                   (ad.adbin IS NOT NULL)
            FROM pg_attribute a
            JOIN pg_class c ON c.oid = a.attrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_type t ON t.oid = a.atttypid
            JOIN pg_namespace tn ON tn.oid = t.typnamespace
            LEFT JOIN pg_attrdef ad
                   ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
            WHERE n.nspname = 'public'
              AND c.relname = %s
              AND a.attnum > 0
              AND NOT a.attisdropped
            ORDER BY a.attnum
            """,
            (table,),
        )
        rows = cursor.fetchall()
    return tuple(
        ColumnInfo(
            name=str(row[0]),
            type_schema=str(row[1]),
            type_name=str(row[2]),
            type_mod=int(row[3]),
            generated=bool(row[4]),
            identity=str(row[5]),
            nullable=bool(row[6]),
            has_default=bool(row[7]),
        )
        for row in rows
    )


def find_fk_edges(
    conn: psycopg.Connection,
    selected: set[str],
) -> tuple[tuple[str, str], ...]:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT child.relname, parent.relname
            FROM pg_constraint con
            JOIN pg_class child ON child.oid = con.conrelid
            JOIN pg_namespace cn ON cn.oid = child.relnamespace
            JOIN pg_class parent ON parent.oid = con.confrelid
            JOIN pg_namespace pn ON pn.oid = parent.relnamespace
            WHERE con.contype = 'f'
              AND cn.nspname = 'public'
              AND pn.nspname = 'public'
            """
        )
        rows = cursor.fetchall()
    edges: set[tuple[str, str]] = set()
    for child, parent in rows:
        parent_name = str(parent)
        child_name = str(child)
        if parent_name in selected and child_name in selected:
            edges.add((parent_name, child_name))
    return tuple(sorted(edges))


def table_sequences(
    conn: psycopg.Connection,
    table: str,
) -> dict[str, tuple[str, str]]:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT DISTINCT a.attname, sn.nspname, s.relname
            FROM pg_class t
            JOIN pg_namespace tn ON tn.oid = t.relnamespace
            JOIN pg_attribute a
              ON a.attrelid = t.oid
             AND a.attnum > 0
             AND NOT a.attisdropped
            JOIN pg_depend d
              ON d.refclassid = 'pg_class'::regclass
             AND d.refobjid = t.oid
             AND d.refobjsubid = a.attnum
             AND d.classid = 'pg_class'::regclass
            JOIN pg_class s ON s.oid = d.objid AND s.relkind = 'S'
            JOIN pg_namespace sn ON sn.oid = s.relnamespace
            WHERE tn.nspname = 'public'
              AND t.relname = %s
              AND d.deptype IN ('a', 'i')
            ORDER BY a.attname, sn.nspname, s.relname
            """,
            (table,),
        )
        rows = cursor.fetchall()
    result: dict[str, tuple[str, str]] = {}
    for column, schema, name in rows:
        column_name = str(column)
        if column_name in result:
            raise MigrationError(f"列存在多个序列：{table}.{column_name}")
        result[column_name] = (str(schema), str(name))
    return result


def table_is_hypertable(conn: psycopg.Connection, table: str) -> bool:
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT to_regclass('timescaledb_information.hypertables') IS NOT NULL"
        )
        row = cursor.fetchone()
        if not row or not bool(row[0]):
            return False
        cursor.execute(
            """
            SELECT EXISTS (
                SELECT 1
                FROM timescaledb_information.hypertables
                WHERE hypertable_schema = 'public'
                  AND hypertable_name = %s
            )
            """,
            (table,),
        )
        found = cursor.fetchone()
    return bool(found and found[0])


def metadata_receipt_exists(conn: psycopg.Connection) -> bool:
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT to_regclass(%s) IS NOT NULL",
            (f"{METADATA_SCHEMA}.{RECEIPT_TABLE}",),
        )
        row = cursor.fetchone()
    return bool(row and row[0])


def read_receipt(conn: psycopg.Connection) -> Receipt | None:
    if not metadata_receipt_exists(conn):
        return None
    query = sql.SQL(
        """
        SELECT schema_version,
               manifest_version,
               manifest_sha256,
               manifest_json,
               source_database,
               target_database,
               source_system_identifier,
               target_system_identifier,
               tool_version,
               completed_at
        FROM {}.{}
        WHERE receipt_id = 1
        """
    ).format(
        sql.Identifier(METADATA_SCHEMA),
        sql.Identifier(RECEIPT_TABLE),
    )
    with conn.cursor() as cursor:
        cursor.execute(query)
        row = cursor.fetchone()
    if row is None:
        return None
    return Receipt(
        schema_version=int(row[0]),
        manifest_version=int(row[1]),
        manifest_sha256=str(row[2]),
        manifest_json=str(row[3]),
        source_database=str(row[4]),
        target_database=str(row[5]),
        source_system_identifier=str(row[6]),
        target_system_identifier=str(row[7]),
        tool_version=str(row[8]),
        completed_at=row[9],
    )


def read_all_progress(conn: psycopg.Connection) -> dict[str, ProgressRow]:
    query = sql.SQL(
        """
        SELECT table_name, status, copied_rows, resume_at, sequences_done, completed_at
        FROM {}.{}
        ORDER BY table_name
        """
    ).format(
        sql.Identifier(METADATA_SCHEMA),
        sql.Identifier(TABLE_PROGRESS_TABLE),
    )
    with conn.cursor() as cursor:
        cursor.execute(query)
        rows = cursor.fetchall()
    return {
        str(row[0]): ProgressRow(
            table_name=str(row[0]),
            status=str(row[1]),
            copied_rows=int(row[2]),
            resume_at=None if row[3] is None else str(row[3]),
            sequences_done=bool(row[4]),
            completed_at=row[5],
        )
        for row in rows
    }


def evaluate_target_guard(
    *,
    nonempty_tables: Sequence[str],
    receipt: Receipt | None,
    expected_manifest_sha: str,
    expected_manifest_json: str,
    source_database: str,
    target_database: str,
    source_system_identifier: str,
    target_system_identifier: str,
    expected_tables: Sequence[str],
    progress: Mapping[str, ProgressRow] | None = None,
) -> str:
    nonempty = set(nonempty_tables)
    if receipt is None:
        if nonempty:
            raise UnsafeTargetError("目标库非空且缺少匹配的迁移回执，拒绝写入")
        return "initialize"

    if (
        receipt.schema_version != METADATA_SCHEMA_VERSION
        or receipt.manifest_version != MANIFEST_VERSION
        or receipt.manifest_sha256 != expected_manifest_sha
        or receipt.manifest_json != expected_manifest_json
        or receipt.source_database != source_database
        or receipt.target_database != target_database
        or receipt.source_system_identifier != source_system_identifier
        or receipt.target_system_identifier != target_system_identifier
    ):
        raise UnsafeTargetError("目标库已有不同的迁移回执，拒绝覆盖")

    progress_map = dict(progress or {})
    if set(progress_map) != set(expected_tables):
        raise UnsafeTargetError("迁移进度清单与当前选择不一致，拒绝继续")

    if receipt.completed_at is not None:
        if any(row.status != "complete" for row in progress_map.values()):
            raise UnsafeTargetError("迁移回执显示完成但仍有未完成表，拒绝继续")

    for table, row in progress_map.items():
        if row.status == "pending" and row.copied_rows != 0:
            raise UnsafeTargetError("迁移进度损坏，拒绝继续")
        if row.copied_rows > 0 and table not in nonempty:
            raise UnsafeTargetError("目标表已有进度但数据缺失，拒绝继续")

    for table in nonempty:
        row = progress_map.get(table)
        if row is None or row.copied_rows == 0:
            raise UnsafeTargetError("目标库包含未登记的数据，拒绝继续")

    return "resume"


def create_metadata(
    conn: psycopg.Connection,
    *,
    manifest_json: str,
    manifest_sha256: str,
    source_database: str,
    target_database: str,
    source_system_identifier: str,
    target_system_identifier: str,
    tables: Sequence[str],
) -> None:
    schema = METADATA_SCHEMA
    ddl = (
        f'CREATE SCHEMA IF NOT EXISTS "{schema}"',
        f'REVOKE ALL ON SCHEMA "{schema}" FROM PUBLIC',
        f"""
        CREATE TABLE IF NOT EXISTS "{schema}".{RECEIPT_TABLE} (
            receipt_id smallint PRIMARY KEY CHECK (receipt_id = 1),
            schema_version integer NOT NULL,
            manifest_version integer NOT NULL,
            manifest_sha256 text NOT NULL,
            manifest_json text NOT NULL,
            source_database text NOT NULL,
            target_database text NOT NULL,
            source_system_identifier text NOT NULL,
            target_system_identifier text NOT NULL,
            tool_version text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            completed_at timestamptz
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS "{schema}".{TABLE_PROGRESS_TABLE} (
            table_name text PRIMARY KEY,
            status text NOT NULL CHECK (status IN ('pending', 'copying', 'complete')),
            copied_rows bigint NOT NULL DEFAULT 0 CHECK (copied_rows >= 0),
            resume_at text,
            sequences_done boolean NOT NULL DEFAULT false,
            updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            completed_at timestamptz
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS "{schema}".{CHUNK_PROGRESS_TABLE} (
            table_name text NOT NULL,
            chunk_start text NOT NULL,
            chunk_end text NOT NULL,
            rows_copied bigint NOT NULL CHECK (rows_copied >= 0),
            compressed_at timestamptz,
            PRIMARY KEY (table_name, chunk_start),
            FOREIGN KEY (table_name)
                REFERENCES "{schema}".{TABLE_PROGRESS_TABLE}(table_name)
                ON DELETE RESTRICT
        )
        """,
        f'REVOKE ALL ON ALL TABLES IN SCHEMA "{schema}" FROM PUBLIC',
    )
    insert_receipt = sql.SQL(
        """
        INSERT INTO {}.{} (
            receipt_id,
            schema_version,
            manifest_version,
            manifest_sha256,
            manifest_json,
            source_database,
            target_database,
            source_system_identifier,
            target_system_identifier,
            tool_version
        ) VALUES (1, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """
    ).format(
        sql.Identifier(schema),
        sql.Identifier(RECEIPT_TABLE),
    )
    insert_progress = sql.SQL(
        "INSERT INTO {}.{} (table_name, status) VALUES (%s, 'pending')"
    ).format(
        sql.Identifier(schema),
        sql.Identifier(TABLE_PROGRESS_TABLE),
    )
    try:
        with conn.cursor() as cursor:
            for statement in ddl:
                cursor.execute(statement)
            cursor.execute(
                insert_receipt,
                (
                    METADATA_SCHEMA_VERSION,
                    MANIFEST_VERSION,
                    manifest_sha256,
                    manifest_json,
                    source_database,
                    target_database,
                    source_system_identifier,
                    target_system_identifier,
                    TOOL_VERSION,
                ),
            )
            for table in tables:
                cursor.execute(insert_progress, (table,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def record_chunk_completion(
    conn: psycopg.Connection,
    table: str,
    chunk_start: str,
    chunk_end: str,
    rows_copied: int,
) -> None:
    try:
        with conn.cursor() as cursor:
            if rows_copied == 0:
                cursor.execute(
                    sql.SQL(
                        """
                        INSERT INTO {}.{} (
                            table_name, chunk_start, chunk_end, rows_copied, compressed_at
                        ) VALUES (%s, %s, %s, %s, clock_timestamp())
                        """
                    ).format(
                        sql.Identifier(METADATA_SCHEMA),
                        sql.Identifier(CHUNK_PROGRESS_TABLE),
                    ),
                    (table, chunk_start, chunk_end, rows_copied),
                )
            else:
                cursor.execute(
                    sql.SQL(
                        """
                        INSERT INTO {}.{} (
                            table_name, chunk_start, chunk_end, rows_copied, compressed_at
                        ) VALUES (%s, %s, %s, %s, NULL)
                        """
                    ).format(
                        sql.Identifier(METADATA_SCHEMA),
                        sql.Identifier(CHUNK_PROGRESS_TABLE),
                    ),
                    (table, chunk_start, chunk_end, rows_copied),
                )
            cursor.execute(
                sql.SQL(
                    """
                    UPDATE {}.{}
                    SET status = 'copying',
                        copied_rows = copied_rows + %s,
                        resume_at = %s,
                        updated_at = clock_timestamp()
                    WHERE table_name = %s
                    """
                ).format(
                    sql.Identifier(METADATA_SCHEMA),
                    sql.Identifier(TABLE_PROGRESS_TABLE),
                ),
                (rows_copied, chunk_end, table),
            )
            if cursor.rowcount != 1:
                raise MigrationError("迁移进度更新失败")
    except psycopg.IntegrityError as exc:
        conn.rollback()
        raise MigrationError("迁移分块元数据冲突") from exc


def mark_table_complete(
    conn: psycopg.Connection,
    table: str,
    *,
    copied_rows: int | None,
) -> None:
    if copied_rows is None:
        query = sql.SQL(
            """
            UPDATE {}.{}
            SET status = 'complete',
                sequences_done = true,
                completed_at = COALESCE(completed_at, clock_timestamp()),
                updated_at = clock_timestamp()
            WHERE table_name = %s
            """
        ).format(
            sql.Identifier(METADATA_SCHEMA),
            sql.Identifier(TABLE_PROGRESS_TABLE),
        )
        params: tuple[Any, ...] = (table,)
    else:
        query = sql.SQL(
            """
            UPDATE {}.{}
            SET status = 'complete',
                copied_rows = %s,
                sequences_done = true,
                completed_at = COALESCE(completed_at, clock_timestamp()),
                updated_at = clock_timestamp()
            WHERE table_name = %s
            """
        ).format(
            sql.Identifier(METADATA_SCHEMA),
            sql.Identifier(TABLE_PROGRESS_TABLE),
        )
        params = (copied_rows, table)
    with conn.cursor() as cursor:
        cursor.execute(query, params)
        if cursor.rowcount != 1:
            raise MigrationError("完成状态更新失败")


def mark_receipt_complete(conn: psycopg.Connection) -> None:
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                sql.SQL("SELECT count(*) FROM {}.{} WHERE status <> 'complete'").format(
                    sql.Identifier(METADATA_SCHEMA),
                    sql.Identifier(TABLE_PROGRESS_TABLE),
                )
            )
            remaining = int(cursor.fetchone()[0])
            if remaining:
                raise MigrationError("仍有未完成的表")
            cursor.execute(
                sql.SQL(
                    """
                    UPDATE {}.{}
                    SET completed_at = COALESCE(completed_at, clock_timestamp())
                    WHERE receipt_id = 1
                    """
                ).format(
                    sql.Identifier(METADATA_SCHEMA),
                    sql.Identifier(RECEIPT_TABLE),
                )
            )
            if cursor.rowcount != 1:
                raise MigrationError("迁移回执更新失败")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def count_all_rows(conn: psycopg.Connection, table: str) -> int:
    with conn.cursor() as cursor:
        cursor.execute(
            sql.SQL("SELECT count(*)::bigint FROM {}").format(_public_table(table))
        )
        row = cursor.fetchone()
    return int(row[0]) if row else 0


def count_rows_range(
    conn: psycopg.Connection,
    table: str,
    time_column: str,
    start: date | datetime,
    end: date | datetime,
) -> int:
    query = sql.SQL(
        "SELECT count(*)::bigint FROM {} WHERE {} >= %s AND {} < %s"
    ).format(
        _public_table(table),
        sql.Identifier(time_column),
        sql.Identifier(time_column),
    )
    with conn.cursor() as cursor:
        cursor.execute(query, (start, end))
        row = cursor.fetchone()
    return int(row[0]) if row else 0


def read_source_sequence_states(
    conn: psycopg.Connection,
    bindings: Sequence[SequenceBinding],
) -> tuple[tuple[SequenceBinding, int, bool], ...]:
    states: list[tuple[SequenceBinding, int, bool]] = []
    if not bindings:
        return ()
    with conn.cursor() as cursor:
        for binding in bindings:
            cursor.execute(
                sql.SQL("SELECT last_value, is_called FROM {}.{}").format(
                    sql.Identifier(binding.source_schema),
                    sql.Identifier(binding.source_name),
                )
            )
            row = cursor.fetchone()
            if row is None:
                raise MigrationError("无法读取源序列状态")
            states.append((binding, int(row[0]), bool(row[1])))
    return tuple(states)


def apply_target_sequence_states(
    conn: psycopg.Connection,
    states: Sequence[tuple[SequenceBinding, int, bool]],
) -> None:
    if not states:
        return
    with conn.cursor() as cursor:
        for binding, value, is_called in states:
            cursor.execute(
                "SELECT setval(%s::regclass, %s::bigint, %s)",
                (
                    sql.Identifier(
                        binding.target_schema, binding.target_name
                    ).as_string(conn),
                    value,
                    is_called,
                ),
            )


def restore_sequences_and_complete(
    source_conn: psycopg.Connection,
    target_conn: psycopg.Connection,
    table: str,
    bindings: Sequence[SequenceBinding],
) -> None:
    source_conn.commit()
    states = read_source_sequence_states(source_conn, bindings)
    source_conn.commit()
    try:
        apply_target_sequence_states(target_conn, states)
        mark_table_complete(target_conn, table, copied_rows=None)
        target_conn.commit()
    except Exception:
        target_conn.rollback()
        raise


def chunk_progress_exists(
    conn: psycopg.Connection,
    table: str,
    chunk_start: str,
) -> bool:
    query = sql.SQL(
        "SELECT EXISTS (SELECT 1 FROM {}.{} WHERE table_name = %s AND chunk_start = %s)"
    ).format(
        sql.Identifier(METADATA_SCHEMA),
        sql.Identifier(CHUNK_PROGRESS_TABLE),
    )
    with conn.cursor() as cursor:
        cursor.execute(query, (table, chunk_start))
        row = cursor.fetchone()
    return bool(row and row[0])


def compress_ready_for_range(
    target_conn: psycopg.Connection,
    table: str,
    spec: LargeTableSpec,
    time_kind: str,
    start: date | datetime,
    end: date | datetime,
    rows_copied: int,
    space_check: Callable[[], None],
) -> None:
    start_key = format_time_value(start, time_kind)
    if rows_copied == 0:
        try:
            with target_conn.cursor() as cursor:
                cursor.execute(
                    sql.SQL(
                        """
                        UPDATE {}.{}
                        SET compressed_at = clock_timestamp()
                        WHERE table_name = %s AND chunk_start = %s
                        """
                    ).format(
                        sql.Identifier(METADATA_SCHEMA),
                        sql.Identifier(CHUNK_PROGRESS_TABLE),
                    ),
                    (table, start_key),
                )
                if cursor.rowcount != 1:
                    raise MigrationError("分块压缩状态更新失败")
            target_conn.commit()
        except Exception:
            target_conn.rollback()
            raise
        return

    space_check()
    casts = {
        "date": sql.SQL("date"),
        "timestamp": sql.SQL("timestamp"),
        "timestamptz": sql.SQL("timestamptz"),
    }
    cast = casts.get(time_kind)
    if cast is None:
        raise MigrationError("时间列类型不受支持")

    query = sql.SQL(
        """
        SELECT chunk_schema,
               chunk_name,
               is_compressed,
               (range_start::{cast} >= %s AND range_end::{cast} <= %s) AS fully_inside
        FROM timescaledb_information.chunks
        WHERE hypertable_schema = 'public'
          AND hypertable_name = %s
          AND range_end::{cast} > %s
          AND range_start::{cast} < %s
        """
    ).format(cast=cast)

    try:
        with target_conn.cursor() as cursor:
            cursor.execute(query, (start, end, table, start, end))
            chunks = cursor.fetchall()
            if not chunks:
                raise MigrationError(f"未找到对齐的目标 chunk：{table}")
            if any(not bool(row[3]) for row in chunks):
                raise MigrationError(f"目标 chunk 与迁移分块未对齐：{table}")
            for chunk_schema, chunk_name, is_compressed, _ in chunks:
                if not bool(is_compressed):
                    cursor.execute(
                        "SELECT compress_chunk(%s::regclass)",
                        (
                            sql.Identifier(
                                str(chunk_schema), str(chunk_name)
                            ).as_string(target_conn),
                        ),
                    )
            cursor.execute(
                sql.SQL(
                    """
                    UPDATE {}.{}
                    SET compressed_at = clock_timestamp()
                    WHERE table_name = %s AND chunk_start = %s
                    """
                ).format(
                    sql.Identifier(METADATA_SCHEMA),
                    sql.Identifier(CHUNK_PROGRESS_TABLE),
                ),
                (table, start_key),
            )
            if cursor.rowcount != 1:
                raise MigrationError("分块压缩状态更新失败")
        target_conn.commit()
    except Exception:
        target_conn.rollback()
        raise


def retry_pending_compression(
    target_conn: psycopg.Connection,
    table: str,
    spec: LargeTableSpec,
    time_kind: str,
    space_check: Callable[[], None],
) -> None:
    query = sql.SQL(
        """
        SELECT chunk_start, chunk_end, rows_copied
        FROM {}.{}
        WHERE table_name = %s AND compressed_at IS NULL
        ORDER BY chunk_start
        """
    ).format(
        sql.Identifier(METADATA_SCHEMA),
        sql.Identifier(CHUNK_PROGRESS_TABLE),
    )
    try:
        with target_conn.cursor() as cursor:
            cursor.execute(query, (table,))
            pending = cursor.fetchall()
        target_conn.commit()
    except Exception:
        target_conn.rollback()
        raise

    for start_text, end_text, rows in pending:
        start = parse_time_value(str(start_text), time_kind)
        end = parse_time_value(str(end_text), time_kind)
        compress_ready_for_range(
            target_conn,
            table,
            spec,
            time_kind,
            start,
            end,
            int(rows),
            space_check,
        )


def copy_small_table(
    source_conn: psycopg.Connection,
    target_conn: psycopg.Connection,
    table: str,
    info: TableInfo,
    bindings: Sequence[SequenceBinding],
    space_check: Callable[[], None],
) -> None:
    source_conn.commit()
    target_conn.commit()
    try:
        source_count = count_all_rows(source_conn, table)
        sequence_states = read_source_sequence_states(source_conn, bindings)
        space_check()
        existing_count = count_all_rows(target_conn, table)
        if existing_count != 0:
            raise UnsafeTargetError(f"目标表非空：{table}")

        source_sql = write_direct_copy_sql(table, info.column_names, True)
        target_sql = write_direct_copy_sql(table, info.column_names, False)
        copy_binary_between(source_conn, target_conn, source_sql, target_sql)

        target_count = count_all_rows(target_conn, table)
        if target_count != source_count:
            raise CopyMismatchError(f"行数不一致：{table}")
        apply_target_sequence_states(target_conn, sequence_states)
        mark_table_complete(target_conn, table, copied_rows=source_count)
        target_conn.commit()
        source_conn.commit()
    except Exception:
        target_conn.rollback()
        source_conn.rollback()
        raise


def copy_large_windowed(
    source_conn: psycopg.Connection,
    target_conn: psycopg.Connection,
    table: str,
    info: TableInfo,
    spec: LargeTableSpec,
    bindings: Sequence[SequenceBinding],
    progress: ProgressRow,
    space_check: Callable[[], None],
) -> None:
    source_conn.commit()
    target_conn.commit()
    time_kind = get_time_kind(info)
    time_column = spec.time_column

    try:
        with source_conn.cursor() as cursor:
            cursor.execute(
                sql.SQL("SELECT min({}), max({}) FROM {}").format(
                    sql.Identifier(time_column),
                    sql.Identifier(time_column),
                    _public_table(table),
                )
            )
            row = cursor.fetchone()
        source_conn.commit()
        minimum = row[0] if row else None
        maximum = row[1] if row else None

        if minimum is None or maximum is None:
            if progress.copied_rows != 0:
                raise MigrationError(f"源表为空但已有迁移进度：{table}")
            restore_sequences_and_complete(
                source_conn, target_conn, table, bindings
            )
            return

        first_start, _ = align_time(minimum, spec.interval_days)
        last_start, _ = align_time(maximum, spec.interval_days)
        final_end = add_time(last_start, spec.interval_days)
        start = first_start

        if progress.resume_at is not None:
            resume_value = parse_time_value(progress.resume_at, time_kind)
            aligned_resume, _ = align_time(resume_value, spec.interval_days)
            if aligned_resume != resume_value:
                raise MigrationError("恢复边界未对齐")
            if resume_value > start:
                start = resume_value

        target_sql = write_direct_copy_sql(table, info.column_names, False)

        while start < final_end:
            end = add_time(start, spec.interval_days)
            start_key = format_time_value(start, time_kind)
            end_key = format_time_value(end, time_kind)

            exists = chunk_progress_exists(target_conn, table, start_key)
            target_conn.commit()
            if exists:
                start = end
                continue

            source_count = count_rows_range(
                source_conn, table, time_column, start, end
            )

            if source_count > 0:
                space_check()
                source_sql = sql.SQL(
                    """
                    COPY (
                        SELECT {}
                        FROM {}
                        WHERE {} >= {}
                          AND {} < {}
                    ) TO STDOUT WITH (FORMAT BINARY)
                    """
                ).format(
                    _ident_list(info.column_names),
                    _public_table(table),
                    sql.Identifier(time_column),
                    sql.Literal(start),
                    sql.Identifier(time_column),
                    sql.Literal(end),
                )
                copy_binary_between(
                    source_conn, target_conn, source_sql, target_sql
                )
                target_count = count_rows_range(
                    target_conn, table, time_column, start, end
                )
                if target_count != source_count:
                    raise CopyMismatchError(f"行数不一致：{table}")
            else:
                target_count = count_rows_range(
                    target_conn, table, time_column, start, end
                )
                if target_count != 0:
                    raise CopyMismatchError(f"目标分块含意外数据：{table}")

            record_chunk_completion(
                target_conn, table, start_key, end_key, source_count
            )
            target_conn.commit()
            source_conn.commit()

            if source_count > 0:
                compress_ready_for_range(
                    target_conn,
                    table,
                    spec,
                    time_kind,
                    start,
                    end,
                    source_count,
                    space_check,
                )
            start = end

        restore_sequences_and_complete(source_conn, target_conn, table, bindings)
    except Exception:
        target_conn.rollback()
        source_conn.rollback()
        raise


def build_stream_query(
    table: str,
    columns: Sequence[str],
    time_column: str,
    resume_value: date | datetime | None,
) -> tuple[sql.Composable, tuple[Any, ...]]:
    parts: list[sql.Composable] = [
        sql.SQL("SELECT {} FROM {}").format(
            _ident_list(columns),
            _public_table(table),
        )
    ]
    params: list[Any] = []
    if resume_value is not None:
        parts.append(
            sql.SQL("WHERE {} >= %s").format(sql.Identifier(time_column))
        )
        params.append(resume_value)
    parts.append(sql.SQL("ORDER BY {}").format(sql.Identifier(time_column)))
    return sql.SQL(" ").join(parts), tuple(params)


def copy_large_streamed(
    source_conn: psycopg.Connection,
    target_conn: psycopg.Connection,
    table: str,
    info: TableInfo,
    spec: LargeTableSpec,
    bindings: Sequence[SequenceBinding],
    progress: ProgressRow,
    space_check: Callable[[], None],
) -> None:
    source_conn.commit()
    target_conn.commit()
    time_kind = get_time_kind(info)
    time_column = spec.time_column
    if time_column not in info.column_names:
        raise MigrationError(f"时间列不参与复制：{table}.{time_column}")

    ordered_columns = (time_column,) + tuple(
        name for name in info.column_names if name != time_column
    )
    target_sql = write_direct_copy_sql(table, ordered_columns, False)

    resume_value: date | datetime | None = None
    if progress.resume_at is not None:
        resume_value = parse_time_value(progress.resume_at, time_kind)
        aligned_resume, _ = align_time(resume_value, spec.interval_days)
        if aligned_resume != resume_value:
            raise MigrationError("恢复边界未对齐")

    query, params = build_stream_query(
        table, ordered_columns, time_column, resume_value
    )

    source_cursor: Any = None
    writer: RowCopyWriter | None = None
    chunk_start: date | datetime | None = None
    chunk_end: date | datetime | None = None
    chunk_rows = 0

    def finish_chunk() -> None:
        nonlocal writer, chunk_start, chunk_end, chunk_rows
        if writer is None or chunk_start is None or chunk_end is None:
            return
        local_start = chunk_start
        local_end = chunk_end
        local_rows = chunk_rows
        active_writer = writer
        writer = None
        active_writer.close()

        target_count = count_rows_range(
            target_conn, table, time_column, local_start, local_end
        )
        if target_count != local_rows:
            raise CopyMismatchError(f"行数不一致：{table}")
        start_key = format_time_value(local_start, time_kind)
        end_key = format_time_value(local_end, time_kind)
        record_chunk_completion(
            target_conn, table, start_key, end_key, local_rows
        )
        target_conn.commit()
        chunk_start = None
        chunk_end = None
        chunk_rows = 0
        compress_ready_for_range(
            target_conn,
            table,
            spec,
            time_kind,
            local_start,
            local_end,
            local_rows,
            space_check,
        )

    try:
        source_cursor = source_conn.cursor(
            name="bp_market_copy_stream",
            binary=True,
        )
        if params:
            source_cursor.execute(query, params)
        else:
            source_cursor.execute(query)

        while True:
            batch = source_cursor.fetchmany(STREAM_FETCH_ROWS)
            if not batch:
                break
            for row in batch:
                time_value = row[0]
                if time_value is None:
                    raise MigrationError(f"时间列为空：{table}")
                start, end = align_time(time_value, spec.interval_days)

                if chunk_start is not None and start < chunk_start:
                    raise MigrationError(f"流式结果时间顺序异常：{table}")
                if chunk_start is not None and start != chunk_start:
                    finish_chunk()

                if chunk_start is None:
                    if resume_value is not None and start < resume_value:
                        raise MigrationError("流式恢复位置异常")
                    space_check()
                    writer = RowCopyWriter(target_conn, target_sql)
                    chunk_start = start
                    chunk_end = end
                    chunk_rows = 0

                writer.write_row(row)
                chunk_rows += 1

        source_cursor.close()
        source_cursor = None
        finish_chunk()
        source_conn.commit()
        restore_sequences_and_complete(source_conn, target_conn, table, bindings)
    except BaseException as exc:
        if writer is not None:
            try:
                writer.abort(exc)
            except Exception:
                pass
            writer = None
        try:
            target_conn.rollback()
        except Exception:
            pass
        try:
            source_conn.rollback()
        except Exception:
            pass
        raise
    finally:
        if source_cursor is not None:
            try:
                source_cursor.close()
            except Exception:
                pass


def compute_verification(
    conn: psycopg.Connection,
    table: str,
    info: TableInfo,
) -> tuple[int, int, int, str]:
    row_expression = sql.SQL("ROW({})").format(_ident_list(info.column_names))
    inner = sql.SQL(
        "SELECT hashtextextended(({})::text, 0::bigint) AS h FROM {}"
    ).format(row_expression, _public_table(table))
    outer = sql.SQL(
        """
        SELECT count(*)::bigint,
               COALESCE(min(h), 0)::bigint,
               COALESCE(max(h), 0)::bigint,
               COALESCE(sum(h::numeric), 0)::text
        FROM ({}) AS q
        """
    ).format(inner)
    with conn.cursor() as cursor:
        cursor.execute(outer)
        row = cursor.fetchone()
    if row is None:
        raise MigrationError(f"校验查询无结果：{table}")
    return int(row[0]), int(row[1]), int(row[2]), str(row[3])


def verify_all(
    source_conn: psycopg.Connection,
    target_conn: psycopg.Connection,
    infos: Mapping[str, TableInfo],
) -> None:
    source_conn.commit()
    target_conn.commit()
    for table in sorted(infos):
        source_result = compute_verification(source_conn, table, infos[table])
        source_conn.commit()
        target_result = compute_verification(target_conn, table, infos[table])
        target_conn.commit()
        if source_result != target_result:
            raise CopyMismatchError(f"校验不一致：{table}")


def get_target_data_directory(
    conn: psycopg.Connection,
    explicit: str | None,
) -> str | None:
    if explicit is not None:
        return explicit
    try:
        with conn.cursor() as cursor:
            cursor.execute("SHOW data_directory")
            row = cursor.fetchone()
        conn.commit()
    except psycopg.Error as exc:
        conn.rollback()
        raise MigrationError(
            "无法读取目标 data_directory，请用 --data-dir 指定 DATA 文件系统路径"
        ) from exc
    return str(row[0]) if row and row[0] else None


def run(args: argparse.Namespace) -> int:
    if args.apply and args.verify_only:
        raise MigrationError("--apply 与 --verify-only 不能同时使用")

    source, target = validate_endpoints(args.source, args.target)
    min_free = validate_min_free_gib(args.min_free_gib)
    include = parse_csv_names(args.tables, "--tables")
    exclude = parse_csv_names(args.exclude, "--exclude")

    source_conn: psycopg.Connection | None = None
    target_conn: psycopg.Connection | None = None

    try:
        source_conn = connect_database(source)
        target_conn = connect_database(target)
        configure_source(source_conn)
        configure_target(target_conn)

        source_identity = read_server_identity(source_conn, source)
        target_identity = read_server_identity(target_conn, target)
        ensure_same_cluster(source_identity, target_identity)

        if not args.apply:
            set_target_read_only(target_conn)

        source_tables = list_public_tables(source_conn, bp_only=True)
        target_tables = list_public_tables(target_conn, bp_only=False)
        selected = select_tables(source_tables, include, exclude)
        target_table_set = set(target_tables)

        infos: dict[str, TableInfo] = {}
        bindings_by_table: dict[str, tuple[SequenceBinding, ...]] = {}

        for table in selected:
            if table not in target_table_set:
                raise MigrationError(f"目标库缺少表：{table}")
            source_columns = introspect_columns(source_conn, table)
            target_columns = introspect_columns(target_conn, table)
            if not source_columns:
                raise MigrationError(f"源表不存在或无列：{table}")
            if not target_columns:
                raise MigrationError(f"目标表不存在或无列：{table}")

            info = build_table_info(table, source_columns, target_columns)
            spec = LARGE_TABLE_SPECS.get(table)
            if spec is not None:
                if spec.time_column not in info.column_names:
                    raise MigrationError(f"时间列不参与复制：{table}.{spec.time_column}")
                info = TableInfo(info.name, info.copy_columns, spec.time_column)
                get_time_kind(info)
            infos[table] = info

            source_sequences = table_sequences(source_conn, table)
            target_sequences = table_sequences(target_conn, table)
            bindings_by_table[table] = build_sequence_bindings(
                table,
                info.copy_columns,
                source_sequences,
                target_sequences,
            )

        edges = find_fk_edges(source_conn, set(selected))
        order = topological_order(
            selected,
            edges,
            tuple(LARGE_TABLE_SPECS.keys()),
        )

        manifest_json, manifest_sha256 = build_manifest(
            source,
            target,
            source_identity.system_identifier,
            target_identity.system_identifier,
            infos,
            bindings_by_table,
        )

        source_conn.commit()
        target_conn.commit()

        nonempty = list_nonempty_public_tables(target_conn, target_tables)
        receipt = read_receipt(target_conn)
        progress = read_all_progress(target_conn) if receipt is not None else {}
        action = evaluate_target_guard(
            nonempty_tables=nonempty,
            receipt=receipt,
            expected_manifest_sha=manifest_sha256,
            expected_manifest_json=manifest_json,
            source_database=source,
            target_database=target,
            source_system_identifier=source_identity.system_identifier,
            target_system_identifier=target_identity.system_identifier,
            expected_tables=selected,
            progress=progress,
        )
        target_conn.commit()

        if not args.verify_only:
            for table in selected:
                if table in LARGE_TABLE_SPECS and not table_is_hypertable(
                    target_conn, table
                ):
                    raise MigrationError(
                        f"目标大表尚未设置为 hypertable：{table}"
                    )
            target_conn.commit()

        if not args.apply and not args.verify_only:
            print(f"演练：未写入；使用 --apply 执行传输（共 {len(order)} 张表）")
            return 0

        if args.verify_only:
            verify_all(source_conn, target_conn, infos)
            print(f"校验通过：{len(order)} 张表")
            return 0

        data_dir: str | None = args.data_dir
        if platform.system() == "Linux" and data_dir is None:
            data_dir = get_target_data_directory(target_conn, None)

        def space_check() -> None:
            check_free_space(data_dir, min_free)

        space_check()

        if action == "initialize":
            create_metadata(
                target_conn,
                manifest_json=manifest_json,
                manifest_sha256=manifest_sha256,
                source_database=source,
                target_database=target,
                source_system_identifier=source_identity.system_identifier,
                target_system_identifier=target_identity.system_identifier,
                tables=selected,
            )

        progress = read_all_progress(target_conn)
        target_conn.commit()
        if set(progress) != set(selected):
            raise UnsafeTargetError("迁移进度清单与当前选择不一致，拒绝继续")

        for table in order:
            row = progress.get(table)
            if row is None:
                raise UnsafeTargetError("迁移进度缺失，拒绝继续")
            info = infos[table]
            spec = LARGE_TABLE_SPECS.get(table)
            bindings = bindings_by_table[table]

            if row.status == "complete":
                if spec is not None:
                    retry_pending_compression(
                        target_conn,
                        table,
                        spec,
                        get_time_kind(info),
                        space_check,
                    )
                if not row.sequences_done:
                    restore_sequences_and_complete(
                        source_conn, target_conn, table, bindings
                    )
                    print(f"已迁移：{table}")
                continue

            if spec is not None:
                retry_pending_compression(
                    target_conn,
                    table,
                    spec,
                    get_time_kind(info),
                    space_check,
                )
                if table in LARGE_TABLE_SPECS or table_is_hypertable(
                    source_conn, table
                ):
                    copy_large_windowed(
                        source_conn,
                        target_conn,
                        table,
                        info,
                        spec,
                        bindings,
                        row,
                        space_check,
                    )
                else:
                    copy_large_streamed(
                        source_conn,
                        target_conn,
                        table,
                        info,
                        spec,
                        bindings,
                        row,
                        space_check,
                    )
            else:
                copy_small_table(
                    source_conn,
                    target_conn,
                    table,
                    info,
                    bindings,
                    space_check,
                )
            print(f"已迁移：{table}")

        if args.verify:
            verify_all(source_conn, target_conn, infos)
        mark_receipt_complete(target_conn)
        print(f"迁移完成：{len(order)} 张表")
        return 0
    finally:
        for conn in (source_conn, target_conn):
            if conn is None:
                continue
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="将 public bp_* 数据复制到隔离的 bp_next 数据库"
    )
    parser.add_argument(
        "--source",
        required=True,
        help="源数据库：postgres 或 bp_regular_rehearsal",
    )
    parser.add_argument(
        "--target",
        required=True,
        help="目标数据库：bp_next 或 bp_next_<字母数字>",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="执行传输；默认仅演练",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="传输完成后执行行哈希校验",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="只校验，不写入",
    )
    parser.add_argument(
        "--tables",
        default=None,
        help="逗号分隔的要迁移 bp_* 表名",
    )
    parser.add_argument(
        "--exclude",
        default=None,
        help="逗号分隔的排除 bp_* 表名",
    )
    parser.add_argument(
        "--min-free-gib",
        type=float,
        default=DEFAULT_MIN_FREE_GIB,
        help="Linux DATA 文件系统最低可用 GiB（不得低于 5）",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="目标 DATA 文件系统上的可读路径",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return run(args)
    except MigrationError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except psycopg.Error as exc:
        print(
            f"数据库错误（SQLSTATE {exc.sqlstate or '未知'}）",
            file=sys.stderr,
        )
        return 1
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"内部错误：{type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
