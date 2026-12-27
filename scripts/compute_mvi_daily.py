# -*- coding: utf-8 -*-
"""日频 MVI 研究 CLI（锁定方法版本 ``mvi_daily_v2``）：``python -m scripts.compute_mvi_daily``。

用法：
  python -m scripts.compute_mvi_daily                 # 只计算并输出证据
  python -m scripts.compute_mvi_daily --as-of YYYY-MM-DD
  python -m scripts.compute_mvi_daily --apply         # 写研究表/证据表；门禁通过则自动发布

约束 / 发布策略（用户 2026-12-27 批准）：
- 只使用显式 psycopg 环境（BP_DATABASE_URL / DATABASE_URL / PGDATABASE 等），
  不加载 .env、不调用旧配置模块；
- 目标数据库必须是 bp_next 或 bp_next_*；
- 即使样本不足、来源缺失或自动门禁不通过，也始终输出 evidence JSON；
- 「达标即自动公开」：validation.passed == True（阈值硬编码在 bp_api/quant/mvi_daily_v2.py，
  且与 ddl/104 的 bp_mvi_published 严格视图一致）时写 bp_mvi_publication(status='approved',
  approved_by='auto_gate:mvi_daily_v2', evidence_hash=日表 evidence_hash)；不达标只写研究表，
  并撤销本版本此前的批准。公开读取永远只走 bp_mvi_published，绝不兜底旧周频。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from typing import Any

import psycopg

# 允许从仓库根目录直接执行 python -m scripts.compute_mvi_daily
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from bp_api.quant.mvi_daily import _json_safe  # noqa: E402
from bp_api.quant.mvi_daily_v2 import (  # noqa: E402
    persist_research_v2,
    run_research_v2,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def _valid_target_database(name: str) -> bool:
    return name == "bp_next" or name.startswith("bp_next_")


def connect_bp_next() -> psycopg.Connection:
    """显式 psycopg 连接并校验库名，禁止误连旧库或 postgres。"""
    dsn = os.getenv("BP_DATABASE_URL") or os.getenv("DATABASE_URL")
    if dsn:
        conn = psycopg.connect(dsn)
    elif os.getenv("PGDATABASE"):
        conn = psycopg.connect()
    else:
        raise RuntimeError(
            "缺少显式 psycopg 环境：请设置 BP_DATABASE_URL / DATABASE_URL / "
            "PGDATABASE，且目标库必须是 bp_next 或 bp_next_*"
        )
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            row = cur.fetchone()
        dbname = str(row[0]) if row and row[0] else ""
        if not _valid_target_database(dbname):
            raise RuntimeError(
                f"拒绝连接数据库 {dbname!r}：仅允许 bp_next 或 bp_next_*"
            )
    except Exception:
        conn.close()
        raise
    return conn


def _resolve_as_of(conn: psycopg.Connection, requested: str | None) -> date:
    if requested:
        as_of = date.fromisoformat(requested)
        if as_of > date.today():
            raise ValueError("--as-of 不能晚于今天")
        return as_of
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT max(cal_date)
              FROM bp_trading_calendar
             WHERE is_trading
               AND cal_date <= CURRENT_DATE
            """
        )
        row = cur.fetchone()
    if row and row[0] is not None:
        return row[0]
    return date.today()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="日频 MVI 研究 v2：输出证据；--apply 写研究表，门禁通过自动发布"
    )
    parser.add_argument(
        "--as-of",
        dest="as_of",
        default=None,
        help="研究截止交易日 YYYY-MM-DD；默认取交易日历最新真实交易日",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="写入 bp_mvi_daily / bp_mvi_research_evidence；validation.passed 为真时自动发布 bp_mvi_publication",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    conn = connect_bp_next()
    try:
        try:
            as_of = _resolve_as_of(conn, args.as_of)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2

        result = run_research_v2(conn, as_of)
        apply_summary: dict[str, Any] | None = None
        if args.apply:
            conn.autocommit = False
            with conn.transaction():
                apply_summary = persist_research_v2(conn, result, apply=True)

        payload: dict[str, Any] = {
            "evidence": result["evidence"],
            "apply": apply_summary,
        }
        print(
            json.dumps(
                _json_safe(payload),
                ensure_ascii=False,
                indent=2,
                allow_nan=False,
            )
        )
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
