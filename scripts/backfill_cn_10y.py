#!/usr/bin/env python3
"""回补十年期国债收益率（中债国债收益率曲线）历史到 bp_macro_series。

背景（2026-12-05）
------------------
估值/MVI 的 cn_10y_yield 只有 2021-01 起（平安 BOND10_TREND 只给近几年），
「10Y 缺口」导致债券收益率图与 ERP 参考窗口偏短。中债官网（chinabond.com.cn）
的国债收益率曲线自 2006 年起可免费获取，akshare 的 bond_china_yield 封装了该接口。

口径
----
- 只取「中债国债收益率曲线」的 10 年列（与平安 bond10 完全一致：2021 年重叠日
  实测 3.178/3.1176/2.7754 三点逐位相同）；
- 按 (series_code, trade_date) 幂等 upsert，**不覆盖**已有行（ON CONFLICT DO NOTHING）；
- series_code='cn_10y_yield'，unit='%'，source='chinabond'。

运行注意
--------
生产服务器 import akshare 约 200-300MB 内存；请在 ETL 空闲时（nice/ionice）运行，
或按 docs/ops 的「本地抓取 CSV + psql \copy」流程离线导入。本脚本仅一次性回补，
不进入 cron。
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import date

logger = logging.getLogger("backfill_cn_10y")


def fetch_year(year: int):
    """返回 [(date, value)]；年份无数据返回空列表。"""
    import akshare as ak  # 延迟导入：避免仅 --help 时就吃内存
    import pandas as pd

    frame = ak.bond_china_yield(start_date=f"{year}0101", end_date=f"{year}1231")
    if frame is None or frame.empty:
        return []
    gov = frame[frame["曲线名称"].astype(str).str.contains("国债收益率曲线")]
    rows: list[tuple[date, float]] = []
    for _, row in gov.iterrows():
        trade_date = pd.to_datetime(row.get("日期"), errors="coerce")
        value = pd.to_numeric(row.get("10年"), errors="coerce")
        if pd.isna(trade_date) or pd.isna(value):
            continue
        rows.append((trade_date.date(), float(value)))
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="回补 cn_10y_yield 历史（中债国债 10Y）")
    parser.add_argument("--start-year", type=int, default=2006)
    parser.add_argument("--end-year", type=int, default=date.today().year - 1)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    rows: list[tuple[date, float]] = []
    for year in range(args.start_year, args.end_year + 1):
        try:
            yearly = fetch_year(year)
        except Exception as exc:  # noqa: BLE001 - 单年失败继续，最后统一报告
            logger.warning("year %s 抓取失败: %s", year, exc)
            continue
        logger.info("year %s rows=%d", year, len(yearly))
        rows.extend(yearly)
    rows = sorted(set(rows))
    logger.info("合计 %d 行（%s ~ %s）", len(rows), rows[0][0] if rows else None, rows[-1][0] if rows else None)
    if args.dry_run or not rows:
        return 0

    from bp_ingest.config import load_config
    from bp_ingest.db import connect

    with connect(load_config().db) as conn:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO bp_macro_series (series_code, trade_date, value, unit, source)"
                " VALUES ('cn_10y_yield', %s, %s, '%', 'chinabond')"
                " ON CONFLICT (series_code, trade_date) DO NOTHING",
                rows,
            )
        conn.commit()
    logger.info("写入完成（已存在的交易日自动跳过）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
