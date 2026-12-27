#!/usr/bin/env python3
"""CLI for the fetch-only Baostock raw archive provider."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bp_ingest.bao_archive import (  # noqa: E402
    ArchiveItem,
    BaoArchiveError,
    DEFAULT_MAX_REQUESTS,
    ProviderUnavailableError,
    make_daily_item,
    make_factor_item,
    make_history_item,
    run_archive,
)

MODES = (
    "stock-daily",
    "etf-daily",
    "factors-daily",
    "history",
    "factors",
)
DAILY_MODES = {"stock-daily", "etf-daily", "factors-daily"}
CN_TZ = timezone(timedelta(hours=8))
DEFAULT_HISTORY_START = date(1990, 1, 1)
DEFAULT_CACHE_DIR = "var/baostock_archive"

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CODE_PREFIX_RE = re.compile(r"^(sh|sz|bj)\.(\d{6})$")
_CODE_PREFIX_NODOT_RE = re.compile(r"^(sh|sz|bj)(\d{6})$")
_CODE_SUFFIX_RE = re.compile(r"^(\d{6})\.(sh|sz|bj)$")
_SIX_DIGIT_RE = re.compile(r"^(\d{6})$")
_SPLIT_RE = re.compile(r"[\s,;]+")


def parse_iso_date(value: Any, label: str = "date") -> date:
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise ValueError(f"{label}: expected YYYY-MM-DD date")
    text = value.strip()
    if not _ISO_DATE_RE.fullmatch(text):
        raise ValueError(f"{label}: expected YYYY-MM-DD, got {value!r}")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label}: invalid date {value!r}") from exc


def _validate_range(start: date, end: date) -> None:
    if start > end:
        raise ValueError("--start must not be after --end")


def list_weekdays(start: date, end: date) -> list[date]:
    days: list[date] = []
    current = start
    while current <= end:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return days


def parse_trading_days(
    value: str,
    *,
    start: Optional[date] = None,
    end: Optional[date] = None,
) -> list[date]:
    """Parse a text file path or inline ISO-date text; weekends are excluded."""

    raw_text = value
    path: Optional[Path] = None
    try:
        candidate = Path(value)
        if candidate.is_file():
            path = candidate
    except (OSError, ValueError):
        path = None
    if path is not None:
        try:
            raw_text = path.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise ValueError(f"cannot read --trading-days file {path}: {exc}") from exc

    parsed: list[date] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        for token in _SPLIT_RE.split(line):
            token = token.strip()
            if token:
                parsed.append(parse_iso_date(token, "--trading-days"))

    days = sorted(set(parsed))
    if start is not None:
        days = [day for day in days if day >= start]
    if end is not None:
        days = [day for day in days if day <= end]
    return [day for day in days if day.weekday() < 5]


def normalize_code(raw: str) -> str:
    if not isinstance(raw, str):
        raise ValueError("code must be text")
    text = raw.strip().lower()
    match = _CODE_PREFIX_RE.fullmatch(text)
    if match:
        return f"{match.group(1)}.{match.group(2)}"
    match = _CODE_PREFIX_NODOT_RE.fullmatch(text)
    if match:
        return f"{match.group(1)}.{match.group(2)}"
    match = _CODE_SUFFIX_RE.fullmatch(text)
    if match:
        return f"{match.group(2)}.{match.group(1)}"
    match = _SIX_DIGIT_RE.fullmatch(text)
    if not match:
        raise ValueError(
            f"invalid code {raw!r}; use sh.510300, sz.159915, or six digits"
        )
    code = match.group(1)
    if code.startswith("920"):
        market = "bj"
    elif code[0] in "5679":
        market = "sh"
    elif code[0] in "0123":
        market = "sz"
    elif code[0] in "48":
        market = "bj"
    else:
        raise ValueError(f"cannot infer market for code {raw!r}")
    return f"{market}.{code}"


def normalize_codes(values: Optional[Sequence[str]]) -> list[str]:
    if not values:
        raise ValueError("--codes requires at least one code")
    result: list[str] = []
    seen: set[str] = set()
    for group in values:
        for token in _SPLIT_RE.split(str(group)):
            token = token.strip()
            if not token:
                continue
            code = normalize_code(token)
            if code not in seen:
                seen.add(code)
                result.append(code)
    if not result:
        raise ValueError("--codes produced no codes")
    return result


def parse_universe_csv(path: str | Path, kind: str) -> list[str]:
    if kind not in ("stock", "etf"):
        raise ValueError("--kind must be stock or etf")
    csv_path = Path(path)
    if not csv_path.is_file():
        raise ValueError(f"universe CSV not found: {csv_path}")

    codes: list[str] = []
    seen: set[str] = set()
    try:
        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            if not reader.fieldnames:
                raise ValueError("universe CSV is empty or has no header")
            names = {
                name.strip().lower(): name
                for name in reader.fieldnames
                if isinstance(name, str)
            }
            for required in ("kind", "code", "market"):
                if required not in names:
                    raise ValueError(f"universe CSV must include {required!r} column")
            for line_no, row in enumerate(reader, start=2):
                row_kind = str(row.get(names["kind"]) or "").strip().lower()
                if row_kind != kind:
                    continue
                code = str(row.get(names["code"]) or "").strip()
                market = str(row.get(names["market"]) or "").strip().upper()
                if not _SIX_DIGIT_RE.fullmatch(code):
                    raise ValueError(
                        f"universe CSV line {line_no}: invalid six-digit code {code!r}"
                    )
                if market not in ("SH", "SZ", "BJ"):
                    raise ValueError(
                        f"universe CSV line {line_no}: unsupported market {market!r}"
                    )
                baostock_code = f"{market.lower()}.{code}"
                if baostock_code not in seen:
                    seen.add(baostock_code)
                    codes.append(baostock_code)
    except OSError as exc:
        raise ValueError(f"cannot read universe CSV {csv_path}: {exc}") from exc

    if not codes:
        raise ValueError(f"no {kind} rows found in universe CSV {csv_path}")
    return codes


def _default_history_end() -> date:
    return datetime.now(CN_TZ).date()


def resolve_items(args: argparse.Namespace) -> tuple[list[ArchiveItem], str]:
    mode = str(args.mode)
    if args.max_requests is not None and args.max_requests < 0:
        raise ValueError("--max-requests must be non-negative")

    if mode in DAILY_MODES:
        start: Optional[date] = None
        end: Optional[date] = None
        if args.start or args.end:
            if not (args.start and args.end):
                raise ValueError("--start and --end must be provided together")
            start = parse_iso_date(args.start, "--start")
            end = parse_iso_date(args.end, "--end")
            _validate_range(start, end)

        if args.trading_days:
            dates = parse_trading_days(args.trading_days, start=start, end=end)
        else:
            if start is None or end is None:
                raise ValueError(
                    "daily modes require --start and --end (or --trading-days)"
                )
            dates = list_weekdays(start, end)
        return [make_daily_item(mode, day) for day in dates], mode

    if args.trading_days:
        raise ValueError("--trading-days is only supported for daily modes")

    start = (
        parse_iso_date(args.start, "--start")
        if args.start
        else DEFAULT_HISTORY_START
    )
    end = parse_iso_date(args.end, "--end") if args.end else _default_history_end()
    _validate_range(start, end)

    if args.codes and args.universe:
        raise ValueError("--codes and --universe are mutually exclusive")
    if args.codes:
        codes = normalize_codes(args.codes)
    elif args.universe:
        if not args.kind:
            raise ValueError("--universe requires --kind stock|etf")
        codes = parse_universe_csv(args.universe, args.kind)
    else:
        raise ValueError("history/factors modes require --codes or --universe")

    if mode == "history":
        return [
            make_history_item(code, start.isoformat(), end.isoformat())
            for code in codes
        ], mode
    return [
        make_factor_item(code, start.isoformat(), end.isoformat())
        for code in codes
    ], mode


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Fetch-only Baostock raw archive. Requires optional "
            "baostock==0.9.4 SDK for live requests."
        )
    )
    parser.add_argument("--mode", required=True, choices=MODES)
    parser.add_argument("--start", help="Inclusive ISO start date (YYYY-MM-DD)")
    parser.add_argument("--end", help="Inclusive ISO end date (YYYY-MM-DD)")
    parser.add_argument(
        "--cache-dir",
        default=DEFAULT_CACHE_DIR,
        help="Local archive cache directory",
    )
    parser.add_argument(
        "--max-requests",
        type=int,
        default=DEFAULT_MAX_REQUESTS,
        help="Maximum logical API requests in this bounded session",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Re-fetch selected items even when valid local evidence exists",
    )
    parser.add_argument(
        "--trading-days",
        help=(
            "Daily-mode ISO date text: path to a text file or inline "
            "comma/space-separated YYYY-MM-DD values"
        ),
    )
    parser.add_argument(
        "--universe",
        help="CSV from cn_security_master with kind,code,market[,name] columns",
    )
    parser.add_argument("--kind", choices=["stock", "etf"])
    parser.add_argument(
        "--codes",
        nargs="+",
        action="extend",
        default=None,
        help="Baostock codes or six-digit codes (comma separated also accepted)",
    )
    return parser


def _stderr_progress(event: dict[str, Any]) -> None:
    event_type = event.get("event")
    if event_type == "session_error":
        print(
            f"session error: {event.get('error')} "
            f"(code={event.get('error_code')})",
            file=sys.stderr,
            flush=True,
        )
        return
    if event_type != "item":
        return
    status = event.get("status")
    line = (
        f"[{event.get('index')}/{event.get('total')}] "
        f"{event.get('key')} {status}"
    )
    if status in ("ok", "no_data"):
        line += f" rows={event.get('row_count', 0)}"
    elif status == "failure":
        line += f" error_code={event.get('error_code')} error={event.get('error')}"
    print(line, file=sys.stderr, flush=True)


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    sdk: Any = None,
    sleeper: Optional[Any] = None,
    monotonic: Optional[Any] = None,
    progress: Optional[Any] = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        if args.max_requests < 0:
            raise ValueError("--max-requests must be non-negative")
        items, mode = resolve_items(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr, flush=True)
        return 2

    progress_cb = progress if progress is not None else _stderr_progress
    print(
        f"mode={mode} selected={len(items)} cache_dir={args.cache_dir} "
        f"refresh={bool(args.refresh)} max_requests={args.max_requests}",
        file=sys.stderr,
        flush=True,
    )

    try:
        report = run_archive(
            items,
            args.cache_dir,
            mode=mode,
            refresh=bool(args.refresh),
            max_requests=args.max_requests,
            sdk=sdk,
            progress=progress_cb,
            sleep=sleeper,
            monotonic=monotonic,
        )
    except ProviderUnavailableError as exc:
        print(f"error: {exc}", file=sys.stderr, flush=True)
        return 2
    except (BaoArchiveError, OSError) as exc:
        print(
            f"error: {type(exc).__name__}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return 2

    report_document = report.to_dict()
    print(
        json.dumps(report_document, ensure_ascii=False, indent=2, sort_keys=True),
        flush=True,
    )
    if report.failures:
        print(
            f"failures={len(report.failures)} remaining={report.remaining}",
            file=sys.stderr,
            flush=True,
        )
    if report.session_error or report.logout_error:
        print(
            f"session_error={report.session_error} logout_error={report.logout_error}",
            file=sys.stderr,
            flush=True,
        )

    if (
        report.failed
        or report.circuit_open
        or report.session_error
        or report.logout_error
    ):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
