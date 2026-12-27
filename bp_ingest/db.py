"""PostgreSQL / TimescaleDB 访问层 (psycopg3)。"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Iterable, Iterator, Optional

import psycopg

from .config import DBConfig

logger = logging.getLogger(__name__)


@dataclass
class ConfigRow:
    config_id: int
    symbol: str
    source: str
    category: Optional[str]
    name: Optional[str]
    start_date: Optional[date]
    extra_params: dict
    has_data: bool  # 配置对应行情表是否已有数据(由查询填充)
    adjust: str = "bfq"  # 回测/展示主口径
    adjust_modes: tuple[str, ...] = ("bfq",)  # 需要抓取的全部口径


@dataclass
class QuoteRow:
    trade_date: date
    symbol: str
    source: str
    category: Optional[str]
    name: Optional[str]
    open: Optional[Decimal]
    high: Optional[Decimal]
    low: Optional[Decimal]
    close: Decimal
    volume: Optional[int]
    amount: Optional[Decimal]
    turnover_rate: Optional[Decimal]
    pct_change: Optional[Decimal]
    adjust: str = "bfq"


def open_connection(db: DBConfig) -> psycopg.Connection:
    """打开一个独立连接（调用方负责 commit/rollback/close；供显式管理生命周期的调用方）。"""
    return psycopg.connect(db.conninfo())


@contextmanager
def connect(db: DBConfig) -> Iterator[psycopg.Connection]:
    conn = psycopg.connect(db.conninfo())
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ping(db: DBConfig) -> str:
    """连通性测试, 返回服务器版本字符串。"""
    with connect(db) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT version();")
            row = cur.fetchone()
            return row[0] if row else "unknown"


def fetch_active_configs(
    conn: psycopg.Connection, symbols: Optional[list[str]] = None
) -> list[ConfigRow]:
    """读取有效配置。symbols 非空时按 symbol 过滤(管理员显式单标的, 含停用品种)。
    symbols 为空(全量/调度)时取启用品种(is_selectable=1) **加上汇率源**——
    fx_sina 标的是清洗期折算的依赖(USDCNY/HKDCNY/JPYCNY), is_selectable=FALSE 使其
    不进 /builder 可选池, 但必须被 6h 调度器增量拉取, 否则折算输入会停更。
    """
    sql = """
        SELECT config_id, symbol, source, category, name, start_date, extra_params,
               adjust, adjust_modes
        FROM bp_index_config
        WHERE is_deleted = 0
          AND (managed_by IS NULL)
    """
    params: list = []
    if symbols:
        sql += " AND symbol = ANY(%s)"
        params.append(symbols)
    else:
        sql += " AND (is_selectable = TRUE OR source = 'fx_sina')"
    sql += " ORDER BY source, symbol"

    rows: list[ConfigRow] = []
    with conn.cursor() as cur:
        try:
            cur.execute(sql, params)
        except psycopg.errors.UndefinedColumn:
            # 未应用 77 号迁移的开发库/临时库：退回原查询（此时不存在 managed_by 资产）
            conn.rollback()
            cur.execute(sql.replace(" AND (managed_by IS NULL)", ""), params)
        for r in cur.fetchall():
            rows.append(
                ConfigRow(
                    config_id=r[0],
                    symbol=r[1],
                    source=r[2],
                    category=r[3],
                    name=r[4],
                    start_date=r[5],
                    extra_params=r[6] or {},
                    has_data=False,
                    adjust=(r[7] or "bfq"),
                    adjust_modes=tuple(r[8] or ("bfq",)),
                )
            )
    return rows


def get_last_trade_date(
    conn: psycopg.Connection, symbol: str, source: str, adjust: str = "bfq"
) -> Optional[date]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT max(trade_date) FROM bp_index_quote_daily "
            "WHERE symbol = %s AND source = %s AND adjust = %s",
            (symbol, source, adjust),
        )
        row = cur.fetchone()
        return row[0] if row else None


def get_close_at(
    conn: psycopg.Connection, symbol: str, source: str, trade_date: date, adjust: str = "bfq"
) -> Optional[Decimal]:
    """取某交易日的收盘价; 用于多源降级时把降级源价格重锚到主源口径。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT close FROM bp_index_quote_daily "
            "WHERE symbol = %s AND source = %s AND adjust = %s AND trade_date = %s",
            (symbol, source, adjust, trade_date),
        )
        row = cur.fetchone()
        return row[0] if row else None


