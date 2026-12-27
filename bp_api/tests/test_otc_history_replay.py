# -*- coding: utf-8 -*-
"""历史状态回放 / 估值日收盘确认 / 引擎真实能力 / 2018-19 日历完整性回归。"""
from __future__ import annotations

import copy
from datetime import date, timedelta

import pandas as pd
import pytest

from bp_api.quant.otc.calendar import TradingCalendarView
from bp_api.quant.otc.enums import DayCount
from bp_api.quant.otc.pricer import (
    _df,
    _effective_start,
    _lifecycle_pv,
    _maturity_settlement_pv,
    price_deal,
)
from bp_api.schemas_otc import OtcPriceIn


@pytest.fixture(scope="module")
def cal() -> TradingCalendarView:
    days = []
    d = date(2017, 12, 1)
    end = date(2023, 12, 31)
    while d <= end:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return TradingCalendarView(days)


def _snowball_spec(**overrides) -> dict:
    spec = {
        "product_type": "snowball",
        "direction": "buy",
        "engine": "mc",
        "start_date": "2021-03-15",
        "maturity_date": "2022-03-15",
        "valuation_date": "2021-09-15",
        "s0": 100.0,
        "spot": 100.0,
        "r": 0.02,
        "q": 0.0,
        "vol": 0.25,
        "notional": 1_000_000.0,
        "ko_barrier_pct": 120.0,
        "ki_barrier_pct": 75.0,
        "ki_strike_pct": 100.0,
        "coupon_out": 0.20,
        "coupon_div": 0.20,
        "lock_term_months": 0,
        "already_ki": False,
        "day_count": "ACT365",
        "coupon_day_count": "ACT365",
        "discount_day_count": "BUS252",
        "t_step_per_year": 252,
        "n_paths": 5_000,
        "seed": 7,
        "greeks": False,
        "compute_pnl": False,
    }
    spec.update(overrides)
    return spec


def _rebound_market() -> pd.Series:
    """先跌破 75 敲入线到 70，再反弹回 100；用于确认敲入状态不因反弹消失。"""
    idx = pd.date_range("2021-03-15", "2022-03-15", freq="B")
    vals = []
    for ts in idx:
        ds = ts.date()
        if date(2021, 4, 20) <= ds <= date(2021, 4, 30):
            vals.append(70.0)
        else:
            vals.append(100.0)
    return pd.Series(vals, index=idx)


def test_historical_knockin_rebound_base_lifecycle_and_spec_isolation(cal):
    market = _rebound_market()
    spec = _snowball_spec(spot=100.0, n_paths=5_000)
    spec_before = copy.deepcopy(spec)

    res = price_deal(spec, cal, market=market)
    assert spec == spec_before  # 禁止污染原 spec
    assert res.status == "knocked_in"
    assert res.meta.get("already_ki") is True
    assert res.meta.get("historical_rebound") is True

    ref = price_deal(
        {**spec, "already_ki": True, "valuation_date": "2021-09-15", "spot": 100.0},
        cal,
    )
    assert ref.status == "knocked_in"
    assert res.price == pytest.approx(ref.price, rel=1e-9, abs=1e-6)

    no_ki = price_deal(
        {**spec, "already_ki": False, "valuation_date": "2021-09-15", "spot": 100.0},
        cal,
    )
    assert res.price < no_ki.price - 100.0

    eff_start = _effective_start(date(2021, 3, 15), cal)
    life = _lifecycle_pv(
        spec, cal, market, date(2021, 9, 15),
        s0=100.0, eff_start=eff_start, maturity=date(2022, 3, 15),
        ko_event_date=None, first_ki_date=None,
    )
    assert round(life, 4) == res.price


def test_historical_knockin_rebound_greeks_use_same_state(cal):
    market = _rebound_market()
    spec = _snowball_spec(spot=100.0, n_paths=3_000, greeks=True)
    res = price_deal(spec, cal, market=market)
    ref = price_deal({**spec, "already_ki": True}, cal)
    for k in ("delta", "gamma", "vega", "theta", "rho"):
        assert res.greeks[k] == pytest.approx(ref.greeks[k], rel=1e-6, abs=1e-6)


def _airbag_expiry_spec() -> dict:
    return {
        "product_type": "airbag",
        "direction": "buy",
        "engine": "mc",
        "start_date": "2021-03-15",
        "maturity_date": "2022-03-15",
        "s0": 100.0,
        "notional": 1_000_000.0,
        "r": 0.02,
        "q": 0.0,
        "vol": 0.2,
        "strike_pct": 100.0,
        "barrier_pct": 70.0,
        "knockin_parti": 1.0,
        "call_parti": 0.5,
        "reset_call_parti": 1.0,
        "discrete_obs": True,
    }


