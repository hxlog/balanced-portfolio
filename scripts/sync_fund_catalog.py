# -*- coding: utf-8 -*-
"""基金目录与 pingzhongdata 历史净值缓存/同步 CLI。

仅使用 bp_ingest.fund_catalog 既有接口；请求由模块内置的每主机 1 rps
限速、重试、Retry-After 和 429/403 停止策略控制。--fetch-only 不触碰数据库；
--apply 必须显式给出且数据库名校验通过。缓存只新增 gzip ODS 修订。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

from bp_ingest.fund_catalog import (
    CATALOG_URL,
    CODE_RE,
    MAX_CATALOG_BYTES,
    MAX_PINGZHONG_BYTES,
    PINGZHONG_URL_TEMPLATE,
    SOURCE_CATALOG,
    SOURCE_PINGZHONG,
    CacheError,
    CacheMeta,
    CacheStore,
    CatalogParseResult,
    FundCatalogError,
    FundImportItem,
    ImportStats,
    PingzhongParseResult,
    SourceValidationError,
    UnsafeDatabaseError,
    UpstreamStop,
    connect_db,
    ensure_writable_database,
    filter_nav_rows,
    import_batch_atomic,
    incremental_start,
    load_last_nav_dates,
    make_http_client,
    ordered_catalog_entries,
    parse_catalog_js,
    parse_pingzhongdata_js,
)

CACHE_FRESH_AGE = timedelta(hours=20)
LAST_DATE_QUERY_CHUNK = 500


def _err(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def _cache_is_fresh(meta: CacheMeta, current: datetime) -> bool:
    return (current - meta.captured_at) <= CACHE_FRESH_AGE


def load_valid_catalog_cache(
    store: CacheStore,
) -> tuple[CacheMeta | None, CatalogParseResult | None, list[str]]:
    errors: list[str] = []
    for meta in store.list_revisions(SOURCE_CATALOG):
        try:
            raw = store.read_response(meta)
            parsed = parse_catalog_js(raw)
            return meta, parsed, errors
        except Exception as exc:  # 损坏缓存继续尝试更早修订
            errors.append(f"{meta.relpath}: {_err(exc)}")
    return None, None, errors


def load_valid_fund_cache(
    store: CacheStore, fund_code: str
) -> tuple[CacheMeta | None, PingzhongParseResult | None, list[str]]:
    errors: list[str] = []
    for meta in store.list_revisions(SOURCE_PINGZHONG, fund_code):
        try:
            raw = store.read_response(meta)
            parsed = parse_pingzhongdata_js(raw, fund_code)
            return meta, parsed, errors
        except Exception as exc:
            errors.append(f"{meta.relpath}: {_err(exc)}")
    return None, None, errors


def acquire_catalog(
    store: CacheStore,
    client: Any | None,
    *,
    offline: bool,
    refresh: bool,
    now: datetime | None = None,
) -> tuple[CacheMeta, CatalogParseResult, str, list[str]]:
    current = now or datetime.now(timezone.utc)
    cached_meta, cached_parsed, cache_errors = load_valid_catalog_cache(store)
    if cached_meta is not None and cached_parsed is not None and not refresh:
        if offline or _cache_is_fresh(cached_meta, current):
            return cached_meta, cached_parsed, "cache", cache_errors
    if offline:
        detail = f": {cache_errors[-1]}" if cache_errors else ""
        raise CacheError(f"offline 无有效基金目录缓存{detail}")
    if client is None:
        raise FundCatalogError("未创建 HTTP 客户端")
    raw = client.get_bytes(CATALOG_URL, max_bytes=MAX_CATALOG_BYTES)
    parsed = parse_catalog_js(raw)
    meta = store.save_response(
        SOURCE_CATALOG, None, CATALOG_URL, raw, captured_at=current
    )
    return meta, parsed, "fetched", cache_errors


def acquire_fund(
    store: CacheStore,
    client: Any | None,
    fund_code: str,
    *,
    offline: bool,
    refresh: bool,
    now: datetime | None = None,
) -> tuple[CacheMeta, PingzhongParseResult, str, list[str]]:
    current = now or datetime.now(timezone.utc)
    cached_meta, cached_parsed, cache_errors = load_valid_fund_cache(store, fund_code)
    if cached_meta is not None and cached_parsed is not None and not refresh:
        if offline or _cache_is_fresh(cached_meta, current):
            return cached_meta, cached_parsed, "cache", cache_errors
    if offline:
        detail = f": {cache_errors[-1]}" if cache_errors else ""
        raise CacheError(f"offline 无有效基金缓存 {fund_code}{detail}")
    if client is None:
        raise FundCatalogError("未创建 HTTP 客户端")
    url = PINGZHONG_URL_TEMPLATE.format(fund_code=fund_code)
    raw = client.get_bytes(url, max_bytes=MAX_PINGZHONG_BYTES)
    parsed = parse_pingzhongdata_js(raw, fund_code)
    meta = store.save_response(
        SOURCE_PINGZHONG,
        fund_code,
        url,
        raw,
        captured_at=current,
        is_money_market=parsed.profile.is_money_market,
    )
    return meta, parsed, "fetched", cache_errors


def load_last_dates_bounded(
    conn: Any, codes: Sequence[str], chunk_size: int = LAST_DATE_QUERY_CHUNK
) -> dict[str, date]:
    result: dict[str, date] = {}
    for pos in range(0, len(codes), chunk_size):
        result.update(load_last_nav_dates(conn, codes[pos : pos + chunk_size]))
    return result


def _apply_one(
    conn: Any,
    item: FundImportItem,
    catalog_meta: CacheMeta,
    stats: ImportStats,
) -> str | None:
    result = import_batch_atomic(conn, [item], catalog_meta)
    stats.merge(result.stats)
    if result.failures:
        return result.failures.get(item.entry.fund_code) or "; ".join(
            str(value) for value in result.failures.values()
        )
    return None


def _print_progress(index: int, total: int, rec: dict[str, Any]) -> None:
    observed = (
        f"{rec.get('observed_min') or '-'}..{rec.get('observed_max') or '-'}"
    )
    parts = [
        f"[{index}/{total}] {rec['code']} status={rec['status']}",
        f"action={rec.get('action') or '-'}",
        f"captured={rec.get('captured_at') or '-'}",
        f"observed={observed}",
        f"rows={int(rec.get('observed_rows') or 0)}",
        f"selected={int(rec.get('selected_rows') or 0)}",
    ]
    if rec.get("skipped_reason"):
        parts.append(f"skipped={rec['skipped_reason']}")
    if rec.get("cache_warnings"):
        parts.append(f"cache_warnings={rec['cache_warnings']}")
    if rec.get("error"):
        parts.append(f"error={rec['error']}")
    print(" ".join(parts), flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.sync_fund_catalog",
        description="基金目录与 pingzhongdata 历史净值 ODS 缓存/同步",
    )
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("--all", action="store_true", help="同步基金目录全量")
    selector.add_argument("--codes", help="逗号分隔的严格六位基金代码")
    parser.add_argument("--start", type=date.fromisoformat, help="起始交易日 YYYY-MM-DD")
    parser.add_argument("--end", type=date.fromisoformat, help="结束交易日 YYYY-MM-DD")
    parser.add_argument("--cache-dir", required=True, type=Path, help="本地 ODS 缓存目录")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fetch-only", action="store_true", help="仅抓取/校验缓存，完全不连接数据库")
    mode.add_argument("--offline", action="store_true", help="仅使用缓存，禁止网络请求")
    parser.add_argument("--apply", action="store_true", help="显式写入 bp_next / bp_next_* 数据库")
    parser.add_argument("--max-codes", type=int, help="限制本次处理基金数量（ETF 优先）")
    parser.add_argument("--refresh", action="store_true", help="忽略新鲜缓存并强制重新抓取")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.start and args.end and args.start > args.end:
        parser.error("--start 不能晚于 --end")
    if args.fetch_only and args.apply:
        parser.error("--fetch-only 不能与 --apply 同用")
    if args.offline and args.refresh:
        parser.error("--offline 不能与 --refresh 同用")
    if args.max_codes is not None and args.max_codes < 1:
        parser.error("--max-codes 必须为正整数")

    codes_requested: list[str] | None = None
    if args.codes is not None:
        tokens = [part.strip() for part in args.codes.split(",") if part.strip()]
        if not tokens:
            parser.error("--codes 不能为空")
        for token in tokens:
            if not CODE_RE.fullmatch(token):
                parser.error(f"--codes 含非法基金代码: {token!r}")
        codes_requested = list(dict.fromkeys(tokens))

    mode = "offline" if args.offline else ("fetch-only" if args.fetch_only else "online")
    store = CacheStore(args.cache_dir)
    failures: list[dict[str, Any]] = []
    validation_failures: list[dict[str, Any]] = []

    def add_failure(
        stage: str, code: str | None, error: str, *, validation: bool = False
    ) -> None:
        item = {"stage": stage, "code": code, "error": error}
        failures.append(item)
        if validation:
            validation_failures.append(item)

    conn: Any = None
    client: Any = None
    dbname: str | None = None
    stopped = False
    stop_reason: str | None = None
    stop_retry_after: float | None = None
    catalog_meta: CacheMeta | None = None
    catalog_parsed: CatalogParseResult | None = None
    catalog_action: str | None = None
    catalog_cache_errors: list[str] = []
    cache_warning_count = 0
    available = 0
    planned: list[Any] = []
    remaining_limit = 0
    attempted = 0
    records: dict[str, dict[str, Any]] = {}
    stats = ImportStats()

    try:
        if args.apply:
            try:
                conn = connect_db()
                dbname = ensure_writable_database(conn)
                conn.commit()
            except UnsafeDatabaseError as exc:
                print(str(exc), file=sys.stderr, flush=True)
                return 2
            except Exception as exc:
                print(f"数据库连接/校验失败: {_err(exc)}", file=sys.stderr, flush=True)
                return 2

        if not args.offline:
            try:
                client = make_http_client()
            except Exception as exc:
                add_failure("http_client", None, _err(exc))

        try:
            catalog_meta, catalog_parsed, catalog_action, catalog_cache_errors = acquire_catalog(
                store,
                client,
                offline=args.offline,
                refresh=args.refresh,
            )
            cache_warning_count += len(catalog_cache_errors)
        except UpstreamStop as exc:
            stopped = True
            stop_reason = _err(exc)
            stop_retry_after = exc.retry_after
            add_failure("catalog_stop", None, stop_reason)
        except Exception as exc:
            add_failure(
                "catalog",
                None,
                _err(exc),
                validation=isinstance(exc, (SourceValidationError, CacheError, ValueError)),
            )

        if catalog_parsed is not None and catalog_meta is not None:
            ordered = ordered_catalog_entries(catalog_parsed.entries, codes_requested)
            available = len(ordered)
            planned = ordered[: args.max_codes] if args.max_codes is not None else ordered
            remaining_limit = available - len(planned)

            if codes_requested is not None:
                known = {entry.fund_code for entry in catalog_parsed.entries}
                for code in codes_requested:
                    if code not in known:
                        add_failure(
                            "catalog",
                            code,
                            "code_not_in_catalog",
                            validation=True,
                        )

            last_dates: dict[str, date] = {}
            if args.apply:
                try:
                    last_dates = load_last_dates_bounded(
                        conn, [entry.fund_code for entry in planned]
                    )
                    conn.commit()
                except Exception as exc:
                    print(
                        f"读取既有净值日期失败: {_err(exc)}",
                        file=sys.stderr,
                        flush=True,
                    )
                    return 2

            for index, entry in enumerate(planned, 1):
                code = entry.fund_code
                rec: dict[str, Any] = {
                    "code": code,
                    "status": "failed",
                    "action": None,
                    "captured_at": None,
                    "observed_min": None,
                    "observed_max": None,
                    "observed_rows": 0,
                    "selected_rows": 0,
                    "skipped_reason": None,
                    "cache_warnings": 0,
                    "error": None,
                }
                records[code] = rec
                try:
                    last = last_dates.get(code) if args.apply else None
                    start = incremental_start(last, args.start) if args.apply else args.start
                    meta, parsed, action, fund_cache_errors = acquire_fund(
                        store,
                        client,
                        code,
                        offline=args.offline,
                        refresh=args.refresh,
                    )
                    cache_warning_count += len(fund_cache_errors)

                    if parsed.skipped_reason is None and not parsed.nav_rows:
                        raise SourceValidationError("非货币基金无有效净值观测")

                    rows = filter_nav_rows(parsed.nav_rows, start, args.end)
                    dates = [row.trade_date for row in parsed.nav_rows]
                    rec.update(
                        {
                            "status": "ok",
                            "action": action,
                            "captured_at": meta.captured_at.isoformat(),
                            "observed_min": min(dates).isoformat() if dates else None,
                            "observed_max": max(dates).isoformat() if dates else None,
                            "observed_rows": len(dates),
                            "selected_rows": len(rows),
                            "skipped_reason": parsed.skipped_reason,
                            "cache_warnings": len(fund_cache_errors),
                        }
                    )
                    if args.apply and conn is not None:
                        item = FundImportItem(
                            entry=entry,
                            cache_meta=meta,
                            parsed=parsed,
                            nav_rows=tuple(rows),
                        )
                        db_error = _apply_one(conn, item, catalog_meta, stats)
                        if db_error is not None:
                            rec["status"] = "failed"
                            rec["error"] = f"db: {db_error}"
                            add_failure("apply", code, rec["error"])
                except UpstreamStop as exc:
                    rec["status"] = "failed"
                    rec["error"] = _err(exc)
                    rec["retry_after"] = exc.retry_after
                    rec["stop_status"] = exc.status
                    stopped = True
                    stop_reason = rec["error"]
                    stop_retry_after = exc.retry_after
                    add_failure("upstream_stop", code, rec["error"])
                    attempted += 1
                    _print_progress(index, len(planned), rec)
                    break
                except Exception as exc:
                    rec["status"] = "failed"
                    rec["error"] = _err(exc)
                    add_failure(
                        "fund",
                        code,
                        rec["error"],
                        validation=isinstance(
                            exc, (SourceValidationError, CacheError, ValueError)
                        ),
                    )
                    attempted += 1
                    _print_progress(index, len(planned), rec)
                    continue

                attempted += 1
                _print_progress(index, len(planned), rec)
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    catalog_ok = catalog_parsed is not None and catalog_meta is not None
    catalog_summary = None
    if catalog_ok:
        catalog_summary = {
            "action": catalog_action,
            "captured_at": catalog_meta.captured_at.isoformat(),
            "entries": len(catalog_parsed.entries),
            "invalid_rows": len(catalog_parsed.invalid_rows),
            "invalid_row_samples": list(catalog_parsed.invalid_rows[:5]),
        }

    completed = sum(1 for rec in records.values() if rec.get("status") == "ok")
    failed = len(records) - completed
    skipped_cache = sum(
        1
        for rec in records.values()
        if rec.get("status") == "ok" and rec.get("action") == "cache"
    )
    fetched = sum(
        1
        for rec in records.values()
        if rec.get("status") == "ok" and rec.get("action") == "fetched"
    )
    pending = max(0, len(planned) - attempted) + remaining_limit
    obs_min_values = [
        rec["observed_min"] for rec in records.values() if rec.get("observed_min")
    ]
    obs_max_values = [
        rec["observed_max"] for rec in records.values() if rec.get("observed_max")
    ]
    observation_rows = sum(int(rec.get("observed_rows") or 0) for rec in records.values())
    selected_rows = sum(int(rec.get("selected_rows") or 0) for rec in records.values())
    complete = bool(
        catalog_ok
        and not stopped
        and not failures
        and failed == 0
        and pending == 0
        and len(records) == len(planned)
        and attempted == len(planned)
    )

    summary = {
        "mode": mode,
        "apply": bool(args.apply),
        "db": dbname,
        "catalog": catalog_summary,
        "requested_codes": len(codes_requested) if codes_requested is not None else None,
        "available": available,
        "planned": len(planned),
        "attempted": attempted,
        "completed": completed,
        "failed": failed,
        "pending": pending,
        "remaining_due_to_max_codes": remaining_limit,
        "skipped_cache": skipped_cache,
        "fetched": fetched,
        "cache_warnings": cache_warning_count,
        "stopped": stopped,
        "stop_reason": stop_reason,
        "stop_retry_after": stop_retry_after,
        "complete": complete,
        "observation_min_date": min(obs_min_values) if obs_min_values else None,
        "observation_max_date": max(obs_max_values) if obs_max_values else None,
        "observation_rows": observation_rows,
        "selected_rows": selected_rows,
        "failure_count": len(failures),
        "failures": failures,
        "validation_failures": validation_failures,
        "apply_stats": stats.as_dict() if args.apply else None,
    }
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True), flush=True)
    return 1 if (failures or failed or stopped) else 0


if __name__ == "__main__":
    raise SystemExit(main())
