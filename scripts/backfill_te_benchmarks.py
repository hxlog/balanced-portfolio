# -*- coding: utf-8 -*-
"""跟踪误差基准序列回填：中证官网 index-perf → bp_index_quote_daily (csindex_perf, bfq)。

背景（2026-12-27 数据层审计 A2）：
- `ads.fund_tracking_latest` 中 506 只基金是 `missing_benchmark_series`，涉及 184 个基准指数代码；
- `scripts/sync_tracking_error.py` 的基准口径固定为 `bp_index_quote_daily(source='csindex_perf', adjust='bfq')`，
  其中 162 个中证系代码（000xxx / 930xxx / 931xxx / ...）尚未回填行情；
- 本脚本低速拉取 [start, end] 官方日线并幂等 upsert，供 TE 重算使用。

安全 / 治理：
- 默认 dry-run（只打印）；`--apply` 才写库，守卫 bp_next / bp_next_x；
- 逐代码节流（--sleep + 随机抖动）；遇 403/429/5xx/超时指数退避重试，连续阻断则中止（已写入的提交保留，
  复跑自动跳过已有代码 → 断点续跑）；
- 源返回的指数名与 bp_index_master.name 不兼容（如代码撞号）则记 `name_mismatch` 跳过；
- 周末行、非正收盘价、区间外行全部过滤；同 trade_date 去重后按日期排序；pct_change 由 close 计算；
- 不属于中证指数的代码（HSI / NDX / TPX / SGESHAU / 399xxx 等）API 返回空 → 记 `empty` 跳过，
  仍保留 missing_benchmark_series（fail-closed，不造数）。

用法：
    python -m scripts.backfill_te_benchmarks --codes-file /tmp/te_bench_codes.txt --apply
    python -m scripts.backfill_te_benchmarks --all-missing --sleep 1.5 --apply
"""
from __future__ import annotations

import argparse
import importlib.util
import random
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "csindex_perf"
ADJUST = "bfq"
TARGET_DB = ("bp_next", "bp_next_x")
DEFAULT_START = date(2024, 12, 1)
DEFAULT_END = date(2026, 12, 25)

_BLOCK_MARKERS = (
    "403",
    "429",
    "Forbidden",
    "Too Many Requests",
    "HTTP Error 5",
    "Server Error",
    "Timeout",
    "timed out",
    "ConnectionError",
    "Connection refused",
    "RemoteDisconnected",
    "ConnectionReset",
)


def _load_iqf() -> Any:
    path = ROOT / "scripts" / "index_quotes_free.py"
    spec = importlib.util.spec_from_file_location("index_quotes_free", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("index_quotes_free", mod)
    spec.loader.exec_module(mod)
    return mod


def read_codes(path: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            code = raw.strip()
            if not code or code.startswith("#") or code in seen:
                continue
            seen.add(code)
            out.append(code)
    return out


def is_block_error(exc: BaseException) -> bool:
    text = f"{type(exc).__name__}: {exc}"
    return any(marker in text for marker in _BLOCK_MARKERS)


def _as_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def prepare_rows(
    code: str,
    bars: Sequence[dict[str, Any]],
    master_name: Optional[str],
    *,
    start: date,
    end: date,
    name_compatible: Optional[Callable[[Any, Any], bool]] = None,
) -> tuple[str, list[dict[str, Any]]]:
    """把 index-perf bars 归一为待写入行。返回 (status, rows)。

    status: ok / empty / name_mismatch
    """
    src_name = next((b.get("index_name") for b in bars if b.get("index_name")), None)
    if src_name and master_name and name_compatible is not None:
        if not name_compatible(master_name, src_name):
            return "name_mismatch", []

    by_date: dict[date, dict[str, Any]] = {}
    for bar in bars:
        td = _as_date(bar.get("trade_date"))
        close = bar.get("close")
        if td is None or close is None:
            continue
        try:
            close_f = float(close)
        except (TypeError, ValueError):
            continue
        if close_f <= 0 or td.weekday() >= 5 or td < start or td > end:
            continue
        # 同交易日重复时以后出现的为准（API 分页重叠时后页更新）
        by_date[td] = {**bar, "trade_date": td, "close": close_f}

    if not by_date:
        return "empty", []

    name = master_name or src_name or code
    rows: list[dict[str, Any]] = []
    prev_close: Optional[float] = None
    for td in sorted(by_date):
        bar = by_date[td]
        close_f = bar["close"]
        pct = ((close_f / prev_close - 1.0) * 100.0) if (prev_close and prev_close > 0) else None
        volume = bar.get("volume")
        rows.append(
            {
                "trade_date": td,
                "symbol": code,
                "source": SOURCE,
                "category": "index",
                "name": name,
                "open": bar.get("open"),
                "high": bar.get("high"),
                "low": bar.get("low"),
                "close": close_f,
                "volume": int(volume) if volume is not None and float(volume) >= 0 else None,
                "amount": bar.get("amount"),
                "turnover_rate": None,
                "pct_change": pct,
                "adjust": ADJUST,
            }
        )
        prev_close = close_f
    return "ok", rows


# ---------------------------------------------------------------------------
# DB 访问（lazy import，单测可不连库）
# ---------------------------------------------------------------------------
def connect_pg():
    import psycopg  # noqa: PLC0415

    from bp_ingest.config import load_config  # noqa: PLC0415

    cfg = load_config()
    return psycopg.connect(cfg.db.conninfo())


def ensure_target(conn: Any) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        db = cur.fetchone()[0]
    if db not in TARGET_DB:
        raise RuntimeError(f"refusing to run on database={db}, target={'/'.join(TARGET_DB)}")
    return db


def load_master_names(conn: Any, codes: Sequence[str]) -> dict[str, str]:
    if not codes:
        return {}
    with conn.cursor() as cur:
        cur.execute("SELECT index_code, name FROM bp_index_master WHERE index_code = ANY(%s)", (list(codes),))
        return {r[0]: r[1] for r in cur.fetchall() if r[0]}


def load_existing_codes(conn: Any, codes: Sequence[str]) -> set[str]:
    if not codes:
        return set()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT symbol FROM bp_index_quote_daily"
            " WHERE source = %s AND adjust = %s AND symbol = ANY(%s)",
            (SOURCE, ADJUST, list(codes)),
        )
        return {r[0] for r in cur.fetchall() if r[0]}


def load_missing_benchmark_codes(conn: Any) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT benchmark_code FROM ads.fund_tracking_latest"
            " WHERE missing_status = 'missing_benchmark_series'"
            "   AND benchmark_code IS NOT NULL"
            " ORDER BY benchmark_code"
        )
        return [r[0] for r in cur.fetchall() if r[0]]


