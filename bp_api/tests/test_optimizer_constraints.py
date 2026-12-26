"""风险预算与上限在奇异矩阵、无可用资产或求解失败时仍需有效。"""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from bp_api import basket as basket_api, baskets
from bp_api.quant import basket, optimizer
from bp_api.schemas import BasketOptimizeIn, CreatePortfolioIn


def _window():
    sample = np.random.default_rng(37).normal(size=(100, 3)) * [0.0001, 0.03, 0.06]
    return pd.DataFrame(sample, columns=["A", "B", "C"])


@pytest.mark.parametrize("method", basket.METHODS)
def test_basket_rejects_impossible_weight_cap_instead_of_raising_it(method):
    with pytest.raises(ValueError, match="上限|max_weight"):
        basket.optimize(_window(), method, lookback=100, max_weight=0.3)
    with pytest.raises(ValueError, match="上限|max_weight"):
        basket.optimize(_window().assign(C=np.nan), method, lookback=100, max_weight=0.4)


@pytest.mark.parametrize("invalid", [np.zeros(3), [1, -0.1, 0.1], [1, np.nan, 0]])
def test_optimizer_rejects_blank_negative_or_nonfinite_budgets(invalid):
    with pytest.raises(ValueError, match="预算|budget"):
        optimizer.risk_budget_ccd(np.eye(3), np.array(invalid))


def test_optimizer_zero_budget_assets_cannot_fill_cap_shortfall():
    with pytest.raises(ValueError, match="上限|max_weight"):
        optimizer.risk_budget_ccd(np.eye(3), np.array([0.7, 0.3, 0]), max_weight=0.4)
    weights = optimizer.risk_budget_ccd(np.eye(3), np.array([0.95, 0.05, 0]), max_weight=0.6)
    assert weights == pytest.approx([0.6, 0.4, 0])


def test_optimizer_rejects_missing_asset_keys_and_budget_on_only_unusable_asset():
    with pytest.raises(ValueError, match="risk_budget"):
        basket.optimize(_window(), "risk_budget", lookback=5, risk_budget={"a": 1, "b": 0, "c": 0})
    with pytest.raises(ValueError, match="risk_budget"):
        basket.optimize(
            _window().assign(B=np.nan, C=np.nan), "risk_budget", lookback=5, risk_budget={"B": 1},
        )


@pytest.mark.parametrize("method", ["min_variance", "max_sharpe", "max_sortino"])
def test_basket_solver_failure_does_not_publish_unconstrained_weights(method, monkeypatch):
    def failed(*args, **kwargs):
        return SimpleNamespace(success=False, fun=np.nan, x=np.array([np.nan] * 3))

    monkeypatch.setattr(basket, "minimize", failed)
    monkeypatch.setattr(optimizer, "minimize", failed)
    with pytest.raises(ValueError, match="求解|收敛"):
        basket.optimize(_window(), method, lookback=90, max_weight=0.4)


def test_optimizer_nonconverged_budget_solver_rejects_large_residual():
    cov = np.array([[1.0, 0.7, 0.2], [0.7, 1.0, 0.1], [0.2, 0.1, 0.8]])
    with pytest.raises(ValueError, match="收敛|残差"):
        optimizer.risk_budget_ccd(cov, np.array([0.01, 0.79, 0.2]), max_iter=1)


def test_optimizer_cap_can_assign_weight_when_other_assets_start_at_zero():
    series = pd.Series([1.0, 0.0, 0.0])
    assert optimizer._apply_max_weight(series, 0.4).tolist() == pytest.approx([0.4, 0.3, 0.3])


def test_basket_cap_and_explicit_zero_survive_saved_recomputation():
    params = baskets._recompute_params({"max_weight": 0.4, "risk_free": 0, "rebalance_band": 0})
    assert params["max_weight"] == pytest.approx(0.4)
    assert params["risk_free"] == params["rebalance_band"] == 0
    panel = (_window() + 1).cumprod()
    panel.index = pd.bdate_range("2022-01-01", periods=len(panel)).date
    saved = basket_api.build_latest_result(panel, method="min_variance", **params)
    assert max(w["weight"] for w in saved["weights"]) <= 0.4 + 1e-8
    assert saved["params"]["max_weight"] == pytest.approx(0.4)
    with pytest.raises(ValidationError):
        BasketOptimizeIn(assets=[{"symbol": "A", "source": "s"}], max_weight=0)


def test_basket_no_early_cap_relaxation_and_no_rebalance_into_insufficient_universe():
    prices = pd.DataFrame(
        {
            "A": [100] * 8,
            "B": [100] * 8,
            "C": [np.nan, np.nan, 100, 100, 100, 100, np.nan, 150],
        },
        index=pd.bdate_range("2024-01-02", periods=8).date,
    )
    result = basket.run_basket_backtest(
        prices, method="equal_weight", lookback=2, min_window=2, max_weight=0.4,
        fee_rate=0, slippage_rate=0, stamp_duty_rate=0,
    )
    assert result.effective_start == prices.index[4]
    assert len(result.rebalances) == 1
    assert result.nav.iloc[-1]["nav"] == pytest.approx(7 / 6)


@pytest.mark.parametrize("kwargs", [
    {"rebalance_band": -0.01}, {"risk_free_rate": np.inf}, {"lookback_days": 1},
    {"max_weight": 0.000001},
])
def test_optimizer_invalid_portfolio_inputs_cannot_silently_enter_engine(kwargs):
    with pytest.raises(ValidationError):
        CreatePortfolioIn(assets=[], start_date="2024-01-02", **kwargs)
