"""Sync the verified China A-share trading calendar into PostgreSQL.

Usage (run from the repository root):

    python -m scripts.sync_cn_calendar [--apply] [--year 2027]

Dry-run is the default. PostgreSQL connection parameters are read only from
libpq's PG* environment variables via ``psycopg.connect()``. Writes are
refused unless the connected database is named ``bp_next`` or ``bp_next_*``.
"""

from __future__ import annotations

import argparse
import calendar as _calendar
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Sequence

from bp_ingest.holidays_cn import (
    CN_HOLIDAYS_BY_YEAR,
    CN_MAKEUP_WORKDAYS_2027,
    HOLIDAY_2027_SOURCE,
)

MARKET = "CN"
TABLE = "public.bp_trading_calendar"
ALLOWED_DATABASE_PREFIX = "bp_next"

DEFAULT_YEAR = 2027
FIRST_VERIFIED_YEAR = 2019
LAST_VERIFIED_YEAR = 2027
SUPPORTED_YEARS = tuple(range(FIRST_VERIFIED_YEAR, LAST_VERIFIED_YEAR + 1))
EXPECTED_2027_TRADING_DAYS = 243

SSE_2027_SOURCE_URL = (
    "https://www.sse.com.cn/disclosure/announcement/general/c/"
    "c_20261223_10841920.shtml"
)
NOTE_2027 = (
    f"SSE official 2027 calendar ({HOLIDAY_2027_SOURCE}): {SSE_2027_SOURCE_URL}"
)
NOTE_VERIFIED = "bp_ingest.holidays_cn verified CN exchange calendar"


class SyncError(RuntimeError):
    """Base class for expected synchronization failures."""


class UnsupportedYearError(ValueError):
    """Raised when a year has no verified CN calendar source."""


class CalendarSanityError(SyncError):
    """Raised when generated calendar rows fail count/closure checks."""


class UnsafeDatabaseError(SyncError):
    """Raised when the target database is outside the bp_next allowlist."""


class OfficialConflictError(SyncError):
    """Raised when existing official rows disagree with the verified calendar."""


@dataclass(frozen=True)
class CalendarRow:
    cal_date: date
    is_trading: bool
    confidence: str
    note: str


@dataclass(frozen=True)
class ExistingCalendarRow:
    cal_date: date
    is_trading: bool
    confidence: str
    note: str | None


@dataclass
class SyncPlan:
    inserts: list[CalendarRow]
    updates: list[tuple[CalendarRow, ExistingCalendarRow]]
    unchanged: int
    conflicts: list[str]

    @property
    def has_conflicts(self) -> bool:
        return bool(self.conflicts)


def validate_year(year: int) -> int:
    """Return ``year`` if it has a verified static CN calendar."""
    if year not in SUPPORTED_YEARS or year not in CN_HOLIDAYS_BY_YEAR:
        raise UnsupportedYearError(
            f"year {year} is outside the verified CN calendar "
            f"({FIRST_VERIFIED_YEAR}-{LAST_VERIFIED_YEAR}); "
            "unverified/future years including 2028+ will not be marked official"
        )
    return year


def is_safe_database_name(name: str | None) -> bool:
    """True only for ``bp_next`` and non-empty ``bp_next_*`` names."""
    if not isinstance(name, str):
        return False
    prefix = f"{ALLOWED_DATABASE_PREFIX}_"
    return name == ALLOWED_DATABASE_PREFIX or (
        name.startswith(prefix) and len(name) > len(prefix)
    )


def assert_safe_database_name(name: str | None) -> str:
    if not is_safe_database_name(name):
        raise UnsafeDatabaseError(
            f"refusing to touch database {name!r}; "
            f"allowed names are '{ALLOWED_DATABASE_PREFIX}' or "
            f"'{ALLOWED_DATABASE_PREFIX}_*'"
        )
    assert name is not None
    return name


