# -*- coding: utf-8 -*-
"""为 bp_index_tracker_fund 的交易所前缀基金代码（SH/SZ+6 位）写入已核实别名 → bp_fund_alias。

背景：bp_index_tracker_fund 以带前缀代码（如 SH560780）登记跟踪基金，而 bp_fund_master /
em_lsjz 净值与观测均以裸 6 位代码为键。bp_fund_alias 为空时：
  - scripts/sync_fund_history.py --tracked 全部报「缺少覆盖区间的已核实别名」；
  - bp_etl/datasets/fund_nav.py 的 tracked 集合为空（跟踪基金不保留增长率/分红）。

规则（确定性、可复核）：alias = SH/SZ + 6 位裸码，fund_code = 裸码，仅当裸码存在于
bp_fund_master 时写入；valid_from=2000-01-01、valid_to=NULL、verified_at=now()、
source='exchange_prefix_verified'。不覆盖已有别名行；不删除任何行；默认 dry-run。
"""
from __future__ import annotations

import argparse
import re
from typing import Iterable, Sequence

import psycopg

PREFIXED = re.compile(r"^(SH|SZ)(\d{6})$")
VALID_FROM = "2000-01-01"
SOURCE = "exchange_prefix_verified"


def plan_aliases(tracked: Iterable[str], master_codes: set[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """返回 (可写入的 (alias, fund_code) 列表, 无法匹配 master 的 tracked 代码列表)。"""
    aliases: list[tuple[str, str]] = []
    unmatched: list[str] = []
    seen: set[str] = set()
    for raw in sorted({str(c).strip() for c in tracked if str(c or "").strip()}):
        if raw in seen:
            continue
        seen.add(raw)
        m = PREFIXED.match(raw)
        if m and m.group(2) in master_codes:
            aliases.append((raw, m.group(2)))
        else:
            unmatched.append(raw)
    return aliases, unmatched


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="播种 bp_fund_alias（跟踪基金前缀代码别名）")
    parser.add_argument("--apply", action="store_true", help="写库（默认 dry-run 仅统计）")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    with psycopg.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
        db = str(row[0]) if row and row[0] is not None else ""
        if not (db == "bp_next" or db.startswith("bp_next_")):
            print(f"拒绝执行：目标库 {db!r} 不是 bp_next / bp_next_*")
            return 2
        cur.execute("SELECT DISTINCT fund_code FROM bp_index_tracker_fund ORDER BY 1")
        tracked = [r[0] for r in cur.fetchall() if r and r[0]]
        cur.execute("SELECT fund_code FROM bp_fund_master")
        master_codes = {str(r[0]) for r in cur.fetchall() if r and r[0]}
        aliases, unmatched = plan_aliases(tracked, master_codes)
        inserted = 0
        if args.apply:
            for alias, bare in aliases:
                cur.execute(
                    "INSERT INTO public.bp_fund_alias"
                    " (alias, fund_code, valid_from, valid_to, source, verified_at)"
                    " VALUES (%s, %s, %s::date, NULL, %s, now())"
                    # 无目标 ON CONFLICT：同时吸收 PK 冲突与 verified 别名排他约束
                    # （bp_fund_alias_confirmed_no_overlap）冲突，已有别名行绝不覆盖。
                    " ON CONFLICT DO NOTHING",
                    (alias, bare, VALID_FROM, SOURCE),
                )
                inserted += int(cur.rowcount or 0)
            conn.commit()
        print(
            f"db={db} tracked={len(tracked)} aliases={len(aliases)} "
            f"unmatched={len(unmatched)} inserted={inserted} apply={args.apply}"
        )
        if unmatched:
            print("unmatched: " + ",".join(unmatched[:50]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
