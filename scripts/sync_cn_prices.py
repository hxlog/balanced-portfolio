"""A 股 / ETF / LOF 全量历史与增量重叠日线归档 CLI。

用法：
    python -m scripts.sync_cn_prices --kind etf --codes 510300,511260,518880,513500 \\
        --cache-dir ./cache --adjust bfq,hfq --apply
"""

from __future__ import annotations

import argparse
import shutil
import sys
from datetime import date
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bp_ingest.cn_price_archive import (  # noqa: E402
    ALLOWED_ADJUST,
    ALLOWED_KINDS,
    ALLOWED_PROVIDERS,
    ArchiveError,
    ArchiveRunner,
    DatabaseGuardError,
    HostBlockedError,
    Instrument,
    InstrumentResult,
    ProviderError,
    CacheError,
    DEFAULT_END,
    DEFAULT_START,
    apply_instrument_result,
    connect_pg,
    ensure_archive_schema,
    load_pg_universe,
    load_universe_csv,
    make_instrument,
    mark_manifest_needs_full,
    normalize_code,
    parse_iso_date,
    verify_target_database,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.sync_cn_prices",
        description="A股/ETF/LOF日线全量历史与增量重叠下载（东财/腾讯独立来源，不混用复权口径）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--kind", required=True, choices=ALLOWED_KINDS, help="证券类别")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--codes", help="逗号分隔代码，例如 510300,511260")
    group.add_argument("--all", dest="all_codes", action="store_true", help="使用全量标的（CSV或PG主数据）")
    parser.add_argument("--cache-dir", required=True, type=Path, help="本地原子缓存目录")
    parser.add_argument(
        "--universe",
        type=Path,
        help="universe CSV（kind,code,market,name）；缺省时 --all 读取 PG 主数据",
    )
    parser.add_argument("--adjust", default="bfq", help="逗号分隔复权口径 bfq,hfq")
    parser.add_argument("--start", default=DEFAULT_START.isoformat(), help="开始日期 YYYY-MM-DD")
    parser.add_argument("--end", default=DEFAULT_END.isoformat(), help="结束日期 YYYY-MM-DD")
    parser.add_argument("--apply", action="store_true", help="显式写入数据库（校验 bp_next/bp_next_）")
    parser.add_argument("--fetch-only", action="store_true", help="仅抓取/写缓存，不写数据库")
    parser.add_argument("--offline", action="store_true", help="离线读取本地缓存，不发网络请求")
    parser.add_argument("--refresh", action="store_true", help="忽略增量游标，全量刷新")
    parser.add_argument("--max-codes", type=int, default=None, help="最多处理N个代码")
    parser.add_argument("--start-after", help="仅处理按代码稳定排序后位于该代码之后的标的，用于断点续跑")
    parser.add_argument("--min-free-gib", type=int, default=None, help="每个标的处理前检查缓存盘剩余空间，低于该 GiB 停止")
    parser.add_argument("--provider", default="auto", choices=("auto", "em", "tx"), help="行情提供方")
    return parser


def parse_adjust_list(value: str) -> list[str]:
    items: list[str] = []
    seen: set[str] = set()
    for part in str(value).split(","):
        item = part.strip().lower()
        if not item:
            continue
        if item not in ALLOWED_ADJUST:
            raise ValueError(f"非法 adjust: {item!r}")
        if item not in seen:
            seen.add(item)
            items.append(item)
    if not items:
        raise ValueError("--adjust 至少包含 bfq/hfq 之一")
    return items


def parse_codes_arg(value: str) -> list[str]:
    parts = [p.strip() for p in str(value).split(",") if p.strip()]
    if not parts:
        raise ValueError("--codes 不能为空")
    return parts


def provider_candidates(provider: str) -> list[str]:
    if provider == "auto":
        return ["em", "tx"]
    if provider not in ALLOWED_PROVIDERS:
        raise ValueError(f"非法 provider: {provider!r}")
    return [provider]


def _cache_free_bytes(cache_dir: Path) -> int:
    path = cache_dir.resolve()
    while not path.exists() and path.parent != path:
        path = path.parent
    return shutil.disk_usage(path).free