def _airbag_touch_then_rebound_market(final: float = 120.0, after_maturity: float = 50.0) -> pd.Series:
    idx = pd.date_range("2021-03-15", "2022-03-16", freq="B")
    vals = []
    for ts in idx:
        ds = ts.date()
        if date(2021, 4, 16) <= ds <= date(2021, 5, 31):
            vals.append(60.0)
        elif ds > date(2022, 3, 15):
            vals.append(after_maturity)
        else:
            vals.append(final if ds > date(2021, 5, 31) else 100.0)
    return pd.Series(vals, index=idx)


def test_airbag_expiry_uses_historical_touch_not_only_two_points(cal):
    market = _airbag_touch_then_rebound_market(final=120.0, after_maturity=50.0)
    pv = _maturity_settlement_pv(
        _airbag_expiry_spec(), cal, market, 100.0, date(2022, 3, 15), already_ki=False,
    )
    # 历史 60<=70 已敲入，到期 120>100 应按 reset_call_parti=1.0 计 20 点
    assert pv == pytest.approx(200_000.0, rel=1e-9)


def test_airbag_expired_price_uses_maturity_price_and_touch_state(cal):
    market = _airbag_touch_then_rebound_market(final=120.0, after_maturity=50.0)
    spec = {
        **_airbag_expiry_spec(),
        "valuation_date": "2022-03-20",
        "n_paths": 1_000,
        "seed": 3,
        "greeks": False,
        "compute_pnl": False,
    }
    res = price_deal(spec, cal, market=market)
    assert res.status == "expired"
    assert res.price == pytest.approx(200_000.0, rel=1e-9)
    assert res.meta.get("maturity_spot") == pytest.approx(120.0, abs=1e-6)


def _barrier_in_market() -> pd.Series:
    idx = pd.date_range("2021-03-15", "2022-03-15", freq="B")
    vals = []
    for ts in idx:
        ds = ts.date()
        if date(2021, 4, 15) <= ds <= date(2021, 4, 30):
            vals.append(70.0)
        elif ds > date(2021, 4, 30):
            vals.append(120.0)
        else:
            vals.append(100.0)
    return pd.Series(vals, index=idx)


def test_barrier_in_expiry_uses_historical_touch_not_two_points(cal):
    market = _barrier_in_market()
    spec = {
        "product_type": "barrier",
        "direction": "buy",
        "engine": "mc",
        "start_date": "2021-03-15",
        "maturity_date": "2022-03-15",
        "valuation_date": "2022-03-15",
        "s0": 100.0,
        "notional": 1_000_000.0,
        "r": 0.02,
        "q": 0.0,
        "vol": 0.2,
        "strike_pct": 100.0,
        "barrier_pct": 80.0,
        "updown": "down",
        "inout": "in",
        "callput": "call",
        "parti": 1.0,
        "rebate": 0.0,
        "rebate_mode": "fixed",
        "discrete_obs": True,
        "n_paths": 1_000,
        "seed": 3,
        "greeks": False,
        "compute_pnl": False,
    }
    res = price_deal(spec, cal, market=market)
    assert res.status == "expired"
    # 历史 70<=80 已敲入；到期 120 的 call 内在价值 20 点
    assert res.price == pytest.approx(200_000.0, rel=1e-9)


