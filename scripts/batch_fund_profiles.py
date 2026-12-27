# -*- coding: utf-8 -*-
"""批量抓取/离线入库基金概况（jbgk）。

仅从本地 --catalog-cache-dir 的 fund_catalog 缓存读取基金目录，不请求外部目录。
复用 sync_fund_profiles 的 ProfileCache、HTTP 客户端与写库函数；默认 --fetch-only，
只有显式 --apply 才连接并写入 bp_next / bp_next_*。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from bp_ingest.fund_catalog import (
    CODE_RE,
    SOURCE_CATALOG,
    CacheStore,
    FundCatalogError,
    UnsafeDatabaseError,
    UpstreamProtocolError,
    UpstreamStop,
    parse_catalog_js,
)

try:
    from scripts import sync_fund_profiles as profile_sync
except ImportError:  # pragma: no cover - 直接以脚本方式运行时的回退
    import sync_fund_profiles as profile_sync  # type: ignore

PROGRESS_EVERY = 50
MAX_ERROR_CHARS = 500
CIRCUIT_FAILURE_THRESHOLD = 20
_UTC = timezone.utc
_HTTP_STOP_RE = re.compile(r"\bHTTP\b[^\d\r\n]{0,16}(401|403|429)\b", re.IGNORECASE)
_REQUIRED_PROFILE_FIELDS = (
    "full_name",
    "short_name",
    "fund_type",
    "company_name",
    "manager",
    "established_date",
    "fund_scale",
    "scale_as_of",
    "benchmark",
    "management_fee",
    "custody_fee",
    "is_etf",
    "is_lof",
    "is_feeder",
)


class ProfileIncompleteError(FundCatalogError):
    """概况对象缺少必需字段或解析校验未通过。"""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = tuple(str(item) for item in errors)
        detail = " | ".join(self.errors[:5])
        if len(self.errors) > 5:
            detail += f" | ...(+{len(self.errors) - 5})"
        super().__init__(f"概况对象不完整: {detail}")


def _error_text(value: BaseException | str, limit: int = MAX_ERROR_CHARS) -> str:
    if isinstance(value, BaseException):
        text = f"{type(value).__name__}: {value}"
    else:
        text = str(value)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: max(0, limit - 3)] + "..."
    return text


def _stage_error(stage: str, exc: BaseException) -> str:
    return _error_text(f"{stage}: {type(exc).__name__}: {exc}")


def profile_completion_errors(profile: Any) -> tuple[str, ...]:
    """检查规范化概况对象是否完整，返回去重后的错误列表。"""
    errors: list[str] = []
    seen: set[str] = set()

    def add(message: str) -> None:
        text = str(message).strip()
        if text and text not in seen:
            seen.add(text)
            errors.append(text)

    for item in getattr(profile, "errors", ()) or ():
        add(item)

    code = getattr(profile, "fund_code", None)
    if not isinstance(code, str) or not CODE_RE.fullmatch(code):
        add("fund_code缺失或非法")

    for field in _REQUIRED_PROFILE_FIELDS:
        if getattr(profile, field, None) is None:
            add(f"{field}缺失")

    if not getattr(profile, "raw", None):
        add("raw缺失")

    return tuple(errors)


def _ensure_profile_parser_compat() -> None:
    """兼容 sync_fund_profiles 未提供内部 _FirstTableParser 的情况。"""
    if hasattr(profile_sync, "_FirstTableParser"):
        return
    table_parser = getattr(profile_sync, "_TableParser", None)
    pairs_from_rows = getattr(profile_sync, "_pairs_from_rows", None)
    if not isinstance(table_parser, type) or not callable(pairs_from_rows):
        return
    substantive = tuple(getattr(profile_sync, "_SUBSTANTIVE_FIELDS", ()))

    class _CompatFirstTableParser(table_parser):  # type: ignore[misc, valid-type]
        def pairs(self) -> dict[str, str]:
            finish = getattr(self, "finish", None)
            if callable(finish):
                finish()
            fallback: dict[str, str] = {}
            for rows in self.tables:
                pairs, _counts = pairs_from_rows(rows)
                if not pairs:
                    continue
                if any(key in pairs for key in substantive):
                    return pairs
                if not fallback:
                    fallback = pairs
            return fallback

    setattr(profile_sync, "_FirstTableParser", _CompatFirstTableParser)


def load_catalog_codes(
    catalog_cache_dir: Path,
) -> tuple[list[str], Any, Any, list[str]]:
    """只读本地 fund_catalog 缓存，返回最新有效修订中的全部基金代码。"""
    store = CacheStore(catalog_cache_dir)
    revisions = store.list_revisions(SOURCE_CATALOG)
    if not revisions:
        raise FundCatalogError(f"缺少本地基金目录缓存: {catalog_cache_dir}")

    warnings: list[str] = []
    for meta in revisions:
        try:
            raw = store.read_response(meta)
            parsed = parse_catalog_js(raw)
        except Exception as exc:
            warnings.append(_error_text(f"{meta.relpath}: {exc}"))
            continue
        codes = sorted({entry.fund_code for entry in parsed.entries})
        if not codes:
            warnings.append(_error_text(f"{meta.relpath}: 目录无有效基金代码"))
            continue
        return codes, meta, parsed, warnings

    detail = f"; last={warnings[-1]}" if warnings else ""
    raise FundCatalogError(f"本地基金目录缓存无有效修订{detail}")


def _load_cached(cache: Any, code: str) -> tuple[Any | None, bytes | None]:
    entry = cache.latest(code, verify=True)
    if entry is None:
        return None, None
    return entry, cache.read(entry)


def _process_code(
    code: str,
    *,
    cache: Any,
    client: Any | None,
    offline: bool,
    skip_cached: bool,
    apply_mode: bool,
    conn: Any | None,
    stats: dict[str, int],
) -> str:
    entry: Any = None
    raw: bytes | None = None
    used_cache = False
    skipped_existing = False

    if offline:
        entry, raw = _load_cached(cache, code)
        if entry is None or raw is None:
            raise FundCatalogError("offline 缺少有效概况缓存")
        used_cache = True
        skipped_existing = skip_cached
    elif skip_cached:
        entry, raw = _load_cached(cache, code)
        if entry is not None and raw is not None:
            used_cache = True
            skipped_existing = True

    if raw is None:
        if offline:
            raise FundCatalogError("offline 缺少有效概况缓存")
        if client is None:
            raise FundCatalogError("缺少 HTTP 客户端")
        url = profile_sync.PROFILE_URL_TEMPLATE.format(code)
        raw = client.get_bytes(url, max_bytes=profile_sync.MAX_HTML_BYTES)
        entry = cache.save(code, raw, datetime.now(_UTC))
        used_cache = False
        skipped_existing = False
        stats["fetched"] += 1
        action = "fetched"
    elif skipped_existing:
        stats["cache_hits"] += 1
        stats["skipped_cached"] += 1
        action = "skipped_cached"
    elif used_cache:
        stats["cache_hits"] += 1
        action = "cache"
    else:
        action = "fetched"

    if entry is None:
        raise FundCatalogError("缓存条目缺失")

    profile = profile_sync.parse_profile_html(raw, code)
    errors = profile_completion_errors(profile)
    if errors:
        raise ProfileIncompleteError(errors)

    if apply_mode:
        if conn is None:
            raise FundCatalogError("apply 模式缺少数据库连接")
        profile_sync.apply_profile(conn, profile, entry)
        stats["applied"] += 1

    return action


def _immediate_stop_reason(exc: BaseException) -> str | None:
    """401/403/429 以及上游 Stop 信号立即停止整批。"""
    if isinstance(exc, UpstreamStop):
        status = getattr(exc, "status", None)
        reason = getattr(exc, "reason", None)
        retry_after = getattr(exc, "retry_after", None)
        parts = [str(reason or "upstream_stop"), str(exc)]
        if status is not None:
            parts.append(f"status={status}")
        if retry_after is not None:
            parts.append(f"retry_after={retry_after}")
        return _error_text("; ".join(parts))

    status = getattr(exc, "status", None)
    if status is None:
        status = getattr(exc, "status_code", None)
    if status in (401, 403, 429) or str(status) in {"401", "403", "429"}:
        return _error_text(exc)

    if isinstance(exc, (FundCatalogError, UpstreamProtocolError)):
        if _HTTP_STOP_RE.search(str(exc)):
            return _error_text(exc)
    return None


def _progress_message(
    processed: int,
    total: int,
    *,
    fetched: int,
    cache_hits: int,
    skipped_cached: int,
    applied: int,
    failed: int,
    validation_error_count: int,
) -> str:
    utc_now = datetime.now(_UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        f"progress utc={utc_now} processed={processed}/{total} "
        f"fetched={fetched} cache_hits={cache_hits} "
        f"skipped_cached={skipped_cached} applied={applied} "
        f"failed={failed} validation_errors={validation_error_count}"
    )


def _emit_progress(
    processed: int,
    total: int,
    *,
    fetched: int,
    cache_hits: int,
    skipped_cached: int,
    applied: int,
    failed: int,
    validation_error_count: int,
) -> None:
    if processed > 0 and processed % PROGRESS_EVERY == 0:
        print(
            _progress_message(
                processed,
                total,
                fetched=fetched,
                cache_hits=cache_hits,
                skipped_cached=skipped_cached,
                applied=applied,
                failed=failed,
                validation_error_count=validation_error_count,
            ),
            file=sys.stderr,
            flush=True,
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.batch_fund_profiles",
        description="使用本地基金目录缓存批量抓取基金概况（默认仅缓存）",
    )
    parser.add_argument(
        "--cache-dir",
        required=True,
        type=Path,
        help="ProfileCache 根目录（ods/fund_profiles 布局）",
    )
    parser.add_argument(
        "--catalog-cache-dir",
        type=Path,
        help="本地基金目录 CacheStore 根目录；默认同 --cache-dir",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--fetch-only",
        action="store_true",
        help="仅抓取/校验缓存，不连接数据库（默认）",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="显式写入 bp_next / bp_next_* 数据库",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="禁止网络请求，仅使用本地概况缓存",
    )
    parser.add_argument(
        "--skip-cached",
        action="store_true",
        help="已有有效缓存时跳过网络抓取",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    apply_mode = bool(args.apply)
    offline = bool(args.offline)
    skip_cached = bool(args.skip_cached)
    catalog_dir = args.catalog_cache_dir or args.cache_dir

    cache: Any = None
    client: Any = None
    conn: Any = None
    dbname: str | None = None
    catalog_meta: Any = None
    catalog_parsed: Any = None
    catalog_warnings: list[str] = []
    codes: list[str] = []
    fatal_error: str | None = None

    failures: dict[str, str] = {}
    stats = {
        "fetched": 0,
        "cache_hits": 0,
        "skipped_cached": 0,
        "applied": 0,
    }
    processed = 0
    validation_error_count = 0
    validation_failure_codes = 0
    consecutive_failures = 0
    circuit_open = False
    stopped = False
    stop_reason: str | None = None

    try:
        try:
            cache = profile_sync.ProfileCache(args.cache_dir)
            codes, catalog_meta, catalog_parsed, catalog_warnings = load_catalog_codes(
                catalog_dir
            )
        except Exception as exc:
            fatal_error = _stage_error("catalog", exc)
            print(f"ERROR {fatal_error}", file=sys.stderr, flush=True)

        if fatal_error is None:
            _ensure_profile_parser_compat()
            if not offline:
                try:
                    client = profile_sync.make_http_client()
                except Exception as exc:
                    fatal_error = _stage_error("http_client", exc)
                    print(f"ERROR {fatal_error}", file=sys.stderr, flush=True)

        if fatal_error is None and apply_mode:
            try:
                conn = profile_sync.connect_db()
                dbname = profile_sync.ensure_writable_database(conn)
                profile_sync.ensure_schema(conn)
            except UnsafeDatabaseError as exc:
                fatal_error = _stage_error("database", exc)
                print(f"ERROR {fatal_error}", file=sys.stderr, flush=True)
            except Exception as exc:
                fatal_error = _stage_error("database", exc)
                print(f"ERROR {fatal_error}", file=sys.stderr, flush=True)

        if fatal_error is None:
            total_codes = len(codes)
            for code in codes:
                processed += 1
                try:
                    _process_code(
                        code,
                        cache=cache,
                        client=client,
                        offline=offline,
                        skip_cached=skip_cached,
                        apply_mode=apply_mode,
                        conn=conn,
                        stats=stats,
                    )
                except Exception as exc:
                    failures[code] = _error_text(exc)
                    if isinstance(exc, ProfileIncompleteError):
                        validation_error_count += len(exc.errors)
                        validation_failure_codes += 1
                    consecutive_failures += 1
                    stop_msg = _immediate_stop_reason(exc)
                    if stop_msg is not None:
                        stopped = True
                        stop_reason = stop_msg
                    elif consecutive_failures >= CIRCUIT_FAILURE_THRESHOLD:
                        circuit_open = True
                        stopped = True
                        stop_reason = _error_text(
                            "circuit_open: "
                            f"{consecutive_failures} consecutive failures; "
                            f"last={failures[code]}"
                        )
                else:
                    consecutive_failures = 0

                _emit_progress(
                    processed,
                    total_codes,
                    fetched=stats["fetched"],
                    cache_hits=stats["cache_hits"],
                    skipped_cached=stats["skipped_cached"],
                    applied=stats["applied"],
                    failed=len(failures),
                    validation_error_count=validation_error_count,
                )
                if stopped:
                    break
    finally:
        if client is not None:
            try:
                close = getattr(client, "close", None)
                if callable(close):
                    close()
            except Exception:
                pass
        if conn is not None:
            try:
                close = getattr(conn, "close", None)
                if callable(close):
                    close()
            except Exception:
                pass

    total = len(codes)
    catalog_summary = None
    if catalog_meta is not None and catalog_parsed is not None:
        catalog_summary = {
            "cache_relpath": catalog_meta.relpath,
            "captured_at": catalog_meta.captured_at.isoformat(),
            "entries": len(catalog_parsed.entries),
            "invalid_rows": len(catalog_parsed.invalid_rows),
            "invalid_row_samples": [
                _error_text(sample) for sample in catalog_parsed.invalid_rows[:5]
            ],
            "cache_warnings": len(catalog_warnings),
            "cache_warning_samples": [
                _error_text(warning) for warning in catalog_warnings[:5]
            ],
        }

    complete = bool(
        fatal_error is None
        and not stopped
        and not failures
        and processed == total
        and (not apply_mode or stats["applied"] == total)
    )
    summary = {
        "mode": "apply" if apply_mode else "fetch-only",
        "apply": apply_mode,
        "offline": offline,
        "skip_cached": skip_cached,
        "database": dbname,
        "db": dbname,
        "database_applied": bool(apply_mode and dbname is not None),
        "catalog": catalog_summary,
        "total": total,
        "processed": processed,
        "pending": max(0, total - processed),
        "fetched": stats["fetched"],
        "cache_hits": stats["cache_hits"],
        "skipped_cached": stats["skipped_cached"],
        "applied": stats["applied"],
        "failed": len(failures),
        "failure_count": len(failures),
        "validation_error_count": validation_error_count,
        "validation_failure_codes": validation_failure_codes,
        "circuit_open": circuit_open,
        "circuit_failure_threshold": CIRCUIT_FAILURE_THRESHOLD,
        "stopped": stopped,
        "stop_reason": stop_reason,
        "stop": stop_reason,
        "complete": complete,
        "fatal_error": fatal_error,
        "failures": failures,
    }
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True), flush=True)

    if fatal_error is not None or stopped:
        return 2
    if failures or not complete:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
