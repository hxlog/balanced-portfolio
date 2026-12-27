# -*- coding: utf-8 -*-
"""自动解决 bp_etl_quality_issue 中「候选行已丢弃 / 过期」的未解决告警。

规则（2026-12-27 二次审计 A7）：
1. sanitize 类（high_lt_close / low_gt_close / high_lt_open / low_gt_open /
   non_positive_price / close_non_positive）：对应非法候选行已被 sanitize_bars 丢弃、
   从未落库；超过 --sanitize-age-days 天仍 open 的标记 resolved（保留当日用于可见性）；
2. 其余任何 open 问题超过 --max-age-days 天自动过期（每日 audit:* 重复报告等）。

默认 dry-run；--apply 才写库，目标库守卫 bp_next / bp_next_*。
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Optional, Sequence

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TARGET_DB = ("bp_next", "bp_next_x")
SANITIZE_KINDS = (
    "high_lt_close",
    "low_gt_close",
    "high_lt_open",
    "low_gt_open",
    "non_positive_price",
    "close_non_positive",
)


def connect_pg():
    import psycopg  # noqa: PLC0415

    from bp_ingest.config import load_config  # noqa: PLC0415

    return psycopg.connect(load_config().db.conninfo())


def ensure_target(conn) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
    db = str(row[0]) if row else ""
    if db not in TARGET_DB:
        raise RuntimeError(f"refusing to run on database={db!r}, target={'/'.join(TARGET_DB)}")
    return db


def run(args: argparse.Namespace) -> int:
    conn = connect_pg()
    try:
        db = ensure_target(conn) if args.apply else "dry-run"
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM bp_etl_quality_issue WHERE resolved_at IS NULL"
            )
            open_before = int(cur.fetchone()[0])
            s_where = (
                "resolved_at IS NULL AND kind = ANY(%s)"
                " AND created_at < now() - make_interval(days => %s)"
            )
            cur.execute(
                f"SELECT count(*) FROM bp_etl_quality_issue WHERE {s_where}",
                (list(SANITIZE_KINDS), args.sanitize_age_days),
            )
            sanitize_n = int(cur.fetchone()[0])
            cur.execute(
                "SELECT count(*) FROM bp_etl_quality_issue WHERE resolved_at IS NULL"
                " AND created_at < now() - make_interval(days => %s)",
                (args.max_age_days,),
            )
            stale_n = int(cur.fetchone()[0])
            print(
                f"[quality-resolve] db={db} open={open_before} sanitize_targets={sanitize_n}"
                f" stale_targets={stale_n} apply={bool(args.apply)}",
                flush=True,
            )
            if args.apply:
                # 先解决 sanitize 候选（其余类中满足 max_age 的再处理）
                cur.execute(
                    f"UPDATE bp_etl_quality_issue SET resolved_at = now(),"
                    f" resolved_by = 'auto_resolve',"
                    f" resolved_note = 'sanitize_dropped: invalid candidate bar was not persisted'"
                    f" WHERE {s_where}",
                    (list(SANITIZE_KINDS), args.sanitize_age_days),
                )
                # 其余 stale
                cur.execute(
                    "UPDATE bp_etl_quality_issue SET resolved_at = now(),"
                    " resolved_by = 'auto_resolve',"
                    " resolved_note = 'auto: stale unresolved issue expired'"
                    " WHERE resolved_at IS NULL"
                    " AND created_at < now() - make_interval(days => %s)",
                    (args.max_age_days,),
                )
                conn.commit()
                cur.execute(
                    "SELECT dataset, kind, count(*) FROM bp_etl_quality_issue"
                    " WHERE resolved_at IS NULL GROUP BY 1,2 ORDER BY 3 DESC LIMIT 20"
                )
                print("remaining open:", cur.fetchall(), flush=True)
            else:
                conn.rollback()
        return 0
    finally:
        conn.close()


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Resolve stale / sanitized bp_etl_quality_issue rows")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--sanitize-age-days", type=int, default=1)
    p.add_argument("--max-age-days", type=int, default=7)
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