def _select_by_codes(
    kind: str,
    raw_codes: Sequence[str],
    universe_by_code: dict[str, Instrument],
) -> tuple[list[Instrument], list[str]]:
    issues: list[str] = []
    out: list[Instrument] = []
    seen: set[str] = set()
    for raw in raw_codes:
        try:
            code, prefix_market = normalize_code(raw)
        except ValueError as exc:
            issues.append(f"--codes 忽略非法代码 {raw!r}: {exc}")
            continue
        if code in seen:
            issues.append(f"--codes 重复代码 {code}，忽略重复项")
            continue
        seen.add(code)
        existing = universe_by_code.get(code)
        if existing is not None:
            if prefix_market is not None and prefix_market != existing.market:
                issues.append(f"--codes {raw!r} 前缀市场与 universe 市场 {existing.market} 冲突")
                continue
            out.append(existing)
            continue
        try:
            out.append(make_instrument(kind, raw))
        except ValueError as exc:
            issues.append(f"--codes 代码 {raw!r}: {exc}")
    return out, issues


def _apply_result_if_needed(
    conn: Any,
    result: InstrumentResult,
    *,
    apply_enabled: bool,
) -> None:
    if not apply_enabled or conn is None:
        return
    if result.should_write:
        try:
            apply_instrument_result(conn, result)
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            result.status = "db_failed"
            result.error = f"数据库写入失败: {exc}"
        return
    if result.needs_full:
        try:
            mark_manifest_needs_full(
                conn,
                result.kind,
                result.code,
                result.source,
                result.adjust,
            )
            conn.commit()
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            suffix = f"清单失效记录失败: {exc}"
            result.error = f"{result.error}; {suffix}" if result.error else suffix


def _print_result(result: InstrumentResult) -> None:
    ok_statuses = ("ok", "ok_with_issues", "up_to_date")
    label = "OK" if result.status in ok_statuses else result.status.upper()
    observed = (
        f"{result.observed_start.isoformat()}..{result.observed_end.isoformat()}"
        if result.observed_start and result.observed_end
        else "none"
    )
    archived = (
        f"{result.archive_start.isoformat()}..{result.archive_end.isoformat()}"
        if result.archive_start and result.archive_end
        else "none"
    )
    parts = [
        f"[{label}]",
        f"{result.kind}:{result.code}",
        f"{result.source}/{result.adjust}",
        f"mode={result.mode}",
        f"observed={observed}",
        f"n={result.valid_rows}",
        f"archived={archived}",
    ]
    if result.inserted or result.updated or result.unchanged:
        parts.append(f"ins={result.inserted} upd={result.updated} unch={result.unchanged}")
    if result.listing_unknown:
        parts.append("listing=unknown")
    elif result.listing_note:
        parts.append("listing=check")
    if result.issues.counts:
        issue_text = ",".join(f"{k}:{v}" for k, v in sorted(result.issues.counts.items()))
        parts.append(f"issues={issue_text}")
    if result.error:
        parts.append(f"error={result.error}")
    print(" ".join(parts))


