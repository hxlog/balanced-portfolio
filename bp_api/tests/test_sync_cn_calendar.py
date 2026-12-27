"""Sanity and safety tests for scripts.sync_cn_calendar."""

from __future__ import annotations

import calendar
from datetime import date

import pytest

from bp_ingest.holidays_cn import CN_HOLIDAYS_BY_YEAR, CN_MAKEUP_WORKDAYS_2027
from scripts.sync_cn_calendar import (
    EXPECTED_2027_TRADING_DAYS,
    NOTE_2027,
    SSE_2027_SOURCE_URL,
    SUPPORTED_YEARS,
    ExistingCalendarRow,
    OfficialConflictError,
    UnsupportedYearError,
    build_cn_year_rows,
    build_sync_plan,
    ensure_no_conflicts,
    is_safe_database_name,
    main,
    validate_year,
)


def _rows_by_date(year: int) -> dict[date, object]:
    return {row.cal_date: row for row in build_cn_year_rows(year)}


def test_2027_makeup_weekends_remain_exchange_closed():
    rows = _rows_by_date(2027)
    assert len(CN_MAKEUP_WORKDAYS_2027) == 5

    for day in CN_MAKEUP_WORKDAYS_2027:
        assert day.isoweekday() >= 6
        assert rows[day].is_trading is False


def test_2027_holiday_closures_reopened_weekdays_and_sse_source():
    rows = _rows_by_date(2027)
    holidays = CN_HOLIDAYS_BY_YEAR[2027]
    assert len(holidays) == 18

    for holiday in holidays:
        assert holiday.isoweekday() <= 5
        assert rows[holiday].is_trading is False

    for iso_date in (
        "2027-02-15",
        "2027-04-06",
        "2027-04-07",
        "2027-05-06",
        "2027-06-10",
        "2027-06-11",
        "2027-09-16",
        "2027-09-17",
    ):
        assert rows[date.fromisoformat(iso_date)].is_trading is True

    assert SSE_2027_SOURCE_URL in NOTE_2027
    assert all(row.note == NOTE_2027 for row in rows.values())
    assert all(row.confidence == "official" for row in rows.values())


@pytest.mark.parametrize("year", [2018, 2028, 2030])
def test_unknown_years_are_rejected(year: int):
    with pytest.raises(UnsupportedYearError):
        build_cn_year_rows(year)


def test_2028_can_never_be_marked_official():
    assert 2028 not in SUPPORTED_YEARS
    with pytest.raises(UnsupportedYearError, match="2028"):
        validate_year(2028)

    with pytest.raises(SystemExit) as exc:
        main(["--year", "2028"])
    assert exc.value.code == 2


def test_leap_years_include_feb_29_and_all_366_days():
    for year, feb29_trading in ((2020, False), (2024, True)):
        rows = build_cn_year_rows(year)
        assert len(rows) == 366
        by_date = {row.cal_date: row for row in rows}
        assert date(year, 2, 29) in by_date
        assert by_date[date(year, 2, 29)].is_trading is feb29_trading


def test_full_verified_range_and_2027_verification_counts():
    assert SUPPORTED_YEARS == tuple(range(2019, 2028))

    for year in SUPPORTED_YEARS:
        rows = build_cn_year_rows(year)
        expected_rows = 366 if calendar.isleap(year) else 365
        assert len(rows) == expected_rows
        assert len({row.cal_date for row in rows}) == expected_rows
        assert rows[0].cal_date == date(year, 1, 1)
        assert rows[-1].cal_date == date(year, 12, 31)
        assert all(row.confidence == "official" for row in rows)
        assert all(
            row.cal_date.isoweekday() <= 5
            for row in rows
            if row.is_trading
        )

    rows_2027 = build_cn_year_rows(2027)
    assert len(rows_2027) == 365
    assert (
        sum(row.is_trading for row in rows_2027)
        == EXPECTED_2027_TRADING_DAYS
        == 243
    )
    assert sum(not row.is_trading for row in rows_2027) == 122


def test_plan_promotes_estimated_rows_to_official():
    desired = build_cn_year_rows(2027)
    by_date = {row.cal_date: row for row in desired}
    same_day = date(2027, 1, 4)
    changed_day = date(2027, 1, 1)

    assert by_date[same_day].is_trading is True
    assert by_date[changed_day].is_trading is False

    existing = [
        ExistingCalendarRow(same_day, True, "estimated", "old estimate"),
        ExistingCalendarRow(changed_day, True, "estimated", "wrong estimate"),
    ]
    plan = build_sync_plan(desired, existing)

    assert not plan.has_conflicts
    assert {want.cal_date for want, _ in plan.updates} == {same_day, changed_day}
    assert all(
        want.confidence == "official" and have.confidence == "estimated"
        for want, have in plan.updates
    )
    assert same_day not in {row.cal_date for row in plan.inserts}
    assert changed_day not in {row.cal_date for row in plan.inserts}


def test_plan_leaves_matching_official_row_untouched():
    desired_row = next(
        row for row in build_cn_year_rows(2027) if row.cal_date == date(2027, 1, 1)
    )
    existing = [
        ExistingCalendarRow(
            cal_date=desired_row.cal_date,
            is_trading=desired_row.is_trading,
            confidence="official",
            note="legacy source note",
        )
    ]

    plan = build_sync_plan([desired_row], existing)
    assert not plan.has_conflicts
    assert plan.inserts == []
    assert plan.updates == []
    assert plan.unchanged == 1


def test_existing_official_conflict_aborts_without_override():
    desired_row = next(
        row for row in build_cn_year_rows(2027) if row.cal_date == date(2027, 1, 1)
    )
    existing = [
        ExistingCalendarRow(
            cal_date=desired_row.cal_date,
            is_trading=True,
            confidence="official",
            note="conflicting official row",
        )
    ]

    plan = build_sync_plan([desired_row], existing)
    assert plan.has_conflicts
    assert plan.inserts == []
    assert plan.updates == []

    with pytest.raises(OfficialConflictError):
        ensure_no_conflicts(plan)


def test_missing_row_is_planned_as_insert():
    desired_row = build_cn_year_rows(2027)[0]
    plan = build_sync_plan([desired_row], [])
    assert plan.inserts == [desired_row]
    assert plan.updates == []
    assert plan.unchanged == 0
    assert not plan.has_conflicts


@pytest.mark.parametrize("name", ["bp_next", "bp_next_dev", "bp_next_2027"])
def test_safe_database_names(name: str):
    assert is_safe_database_name(name)


@pytest.mark.parametrize(
    "name",
    ["postgres", "bp_next2", "bp_next-2027", "bp_next_", "", None, "BP_NEXT"],
)
def test_unsafe_database_names(name: str | None):
    assert not is_safe_database_name(name)
