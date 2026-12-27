"""香港交易所公众假期清单（香港政府宪报 General Holidays，2025-2027）。

用途：`bp_etl` 港股日线数据集（hk_stock）的交易日判定。港股休市日（如 2026-12-25
圣诞节、2027-01-01 元旦）在 A 股交易日历里是交易日，但港股无行情；若不识别，
run_due 会把休市日当作「缺失日」无限重试，`last_success_date` 永追不平。
周末已由 A 股交易日历（bp_trading_calendar.market='CN'）统一排除，这里只列
宪报公众假期中的工作日（含落在周末的宪报日期不列，避免冗余）。

来源（2026-12-27 核对）：
- 2025: https://www.gov.hk/en/about/abouthk/holiday/2025.htm
- 2026: https://www.gov.hk/en/about/abouthk/holiday/2026.htm
- 2027: https://www.gov.hk/en/about/abouthk/holiday/2027.htm
"""

from __future__ import annotations

from datetime import date, timedelta

HK_HOLIDAY_YEARS: tuple[int, ...] = (2025, 2026, 2027)


def _d(*iso_dates: str) -> frozenset[date]:
    return frozenset(date.fromisoformat(s) for s in iso_dates)


HK_HOLIDAYS_BY_YEAR: dict[int, frozenset[date]] = {
    2025: _d(
        "2025-01-01",
        "2025-01-29", "2025-01-30", "2025-01-31",
        "2025-04-04", "2025-04-18", "2025-04-21",
        "2025-05-01", "2025-05-05",
        "2025-07-01",
        "2025-10-01", "2025-10-07", "2025-10-29",
        "2025-12-25", "2025-12-26",
    ),
    2026: _d(
        "2026-01-01",
        "2026-02-17", "2026-02-18", "2026-02-19",
        "2026-04-03", "2026-04-06", "2026-04-07",
        "2026-05-01", "2026-05-25", "2026-06-19", "2026-07-01",
        "2026-10-01", "2026-10-19",
        "2026-12-25",
    ),
    2027: _d(
        "2027-01-01",
        "2027-02-08", "2027-02-09",
        "2027-03-26", "2027-03-29", "2027-04-05",
        "2027-05-13", "2027-06-09", "2027-07-01",
        "2027-09-16", "2027-10-01", "2027-10-08", "2027-12-27",
    ),
}

ALL_HK_HOLIDAYS: frozenset[date] = frozenset().union(*HK_HOLIDAYS_BY_YEAR.values())


def has_hk_holidays(year: int) -> bool:
    return year in HK_HOLIDAYS_BY_YEAR


def get_hk_holidays(year: int) -> frozenset[date]:
    """Return weekday HKEX public holidays for the given year (empty if unconfigured)."""
    return HK_HOLIDAYS_BY_YEAR.get(year, frozenset())


def is_hk_holiday(d: date) -> bool:
    """True when ``d`` is a known weekday HKEX holiday closure."""
    return d in ALL_HK_HOLIDAYS


def is_hk_trading_day(d: date) -> bool:
    """True when ``d`` is an HKEX trading day（工作日且非公众假期；无调休补班）。"""
    return d.isoweekday() <= 5 and not is_hk_holiday(d)


def latest_hk_trading_day_on_or_before(reference: date) -> date:
    """<= reference 的最近港股交易日。"""
    day = reference
    for _ in range(40):
        if is_hk_trading_day(day):
            return day
        day -= timedelta(days=1)
    return day


def previous_hk_trading_day(day: date) -> date:
    """严格早于 ``day`` 的最近港股交易日。"""
    return latest_hk_trading_day_on_or_before(day - timedelta(days=1))


def hk_trading_days_between(start: date, end: date) -> list[date]:
    """(start, end] 区间的港股交易日（升序）。"""
    out: list[date] = []
    cur = start + timedelta(days=1)
    while cur <= end:
        if is_hk_trading_day(cur):
            out.append(cur)
        cur += timedelta(days=1)
    return out
