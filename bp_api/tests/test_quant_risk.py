"""bp_api.quant.risk 纯计算测试。"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from bp_api.quant import risk


def _series(days: int, start: float = 100.0, step: float = 0.2, start_date: date | None = None) -> pd.Series:
    start_date = start_date or date(2025, 1, 1)
    index = [start_date + timedelta(days=i) for i in range(days)]
    values = [start + step * i for i in range(days)]
    return pd.Series(values, index=index, dtype=float)


def _rows(source: str, days: int, **kwargs):
    series = _series(days, **kwargs)
    return [(source, day, value) for day, value in series.items()]


def test_annualized_vol_known_value():
    returns = pd.Series([0.01, -0.01, 0.01, -0.01, 0.005])
    expected = float(returns.std(ddof=1) * np.sqrt(252) * 100)
    assert risk.annualized_vol(returns) == pytest.approx(expected, rel=1e-9)


def test_annualized_vol_too_short():
    assert risk.annualized_vol(pd.Series([0.01])) is None
    assert risk.annualized_vol(pd.Series(dtype=float)) is None


def test_beta_identity_and_scaling():
    rng = np.random.default_rng(7)
    bench = pd.Series(rng.normal(0, 0.01, 300))
    asset = bench * 2.0
    assert risk.beta(asset, bench) == pytest.approx(2.0, rel=1e-9)
    assert risk.beta(bench, bench) == pytest.approx(1.0, rel=1e-9)


def test_beta_constant_benchmark_is_none():
    bench = pd.Series([0.001] * 300)
    asset = pd.Series(np.random.default_rng(1).normal(0, 0.01, 300))
    assert risk.beta(asset, bench) is None


def test_beta_too_short():
    assert risk.beta(pd.Series([0.01]), pd.Series([0.02])) is None


def test_aligned_returns_uses_common_dates():
    asset = _series(10)
    bench = _series(10, start=50.0)
    bench = bench.drop(bench.index[3])
    frame = risk.aligned_returns(asset, bench)
    assert len(frame) == 8  # 9 个共同价格 -> 8 个收益
    assert list(frame.columns) == ["asset", "bench"]


def test_select_series_picks_longest_regular_source():
    rows = _rows("sina_kline", 300) + _rows("tencent_kline", 20)
    result = risk.select_series(rows, risk.KIND_STOCK, "hfq")
    assert result.sources == ("sina_kline",)
    assert len(result.series) == 300
    assert result.last_date == date(2025, 1, 1) + timedelta(days=299)


def test_select_series_ignores_stock_special_rows():
    rows = _rows("tencent_hk_kline", 200) + [
        ("tencent_hk_kline:ratio", date(2025, 7, 1), 999.0),
        ("sina_hk_kline:anchored", date(2025, 7, 2), 888.0),
    ]
    result = risk.select_series(rows, risk.KIND_STOCK, "hfq")
    assert 999.0 not in result.series.values
    assert result.sources == ("tencent_hk_kline",)


def test_select_series_etf_hfq_appends_factor():
    base = _rows("tencent_etf_kline", 200)
    factor = [(f"sina_etf_kline:factor", date(2025, 1, 1) + timedelta(days=200 + i), 140.0 + i) for i in range(3)]
    result = risk.select_series(base + factor, risk.KIND_ETF, "hfq")
    assert len(result.series) == 203
    assert result.sources == ("tencent_etf_kline", "sina_etf_kline:factor")
    assert result.series.iloc[-1] == 142.0


def test_select_series_index_splices_when_overlap_matches():
    history = _rows("em", 10)
    tx = [("tx", date(2025, 1, 1) + timedelta(days=8 + i), 101.6 + i * 0.2) for i in range(5)]
    result = risk.select_series(history + tx, risk.KIND_INDEX, "bfq")
    assert len(result.series) == 13
    assert result.sources == ("em", "tx")


def test_select_series_index_does_not_splice_on_mismatch():
    history = _rows("em", 10)
    tx = [("tx", date(2025, 1, 1) + timedelta(days=8 + i), 999.0 + i) for i in range(5)]
    result = risk.select_series(history + tx, risk.KIND_INDEX, "bfq")
    assert len(result.series) == 10
    assert result.sources == ("em",)


def test_select_series_index_splices_with_historical_mismatch_but_tail_match():
    history = _rows("em", 20)
    base_date = date(2025, 1, 1)
    tx = [
        ("tx", base_date + timedelta(days=i), 500.0 + i)
        for i in range(12, 15)
    ] + [
        ("tx", base_date + timedelta(days=i), 100.0 + 0.2 * i)
        for i in range(15, 20)
    ] + [
        ("tx", base_date + timedelta(days=20 + i), 104.0 + 0.2 * i)
        for i in range(3)
    ]
    result = risk.select_series(history + tx, risk.KIND_INDEX, "bfq")
    assert result.sources == ("em", "tx")
    assert len(result.series) == 23


def test_compute_asset_risk_full_and_short_window():
    asset = _series(300)
    bench = _series(300, start=50.0)
    full = risk.compute_asset_risk(asset, bench, window=252)
    assert full["vol_n"] == 252
    assert full["beta_n"] == 252
    assert full["vol_1y"] is not None
    assert full["beta"] is not None
    assert full["as_of"] == asset.index[-1]

    short = risk.compute_asset_risk(asset.iloc[-100:], bench.iloc[-100:], window=252)
    assert short["vol_n"] == 99
    assert short["beta_n"] == 99


def test_trading_days_between():
    calendar = [date(2025, 1, 1), date(2025, 1, 2), date(2025, 1, 3)]
    assert risk.trading_days_between(calendar, date(2025, 1, 1), date(2025, 1, 3)) == 2
    assert risk.trading_days_between(calendar, None, date(2025, 1, 3)) == 0
