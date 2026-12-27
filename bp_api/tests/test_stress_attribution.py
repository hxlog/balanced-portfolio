"""历史压力窗口与逐项亏损归因测试。"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from bp_api import repositories
from bp_api.quant import stress as qstress
from bp_api.quant.backtest import run_backtest
from bp_api.quant.basket import run_basket_backtest
from bp_api.schemas import CreatePortfolioIn


def _find_window(windows: list[dict], needle: str) -> dict:
    for window in windows:
        if needle in window["label"]:
            return window
    raise AssertionError(f"未找到压力窗口: {needle}")


def _window_signature(window: dict) -> tuple:
    return (
        window["start_date"],
        window["end_date"],
        round(float(window["return_pct"]), 10),
        round(float(window["fee_pct"]), 10),
        round(float(window["residual_pct"]), 10),
        tuple(
            (c["symbol"], round(float(c["contribution_pct"]), 10))
            for c in window["contributions"]
        ),
    )


def _nav_from_weights(
    weights: pd.DataFrame,
    returns: pd.DataFrame,
    costs: pd.Series,
) -> pd.Series:
    nav = 1.0
    values = []
    for i in range(len(weights)):
        gross = float(
            np.dot(
                weights.iloc[i].to_numpy(dtype=float),
                returns.iloc[i].to_numpy(dtype=float),
            )
        )
        nav = nav * (1.0 + gross) * (1.0 - float(costs.iloc[i]))
        values.append(nav)
    return pd.Series(values, index=weights.index)


def _panel() -> pd.DataFrame:
    dates = list(pd.bdate_range("2023-08-01", "2024-04-30").date)
    rng = np.random.default_rng(7)
    n = len(dates)
    r_a = rng.normal(0.0003, 0.004, n)
    r_b = rng.normal(0.0001, 0.003, n)
    for i, d in enumerate(dates):
        if date(2024, 1, 2) <= d <= date(2024, 2, 5):
            r_a[i] -= 0.020
            r_b[i] -= 0.006
    return pd.DataFrame(
        {
            "A@s": 100.0 * np.exp(np.cumsum(r_a)),
            "B@s": 100.0 * np.exp(np.cumsum(r_b)),
        },
        index=dates,
    )


def _stress_for_engine(kind: str, panel: pd.DataFrame) -> tuple[object, list[dict]]:
    if kind == "basket":
        result = run_basket_backtest(
            panel,
            method="equal_weight",
            lookback=30,
            min_window=20,
            rebalance_band=0.0,
            risk_free=0.0,
            fee_rate=0.001,
            slippage_rate=0.0,
            stamp_duty_rate=0.0,
        )
        return result, result.metrics["stress_windows"]
    result = run_backtest(
        panel,
        panel["B@s"],
        {"overheat": ["A@s"], "recovery": ["B@s"]},
        method="all_risk_parity",
        lookback=30,
        min_window=20,
        rebalance_band=0.05,
        risk_free=0.0,
        fee_rate=0.001,
        slippage_rate=0.0,
        stamp_duty_rate=0.0,
    )
    metrics = repositories._backtest_metrics(result, 0.0, 244)
    return result, metrics["portfolio"]["stress_windows"]


def test_stress_window_first_day_uses_prior_close_and_holding_change():
    dates = pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"])
    weights = pd.DataFrame(
        {"A": [0.6, 0.5, 0.4], "B": [0.4, 0.5, 0.6]}, index=dates
    )
    returns = pd.DataFrame(
        {"A": [0.0, 0.10, -0.02], "B": [0.0, -0.05, 0.03]}, index=dates
    )
    costs = pd.Series([0.001, 0.002, 0.0], index=dates)
    nav = _nav_from_weights(weights, returns, costs)

    window = qstress.compute_stress_window(
        weights,
        returns,
        nav,
        costs,
        label="测试窗口",
        start_date=dates[1],
        end_date=dates[2],
    )
    assert window is not None
    v0 = float(nav.iloc[0])
    assert window["start_date"] == "2024-01-03"
    assert window["end_date"] == "2024-01-04"
    assert window["return_pct"] == pytest.approx(
        (float(nav.iloc[-1]) / v0 - 1.0) * 100.0
    )

    ratio_d2 = float(nav.iloc[1]) / v0
    expected = {
        "A": (0.5 * 0.10 + ratio_d2 * 0.4 * (-0.02)) * 100.0,
        "B": (0.5 * (-0.05) + ratio_d2 * 0.6 * 0.03) * 100.0,
    }
    actual = {c["symbol"]: c["contribution_pct"] for c in window["contributions"]}
    assert actual["A"] == pytest.approx(expected["A"])
    assert actual["B"] == pytest.approx(expected["B"])
    assert window["fee_pct"] == pytest.approx(-(1.025 * 0.002) * 100.0)
    assert window["residual_pct"] == pytest.approx(0.0, abs=1e-9)
    assert sum(actual.values()) + window["fee_pct"] + window["residual_pct"] == pytest.approx(
        window["return_pct"], abs=1e-9
    )


def test_stress_window_single_day_inception_includes_cost():
    dates = pd.to_datetime(["2024-01-02"])
    weights = pd.DataFrame({"A": [0.6], "B": [0.4]}, index=dates)
    returns = pd.DataFrame({"A": [0.05], "B": [0.03]}, index=dates)
    costs = pd.Series([0.001], index=dates)
    nav = pd.Series([0.999], index=dates)

    window = qstress.compute_stress_window(
        weights,
        returns,
        nav,
        costs,
        label="单日建仓",
        start_date=dates[0],
        end_date=dates[0],
    )
    assert window is not None
    assert window["start_date"] == "2024-01-02"
    assert window["end_date"] == "2024-01-02"
    assert window["return_pct"] == pytest.approx(-0.1)
    assert window["fee_pct"] == pytest.approx(-0.1)
    assert all(c["contribution_pct"] == pytest.approx(0.0) for c in window["contributions"])
    assert window["residual_pct"] == pytest.approx(0.0, abs=1e-12)


def test_stress_window_skips_non_trading_days_and_uses_last_close():
    dates = pd.to_datetime(["2024-01-05", "2024-01-08"])
    weights = pd.DataFrame({"A": [1.0, 1.0]}, index=dates)
    returns = pd.DataFrame({"A": [0.0, 0.02]}, index=dates)
    costs = pd.Series([0.0, 0.0], index=dates)
    nav = pd.Series([1.0, 1.02], index=dates)

    window = qstress.compute_stress_window(
        weights,
        returns,
        nav,
        costs,
        label="跨周末",
        start_date="2024-01-06",
        end_date="2024-01-08",
    )
    assert window is not None
    assert window["start_date"] == "2024-01-08"
    assert window["end_date"] == "2024-01-08"
    assert window["return_pct"] == pytest.approx(2.0)
    assert window["contributions"][0]["contribution_pct"] == pytest.approx(2.0)
    assert window["fee_pct"] == pytest.approx(0.0)


def test_stress_windows_reconcile_and_do_not_double_count_overlaps():
    dates = pd.bdate_range("2023-12-01", "2024-03-01")
    returns = pd.DataFrame(
        {"A": np.full(len(dates), 0.0005)}, index=dates
    )
    jan_mask = (dates >= pd.Timestamp("2024-01-02")) & (
        dates <= pd.Timestamp("2024-02-05")
    )
    returns.loc[jan_mask, "A"] = -0.02
    returns.iloc[0] = 0.0
    weights = pd.DataFrame({"A": 1.0}, index=dates)
    costs = pd.Series(0.0, index=dates)
    costs.iloc[0] = 0.001
    nav = _nav_from_weights(weights, returns, costs)

    windows = qstress.compute_stress_windows(weights, returns, nav, costs)
    jan = _find_window(windows, "2024")
    max_dd = _find_window(windows, "最大回撤")
    assert jan["start_date"] == "2024-01-02"
    assert jan["end_date"] == "2024-02-05"
    assert max_dd["end_date"] == "2024-02-05"

    for window in (jan, max_dd):
        total = window["return_pct"]
        explained = (
            sum(c["contribution_pct"] for c in window["contributions"])
            + window["fee_pct"]
            + window["residual_pct"]
        )
        assert explained == pytest.approx(total, abs=1e-8)
        assert window["residual_pct"] == pytest.approx(0.0, abs=1e-8)
        assert window["fee_pct"] <= 0.0

    standalone = qstress.compute_stress_window(
        weights,
        returns,
        nav,
        costs,
        label="独立窗口",
        start_date=jan["start_date"],
        end_date=jan["end_date"],
    )
    assert standalone is not None
    assert _window_signature(standalone)[2:] == _window_signature(jan)[2:]


@pytest.mark.parametrize("kind", ["basket", "quadrant"])
def test_both_engines_store_reconciled_stress_windows(kind):
    panel = _panel()
    result, windows = _stress_for_engine(kind, panel)
    assert not result.daily_weights.empty
    assert not result.daily_costs.empty
    assert not result.daily_returns.empty
    assert windows

    jan = _find_window(windows, "2024")
    assert jan["start_date"] == "2024-01-02"
    assert jan["end_date"] == "2024-02-05"
    assert jan["fee_pct"] <= 0.0
    assert {c["symbol"] for c in jan["contributions"]} == {"A@s", "B@s"}
    reconciled = (
        sum(c["contribution_pct"] for c in jan["contributions"])
        + jan["fee_pct"]
        + jan["residual_pct"]
    )
    assert reconciled == pytest.approx(jan["return_pct"], abs=1e-8)
    assert jan["residual_pct"] == pytest.approx(0.0, abs=1e-8)


@pytest.mark.parametrize("kind", ["basket", "quadrant"])
def test_stress_fixed_window_ignores_future_price_perturbation(kind):
    panel = _panel()
    perturbed = panel.copy()
    mask = perturbed.index > date(2024, 3, 1)
    perturbed.loc[mask] = perturbed.loc[mask] * 1.37

    _, baseline = _stress_for_engine(kind, panel)
    _, changed = _stress_for_engine(kind, perturbed)
    assert _window_signature(_find_window(baseline, "2024")) == _window_signature(
        _find_window(changed, "2024")
    )


def test_schema_preserves_six_decimal_fee_and_slippage_rates():
    payload = CreatePortfolioIn.model_validate(
        {
            "name": "费率精度",
            "start_date": date(2024, 1, 2),
            "assets": [{"symbol": "A", "source": "s", "quadrant": "overheat"}],
            "fee_rate": 0.00015,
            "slippage_rate": 0.00015,
            "stamp_duty_rate": 0.000125,
        }
    )
    assert payload.fee_rate == pytest.approx(0.00015)
    assert payload.slippage_rate == pytest.approx(0.00015)
    assert payload.stamp_duty_rate == pytest.approx(0.000125)


def test_actual_holdings_query_uses_config_adjust_and_excludes_interp(monkeypatch):
    class _Cursor:
        def __init__(self, record):
            self.record = record

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            self.record["sql"] = sql
            self.record["params"] = params

        def fetchall(self):
            return [("A", "s", 0.01)]

    class _Conn:
        def __init__(self, record):
            self.record = record

        def cursor(self):
            return _Cursor(self.record)

    record: dict = {}
    monkeypatch.setattr(
        repositories,
        "_primary_adjusts",
        lambda conn, pairs: {(sym, src): "hfq" for sym, src in pairs},
    )
    result = repositories._build_actual_holdings(
        _Conn(record),
        {"A@s": 1.0},
        {"A@s": {"symbol": "A", "source": "s", "display_name": "A"}},
        {},
        date(2024, 1, 1),
        date(2024, 1, 2),
    )
    assert result is not None
    sql = record["sql"]
    assert "fill_flag IS DISTINCT FROM 'interp'" in sql
    assert "(symbol, source, adjust)" in sql
    assert record["params"][4] == ["hfq"]
    assert result["holdings"][0]["period_return"] == pytest.approx(0.01)


def test_quadrant_reported_weights_reconcile_after_cap():
    from bp_api.quant.optimizer import optimize

    rng = np.random.default_rng(1)
    returns = pd.DataFrame(
        rng.normal(0.0, 0.01, (200, 4)),
        columns=["A0", "A1", "A2", "A3"],
    )
    quadrants = {"overheat": ["A0", "A1"], "recovery": ["A2", "A3"]}
    weights, quad_weights = optimize(
        returns,
        quadrant_assets=quadrants,
        method="quadrant_inner_sharpe_outer_rp",
        max_weight=0.30,
    )
    assert abs(float(weights.sum()) - 1.0) < 1e-8
    assert float(weights.max()) <= 0.30 + 1e-6
    for quadrant, names in quadrants.items():
        assert quad_weights[quadrant] == pytest.approx(
            sum(float(weights[name]) for name in names), abs=1e-8
        )
