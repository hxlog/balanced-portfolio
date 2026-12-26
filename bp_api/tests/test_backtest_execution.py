"""手算净值和归因，覆盖建仓日、收盘后调仓、休市与标签可用性。"""

from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from bp_api import basket as basket_api, repositories
from bp_api.quant.attribution import compute_attribution
from bp_api.quant.backtest import run_backtest
from bp_api.quant.basket import METHODS, run_basket_backtest
from bp_api.quant.coverage import compute_coverage


QUADRANT_METHODS = (
    "all_risk_parity", "all_max_sharpe", "sharpe_sq_risk_budget",
    "quadrant_inner_sharpe_outer_rp",
)


def _panel(a, b=None):
    return pd.DataFrame(
        {"A@s": a, "B@s": b if b is not None else [100.0] * len(a)},
        index=pd.bdate_range("2024-01-02", periods=len(a)).date, dtype=float,
    )


def _run(prices, method="equal_weight", **kwargs):
    params = dict(
        method=method, lookback=2, min_window=2, risk_free=0.0,
        fee_rate=0.0, slippage_rate=0.0, stamp_duty_rate=0.0,
    )
    params.update(kwargs)
    if method in QUADRANT_METHODS:
        return run_backtest(
            prices, prices["B@s"], {"overheat": ["A@s"], "recovery": ["B@s"]}, **params,
        )
    return run_basket_backtest(prices, **params)


def test_basket_equal_reference_settles_drift_before_rebalancing():
    # A 先涨 20%（漂移到 6/11，仍在带内），再涨 25% 触发调仓。旧仓位合计 1.25。
    prices = _panel([100, 100, 100, 100, 120, 150, 120])
    result = _run(prices)
    assert result.nav["nav"].to_list() == pytest.approx([1, 1.1, 1.25, 1.125])
    assert result.equal_weight_nav.to_list() == pytest.approx([1, 1.1, 1.25, 1.125])
    assert result.buy_hold_nav.to_list() == pytest.approx([1, 1.1, 1.25, 1.1])


def test_basket_reference_fee_and_inception_drag_reconcile_to_nav_and_attribution():
    prices = _panel([100, 100, 100, 100, 120, 150])
    result = _run(prices, fee_rate=0.01, stamp_duty_rate=0.01, trading_days=2)
    # 买入扣 1%，末日从 60/40 调回一半，买卖各 10%，扣 0.3%。
    final = 0.99 * 1.25 * 0.997
    assert result.equal_weight_nav.to_list() == pytest.approx([0.99, 1.089, final])
    assert result.buy_hold_nav.iloc[-1] == pytest.approx(0.99 * 1.25)
    assert result.metrics["total_return"] == pytest.approx(final - 1)
    assert result.metrics["annualized_return"] == pytest.approx(final - 1)
    assert result.metrics["period_returns"]["ytd"] == pytest.approx(final - 1)
    assert result.metrics["annual_returns"]["2024"] == pytest.approx(final ** (2 / 3) - 1)
    assert result.metrics["max_drawdown"] == pytest.approx(-0.01)
    assert result.metrics["max_drawdown_recovery_days"] == 1
    attr = compute_attribution(
        result.daily_weights, prices.pct_change(), None, result.nav["nav"],
        result.rebalances, daily_costs=result.daily_costs,
    )
    summary = attr["summary"]
    assert summary["total_return"] == pytest.approx(final - 1)
    assert summary["costs"] == pytest.approx(1.25 - final)
    assert summary["residual"] == pytest.approx(0, abs=1e-12)
    assert sum(row["contribution"] for row in attr["rebalances"]) == pytest.approx(final - 1)


def test_backtest_beta_identical_asset_and_benchmark_is_one():
    prices = _panel([100, 100, 100, 100, 120, 110, 130])[["A@s"]]
    result = _run(prices)
    ret = prices.pct_change()
    attr = compute_attribution(result.daily_weights, ret, ret["A@s"], result.nav["nav"])
    assert attr["summary"]["beta"] == pytest.approx(1.0)


@pytest.mark.parametrize("method", [*METHODS, *QUADRANT_METHODS])
def test_no_backtest_sells_closed_market_or_loses_reopening_move(method):
    prices = _panel([100, 100, 100, 100, np.nan, 120, 120])
    result = _run(prices, method, rebalance_band=0)
    closed = prices.index[4]
    trades = [rb["trade_date"] if isinstance(rb, dict) else rb.trade_date for rb in result.rebalances]
    assert closed not in trades
    assert result.nav.loc[closed, "ret"] == pytest.approx(0)
    assert result.nav.iloc[2]["ret"] == pytest.approx(0.1)
    assert result.buy_hold_nav.iloc[-1] == pytest.approx(1.1)