def _verify_year_rows(
    year: int,
    holidays: frozenset[date],
    rows: list[CalendarRow],
) -> None:
    expected_rows = 366 if _calendar.isleap(year) else 365
    if len(rows) != expected_rows:
        raise CalendarSanityError(
            f"year {year}: expected {expected_rows} calendar rows, got {len(rows)}"
        )
    if rows[0].cal_date != date(year, 1, 1) or rows[-1].cal_date != date(year, 12, 31):
        raise CalendarSanityError(f"year {year}: calendar row range is incorrect")

    by_date = {row.cal_date: row for row in rows}
    if len(by_date) != expected_rows:
        raise CalendarSanityError(f"year {year}: duplicate or missing calendar dates")
    if any(row.confidence != "official" for row in rows):
        raise CalendarSanityError(f"year {year}: verified rows must be official")
    if any(not row.note for row in rows):
        raise CalendarSanityError(f"year {year}: every row must include a source note")

    for holiday in holidays:
        if holiday.year != year:
            raise CalendarSanityError(
                f"year {year}: holiday {holiday.isoformat()} is outside the year"
            )
        if holiday.isoweekday() > 5:
            raise CalendarSanityError(
                f"year {year}: holiday manifest contains weekend {holiday.isoformat()}"
            )
        row = by_date.get(holiday)
        if row is None or row.is_trading:
            raise CalendarSanityError(
                f"year {year}: holiday {holiday.isoformat()} must be exchange-closed"
            )

    for row in rows:
        weekend = row.cal_date.isoweekday() >= 6
        if row.is_trading and (weekend or row.cal_date in holidays):
            raise CalendarSanityError(
                f"year {year}: {row.cal_date.isoformat()} cannot be trading"
            )
        if not row.is_trading and not weekend and row.cal_date not in holidays:
            raise CalendarSanityError(
                f"year {year}: normal weekday {row.cal_date.isoformat()} is closed"
            )

    if year == 2027:
        if len(holidays) != 18:
            raise CalendarSanityError(
                f"year 2027: expected 18 official weekday holidays, got {len(holidays)}"
            )
        trading_count = sum(1 for row in rows if row.is_trading)
        if trading_count != EXPECTED_2027_TRADING_DAYS:
            raise CalendarSanityError(
                f"year 2027: expected {EXPECTED_2027_TRADING_DAYS} market days, "
                f"got {trading_count}"
            )
        if len(CN_MAKEUP_WORKDAYS_2027) != 5:
            raise CalendarSanityError(
                "year 2027: expected 5 State Council makeup workdays"
            )
        for makeup_day in CN_MAKEUP_WORKDAYS_2027:
            if makeup_day.year != year or makeup_day.isoweekday() < 6:
                raise CalendarSanityError(
                    f"year 2027: {makeup_day.isoformat()} is not a makeup weekend"
                )
            row = by_date.get(makeup_day)
            if row is None or row.is_trading:
                raise CalendarSanityError(
                    f"year 2027: makeup weekend {makeup_day.isoformat()} must remain closed"
                )


def build_cn_year_rows(year: int) -> list[CalendarRow]:
    """Build all calendar-date rows for one verified CN calendar year."""
    validate_year(year)
    holidays = CN_HOLIDAYS_BY_YEAR[year]
    note = NOTE_2027 if year == 2027 else NOTE_VERIFIED
    day_count = 366 if _calendar.isleap(year) else 365
    start = date(year, 1, 1)

    rows: list[CalendarRow] = []
    for offset in range(day_count):
        d = start + timedelta(days=offset)
        is_trading = d.isoweekday() <= 5 and d not in holidays
        rows.append(
            CalendarRow(
                cal_date=d,
                is_trading=is_trading,
                confidence="official",
                note=note,
            )
        )

    _verify_year_rows(year, holidays, rows)
    return rows


def build_sync_plan(
    desired: Sequence[CalendarRow],
    existing: Sequence[ExistingCalendarRow],
) -> SyncPlan:
    """Classify rows into inserts, allowed estimated->official updates, and conflicts."""
    desired_by_date: dict[date, CalendarRow] = {}
    for row in desired:
        if row.cal_date in desired_by_date:
            raise ValueError(f"duplicate desired calendar date: {row.cal_date.isoformat()}")
        if row.confidence != "official":
            raise ValueError("sync plans only accept official desired rows")
        desired_by_date[row.cal_date] = row

    existing_by_date: dict[date, ExistingCalendarRow] = {}
    conflicts: list[str] = []
    for row in existing:
        if row.cal_date in existing_by_date:
            conflicts.append(f"duplicate existing row for {row.cal_date.isoformat()}")
            continue
        existing_by_date[row.cal_date] = row

    inserts: list[CalendarRow] = []
    updates: list[tuple[CalendarRow, ExistingCalendarRow]] = []
    unchanged = 0

    for d in sorted(desired_by_date):
        want = desired_by_date[d]
        have = existing_by_date.get(d)

        if have is None:
            inserts.append(want)
            continue

        if have.confidence == "official":
            if bool(have.is_trading) != bool(want.is_trading):
                conflicts.append(
                    f"official conflict on {d.isoformat()}: "
                    f"existing is_trading={bool(have.is_trading)}, "
                    f"verified is_trading={bool(want.is_trading)}"
                )
            else:
                unchanged += 1
            continue

        if have.confidence == "estimated":
            updates.append((want, have))
            continue

        conflicts.append(
            f"unsupported existing confidence {have.confidence!r} on {d.isoformat()}"
        )

    return SyncPlan(
        inserts=inserts,
        updates=updates,
        unchanged=unchanged,
        conflicts=conflicts,
    )


def ensure_no_conflicts(plan: SyncPlan) -> None:
    if plan.conflicts:
        raise OfficialConflictError("; ".join(plan.conflicts))


_SELECT_EXISTING_SQL = f"""
SELECT cal_date, is_trading, confidence, note
FROM {TABLE}
WHERE market = %s
  AND cal_date >= %s
  AND cal_date < %s
ORDER BY cal_date
"""

_INSERT_SQL = f"""
INSERT INTO {TABLE}
    (market, cal_date, is_trading, confidence, note, created_at, updated_at)
VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
"""