def test_barrier_annualized_historical_ko_terminates_and_locks_rebate(cal):
    ko_dates = [
        "2018-02-05", "2018-03-05", "2018-04-04", "2018-05-04", "2018-06-04",
        "2018-07-04", "2018-08-06", "2018-09-04", "2018-10-08", "2018-11-05",
        "2018-12-04", "2019-01-04",
    ]
    idx = pd.date_range("2018-01-04", "2019-01-04", freq="B")
    vals = []
    for ts in idx:
        ds = ts.date()
        if ds == date(2018, 3, 5):
            vals.append(130.0)
        elif ds > date(2018, 3, 5):
            vals.append(50.0)
        else:
            vals.append(100.0)
    market = pd.Series(vals, index=idx)
    spec = {
        "product_type": "barrier",
        "direction": "buy",
        "engine": "mc",
        "start_date": "2018-01-04",
        "maturity_date": "2019-01-04",
        "valuation_date": "2018-06-04",
        "s0": 100.0,
        "notional": 1_000_000.0,
        "r": 0.035,
        "q": 0.01,
        "vol": 0.35,
        "strike_pct": 100.0,
        "barrier_pct": 120.0,
        "updown": "up",
        "inout": "out",
        "callput": "call",
        "parti": 1.0,
        "rebate_mode": "annualized",
        "rebate_rate": 0.05,
        "ko_observation_dates": ko_dates,
        "day_count": "ACT365",
        "coupon_day_count": "ACT365",
        "discount_day_count": "BUS252",
        "t_step_per_year": 252,
        "n_paths": 5_000,
        "seed": 20210412,
        "greeks": False,
        "compute_pnl": False,
    }
    spec_before = copy.deepcopy(spec)
    res = price_deal(spec, cal, market=market)
    assert spec == spec_before
    assert res.status == "knocked_out"
    assert res.price == 0.0
    assert res.present_notional == 0.0
    assert res.meta.get("terminated") is True
    assert res.meta.get("ko_date") == "2018-03-05"
    assert res.current_pnl is not None and res.current_pnl > 0
    assert res.chart["dates"][-1] == "2018-03-05"
    ko_events = [e for e in res.chart["events"] if e["type"] == "knock_out"]
    assert len(ko_events) == 1 and ko_events[0]["terminated"] is True

    expected_amt = 0.05 * ((date(2018, 3, 5) - date(2018, 1, 4)).days / 365.0) * 1_000_000.0
    expected = expected_amt * _df(0.035, DayCount.BUS252, date(2018, 1, 4), date(2018, 3, 5), cal)
    assert res.current_pnl == pytest.approx(round(expected, 2), abs=0.02)


def test_barrier_annualized_ignores_non_observation_cross(cal):
    ko_dates = ["2018-02-05", "2018-03-05", "2018-04-04"]
    idx = pd.date_range("2018-01-04", "2018-04-05", freq="B")
    vals = []
    for ts in idx:
        ds = ts.date()
        if ds == date(2018, 3, 6):
            vals.append(130.0)  # 非观察日上穿，不算敲出
        elif ds == date(2018, 3, 5):
            vals.append(110.0)
        else:
            vals.append(100.0)
    market = pd.Series(vals, index=idx)
    spec = {
        "product_type": "barrier",
        "direction": "buy",
        "engine": "mc",
        "start_date": "2018-01-04",
        "maturity_date": "2019-01-04",
        "valuation_date": "2018-03-06",
        "s0": 100.0,
        "notional": 1_000_000.0,
        "r": 0.035,
        "q": 0.01,
        "vol": 0.35,
        "strike_pct": 100.0,
        "barrier_pct": 120.0,
        "updown": "up",
        "inout": "out",
        "callput": "call",
        "parti": 1.0,
        "rebate_mode": "annualized",
        "rebate_rate": 0.05,
        "ko_observation_dates": ko_dates,
        "day_count": "ACT365",
        "coupon_day_count": "ACT365",
        "discount_day_count": "BUS252",
        "t_step_per_year": 252,
        "n_paths": 2_000,
        "seed": 5,
        "greeks": False,
        "compute_pnl": False,
    }
    res = price_deal(spec, cal, market=market)
    assert res.status == "alive"
    assert res.meta.get("already_ko") is False


def test_valuation_close_unknown_excludes_valuation_day_from_history_and_chart(cal):
    idx = pd.date_range("2021-03-15", "2021-06-30", freq="B")
    vals = [70.0 if ts.date() == date(2021, 4, 15) else 100.0 for ts in idx]
    market = pd.Series(vals, index=idx)
    base = {
        **_snowball_spec(spot=100.0, valuation_date="2021-04-15", n_paths=2_000),
        "ko_barrier_pct": 120.0,
        "ki_barrier_pct": 75.0,
    }
    known = price_deal({**base, "valuation_close_known": True}, cal, market=market)
    unknown = price_deal({**base, "valuation_close_known": False}, cal, market=market)
    assert known.status == "knocked_in"
    assert known.meta["already_ki"] is True
    assert unknown.status == "alive"
    assert unknown.meta["already_ki"] is False
    assert unknown.meta["valuation_close_known"] is False
    assert unknown.chart["underlying"][-1] is None


def test_weekend_valuation_uses_last_confirmed_close_not_monday_future(cal):
    idx = pd.date_range("2021-03-15", "2021-06-11", freq="B")
    vals = [100.0 if ts.date() <= date(2021, 6, 4) else 50.0 for ts in idx]
    market = pd.Series(vals, index=idx)
    spec = _snowball_spec(spot=None, valuation_date="2021-06-05", n_paths=1_000)
    res = price_deal(spec, cal, market=market)
    assert res.meta["spot"] == pytest.approx(100.0)
    assert res.chart["dates"][-1] == "2021-06-04"
    assert res.chart["underlying"][-1] == pytest.approx(100.0)


