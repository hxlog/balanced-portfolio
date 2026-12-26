"""Static verified China A-share (SSE/SZSE/BSE) exchange holiday manifest (2019-2027).

2027 schedule follows State Council General Office notice 国办发明电〔2026〕10号:
  - 元旦: 2027-01-01 (Fri)
  - 春节: 2027-02-05 (Fri, 除夕) .. 2027-02-12 (Fri); makeup workdays 01-31 (Sun) & 02-14 (Sun) remain exchange-closed
  - 清明: 2027-04-05 (Mon) — 04-06 & 04-07 are normal trading days
  - 劳动节: 2027-05-03 (Mon) .. 2027-05-05 (Wed); makeup workday 05-08 (Sat) remains exchange-closed
  - 端午: 2027-06-09 (Wed) — 06-10 & 06-11 are normal trading days
  - 中秋: 2027-09-15 (Wed) — 09-16 & 09-17 are normal trading days
  - 国庆: 2027-10-01 (Fri), 2027-10-04 (Mon) .. 2027-10-07 (Thu); makeup workdays 09-26 (Sun) & 10-09 (Sat) remain exchange-closed
"""

from __future__ import annotations

from datetime import date, timedelta

HOLIDAY_2027_SOURCE = "国办发明电〔2026〕10号"


def _d(*iso_dates: str) -> frozenset[date]:
    return frozenset(date.fromisoformat(s) for s in iso_dates)


CN_HOLIDAYS_BY_YEAR: dict[int, frozenset[date]] = {
    2019: _d(
        "2019-01-01",
        "2019-02-04", "2019-02-05", "2019-02-06", "2019-02-07", "2019-02-08",
        "2019-04-05",
        "2019-05-01", "2019-05-02", "2019-05-03",
        "2019-06-07",
        "2019-09-13",
        "2019-10-01", "2019-10-02", "2019-10-03", "2019-10-04", "2019-10-07",
    ),
    2020: _d(
        "2020-01-01",
        "2020-01-24", "2020-01-27", "2020-01-28", "2020-01-29", "2020-01-30", "2020-01-31",
        "2020-04-06",
        "2020-05-01", "2020-05-04", "2020-05-05",
        "2020-06-25", "2020-06-26",
        "2020-10-01", "2020-10-02", "2020-10-05", "2020-10-06", "2020-10-07", "2020-10-08",
    ),
    2021: _d(
        "2021-01-01",
        "2021-02-11", "2021-02-12", "2021-02-15", "2021-02-16", "2021-02-17",
        "2021-04-05",
        "2021-05-03", "2021-05-04", "2021-05-05",
        "2021-06-14",
        "2021-09-20", "2021-09-21",
        "2021-10-01", "2021-10-04", "2021-10-05", "2021-10-06", "2021-10-07",
    ),
    2022: _d(
        "2022-01-03",
        "2022-01-31", "2022-02-01", "2022-02-02", "2022-02-03", "2022-02-04",
        "2022-04-04", "2022-04-05",
        "2022-05-02", "2022-05-03", "2022-05-04",
        "2022-06-03",
        "2022-09-12",
        "2022-10-03", "2022-10-04", "2022-10-05", "2022-10-06", "2022-10-07",
    ),
    2023: _d(
        "2023-01-02",
        "2023-01-23", "2023-01-24", "2023-01-25", "2023-01-26", "2023-01-27",
        "2023-04-05",
        "2023-05-01", "2023-05-02", "2023-05-03",
        "2023-06-22", "2023-06-23",
        "2023-09-29",
        "2023-10-02", "2023-10-03", "2023-10-04", "2023-10-05", "2023-10-06",
    ),
    2024: _d(
        "2024-01-01",
        "2024-02-09", "2024-02-12", "2024-02-13", "2024-02-14", "2024-02-15", "2024-02-16",
        "2024-04-04", "2024-04-05",
        "2024-05-01", "2024-05-02", "2024-05-03",
        "2024-06-10",
        "2024-09-16", "2024-09-17",
        "2024-10-01", "2024-10-02", "2024-10-03", "2024-10-04", "2024-10-07",
    ),
    2025: _d(
        "2025-01-01",
        "2025-01-28", "2025-01-29", "2025-01-30", "2025-01-31", "2025-02-03", "2025-02-04",
        "2025-04-04",
        "2025-05-01", "2025-05-02", "2025-05-05",
        "2025-06-02",
        "2025-10-01", "2025-10-02", "2025-10-03", "2025-10-06", "2025-10-07", "2025-10-08",
    ),
    2026: _d(
        "2026-01-01", "2026-01-02",
        "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20", "2026-02-23",
        "2026-04-06",
        "2026-05-01", "2026-05-04", "2026-05-05",
        "2026-06-19",
        "2026-09-25",
        "2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06", "2026-10-07",
    ),
    2027: _d(
        "2027-01-01",
        "2027-02-05",
        "2027-02-08", "2027-02-09", "2027-02-10", "2027-02-11", "2027-02-12",
        "2027-04-05",
        "2027-05-03", "2027-05-04", "2027-05-05",
        "2027-06-09",
        "2027-09-15",
        "2027-10-01",
        "2027-10-04", "2027-10-05", "2027-10-06", "2027-10-07",
    ),
}

# State Council makeup workdays in 2027 (non-exchange days for A-shares)
CN_MAKEUP_WORKDAYS_2027: frozenset[date] = _d(
    "2027-01-31",
    "2027-02-14",
    "2027-05-08",
    "2027-09-26",
    "2027-10-09",
)

ALL_CN_HOLIDAYS: frozenset[date] = frozenset().union(*CN_HOLIDAYS_BY_YEAR.values())


def get_cn_holidays(year: int) -> frozenset[date]:
    """Return weekday exchange holidays for the given year (empty if unconfigured)."""
    return CN_HOLIDAYS_BY_YEAR.get(year, frozenset())


def get_2027_holidays() -> tuple[date, ...]:
    """Return sorted 2027 official weekday exchange holidays (18 days, 国办发明电〔2026〕10号)."""
    return tuple(sorted(CN_HOLIDAYS_BY_YEAR[2027]))


def is_cn_holiday(d: date) -> bool:
    """True when ``d`` is a known weekday A-share holiday closure."""
    return d in ALL_CN_HOLIDAYS


def is_cn_trading_day(d: date) -> bool:
    """True when ``d`` is a weekday and not in the verified holiday manifest."""
    if d.isoweekday() >= 6:
        return False
    return d not in ALL_CN_HOLIDAYS


def iter_cn_trading_days(start: date, end: date) -> list[date]:
    """Return ascending A-share trading days in ``[start, end]`` using static manifest."""
    if end < start:
        return []
    out: list[date] = []
    cur = start
    one_day = timedelta(days=1)
    while cur <= end:
        if is_cn_trading_day(cur):
            out.append(cur)
        cur += one_day
    return out