def write_rows(conn: Any, rows: Sequence[dict[str, Any]]) -> int:
    from bp_ingest.db import QuoteRow, upsert_quotes  # noqa: PLC0415

    total = 0
    for i in range(0, len(rows), 500):
        chunk = [QuoteRow(**r) for r in rows[i : i + 500]]
        total += upsert_quotes(conn, chunk)
    conn.commit()
    return total


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def run(args: argparse.Namespace) -> int:
    iqf = _load_iqf()
    conn = connect_pg()
    try:
        db = ensure_target(conn)
        if args.codes_file:
            codes = read_codes(args.codes_file)
        else:
            codes = load_missing_benchmark_codes(conn)
        master = load_master_names(conn, codes)
        existing = load_existing_codes(conn, codes)
        todo = [c for c in codes if c not in existing]
        if args.limit:
            todo = todo[: args.limit]
        print(
            f"[backfill-te-bench] db={db} codes={len(codes)} already={len(existing)} todo={len(todo)}"
            f" apply={bool(args.apply)} sleep={args.sleep}",
            flush=True,
        )
        stats = {"ok": 0, "empty": 0, "name_mismatch": 0, "error": 0, "rows": 0}
        consecutive_blocks = 0
        for idx, code in enumerate(todo, 1):
            attempt = 0
            bars: Optional[list[dict[str, Any]]] = None
            while True:
                try:
                    bars = iqf.fetch_csindex(code, "CSI", args.start, args.end)
                    break
                except Exception as exc:  # noqa: BLE001
                    blocked = is_block_error(exc)
                    if blocked:
                        consecutive_blocks += 1
                    if attempt >= args.max_retries:
                        stats["error"] += 1
                        print(f"[{idx}/{len(todo)}] error {code} {type(exc).__name__}: {str(exc)[:120]}", flush=True)
                        if blocked and consecutive_blocks >= args.max_consecutive_blocks:
                            print(
                                f"[backfill-te-bench] abort: {consecutive_blocks} consecutive blocked responses"
                                f" (progress committed; rerun to resume)",
                                flush=True,
                            )
                            return 2
                        break
                    backoff = min(args.backoff_base * (2 ** attempt), 300.0) if blocked else 5.0 * (attempt + 1)
                    print(
                        f"[{idx}/{len(todo)}] retry {code} attempt={attempt + 1} blocked={blocked}"
                        f" err={type(exc).__name__}: {str(exc)[:100]} sleep={backoff:.0f}s",
                        flush=True,
                    )
                    time.sleep(backoff)
                    attempt += 1
                    continue
                break
            if bars is not None:
                consecutive_blocks = 0
                status, rows = prepare_rows(
                    code,
                    bars,
                    master.get(code),
                    start=args.start,
                    end=args.end,
                    name_compatible=iqf.name_compatible,
                )
                stats[status] = stats.get(status, 0) + 1
                if status == "ok":
                    if args.apply:
                        stats["rows"] += write_rows(conn, rows)
                    print(
                        f"[{idx}/{len(todo)}] ok {code} n={len(rows)}"
                        f" {rows[0]['trade_date']}..{rows[-1]['trade_date']} {rows[0]['name']}",
                        flush=True,
                    )
                else:
                    src_name = next((b.get("index_name") for b in bars if b.get("index_name")), None)
                    print(
                        f"[{idx}/{len(todo)}] {status} {code} master={master.get(code)!r} src={src_name!r}",
                        flush=True,
                    )
            if idx < len(todo):
                time.sleep(max(0.0, args.sleep + random.uniform(0, args.jitter)))
        print(f"[backfill-te-bench] done {stats}", flush=True)
        return 0
    finally:
        conn.close()


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Backfill TE benchmark index series (csindex_perf bfq)")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--codes-file", help="每行一个指数代码")
    src.add_argument(
        "--all-missing",
        action="store_true",
        help="从 ads.fund_tracking_latest 派生 missing_benchmark_series 的代码",
    )
    p.add_argument("--start", type=date.fromisoformat, default=DEFAULT_START)
    p.add_argument("--end", type=date.fromisoformat, default=DEFAULT_END)
    p.add_argument("--sleep", type=float, default=1.5, help="每个代码之间的基础间隔秒数")
    p.add_argument("--jitter", type=float, default=0.5)
    p.add_argument("--max-retries", type=int, default=3)
    p.add_argument("--max-consecutive-blocks", type=int, default=3)
    p.add_argument("--backoff-base", type=float, default=60.0)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--apply", action="store_true")
    args = p.parse_args(argv)
    if not args.codes_file and not args.all_missing:
        p.error("需要 --codes-file 或 --all-missing")
    if args.start > args.end:
        p.error("--start 不能晚于 --end")
    return args


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