def test_holiday_valuation_uses_previous_trading_day(cal):
    holiday = date(2021, 10, 1)
    cal2 = TradingCalendarView([d for d in cal.days if d != holiday])
    idx = pd.date_range("2021-03-15", "2021-10-08", freq="B")
    vals = [50.0 if ts.date() == holiday else 100.0 for ts in idx]
    market = pd.Series(vals, index=idx)
    spec = _snowball_spec(spot=None, valuation_date="2021-10-01", n_paths=1_000)
    res = price_deal(spec, cal2, market=market)
    assert res.meta["spot"] == pytest.approx(100.0)
    assert res.chart["dates"][-1] == "2021-09-30"
    assert res.chart["underlying"][-1] == pytest.approx(100.0)


def test_insufficient_history_raises_clear_chinese_error(cal):
    spec = _snowball_spec(spot=100.0, valuation_date="2021-06-15", n_paths=1_000)
    late = pd.date_range("2021-04-01", "2021-06-30", freq="B")
    with pytest.raises(ValueError, match="历史行情不足"):
        price_deal(spec, cal, market=pd.Series(100.0, index=late))
    short = pd.date_range("2021-03-15", "2021-05-31", freq="B")
    with pytest.raises(ValueError, match="历史行情不足"):
        price_deal(spec, cal, market=pd.Series(100.0, index=short))


def test_engine_capability_errors_are_explicit_chinese(cal):
    spec = _snowball_spec(valuation_date="2021-03-15", n_paths=1_000)
    with pytest.raises(ValueError, match="PDE"):
        price_deal({**spec, "engine": "pde"}, cal)
    with pytest.raises(ValueError, match="analytic/quad"):
        price_deal({**spec, "engine": "analytic"}, cal)

    barrier = {
        "product_type": "barrier",
        "direction": "buy",
        "engine": "analytic",
        "start_date": "2021-01-04",
        "maturity_date": "2022-01-04",
        "valuation_date": "2021-01-04",
        "s0": 100.0,
        "spot": 100.0,
        "r": 0.03,
        "q": 0.01,
        "vol": 0.2,
        "notional": 1_000_000.0,
        "strike_pct": 100.0,
        "barrier_pct": 110.0,
        "rebate": 0.0,
        "parti": 1.0,
        "updown": "up",
        "inout": "out",
        "callput": "call",
        "rebate_mode": "annualized",
        "rebate_rate": 0.05,
        "n_paths": 1_000,
        "seed": 1,
        "greeks": False,
        "compute_pnl": False,
    }
    with pytest.raises(ValueError, match="annualized"):
        price_deal(barrier, cal)


def test_schema_rejects_pde_with_clear_chinese():
    with pytest.raises(ValueError, match="PDE"):
        OtcPriceIn(
            product_type="snowball",
            underlying_symbol="000300",
            start_date=date(2021, 3, 15),
            maturity_date=date(2022, 3, 15),
            s0=100.0,
            vol=0.2,
            coupon_out=0.1,
            engine="pde",
        )


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params):
        self._query = query
        self._params = params

    def fetchall(self):
        return self._rows


class _FakeConn:
    def __init__(self, rows):
        self._rows = rows

    def cursor(self):
        return _FakeCursor(self._rows)


def test_load_calendar_view_fills_2018_2019_without_truncation():
    from bp_api import repositories_otc as rotc

    rows = [
        (date(2019, 1, 2), True, "official"),
        (date(2019, 1, 3), True, "official"),
        (date(2019, 1, 4), True, "official"),
    ]
    view = rotc.load_calendar_view(_FakeConn(rows), date(2018, 1, 2), date(2019, 1, 4))
    assert view.is_trading_day(date(2018, 2, 14)) is True
    assert view.is_trading_day(date(2018, 2, 15)) is False
    assert view.is_trading_day(date(2018, 12, 31)) is False
    assert view.is_trading_day(date(2019, 1, 1)) is False
    assert view.is_trading_day(date(2019, 2, 4)) is False
    assert view.is_trading_day(date(2019, 1, 2)) is True
    assert view.first is not None and view.first <= date(2018, 1, 2)
    assert view.calendar_confidence == "official"
    assert "official_static" in view.calendar_sources


def test_load_calendar_view_unknown_year_not_closed_or_fake_official():
    from bp_api import repositories_otc as rotc

    view = rotc.load_calendar_view(_FakeConn([]), date(2033, 1, 3), date(2033, 1, 10))
    assert view.is_trading_day(date(2033, 1, 3)) is True  # 未核验的工作日不当休市
    assert view.is_trading_day(date(2033, 1, 8)) is False  # 周末
    assert view.calendar_confidence == "estimated"
    assert "estimated" in view.calendar_sources
