"""Boundary tests for the shared rebalance-drift predicate."""
from __future__ import annotations

try:
    from bp_api.quant.backtest import DEFAULT_REBALANCE_BAND, rebalance_triggered
except ModuleNotFoundError:  # pytest invoked with bp_api as the import root
    from quant.backtest import DEFAULT_REBALANCE_BAND, rebalance_triggered


def test_default_band_is_five_percentage_points_and_strict_boundary_does_not_trigger():
    assert DEFAULT_REBALANCE_BAND == 0.05
    # 0.55 - 0.50 is 0.050000000000000044 in binary floating point.
    assert rebalance_triggered([0.55, 0.45], [0.5, 0.5]) is False


def test_drift_below_band_does_not_trigger():
    assert rebalance_triggered([0.549999, 0.450001], [0.5, 0.5]) is False


def test_drift_exactly_at_band_does_not_trigger():
    assert rebalance_triggered([0.75, 0.25], [0.5, 0.5], 0.25) is False


def test_drift_just_above_band_triggers():
    assert rebalance_triggered([0.5500001, 0.4499999], [0.5, 0.5]) is True


def test_zero_band_is_strict_and_absorbs_binary_noise():
    assert rebalance_triggered([0.5, 0.5], [0.5, 0.5], 0.0) is False
    assert rebalance_triggered([0.1 + 0.2], [0.3], 0.0) is False
    assert rebalance_triggered([0.5000001, 0.4999999], [0.5, 0.5], 0.0) is True


def test_nonfinite_values_or_band_fail_safe_to_no_rebalance():
    assert rebalance_triggered([float("nan"), 0.5], [0.5, 0.5], 0.05) is False
    assert rebalance_triggered([0.5, float("inf")], [0.5, 0.5], 0.05) is False
    assert rebalance_triggered([0.5, 0.5], [0.5, float("nan")], 0.05) is False
    assert rebalance_triggered([0.55, 0.45], [0.5, 0.5], float("nan")) is False
    assert rebalance_triggered([0.55, 0.45], [0.5, 0.5], float("inf")) is False


def test_shape_mismatch_fails_safe():
    assert rebalance_triggered([0.55, 0.45], [0.5], 0.05) is False
