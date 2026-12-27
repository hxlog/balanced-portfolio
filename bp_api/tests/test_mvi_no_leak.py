# -*- coding: utf-8 -*-
"""独立回归：周频/非交易日估值映射不得产生未来泄漏或 NaT 污染。"""
from __future__ import annotations

import pandas as pd

from bp_api.quant import mvi_daily as m


def _metric_rows(
    trade_date: pd.Timestamp,
    values: dict[str, float],
    *,
    is_weekly: bool,
    captured_at: pd.Timestamp,
) -> list[dict]:
    return [
        {
            "index_code": "000300",
            "trade_date": trade_date,
            "metric": metric,
            "calc_src": "csindex_value",
            "value": float(values[metric]),
            "is_weekly": is_weekly,
            "captured_at": captured_at,
        }
        for metric in m.VALUATION_METRICS
    ]


def test_weekly_sunday_effective_valuation_uses_next_session_only():
    thursday = pd.Timestamp("2024-01-04")
    friday = pd.Timestamp("2024-01-05")
    sunday = pd.Timestamp("2024-01-07")
    monday = pd.Timestamp("2024-01-08")
    tuesday = pd.Timestamp("2024-01-09")
    td = pd.DatetimeIndex([thursday, friday, monday, tuesday])
    rows = _metric_rows(
        sunday,
        {
            "pe_ttm": 12.0,
            "pb": 1.2,
            "dividend_yield_ttm": 2.0,
            "erp": 3.0,
        },
        is_weekly=True,
        captured_at=sunday + pd.Timedelta(hours=18),
    )
    wide, diag = m.select_valuation_source(
        rows, "000300", td, as_of=tuesday.date()
    )
    assert wide is not None
    assert diag["selected_source"] == "csindex_value"
    assert pd.isna(wide.loc[friday, "pe_ttm"])
    assert float(wide.loc[monday, "pe_ttm"]) == 12.0
    assert int(wide["pe_ttm"].notna().sum()) == 1
    assert diag["weekly_used_rows"] == len(m.VALUATION_METRICS)
    assert "weekly_valuation_used" in diag["retrospective_reasons"]
    assert diag["nontrading_weekly_dropped"] == 0


def test_no_next_session_and_nontrading_rows_do_not_pollute_or_backfill():
    thursday = pd.Timestamp("2024-01-04")
    friday = pd.Timestamp("2024-01-05")
    saturday = pd.Timestamp("2024-01-06")
    sunday = pd.Timestamp("2024-01-07")
    future_monday = pd.Timestamp("2024-01-08")
    td = pd.DatetimeIndex([thursday, friday])
    rows = _metric_rows(
        friday,
        {
            "pe_ttm": 10.0,
            "pb": 1.0,
            "dividend_yield_ttm": 2.0,
            "erp": 3.0,
        },
        is_weekly=False,
        captured_at=friday + pd.Timedelta(hours=16),
    )
    rows += _metric_rows(
        saturday,
        {
            "pe_ttm": 20.0,
            "pb": 2.0,
            "dividend_yield_ttm": 4.0,
            "erp": 5.0,
        },
        is_weekly=False,
        captured_at=saturday + pd.Timedelta(hours=12),
    )
    rows += _metric_rows(
        sunday,
        {
            "pe_ttm": 99.0,
            "pb": 9.0,
            "dividend_yield_ttm": 9.0,
            "erp": 9.0,
        },
        is_weekly=True,
        captured_at=sunday + pd.Timedelta(hours=18),
    )
    rows += _metric_rows(
        future_monday,
        {
            "pe_ttm": 500.0,
            "pb": 50.0,
            "dividend_yield_ttm": 50.0,
            "erp": 50.0,
        },
        is_weekly=False,
        captured_at=future_monday + pd.Timedelta(hours=16),
    )
    wide, diag = m.select_valuation_source(
        rows, "000300", td, as_of=sunday.date()
    )
    assert wide is not None
    assert float(wide.loc[friday, "pe_ttm"]) == 10.0
    assert pd.isna(wide.loc[thursday, "pe_ttm"])
    assert int(wide["pe_ttm"].notna().sum()) == 1
    assert diag["selected_source"] == "csindex_value"
    assert diag["rows"] == len(m.VALUATION_METRICS)
    assert diag["nontrading_daily_dropped"] == len(m.VALUATION_METRICS)
    assert diag["nontrading_weekly_dropped"] == len(m.VALUATION_METRICS)
    assert diag["nontrading_rows_dropped"] == 2 * len(m.VALUATION_METRICS)
    assert diag["weekly_used_rows"] == 0
    assert "weekly_valuation_used" not in diag["retrospective_reasons"]


def test_weekly_nontrading_non_sunday_is_dropped_even_with_next_session():
    friday = pd.Timestamp("2024-01-05")
    saturday = pd.Timestamp("2024-01-06")
    monday = pd.Timestamp("2024-01-08")
    td = pd.DatetimeIndex([friday, monday])
    rows = _metric_rows(
        saturday,
        {
            "pe_ttm": 15.0,
            "pb": 1.5,
            "dividend_yield_ttm": 2.5,
            "erp": 3.5,
        },
        is_weekly=True,
        captured_at=saturday + pd.Timedelta(hours=12),
    )
    wide, diag = m.select_valuation_source(
        rows, "000300", td, as_of=monday.date()
    )
    assert wide is None
    assert diag["selected_source"] is None
    assert diag["nontrading_weekly_dropped"] == len(m.VALUATION_METRICS)
    assert diag["weekly_used_rows"] == 0
    assert "weekly_valuation_used" not in diag["retrospective_reasons"]
