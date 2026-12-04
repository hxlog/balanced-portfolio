"""手动执行指数估值抓取（首次回填 / 补跑 / 排查）。

用法:
  python -m bp_ingest valuation-run            # 抓取最近交易日并落库 + 重算分位
  python -m bp_ingest valuation-run --as-of 2026-11-13
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import urllib.request
from datetime import date

from .config import load_config, setup_logging
from .db import connect
from .valuation_ingest import run_valuation_ingest

logger = logging.getLogger(__name__)

REVALIDATE_PATH = "/api/revalidate/valuation"


def ping_valuation_revalidate() -> bool:
    """估值落库后失效 Next 的 valuation cacheTag；失败只告警不阻塞任务。

    历史缺口：valuation ingest 落库后没有任何 revalidate 调用，页面 cacheLife("hours")
    会让数据在 TTL 内仍显示旧日期（2026-12-02 估值页滞后原因之一）。
    """
    token = os.getenv("BP_INTERNAL_REVALIDATE_TOKEN")
    if not token:
        logger.warning("BP_INTERNAL_REVALIDATE_TOKEN 未配置，跳过 valuation revalidate")
        return False
    base = (os.getenv("BP_WEB_INTERNAL_URL") or "http://127.0.0.1:3000").rstrip("/")
    try:
        req = urllib.request.Request(
            base + REVALIDATE_PATH,
            method="POST",
            headers={"X-Internal-Token": token},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode("utf-8", "replace")
        logger.info("valuation revalidate: %s %s", resp.status, body[:200])
        return True
    except Exception as exc:  # noqa: BLE001 - 缓存失效失败不阻塞采集
        logger.warning("valuation revalidate 失败（TTL 兜底）: %s", exc)
        return False


def is_complete() -> bool:
    """最近确认交易日的主口径估值是否已完成；供 16:xx 早跑 cron 跳过重复抓取。"""
    from .valuation_job import coverage, theoretical_latest_trade_date

    app = load_config()
    with connect(app.db) as conn:
        as_of = theoretical_latest_trade_date(conn)
        if as_of is None:
            return False
        done, total, fallback_missing = coverage(conn, as_of)
    ratio = (done / total) if total else 0.0
    return bool(total and ratio >= 0.99 and not fallback_missing)


def run(cli_as_of: date | None = None, *, skip_if_complete: bool = False) -> dict:
    if skip_if_complete and cli_as_of is None and is_complete():
        ping_valuation_revalidate()
        logger.info("估值已完备，跳过本轮抓取")
        return {"status": "complete", "skipped": True}
    from .valuation_job import theoretical_latest_trade_date

    app = load_config()
    with connect(app.db) as conn:
        conn.autocommit = False
        # 平安 updateDate 在次日开盘前会滚到「今天」但数据仍是上一交易日快照；
        # 显式指定 --as-of 的回填不受限制，日常调度只允许写到最近已确认交易日。
        max_trade_date = (
            None if cli_as_of is not None else theoretical_latest_trade_date(conn)
        )
        summary = run_valuation_ingest(
            conn, as_of=cli_as_of, max_trade_date=max_trade_date
        )
        conn.commit()
    ping_valuation_revalidate()
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bp_ingest.valuation_run")
    parser.add_argument("--as-of", dest="as_of", default=None, help="指定交易日 YYYY-MM-DD")
    parser.add_argument(
        "--skip-if-complete",
        action="store_true",
        help="已到最近确认交易日且主口径>=99%%时跳过（供收盘后高频 cron 使用）",
    )
    args = parser.parse_args(argv)
    setup_logging()
    as_of = date.fromisoformat(args.as_of) if args.as_of else None
    summary = run(as_of, skip_if_complete=args.skip_if_complete)
    logger.info("估值抓取完成: %s", json.dumps(summary, ensure_ascii=False, default=str))
    print(json.dumps(summary, ensure_ascii=False, default=str))
    return 0 if not (summary.get("errors") and summary.get("indices", 0) == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())