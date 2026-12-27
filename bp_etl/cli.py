"""bp_etl CLI：run / service / health（rebuild/verify 由 T11 追加）。"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time

from bp_etl.config import load_etl_config
from bp_etl.datasets import get_runners
from bp_etl.orchestrator import CN, Orchestrator
from bp_etl.registry import REGISTRY


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m bp_etl", description="统一行情 ETL")
    parser.add_argument("--log-level", default=None)
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="手动执行单个 dataset 的波次（默认 1 波）")
    run_p.add_argument("--dataset", required=True, choices=sorted(REGISTRY))
    run_p.add_argument("--adjust", default=None, help="bfq/hfq；nav 数据集省略")
    run_p.add_argument("--date", default=None, help="目标交易日 YYYY-MM-DD（默认按收盘确认推断）")
    run_p.add_argument("--waves", type=int, default=1, help="连续波次数（未达标自动退避重试）")
    run_p.add_argument("--force", action="store_true", help="忽略已完成状态/退避，强制重跑")
    run_p.add_argument("--json", action="store_true", help="以 JSON 输出结果")

    sub.add_parser("service", help="常驻调度（PM2 bp-etl 使用，无限追赶）")

    health_p = sub.add_parser("health", help="打印 dataset 状态/最近运行/backlog")
    health_p.add_argument("--dataset", default=None)
    health_p.add_argument("--limit", type=int, default=10)

    rebuild_p = sub.add_parser("rebuild", help="历史单锚重建（A股 hfq 全量 / 港股ETF 源收敛+补缺）")
    rebuild_p.add_argument("--dataset", default="all", choices=["all", "a_stock", "hk_stock", "etf"])
    rebuild_p.add_argument("--since", default="2020-01-01")
    rebuild_p.add_argument("--limit", type=int, default=0, help="仅处理前 N 只（冒烟）")
    rebuild_p.add_argument("--force", action="store_true")
    rebuild_p.add_argument("--mode", default="delta", choices=["delta", "full"],
                          help="delta=只补缺失 hfq 日期（默认，快）；full=整段重写历史")
    rebuild_p.add_argument("--json", action="store_true")

    verify_p = sub.add_parser("verify", help="重建/日常校验（覆盖、比率漂移）")
    verify_p.add_argument("--sample", type=int, default=100)
    verify_p.add_argument("--out", default=None, help="输出 JSON 路径")
    return parser


def _setup_logging(level: str | None) -> None:
    logging.basicConfig(
        level=getattr(logging, (level or "INFO").upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )


def _wave_dict(result: object) -> dict:
    return {
        "dataset": getattr(result, "dataset", None),
        "adjust": getattr(result, "adjust", None),
        "trade_date": str(getattr(result, "trade_date", "")),
        "wave": getattr(result, "wave", None),
        "fetched": getattr(result, "fetched", None),
        "written": getattr(result, "written", None),
        "coverage": round(getattr(result, "coverage", 0.0), 6),
        "ok": getattr(result, "ok", None),
        "skipped": getattr(result, "skipped", None),
        "skip_reason": getattr(result, "skip_reason", ""),
    }


def cmd_run(args: argparse.Namespace) -> int:
    from bp_etl.guard import heavy_lock, require_memory

    config = load_etl_config()
    require_memory()
    orchestrator = Orchestrator(config, runners=get_runners(config))
    runner = orchestrator.runners[args.dataset]
    keys = ("nav",) if runner.spec.value_kind == "nav" else runner.spec.adjust_modes
    adjusts = [args.adjust] if args.adjust else list(keys)
    trade_date = None
    if args.date:
        from datetime import date

        trade_date = date.fromisoformat(args.date)
    results = []
    with heavy_lock():
        for adjust in adjusts:
            for wave in range(1, args.waves + 1):
                outcome = orchestrator.run_wave(
                    args.dataset, adjust, trade_date=trade_date, wave=wave, force=args.force
                )
                results.append(_wave_dict(outcome))
                if outcome.ok or outcome.skipped:
                    break
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=1))
    else:
        for item in results:
            print(item)
    return 0


def cmd_service(_args: argparse.Namespace) -> int:
    from datetime import time as dt_time

    from bp_etl.guard import mem_available_mb

    config = load_etl_config()
    if config.mode == "off":
        # 常驻空转：避免 PM2 autorestart 因 exit 0 反复拉起；改 env 后 pm2 restart 即生效
        print("BP_ETL_MODE=off：ETL 未启用（常驻等待；修改 .env 后 pm2 restart bp-etl --update-env）", flush=True)
        while True:
            time.sleep(3600)
    orch = Orchestrator(config, runners=get_runners(config))
    memory_min = int(os.getenv("BP_ETL_MIN_MEM_MB", "500") or "500")
    critical_min = int(os.getenv("BP_ETL_CRITICAL_MEM_MB", "120") or "120")
    logger = logging.getLogger(__name__)
    logger.info("bp-etl service 启动: mode=%s relay_sg=%s relay2=%s", config.mode, config.relay_sg, config.relay_prologue)

    def _in_priority_window(now: dt_time) -> bool:
        """15:00-23:00 为当日行情优先窗口：先跑计划波次，backlog 留到夜间/凌晨。"""
        return dt_time(15, 0) <= now <= dt_time(23, 0)

    while True:
        try:
            available = mem_available_mb()
            # 内存分级：极低（< critical）整轮暂停；偏低（< memory_min）只暂停重活 backlog，
            # 当日波次照常（12-24/25 晚间整轮内存门跳过 hk_stock/fund_nav 导致漏日）。
            if available is not None and available < critical_min:
                logger.warning(
                    "可用内存 %sMB < %sMB（极低），ETL 暂停本轮（等待重活结束）",
                    available, critical_min,
                )
                time.sleep(120)
                continue
            low_mem = available is not None and available < memory_min
            due = orch.run_due()
            ran = any(not getattr(item, "skipped", True) for item in due)
            # 收盘优先窗口内：只要有计划波次在进行/刚完成，就先不跑 backlog（避免长尾拖慢当日 SLA）
            now_time = orch._now_fn().astimezone(CN).time()
            if not _in_priority_window(now_time) and not ran:
                if low_mem:
                    logger.warning(
                        "可用内存 %sMB < %sMB，跳过 backlog 本轮（等待重活结束）",
                        available, memory_min,
                    )
                else:
                    orch.run_backlog(limit=1)
        except KeyboardInterrupt:
            logger.info("bp-etl 收到中断信号，退出")
            return 0
        except Exception:  # noqa: BLE001 - 单轮失败不终止常驻
            logger.exception("ETL 轮次异常（继续下一轮）")
        try:
            time.sleep(60)
        except KeyboardInterrupt:
            logger.info("bp-etl 收到中断信号，退出")
            return 130


def cmd_health(args: argparse.Namespace) -> int:
    config = load_etl_config()
    from bp_ingest.db import connect

    with connect(config.db) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT dataset, last_success_date, last_run_id, updated_at FROM bp_etl_dataset_state ORDER BY dataset")
            states = [dict(zip(("dataset", "last_success_date", "last_run_id", "updated_at"), row)) for row in cur.fetchall()]
            params: list = []
            sql = (
                "SELECT dataset, trade_date, wave, status, achieved_coverage, rows_written,"
                " started_at, finished_at FROM bp_etl_run"
            )
            if args.dataset:
                sql += " WHERE dataset = %s"
                params.append(args.dataset)
            sql += " ORDER BY run_id DESC LIMIT %s"
            params.append(args.limit)
            cur.execute(sql, params)
            runs = [dict(zip(("dataset", "trade_date", "wave", "status", "coverage", "rows", "started_at", "finished_at"), row)) for row in cur.fetchall()]
            cur.execute(
                "SELECT dataset, count(*), min(trade_date), max(trade_date) FROM bp_etl_backlog GROUP BY dataset ORDER BY dataset"
            )
            backlog = [dict(zip(("dataset", "pending", "oldest", "newest"), row)) for row in cur.fetchall()]
    payload = {
        "mode": config.mode,
        "states": [{k: (str(v) if k in ("last_success_date", "updated_at") else v) for k, v in s.items()} for s in states],
        "recent_runs": [{k: (str(v) if k in ("trade_date", "started_at", "finished_at") else v) for k, v in r.items()} for r in runs],
        "backlog": [{k: (str(v) if k in ("oldest", "newest") else v) for k, v in b.items()} for b in backlog],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=1, default=str))
    return 0


def cmd_rebuild(args: argparse.Namespace) -> int:
    from datetime import date

    from bp_etl.guard import heavy_lock, require_memory
    from bp_etl.rebuild import rebuild

    config = load_etl_config()
    require_memory()
    with heavy_lock():
        reports = rebuild(
        config,
        args.dataset,
        since=date.fromisoformat(args.since),
            limit=args.limit or None,
            force=args.force,
            mode=args.mode,
        )
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=1))
    else:
        for report in reports:
            print(report)
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    from bp_etl.verify import verify_rebuild

    config = load_etl_config()
    payload = verify_rebuild(config, sample=args.sample)
    text = json.dumps(payload, ensure_ascii=False, indent=1, default=str)
    if args.out:
        import pathlib

        pathlib.Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.log_level)
    if args.command == "run":
        return cmd_run(args)
    if args.command == "service":
        return cmd_service(args)
    if args.command == "health":
        return cmd_health(args)
    if args.command == "rebuild":
        return cmd_rebuild(args)
    if args.command == "verify":
        return cmd_verify(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())