@pytest.mark.parametrize("method", ["equal_weight", "all_risk_parity"])
def test_no_entry_at_missing_close_or_before_requested_date(method):
    prices = _panel([100, 100, 100, np.nan, 120, 125])
    result = _run(prices, method)
    assert result.daily_weights.iloc[0].to_dict() == pytest.approx({"A@s": 0, "B@s": 1})
    assert result.nav.iloc[1]["ret"] == pytest.approx(0)
    coverage = compute_coverage(prices, 2, 2)
    assert not coverage["assets"][0]["covered_at_start"]
    start = prices.index[-1] + timedelta(days=1)
    assert compute_coverage(prices, 2, 2, start)["effective_start"] is None
    with pytest.raises(ValueError):
        _run(prices, method, user_start=start)


def test_basket_positive_budget_asset_must_be_tradable_to_start():
    prices = _panel([np.nan, np.nan, np.nan, 90, 100, 110, 120])
    result = _run(prices, "risk_budget", risk_budget={"A@s": 1.0, "B@s": 0.0})
    assert result.effective_start == prices.index[5]
    assert result.daily_weights.iloc[0].to_dict() == pytest.approx({"A@s": 1, "B@s": 0})
    prices["A@s"] = np.nan
    with pytest.raises(ValueError):
        _run(prices, "risk_budget", risk_budget={"A@s": 1.0, "B@s": 0.0})


def test_basket_empty_available_universe_preserves_actual_holdings():
    prices = _panel(
        [100, 100, 100, 100, np.nan, 120],
        [100, 100, 100, 100, 100, np.nan],
    )
    result = _run(prices)
    assert result.latest_drift == pytest.approx({"A@s": 6 / 11, "B@s": 5 / 11})
    assert result.end_optimal_target == {}
    assert len(result.rebalances) == 1


def test_saved_basket_and_portfolio_reference_pay_same_inception_cost():
    prices = _panel([100] * 7)
    result = basket_api.build_latest_result(
        prices, method="equal_weight", lookback_days=2,
        risk_free=0, fee_rate=0.01, slippage_rate=0, rebalance_band=0,
    )
    assert result["params"]["risk_free"] == 0
    assert result["params"]["rebalance_band"] == 0
    assert result["buy_hold_metrics"]["total_return"] == pytest.approx(-0.01)
    assert result["equal_weight_metrics"]["total_return"] == pytest.approx(-0.01)
    assert result["metrics"]["total_return"] == pytest.approx(-0.01)
    args = (
        "all_risk_parity", prices, prices["B@s"], None, "sharpe",
        2, 2, None, 0.05, 0.0, 0.01, 0.0, 0.0, 244, None,
    )
    _, (bt, metrics), _ = repositories._compute_method_job(args)
    assert bt.nav["benchmark_nav"].to_list() == pytest.approx([0.99] * 4)
    assert metrics["portfolio"]["total_return"] == pytest.approx(-0.01)
    assert metrics["benchmark"]["total_return"] == pytest.approx(-0.01)
    assert metrics["portfolio"]["buy_hold_metrics"]["total_return"] == pytest.approx(-0.01)


def test_backtest_benchmark_has_no_quote_before_first_valid_and_postpones_holiday_trade(monkeypatch):
    prices = _panel([np.nan, 100, 120, np.nan, 150], [100, 100, 100, 200, 200])
    monkeypatch.setattr(repositories, "BENCHMARKS", {"blend": {"legs": [(0.5, "A", "s"), (0.5, "B", "s")]}})
    monkeypatch.setattr(repositories, "_primary_adjusts", lambda *args: {})
    monkeypatch.setattr(repositories, "_load_series", lambda _, symbol, *args: prices[f"{symbol}@s"])
    nav = repositories._compute_benchmark_navs(None, list(prices.index))["blend"]["nav"]
    assert nav.index[0] == prices.index[1]
    # 1.1 当日收盘调回等权。A 休市，B 翻倍时不能调仓。复市时 A 再涨 25%。
    assert nav.to_list() == pytest.approx([1, 1.1, 1.65, 1.7875])
