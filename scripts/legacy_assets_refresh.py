#!/usr/bin/env python3
"""旧链资产（商品/债券/美股 ETF/全球指数）收盘后刷新。

背景：旧 bp-ingest 小时调度退役后，bp_etl 的 legacy_index 波次仍用旧 ingest 逐
标的抓取，且东财（etf_em）被反爬时每个标的要重试 4 次（约 40s），几百只 ETF
会把波次拖到数小时；指数已由 scripts/index_quotes_free.py 覆盖，ETF 由 bp_etl
etf 数据集覆盖。真正没有新链路 owner 的是：
  - cmdty_main_sina（商品主连）
  - bond_csi_treasury（中债收益率）
  - crypto_yfinance（VOO/IEF/SGOV/TLT/VXUS/IAUM 等美股 ETF）
  - global_index_em（标普500 等全球指数）
  - etf_em 中「v3 ETF 表没有、只存在于旧链」的少数 ETF（如 159399）

本脚本只刷新「组合实际持有、且属于上述 source」的标的，抓取 + 清洗一次完成，
通常在 1-3 分钟内结束（~20 个标的），保证组合能按最新完整交易日更新。

用法:
  python scripts/legacy_assets_refresh.py
  python scripts/legacy_assets_refresh.py --dry-run
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TARGET_SOURCES = (
    "cmdty_main_sina",
    "bond_csi_treasury",
    "crypto_yfinance",
    "global_index_em",
)


def _symbols(conn) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT a.symbol FROM bp_portfolio_asset a"
            " WHERE a.source = ANY(%s)"
            "    OR (a.source = 'etf_em' AND NOT EXISTS ("
            "        SELECT 1 FROM bp_etf_quote_daily e WHERE e.etf_code = a.symbol"
            "    ))"
            " UNION"
            # 汇率是外币资产清洗的输入：旧链退役后没有独立任务更新 fx_sina；
            # 汇率晚一天 → 港股/标普500 等 clean 就晚一天（2026-12-04 HSTECH 卡 12-02 的根因）。
            " SELECT DISTINCT c.symbol FROM bp_index_config c"
            " WHERE c.source = 'fx_sina' AND c.is_deleted = 0"
            " ORDER BY 1",
            (list(TARGET_SOURCES),),
        )
        return [row[0] for row in cur.fetchall()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="legacy_assets_refresh")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    from bp_ingest.config import load_config
    from bp_ingest.db import connect

    app = load_config()
    with connect(app.db) as conn:
        symbols = _symbols(conn)
    if not symbols:
        print(json.dumps({"symbols": [], "skipped": True}, ensure_ascii=False))
        return 0
    print(json.dumps({"symbols": symbols}, ensure_ascii=False))
    if args.dry_run:
        return 0
    py = str(ROOT / ".venv" / "bin" / "python")
    env = None
    ingest = subprocess.run(
        [py, "-m", "bp_ingest", "run", "--symbols", *symbols, "--no-clean"],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=900,
    )
    print((ingest.stdout or "")[-4000:])
    print((ingest.stderr or "")[-4000:], file=sys.stderr)
    clean = subprocess.run(
        [py, "-m", "bp_ingest", "clean", "--symbols", *symbols],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=900,
    )
    print((clean.stdout or "")[-3000:])
    print((clean.stderr or "")[-3000:], file=sys.stderr)
    ok = ingest.returncode == 0 and clean.returncode == 0
    print(json.dumps({"ok": ok, "ingest": ingest.returncode, "clean": clean.returncode}))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())