def _print_report(
    results: Sequence[InstrumentResult],
    *,
    kind: str,
    provider: str,
    adjusts: Sequence[str],
    apply_enabled: bool,
    fetch_only: bool,
    offline: bool,
    refresh: bool,
    universe_issues: Sequence[str],
    blocked_error: str | None,
    halt_error: str | None = None,
    include_results: bool = True,
) -> int:
    mode = "apply" if apply_enabled and not fetch_only else ("fetch-only" if fetch_only else "dry-run")
    print(
        f"CN price archive: kind={kind} provider={provider} adjust={','.join(adjusts)} "
        f"mode={mode} offline={offline} refresh={refresh}"
    )
    if universe_issues:
        print(f"Universe issues: {len(universe_issues)}")
        for issue in list(universe_issues)[:20]:
            print(f"  - {issue}")
    if include_results:
        for result in results:
            _print_result(result)

    issue_counts: dict[str, int] = {}
    issue_examples: list[tuple[str, dict[str, Any]]] = []
    for result in results:
        for code, count in result.issues.counts.items():
            issue_counts[code] = issue_counts.get(code, 0) + int(count)
        for example in result.issues.examples:
            if len(issue_examples) < 12:
                issue_examples.append((result.code, example))

    observed_starts = [r.observed_start for r in results if r.observed_start]
    observed_ends = [r.observed_end for r in results if r.observed_end]
    archived_starts = [r.archive_start for r in results if r.archive_start]
    archived_ends = [r.archive_end for r in results if r.archive_end]
    total_inserted = sum(r.inserted for r in results)
    total_updated = sum(r.updated for r in results)
    total_unchanged = sum(r.unchanged for r in results)
    total_fetched = sum(r.fetched_rows for r in results)
    total_valid = sum(r.valid_rows for r in results)

    print(
        f"Totals: targets={len(results)} rows_parsed={total_fetched} rows_accepted={total_valid} "
        f"inserted={total_inserted} updated={total_updated} unchanged={total_unchanged}"
    )
    if observed_starts and observed_ends:
        print(
            f"Actual dated observations: {min(observed_starts).isoformat()}..{max(observed_ends).isoformat()}"
        )
    else:
        print("Actual dated observations: none")
    if archived_starts and archived_ends:
        print(f"Archived known range: {min(archived_starts).isoformat()}..{max(archived_ends).isoformat()}")
    else:
        print("Archived known range: none")

    if issue_counts:
        print("Validation failures: " + ", ".join(f"{k}={v}" for k, v in sorted(issue_counts.items())))
        for code, example in issue_examples[:8]:
            day = example.get("trade_date")
            suffix = f" [{day}]" if day else ""
            print(f"  - {code} {example.get('code')}{suffix}: {example.get('detail')}")
    else:
        print("Validation failures: none")

    listing_unknown = sorted({r.code for r in results if r.listing_unknown})
    listing_notes = sorted({r.code for r in results if r.listing_note and not r.listing_unknown})
    if listing_unknown:
        print("Listing date unknown (separate): " + ",".join(listing_unknown))
    else:
        print("Listing date unknown (separate): none")
    if listing_notes:
        print("Listing history incomplete/unverified (separate): " + ",".join(listing_notes))
    else:
        print("Listing history incomplete/unverified (separate): none")

    failures = [
        r for r in results
        if r.status not in ("ok", "ok_with_issues", "up_to_date") or r.error
    ]
    if failures:
        print(f"Failures: {len(failures)}")
        for result in failures[:20]:
            print(f"  - {result.code} {result.source}/{result.adjust}: {result.error or result.status}")
    else:
        print("Failures: none")

    if blocked_error:
        print(f"BLOCKED: {blocked_error}")
        return 2
    if halt_error:
        print(f"HALTED: {halt_error}")
        return 2
    if failures or issue_counts or universe_issues:
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.apply and args.fetch_only:
        parser.error("--apply 与 --fetch-only 不能同时使用")
    if args.max_codes is not None and args.max_codes < 1:
        parser.error("--max-codes 必须为正整数")
    if args.min_free_gib is not None and args.min_free_gib < 0:
        parser.error("--min-free-gib 必须为非负整数")
    try:
        adjusts = parse_adjust_list(args.adjust)
        start = parse_iso_date(args.start)
        end = parse_iso_date(args.end)
        if start > end:
            raise ValueError("--start 不得晚于 --end")
        raw_codes = parse_codes_arg(args.codes) if args.codes is not None else None
        start_after_code = normalize_code(args.start_after)[0] if args.start_after is not None else None
    except ValueError as exc:
        parser.error(str(exc))
        return 2  # pragma: no cover

    kind = args.kind
    universe_issues: list[str] = []
    csv_by_code: dict[str, Instrument] = {}
    instruments: list[Instrument] = []

    conn: Any = None
    blocked_error: str | None = None
    halt_error: str | None = None
    results: list[InstrumentResult] = []

    try:
        if args.apply:
            conn = connect_pg()
            verify_target_database(conn)
            ensure_archive_schema(conn)

        if args.universe is not None:
            csv_instruments, csv_issues = load_universe_csv(args.universe, kind)
            universe_issues.extend(csv_issues)
            csv_by_code = {inst.code: inst for inst in csv_instruments}

        if args.codes is not None:
            instruments, code_issues = _select_by_codes(kind, raw_codes or [], csv_by_code)
            universe_issues.extend(code_issues)
        elif args.universe is not None:
            instruments = sorted(csv_by_code.values(), key=lambda inst: inst.code)
        else:
            if conn is None:
                conn = connect_pg()
            instruments, pg_issues = load_pg_universe(conn, kind)
            universe_issues.extend(pg_issues)
            if args.apply:
                conn.commit()
            else:
                conn.close()
                conn = None

        instruments = sorted(instruments, key=lambda inst: inst.code)
        if start_after_code is not None:
            before = len(instruments)
            instruments = [inst for inst in instruments if inst.code > start_after_code]
            print(f"--start-after {start_after_code} 过滤：{before} -> {len(instruments)}")

        if args.max_codes is not None and len(instruments) > args.max_codes:
            print(f"--max-codes 截断：{len(instruments)} -> {args.max_codes}")
            instruments = instruments[: args.max_codes]

        if not instruments:
            print("没有可处理的标的")
            return _print_report(
                results,
                kind=kind,
                provider=args.provider,
                adjusts=adjusts,
                apply_enabled=args.apply,
                fetch_only=args.fetch_only,
                offline=args.offline,
                refresh=args.refresh,
                universe_issues=universe_issues,
                blocked_error=None,
            )

        if args.offline and args.refresh:
            print("提示：--offline 模式忽略 --refresh，仅重放本地缓存")

        runner = ArchiveRunner(
            args.cache_dir,
            as_of=date.today(),
            provider=args.provider,
        )
        providers = provider_candidates(args.provider)
        zero_success_streak = 0
        cumulative_success = 0
        cumulative_failures = 0
        cumulative_fetched = 0
        cumulative_valid = 0
        cumulative_inserted = 0
        cumulative_updated = 0
        cumulative_unchanged = 0

        def _record_result(result: InstrumentResult) -> bool:
            nonlocal cumulative_success, cumulative_failures
            nonlocal cumulative_fetched, cumulative_valid, cumulative_inserted, cumulative_updated, cumulative_unchanged
            results.append(result)
            _apply_result_if_needed(conn, result, apply_enabled=args.apply and not args.fetch_only)
            _print_result(result)
            success = result.status in ("ok", "ok_with_issues", "up_to_date")
            if success:
                cumulative_success += 1
            else:
                cumulative_failures += 1
            cumulative_fetched += result.fetched_rows
            cumulative_valid += result.valid_rows
            cumulative_inserted += result.inserted
            cumulative_updated += result.updated
            cumulative_unchanged += result.unchanged
            print(
                f"[CUMULATIVE] targets={len(results)} success={cumulative_success} failed={cumulative_failures} "
                f"rows_parsed={cumulative_fetched} rows_accepted={cumulative_valid} "
                f"inserted={cumulative_inserted} updated={cumulative_updated} unchanged={cumulative_unchanged}",
                flush=True,
            )
            result.bars.clear()
            return success

        try:
            for instrument in instruments:
                if args.min_free_gib is not None:
                    try:
                        free_bytes = _cache_free_bytes(args.cache_dir)
                    except OSError as exc:
                        halt_error = f"无法检查缓存盘剩余空间: {exc}"
                        print(f"HALT: {halt_error}", flush=True)
                        break
                    min_free_bytes = args.min_free_gib * (1024 ** 3)
                    if free_bytes < min_free_bytes:
                        halt_error = (
                            f"缓存盘剩余 {free_bytes / (1024 ** 3):.2f} GiB "
                            f"< --min-free-gib {args.min_free_gib}"
                        )
                        print(f"HALT: {halt_error}", flush=True)
                        break
                symbol_had_success = False
                for adjust in adjusts:
                    if args.offline:
                        try:
                            offline_results = runner.replay_cached(
                                instrument,
                                adjust,
                                start,
                                end,
                                provider=args.provider,
                            )
                        except CacheError as exc:
                            offline_results = [
                                runner.failure_result(
                                    instrument, adjust, providers[0], start, end, f"离线缓存错误: {exc}"
                                )
                            ]
                        for result in offline_results:
                            if _record_result(result):
                                symbol_had_success = True
                        continue

                    for provider in providers:
                        try:
                            result = runner.sync_provider(
                                instrument,
                                adjust,
                                start,
                                end,
                                provider=provider,
                                refresh=args.refresh,
                            )
                        except HostBlockedError:
                            raise
                        except (ProviderError, CacheError) as exc:
                            result = runner.failure_result(
                                instrument, adjust, provider, start, end, str(exc)
                            )
                            _record_result(result)
                            if args.provider == "auto":
                                continue
                            break
                        else:
                            if _record_result(result):
                                symbol_had_success = True
                            if result.status in ("ok", "ok_with_issues", "up_to_date"):
                                break
                            if result.status == "db_failed":
                                break
                            if args.provider == "auto" and not result.should_write and not result.up_to_date:
                                continue
                            break
                if symbol_had_success:
                    zero_success_streak = 0
                else:
                    zero_success_streak += 1
                    if zero_success_streak >= 4:
                        print(
                            f"HALT: 连续 {zero_success_streak} 个标的无成功抓取，停止以避免持续请求",
                            flush=True,
                        )
                        break
        except HostBlockedError as exc:
            blocked_error = str(exc)
    except (DatabaseGuardError, ArchiveError) as exc:
        print(f"ERROR: {exc}")
        return 2
    except Exception as exc:  # DB 初始化等非业务异常，明确返回失败而不静默
        print(f"ERROR: {type(exc).__name__}: {exc}")
        return 2
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    return _print_report(
        results,
        kind=kind,
        provider=args.provider,
        adjusts=adjusts,
        apply_enabled=args.apply,
        fetch_only=args.fetch_only,
        offline=args.offline,
        refresh=args.refresh,
        universe_issues=universe_issues,
        blocked_error=blocked_error,
        halt_error=halt_error,
        include_results=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
