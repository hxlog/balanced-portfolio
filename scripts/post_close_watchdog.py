#!/usr/bin/env python3
"""收盘后数据时效性看门狗 (post-close freshness watchdog).

目标：交易日收盘后按 SLA 尽快把 8+ 类数据更新到当日；落后时按数据集执行
安全的自愈动作（重启 bp-etl / 重跑估值 / 重跑指数行情 / 重跑 CFFEX / 触发组合
自动更新），并把结果写入日志与 /var/log/bp-watchdog-latest.json。

用法:
  python scripts/post_close_watchdog.py            # 检查 + 自愈
  python scripts/post_close_watchdog.py --dry-run  # 只报告
  python scripts/post_close_watchdog.py --strict   # 有 SL0 未达标时 exit 1（供 cron/告警）

SLO（交易日，北京时间；deadline 之后仍未达标视为 breach）：
  cffex 17:00 | a_stock 15:35 | etf 15:40 | hk_stock 17:00 | legacy_index 17:00
  index_quotes 17:30（同日免费源；T+1 完整性由 daily_data_audit 判定）
  index_valuation 17:00 | fund_nav 21:00 | market_valuation 21:30 | mvi 23:30
  组合自动更新：目标 = 当日 21:45（或各组合 MIN(last_clean_date) 追平后 20 分钟内）

设计原则：
- 只做「幂等 + 可重入」的动作，所有子进程都带 flock 或 timeout；
- 不直接改数据、不伪造缺失值；
- 免费源不可得的数据（如 15 只无源指数）不视为 watchdog 失败，只在 detail 记录。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from zoneinfo import ZoneInfo  # noqa: E402

CN = ZoneInfo("Asia/Shanghai")

# dataset -> (deadline, 自愈动作)
SLO: dict[str, dict] = {
    # 截止时间 = bp_etl.registry.target_time（设计 SLA）+ 10 分钟缓冲；
    # cffex/index_quotes/valuation 由官方/免费源发布时点决定。
    "cffex": {"deadline": time(17, 0), "action": "cffex"},
    "a_stock": {"deadline": time(16, 40), "action": "restart_etl"},
    "etf": {"deadline": time(16, 40), "action": "restart_etl"},
    "hk_stock": {"deadline": time(17, 40), "action": "restart_etl"},
    "legacy_index": {"deadline": time(16, 50), "action": "restart_etl"},
    "index_quotes": {"deadline": time(17, 30), "action": "index_quotes"},
    "index_valuation": {"deadline": time(17, 0), "action": "valuation"},
    "fund_nav": {"deadline": time(21, 10), "action": "restart_etl"},
    "market_valuation": {"deadline": time(21, 30), "action": "market_valuation"},
    "mvi": {"deadline": time(23, 30), "action": "mvi"},
}

LOG_PATH = Path("/var/log/bp-watchdog.log")
LATEST_PATH = Path("/var/log/bp-watchdog-latest.json")
ETL_STALE_MINUTES = 45


def now_cn() -> datetime:
    return datetime.now(CN)


def _pm2_restart(name: str) -> dict:
    try:
        out = subprocess.run(
            ["pm2", "restart", name, "--update-env"],
            capture_output=True, text=True, timeout=120,
        )
        return {"action": f"pm2 restart {name}", "ok": out.returncode == 0,
                "detail": (out.stderr or out.stdout or "")[-500:]}
    except Exception as exc:  # noqa: BLE001
        return {"action": f"pm2 restart {name}", "ok": False, "detail": str(exc)[:300]}


STAMP_DIR = Path("/tmp")


def _cooldown_ok(action: str, seconds: int) -> bool:
    """动作冷却，避免看门狗与 cron 重复劳动。"""
    stamp = STAMP_DIR / f"bp-watchdog-{action}.stamp"
    try:
        if stamp.exists() and (datetime.now().timestamp() - stamp.stat().st_mtime) < seconds:
            return False
    except OSError:
        pass
    try:
        stamp.write_text(str(int(datetime.now().timestamp())), encoding="utf-8")
    except OSError:
        pass
    return True


def _run(args: list[str], action: str, *, timeout: int = 1800,
         lock: str | None = None) -> dict:
    env = dict(os.environ)
    env.setdefault("BP_LOG_LEVEL", "INFO")
    if lock:
        # 与 cron 共用 flock：已有任务在跑时直接跳过，不排队也不并发。
        args = ["flock", "-n", lock] + args
    try:
        proc = subprocess.run(
            args, cwd=str(ROOT), env=env, timeout=timeout,
            capture_output=True, text=True,
        )
        return {"action": action, "ok": proc.returncode == 0,
                "detail": (proc.stdout or proc.stderr or "")[-800:]}
    except Exception as exc:  # noqa: BLE001
        return {"action": action, "ok": False, "detail": str(exc)[:300]}


def _etl_last_run(conn) -> datetime | None:
    """最近一次 ETL 活动时间：进行中的波次 started_at 也算「有推进」。"""
    with conn.cursor() as cur:
        cur.execute("SELECT greatest(max(started_at), max(finished_at)) FROM bp_etl_run")
        row = cur.fetchone()
    value = row[0] if row else None
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=ZoneInfo("UTC"))


def _portfolio_lag(conn) -> dict:
    """组合数据日期与全站最新完整交易日的差距（只读）。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*), max(data_as_of_date) FROM bp_portfolio WHERE status <> 'running'"
        )
        total, newest = cur.fetchone()
        cur.execute(
            "SELECT p.portfolio_id FROM bp_portfolio p"
            " WHERE p.status <> 'running' AND p.data_as_of_date IS NOT NULL"
            " ORDER BY p.data_as_of_date ASC, p.portfolio_id ASC LIMIT 8"
        )
        lagging = [row[0] for row in cur.fetchall()]
    return {"total": int(total or 0),
            "newest_data_as_of": newest.isoformat() if newest else None,
            "lagging_sample": lagging}