_UPDATE_SQL = f"""
UPDATE {TABLE}
SET is_trading = %s,
    confidence = %s,
    note = %s,
    updated_at = CURRENT_TIMESTAMP
WHERE market = %s
  AND cal_date = %s
  AND confidence = 'estimated'
"""


def fetch_existing_rows(
    conn: Any,
    year: int,
    *,
    lock: bool = False,
) -> list[ExistingCalendarRow]:
    """Read only CN rows for the requested year; optionally lock those rows."""
    validate_year(year)
    start = date(year, 1, 1)
    end = date(year + 1, 1, 1)
    sql = _SELECT_EXISTING_SQL + (" FOR UPDATE" if lock else "")

    with conn.cursor() as cur:
        cur.execute(sql, (MARKET, start, end))
        raw_rows = cur.fetchall()

    return [
        ExistingCalendarRow(
            cal_date=row[0],
            is_trading=bool(row[1]),
            confidence=str(row[2]),
            note=row[3],
        )
        for row in raw_rows
    ]


def current_database_name(conn: Any) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
    if not row or not isinstance(row[0], str) or not row[0]:
        raise UnsafeDatabaseError("could not determine the current database")
    return row[0]


def apply_plan(conn: Any, plan: SyncPlan) -> None:
    """Apply inserts and estimated->official updates inside the caller's transaction."""
    ensure_no_conflicts(plan)

    with conn.cursor() as cur:
        if plan.inserts:
            cur.executemany(
                _INSERT_SQL,
                [
                    (
                        MARKET,
                        row.cal_date,
                        row.is_trading,
                        row.confidence,
                        row.note,
                    )
                    for row in plan.inserts
                ],
            )

        for desired_row, _existing_row in plan.updates:
            cur.execute(
                _UPDATE_SQL,
                (
                    desired_row.is_trading,
                    desired_row.confidence,
                    desired_row.note,
                    MARKET,
                    desired_row.cal_date,
                ),
            )
            if cur.rowcount != 1:
                raise OfficialConflictError(
                    f"estimated CN row for {desired_row.cal_date.isoformat()} "
                    "changed during sync; aborting transaction"
                )


def _print_summary(
    *,
    year: int,
    dbname: str,
    apply: bool,
    desired: Sequence[CalendarRow],
    plan: SyncPlan,
) -> None:
    trading = sum(1 for row in desired if row.is_trading)
    closed = len(desired) - trading
    mode = "apply" if apply else "dry-run"
    print(
        f"{mode}: db={dbname} market={MARKET} year={year} "
        f"rows={len(desired)} trading={trading} closed={closed} "
        f"inserts={len(plan.inserts)} updates={len(plan.updates)} "
        f"unchanged={plan.unchanged} conflicts={len(plan.conflicts)}"
    )


def _connect() -> Any:
    try:
        import psycopg  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SyncError(
            "psycopg (v3) is required; provide connection settings via PG* env vars"
        ) from exc
    return psycopg.connect()


def run_sync(
    year: int,
    *,
    apply: bool,
    connect: Callable[[], Any] | None = None,
) -> int:
    desired = build_cn_year_rows(year)
    connector = connect or _connect
    conn = connector()

    try:
        dbname = current_database_name(conn)
        assert_safe_database_name(dbname)

        existing = fetch_existing_rows(conn, year, lock=apply)
        plan = build_sync_plan(desired, existing)
        _print_summary(
            year=year,
            dbname=dbname,
            apply=apply,
            desired=desired,
            plan=plan,
        )

        if plan.has_conflicts:
            for conflict in plan.conflicts:
                print(f"conflict: {conflict}", file=sys.stderr)
            print(
                "aborting: existing official rows conflict; no writes performed",
                file=sys.stderr,
            )
            conn.rollback()
            return 1

        if not apply:
            conn.rollback()
            print("dry-run only; re-run with --apply to write changes")
            return 0

        apply_plan(conn, plan)
        conn.commit()
        print(
            f"applied: inserts={len(plan.inserts)} updates={len(plan.updates)} "
            f"unchanged={plan.unchanged}"
        )
        return 0
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _parse_year_arg(raw: str) -> int:
    try:
        year = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid year: {raw!r}") from exc
    try:
        return validate_year(year)
    except UnsupportedYearError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Synchronize the verified CN A-share trading calendar "
            "into public.bp_trading_calendar (dry-run unless --apply)."
        )
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write changes to PostgreSQL; omitted means read-only dry-run",
    )
    parser.add_argument(
        "--year",
        type=_parse_year_arg,
        default=DEFAULT_YEAR,
        help=f"verified calendar year ({FIRST_VERIFIED_YEAR}-{LAST_VERIFIED_YEAR}); "
        f"default {DEFAULT_YEAR}",
    )
    args = parser.parse_args(argv)

    try:
        return run_sync(args.year, apply=args.apply)
    except (SyncError, UnsupportedYearError, CalendarSanityError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # database/transport failures
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
