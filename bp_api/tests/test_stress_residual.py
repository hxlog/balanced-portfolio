"""压力窗口残差回归测试。"""

from __future__ import annotations

import pandas as pd
import pytest

from bp_api.quant import stress as qstress


def test_stress_window_keeps_unexplained_residual_out_of_asset_contributions():
    dates = pd.to_datetime(["2024-01-02"])
    weights = pd.DataFrame({"A": [0.6], "B": [0.4]}, index=dates)
    returns = pd.DataFrame({"A": [0.05], "B": [0.03]}, index=dates)
    costs = pd.Series([0.001], index=dates)
    # 真实建仓首日 NAV 只应反映成本，这里刻意留下 4.9% 无法解释缺口。
    nav = pd.Series([0.95], index=dates)

    window = qstress.compute_stress_window(
        weights,
        returns,
        nav,
        costs,
        label="建仓首日残差",
        start_date=dates[0],
        end_date=dates[0],
    )

    assert window is not None
    assert window["return_pct"] == pytest.approx(-5.0)
    assert window["fee_pct"] == pytest.approx(-0.1)
    assert all(
        item["contribution_pct"] == pytest.approx(0.0)
        for item in window["contributions"]
    )
    assert window["residual_pct"] == pytest.approx(-4.9)
    assert (
        sum(item["contribution_pct"] for item in window["contributions"])
        + window["fee_pct"]
        + window["residual_pct"]
    ) == pytest.approx(window["return_pct"])