def collect(conn, now: datetime) -> tuple[list[dict], list[str]]:
    from bp_api.freshness import build_payload
    from bp_ingest.db import connect  # noqa: F401  (类型提示用)

    payload = build_payload(conn, now=now)
    items = payload.get("data") or []
    meta = payload.get("meta") or {}
    latest_complete = meta.get("latest_complete_date") or payload.get("latest_complete_date")
    expected = meta.get("expected_date") or payload.get("expected_date")
    report: list[dict] = []
    breaches: list[str] = []
    for item in items:
        key = str(item.get("dataset"))
        slo = SLO.get(key)
        if slo is None:
            continue
        as_of = item.get("as_of")
        status = item.get("status")
        meta = item.get("meta") or {}
        coverage = item.get("coverage") or {}
        same_day_ratio = meta.get("coverage") if isinstance(meta, dict) else None
        ok = bool(as_of and expected and as_of >= expected)
        # index_quotes 的 as_of 已是当日但同日免费源覆盖可能不足：按覆盖率给出子状态。
        if key == "index_quotes" and ok:
            meta_cov = item.get("coverage") or {}
            ratio = float(meta_cov.get("ratio") or same_day_ratio or 0.0)
            if ratio and ratio < 0.6:
                ok = False
                item_note = f"同日免费源覆盖 {ratio:.0%}"
            else:
                item_note = None
        else:
            item_note = item.get("note")
        # v3 四类（A 股/港股/ETF/基金）的 as_of 可能已当日，但覆盖率不足时仍是
        # 「假新鲜」：2026-12-08 港股 bfq 腾讯源域名被 WAF，as_of=当日但覆盖仅 66%，
        # 旧逻辑不告警。这里按 registry.coverage_min 判覆盖（同 ETL 门控口径）。
        if ok and key in ("a_stock", "hk_stock", "etf", "fund_nav"):
            try:
                from bp_etl.registry import REGISTRY  # noqa: PLC0415

                min_ratio = float(REGISTRY[key].coverage_min)
            except Exception:  # noqa: BLE001 - registry 异常时不新增失败
                min_ratio = 0.0
            cov_ratio = None
            if isinstance(coverage, dict):
                cov_ratio = coverage.get("ratio")
            if cov_ratio is None:
                cov_ratio = same_day_ratio
            if min_ratio and cov_ratio is not None and float(cov_ratio) < min_ratio:
                ok = False
                item_note = f"覆盖率 {float(cov_ratio):.1%} < {min_ratio:.0%}"
        deadline_passed = now.time() >= slo["deadline"]
        breach = deadline_passed and not ok
        if breach:
            breaches.append(key)
        report.append({
            "dataset": key,
            "as_of": as_of,
            "expected": expected,
            "status": status,
            "coverage": coverage.get("ratio") if coverage else same_day_ratio,
            "deadline": slo["deadline"].strftime("%H:%M"),
            "deadline_passed": deadline_passed,
            "ok": ok,
            "breach": breach,
            "note": item_note,
        })
    return report, breaches


