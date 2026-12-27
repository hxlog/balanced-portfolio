"""CLI for isolated BTCUSDT/ETHUSDT USD-M perpetual daily sync.

Run:
    python -m scripts.sync_binance_duo --start 2021-12-01 --end 2026-12-26 \
        --cache-dir PATH [--apply] [--offline] [--fetch-only] [--recent]
"""
from __future__ import annotations

import argparse
import json
from datetime import date
from typing import Any, Optional, Sequence

from bp_ingest.binance_duo import (
    SYMBOLS,
    ConfigurationError,
    SyncOptions,
    parse_symbols,
    run_sync,
)


def _emit(event: dict[str, Any]) -> None:
    print(json.dumps(event, ensure_ascii=False, sort_keys=True, default=str), flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Isolated BTCUSDT/ETHUSDT USD-M perpetual daily history/incremental sync"
    )
    parser.add_argument("--start", help="UTC start date YYYY-MM-DD")
    parser.add_argument("--end", help="UTC end date YYYY-MM-DD")
    parser.add_argument("--cache-dir", required=True, help="local validated response cache directory")
    parser.add_argument("--apply", action="store_true", help="write to verified bp_next* DB")
    parser.add_argument("--offline", action="store_true", help="replay only local cache; no network")
    parser.add_argument("--fetch-only", action="store_true", help="fetch/cache only; never write DB")
    parser.add_argument("--recent", action="store_true", help="recent incremental window (defaults to last 7 UTC days)")
    parser.add_argument("--symbols", default=",".join(SYMBOLS), help="comma-separated BTCUSDT,ETHUSDT")
    parser.add_argument("--funding", action="store_true", help="optional: fetch daily funding rate mean")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        start = date.fromisoformat(args.start) if args.start else None
        end = date.fromisoformat(args.end) if args.end else None
        symbols = parse_symbols(args.symbols)
        options = SyncOptions(
            start=start,
            end=end,
            cache_dir=args.cache_dir,
            symbols=symbols,
            apply=bool(args.apply),
            offline=bool(args.offline),
            fetch_only=bool(args.fetch_only),
            recent=bool(args.recent),
            funding=bool(args.funding),
            progress=_emit,
        )
    except (ConfigurationError, ValueError) as exc:
        _emit(
            {
                "event": "final",
                "ok": False,
                "fatal": {"code": type(exc).__name__, "message": str(exc)},
                "summary": {},
                "failure_counts": {},
                "failures": [],
                "failures_truncated": False,
            }
        )
        return 2
    report = run_sync(options)
    _emit(report)
    if report.get("ok"):
        return 0
    return 2 if report.get("fatal") else 1


if __name__ == "__main__":
    raise SystemExit(main())
