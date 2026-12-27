"""CLI：python -m scripts.sync_cn_universe --cache-dir ... [--apply] [--offline] [--export PATH] [--refresh]。"""

from __future__ import annotations

import argparse
import json
from typing import Any, Optional, Sequence

from bp_ingest.cn_security_master import (
    apply_to_database,
    load_or_fetch,
    observation_date,
    parse_universe,
    write_csv,
)


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.sync_cn_universe",
        description="同步沪深北 A 股与场内 ETF/LOF 主数据（默认只读校验，不写库）",
    )
    parser.add_argument("--cache-dir", required=True, help="原子缓存目录（Windows/Linux 均可用）")
    parser.add_argument("--apply", action="store_true", help="显式写库（仍需校验 bp_next* 数据库）")
    parser.add_argument("--offline", action="store_true", help="仅读取本地缓存，禁止联网")
    parser.add_argument("--export", default=None, help="导出 UTF-8 CSV 路径（可在写库前执行）")
    parser.add_argument("--refresh", action="store_true", help="忽略已有缓存并重新联网抓取")
    args = parser.parse_args(argv)
    if args.offline and args.refresh:
        _emit({"status": "error", "error": "--offline and --refresh are mutually exclusive"})
        return 2

    try:
        snap = load_or_fetch(args.cache_dir, offline=args.offline, refresh=args.refresh)
        uni = parse_universe(snap.raw)
    except Exception as exc:  # noqa: BLE001 - CLI 必须报告真实失败
        _emit({"status": "error", "error": f"{type(exc).__name__}: {exc}"})
        return 1

    summary: dict[str, Any] = {
        "status": "ok" if uni.ok else "validation_failed",
        "observed_at": snap.observed_at,
        "observation_date": observation_date(snap.observed_at).isoformat(),
        "sha256": snap.sha256,
        "cache_hit": snap.from_cache,
        "cache_file": snap.cache_file,
        "notes": snap.notes,
        "counts": uni.counts(),
        "validation_failure_count": len(uni.failures),
        "validation_failures": uni.failures[:200],
        "excluded_count": len(uni.excluded),
        "excluded_sample": uni.excluded[:20],
        "apply_requested": bool(args.apply),
        "applied": False,
    }
    if not uni.ok:
        _emit(summary)
        return 1

    if args.export:
        try:
            write_csv(uni, args.export)
            summary["export"] = str(args.export)
        except Exception as exc:  # noqa: BLE001
            summary.update(status="export_failed", error=f"{type(exc).__name__}: {exc}")
            _emit(summary)
            return 1

    if args.apply:
        try:
            result = apply_to_database(uni, snap)
        except Exception as exc:  # noqa: BLE001
            summary.update(status="apply_failed", error=f"{type(exc).__name__}: {exc}")
            _emit(summary)
            return 1
        summary.update(
            applied=True,
            database=result["database"],
            stocks_upserted=result["stocks_upserted"],
            funds_upserted=result["funds_upserted"],
            evidence_date=result["evidence_date"],
        )
        conflicts = result.get("conflicts") or []
        if conflicts:
            summary["status"] = "applied_with_conflicts"
            summary["conflicts"] = conflicts[:200]
            summary["validation_failure_count"] += len(conflicts)
            summary["validation_failures"] = (
                summary["validation_failures"] + conflicts
            )[:200]
        else:
            summary["status"] = "ok"

    _emit(summary)
    return 1 if summary["status"] == "applied_with_conflicts" else 0


if __name__ == "__main__":
    raise SystemExit(main())