def get_quote_updated_at(
    conn: psycopg.Connection, symbol: str, source: str, trade_date: date, adjust: str = "bfq"
) -> Optional[datetime]:
    """单日行情行的 updated_at; 无行则 None。用于判断盘中脏 close 是否需收盘后重拉。"""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT updated_at FROM bp_index_quote_daily
            WHERE symbol = %s AND source = %s AND adjust = %s AND trade_date = %s
            """,
            (symbol, source, adjust, trade_date),
        )
        row = cur.fetchone()
        return row[0] if row else None


def get_prev_close(
    conn: psycopg.Connection, symbol: str, source: str, before_date: date, adjust: str = "bfq"
) -> Optional[Decimal]:
    """取 before_date 之前最近一个交易日的收盘价, 用于 pct_change 基准。"""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT close FROM bp_index_quote_daily
            WHERE symbol = %s AND source = %s AND adjust = %s AND trade_date < %s
            ORDER BY trade_date DESC
            LIMIT 1
            """,
            (symbol, source, adjust, before_date),
        )
        row = cur.fetchone()
        return row[0] if row else None


_UPSERT_SQL = """
INSERT INTO bp_index_quote_daily
    (trade_date, symbol, source, adjust, category, name,
     open, high, low, close, volume, amount, turnover_rate, pct_change)
VALUES
    (%(trade_date)s, %(symbol)s, %(source)s, %(adjust)s, %(category)s, %(name)s,
     %(open)s, %(high)s, %(low)s, %(close)s, %(volume)s, %(amount)s,
     %(turnover_rate)s, %(pct_change)s)
ON CONFLICT (symbol, source, adjust, trade_date) DO UPDATE SET
    category      = EXCLUDED.category,
    name          = EXCLUDED.name,
    open          = EXCLUDED.open,
    high          = EXCLUDED.high,
    low           = EXCLUDED.low,
    close         = EXCLUDED.close,
    volume        = EXCLUDED.volume,
    amount        = EXCLUDED.amount,
    turnover_rate = EXCLUDED.turnover_rate,
    pct_change    = EXCLUDED.pct_change,
    updated_at    = now()
"""


def upsert_quotes(conn: psycopg.Connection, rows: Iterable[QuoteRow]) -> int:
    """幂等写入行情。返回处理行数。"""
    payload = [
        {
            "trade_date": r.trade_date,
            "symbol": r.symbol,
            "source": r.source,
            "adjust": r.adjust,
            "category": r.category,
            "name": r.name,
            "open": r.open,
            "high": r.high,
            "low": r.low,
            "close": r.close,
            "volume": r.volume,
            "amount": r.amount,
            "turnover_rate": r.turnover_rate,
            "pct_change": r.pct_change,
        }
        for r in rows
    ]
    if not payload:
        return 0
    with conn.cursor() as cur:
        cur.executemany(_UPSERT_SQL, payload)
    return len(payload)


def mark_sync_success(
    conn: psycopg.Connection,
    config_id: int,
    start_date_writeback: Optional[date] = None,
) -> None:
    """记录同步成功; start_date_writeback 非空时回写(仅当当前为空)。"""
    if start_date_writeback is not None:
        sql = """
            UPDATE bp_index_config
            SET last_sync_at = now(),
                last_error = NULL,
                start_date = COALESCE(start_date, %s)
            WHERE config_id = %s
        """
        params = (start_date_writeback, config_id)
    else:
        sql = """
            UPDATE bp_index_config
            SET last_sync_at = now(), last_error = NULL
            WHERE config_id = %s
        """
        params = (config_id,)
    with conn.cursor() as cur:
        cur.execute(sql, params)


def mark_sync_error(conn: psycopg.Connection, config_id: int, error: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE bp_index_config SET last_error = %s WHERE config_id = %s",
            (error[:2000], config_id),
        )