def remediate(conn, report: list[dict], now: datetime, dry_run: bool) -> list[dict]:
    actions: list[dict] = []
    by_key = {item["dataset"]: item for item in report}
    etl_last = _etl_last_run(conn)
    etl_stale = (
        etl_last is None
        or (now - etl_last) > timedelta(minutes=ETL_STALE_MINUTES)
    )
    need_restart = any(
        item["breach"] and SLO[item["dataset"]]["action"] == "restart_etl"
        for item in report
    )
    if need_restart and etl_stale and _cooldown_ok("restart-etl", 1200):
        if dry_run:
            return [{"action": "pm2 restart bp-etl", "ok": True, "detail": "dry-run"}]
        actions.append(_pm2_restart("bp-etl"))
        return actions

    for key, item in by_key.items():
        if not item["breach"]:
            continue
        action = SLO[key]["action"]
        if action == "restart_etl":
            continue  # 由上面的 ETL 判断统一处理
        if action == "index_quotes":
            # 指数行情由 /etc/cron.d/bp-index-quotes-free 每 15 分钟跑一次；
            # 看门狗只报告同日免费源覆盖，不重复启动长任务（会与 cron 抢资源）。
            actions.append({"action": "index_quotes (cron-owned)",
                            "ok": True, "detail": "由 bp-index-quotes-free cron 负责"})
            continue
        if dry_run:
            actions.append({"action": action, "ok": True, "detail": "dry-run"})
            continue
        if action == "cffex":
            if not _cooldown_ok("cffex", 600):
                continue
            actions.append(_run(
                [sys.executable, "-m", "bp_ingest", "cffex-incremental"],
                "cffex-incremental", timeout=900, lock="/tmp/bp-cffex.lock",
            ))
        elif action == "valuation":
            if not _cooldown_ok("valuation", 1800):
                continue
            actions.append(_run(
                [sys.executable, "-m", "bp_ingest.valuation_run", "--skip-if-complete"],
                "valuation_run --skip-if-complete", timeout=1800,
                lock="/tmp/bp-valuation.lock",
            ))
        elif action == "market_valuation":
            if not _cooldown_ok("market-valuation", 1800):
                continue
            actions.append(_run(
                [sys.executable, "-m", "bp_ingest.market_valuation"],
                "market_valuation", timeout=600, lock="/tmp/bp-bp-market-valuation.lock",
            ))
        elif action == "mvi":
            if not _cooldown_ok("mvi", 1800):
                continue
            actions.append(_run(
                [sys.executable, "scripts/compute_mvi.py"],
                "compute_mvi", timeout=900, lock="/tmp/bp-bp-mvi.lock",
            ))
    return actions


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="post_close_watchdog")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )
    from bp_ingest.config import load_config
    from bp_ingest.db import connect

    now = now_cn()
    today = now.date()
    weekday = today.weekday()
    app = load_config()
    with connect(app.db) as conn:
        calendar_today = None
        with conn.cursor() as cur:
            cur.execute(
                "SELECT is_trading FROM bp_trading_calendar WHERE market='CN' AND cal_date=%s",
                (today,),
            )
            row = cur.fetchone()
            calendar_today = bool(row[0]) if row else None
        if calendar_today is None:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT is_trading FROM bp_trading_calendar WHERE cal_date=%s",
                    (today,),
                )
                row = cur.fetchone()
                calendar_today = bool(row[0]) if row else weekday < 5
        if not calendar_today:
            print(json.dumps({"trading_day": False, "date": today.isoformat()}, ensure_ascii=False))
            return 0
        report, breaches = collect(conn, now)
        portfolio = _portfolio_lag(conn)
        actions = remediate(conn, report, now, args.dry_run) if breaches else []
        after, after_breaches = collect(conn, now) if actions and not args.dry_run else (report, breaches)

    summary = {
        "generated_at": now.isoformat(),
        "trading_day": True,
        "slo": {key: value["deadline"].strftime("%H:%M") for key, value in SLO.items()},
        "breaches_before": breaches,
        "breaches_after": after_breaches,
        "actions": actions,
        "portfolio": portfolio,
        "datasets": after,
    }
    text = json.dumps(summary, ensure_ascii=False, indent=1, default=str)
    print(text)
    try:
        LATEST_PATH.write_text(text + "\n", encoding="utf-8")
    except OSError:
        pass
    if args.strict and after_breaches:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())