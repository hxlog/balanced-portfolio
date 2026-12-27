"""市场治理迁移的源码契约测试与可选真实 PostgreSQL 验证。"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

SQL_PATH = Path(__file__).resolve().parents[2] / "ddl" / "90_market_governance.sql"


@pytest.fixture(scope="module")
def sql() -> str:
    assert SQL_PATH.is_file(), f"missing migration: {SQL_PATH}"
    return SQL_PATH.read_text(encoding="utf-8")


def test_target_guard_and_header(sql: str) -> None:
    assert "PostgreSQL 18" in sql
    assert "TimescaleDB 2.28+" in sql
    assert "current_database() NOT IN ('bp_next', 'bp_next_x', 'bp_test')" in sql
    assert "RAISE EXCEPTION" in sql
    assert "server_version_num" in sql


def test_additive_idempotent_and_no_destructive_ddl(sql: str) -> None:
    assert "ADD COLUMN IF NOT EXISTS" in sql
    assert "CREATE TABLE IF NOT EXISTS" in sql
    assert "CREATE OR REPLACE FUNCTION" in sql
    assert "CREATE OR REPLACE VIEW" in sql
    assert "CREATE INDEX IF NOT EXISTS" in sql

    forbidden = [
        r"\bDROP\s+TABLE\b",
        r"\bDROP\s+COLUMN\b",
        r"\bDROP\s+SCHEMA\b",
        r"\bDROP\s+VIEW\b",
        r"\bDELETE\s+FROM\b",
        r"\bTRUNCATE\b",
        r"\bUPDATE\s+public\.",
    ]
    for pattern in forbidden:
        assert not re.search(pattern, sql, re.I), pattern


def test_required_master_columns_and_https(sql: str) -> None:
    assert "ADD COLUMN IF NOT EXISTS benchmark text" in sql
    assert "ADD COLUMN IF NOT EXISTS listed_at date" in sql
    assert "ADD COLUMN IF NOT EXISTS delisted_at date" in sql
    for col in (
        "methodology_url text",
        "methodology_summary text",
        "methodology_checked_at timestamptz",
    ):
        assert f"ADD COLUMN IF NOT EXISTS {col}" in sql
    assert "methodology_url ~ '^https://[^[:space:]]+$'" in sql
    assert "COMMENT ON COLUMN public.bp_fund_master.benchmark" in sql
    assert "COMMENT ON COLUMN public.bp_etf_master.listed_at" in sql
    assert "COMMENT ON COLUMN public.bp_etf_master.delisted_at" in sql
    assert "COMMENT ON COLUMN public.bp_index_master.methodology_url" in sql


def test_fund_alias_overlap_exclusion(sql: str) -> None:
    assert "CREATE TABLE IF NOT EXISTS public.bp_fund_alias" in sql
    assert "PRIMARY KEY (alias, valid_from)" in sql
    assert "REFERENCES public.bp_fund_master(fund_code)" in sql
    assert "CHECK (alias <> fund_code)" in sql
    assert "CREATE EXTENSION IF NOT EXISTS btree_gist" in sql
    assert "EXCLUDE USING gist" in sql
    assert "(daterange(valid_from, valid_to, '[]')) WITH &&" in sql
    assert "WHERE (verified_at IS NOT NULL)" in sql


def test_observation_schema_and_dedup(sql: str) -> None:
    assert "CREATE TABLE IF NOT EXISTS public.bp_etl_observation" in sql
    assert "observed_at timestamptz NOT NULL DEFAULT clock_timestamp()" in sql
    assert "published_at timestamptz," in sql
    assert "published_at timestamptz NOT NULL" not in sql
    assert "PRIMARY KEY (dataset, symbol, source, effective_date, observed_at)" in sql
    assert "REFERENCES public.bp_etl_run(run_id)" in sql
    assert "ON CONFLICT (dataset, symbol, source, effective_date)" in sql
    assert "last_payload IS NOT DISTINCT FROM EXCLUDED.last_payload" in sql
    assert "last_published_at IS NOT DISTINCT FROM EXCLUDED.last_published_at" in sql
    assert "RETURN NULL" in sql
    assert "A->B->A" in sql
    assert "CREATE TRIGGER trg_bp_etl_observation_dedup" in sql
    assert "public.bp_etl_observation_insert" in sql


def test_pit_function_no_lookahead(sql: str) -> None:
    assert "FUNCTION public.bp_etl_observation_asof" in sql
    assert "o.observed_at <= p_as_of" in sql
    assert "(o.published_at IS NULL OR o.published_at <= p_as_of)" in sql


def test_source_policy_default_deny(sql: str) -> None:
    assert "CREATE TABLE IF NOT EXISTS public.bp_source_policy" in sql
    assert "allow_web boolean NOT NULL DEFAULT FALSE" in sql
    assert "allow_mcp boolean NOT NULL DEFAULT FALSE" in sql
    assert "PRIMARY KEY (dataset, source)" in sql
    assert not re.search(r"INSERT\s+INTO\s+public\.bp_source_policy", sql, re.I)


def test_logical_schemas_and_readonly_security_invoker_views(sql: str) -> None:
    for schema in ("ods", "dwd", "ads"):
        assert f"CREATE SCHEMA IF NOT EXISTS {schema}" in sql

    views = (
        "ods.bp_etl_observation",
        "dwd.bp_etl_observation_revision",
        "ads.bp_dataset_freshness",
    )
    for view in views:
        create_pattern = (
            rf"CREATE OR REPLACE VIEW {re.escape(view)}\s+"
            rf"WITH \(security_invoker = true\)"
        )
        assert re.search(create_pattern, sql, re.I | re.S), view
        revoke_pattern = (
            rf"REVOKE\s+INSERT,\s+UPDATE,\s+DELETE\s+ON\s+"
            rf"{re.escape(view)}\s+FROM\s+PUBLIC"
        )
        assert re.search(revoke_pattern, sql, re.I), view

    assert "GREATEST(o.observed_at, COALESCE(o.published_at, o.observed_at)) AS available_from" in sql
    assert "LEAD(b.available_from) OVER (" in sql
    assert "PARTITION BY b.dataset, b.symbol, b.source, b.effective_date" in sql
    assert "GROUP BY o.dataset" in sql
    assert "max(o.observed_at) AS last_observed_at" in sql
    assert "max(o.effective_date) AS max_effective_date" in sql


def test_dataset_lineage_physics_and_method_versions(sql: str) -> None:
    assert "CREATE TABLE IF NOT EXISTS public.bp_dataset_lineage" in sql
    for col in (
        "source_schema",
        "source_table",
        "target_schema",
        "target_table",
        "relation_kind",
        "method_version",
    ):
        assert col in sql
    for relation in (
        "quote_to_clean",
        "nav_to_clean",
        "clean_to_valuation",
        "clean_to_tracking",
    ):
        assert relation in sql
    assert "NULLS NOT DISTINCT" in sql


def test_all_comment_on_have_chinese_and_units(sql: str) -> None:
    pattern = re.compile(
        r"COMMENT\s+ON\s+(?:TABLE|COLUMN|FUNCTION|VIEW)\s+.+?\s+IS\s+'((?:''|[^'])*)'\s*;",
        re.I | re.S,
    )
    comments = pattern.findall(sql)
    assert len(comments) >= 50, f"expected many COMMENT ON statements, got {len(comments)}"
    for body in comments:
        assert re.search(r"[\u4e00-\u9fff]", body), body
        assert "单位" in body, body


def test_created_objects_have_comments(sql: str) -> None:
    for table in (
        "bp_fund_alias",
        "bp_etl_observation",
        "bp_etl_observation_head",
        "bp_source_policy",
        "bp_dataset_lineage",
    ):
        assert f"COMMENT ON TABLE public.{table} IS" in sql

    for view in (
        "ods.bp_etl_observation",
        "dwd.bp_etl_observation_revision",
        "ads.bp_dataset_freshness",
    ):
        assert f"COMMENT ON VIEW {view} IS" in sql

    assert "COMMENT ON FUNCTION public.bp_etl_observation_dedup() IS" in sql
    assert "COMMENT ON FUNCTION public.bp_etl_observation_insert(" in sql
    assert "COMMENT ON FUNCTION public.bp_etl_observation_asof(" in sql


def test_no_triggers_on_large_history_tables(sql: str) -> None:
    triggers = re.findall(
        r"CREATE\s+TRIGGER\s+\w+\s+BEFORE\s+\w+\s+ON\s+([\w.]+)",
        sql,
        re.I,
    )
    assert triggers == ["public.bp_etl_observation"]
    for table in (
        "bp_stock_quote_daily",
        "bp_index_quote_daily",
        "bp_etf_quote_daily",
        "bp_fund_nav_daily",
    ):
        assert f"ON public.{table}" not in sql


@pytest.mark.skipif(
    os.getenv("BP_RUN_GOVERNANCE_PG") != "1",
    reason="set BP_RUN_GOVERNANCE_PG=1 and BP_GOVERNANCE_PG_DSN for real PostgreSQL check",
)
def test_real_postgres_optional(sql: str) -> None:
    psycopg = pytest.importorskip("psycopg")
    dsn = os.getenv("BP_GOVERNANCE_PG_DSN")
    if not dsn:
        pytest.skip("BP_GOVERNANCE_PG_DSN is not set")

    with psycopg.connect(dsn, autocommit=True) as conn:
        db = conn.execute("SELECT current_database()").fetchone()[0]
        if db not in {"bp_next", "bp_next_x", "bp_test"}:
            pytest.skip(f"refusing to run outside bp_next/bp_next_x/bp_test: {db}")

        version = int(conn.execute("SHOW server_version_num").fetchone()[0])
        if version < 180000:
            pytest.skip(f"PostgreSQL 18+ required, got {version}")

        conn.execute(sql)
        conn.execute(sql)  # idempotent rerun

        conn.execute("BEGIN")
        try:
            dataset = f"pytest_governance_{os.getpid()}"
            inserted = []
            for payload in ('{"v":"A"}', '{"v":"A"}', '{"v":"B"}', '{"v":"A"}'):
                row = conn.execute(
                    "SELECT public.bp_etl_observation_insert("
                    " %s, %s, %s, %s::date, %s::jsonb)",
                    (dataset, "SYM", "src", "2025-01-02", payload),
                ).fetchone()
                inserted.append(row[0])
            assert inserted == [1, 0, 1, 1]

            count = conn.execute(
                "SELECT count(*) FROM public.bp_etl_observation"
                " WHERE dataset = %s AND symbol = %s AND source = %s"
                " AND effective_date = %s::date",
                (dataset, "SYM", "src", "2025-01-02"),
            ).fetchone()[0]
            assert count == 3

            pit_dataset = f"pytest_pit_{os.getpid()}"
            conn.execute(
                "SELECT public.bp_etl_observation_insert("
                " %s, %s, %s, %s::date, %s::jsonb, %s::timestamptz, NULL, %s::timestamptz)",
                (
                    pit_dataset,
                    "SYM",
                    "src",
                    "2025-01-03",
                    '{"v":1}',
                    "2025-01-05T00:00:00+00",
                    "2025-01-01T00:00:00+00",
                ),
            )

            before_publish = conn.execute(
                "SELECT count(*) FROM public.bp_etl_observation_asof("
                " %s, %s, %s, %s::date, %s::timestamptz)",
                (
                    pit_dataset,
                    "SYM",
                    "src",
                    "2025-01-03",
                    "2025-01-04T00:00:00+00",
                ),
            ).fetchone()[0]
            assert before_publish == 0

            after_publish = conn.execute(
                "SELECT count(*) FROM public.bp_etl_observation_asof("
                " %s, %s, %s, %s::date, %s::timestamptz)",
                (
                    pit_dataset,
                    "SYM",
                    "src",
                    "2025-01-03",
                    "2025-01-06T00:00:00+00",
                ),
            ).fetchone()[0]
            assert after_publish == 1
        finally:
            conn.execute("ROLLBACK")
