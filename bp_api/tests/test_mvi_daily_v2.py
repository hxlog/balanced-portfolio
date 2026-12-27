# -*- coding: utf-8 -*-
"""bp_api/quant/mvi_daily_v2.py：日频 MVI v2 纯函数与门禁单测（不触网不连库）。"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from bp_api.quant import mvi_daily as v1
from bp_api.quant import mvi_daily_v2 as v2


def _diag():
    idx = {code: {"selected_source": "csindex_perf"} for code in v2.BROAD_INDICES}
    return {
        "valuation": {"indices": idx},
        "risk": {"indices": idx},
        "missing_companions": [],
        "material_defects": [],
        "lookahead_free": True,
        "pit_basis": v2.PIT_BASIS,
        "pit_complete": False,
        "retrospective": False,
    }


def _synthetic_panel(noise: float = 0.05):
    td = pd.bdate_range("2014-01-02", "2026-12-25")
    n = len(td)
    x = np.arange(n)
    s = np.sin(2 * np.pi * x / (252 * 4))
    rng = np.random.default_rng(42)
    val = 50 - 35 * s + noise * 10 * rng.standard_normal(n)
    risk = np.clip(50 - 35 * s + noise * 10 * rng.standard_normal(n), 0, 100)
    mvi = 0.70 * (100 - val) + 0.30 * (100 - risk)
    fr = 0.15 * s + noise * 0.02 * rng.standard_normal(n)
    mdd = 0.12 - 0.05 * s + noise * 0.01 * rng.standard_normal(n)
    features = pd.DataFrame(
        {"valuation_score": val, "risk_score": risk, "mvi": mvi}, index=td
    )
    labels = pd.DataFrame({"future_return": np.nan, "matured_at": pd.NaT}, index=td)
    labels["matured_at"] = labels["matured_at"].astype("datetime64[ns]")
    mdd_frame = pd.DataFrame({"future_mdd": np.nan, "mdd_matured_at": pd.NaT}, index=td)
    mdd_frame["mdd_matured_at"] = mdd_frame["mdd_matured_at"].astype("datetime64[ns]")
    for i in range(n - v2.HORIZON_SESSIONS):
        labels.iloc[i, 0] = fr[i]
        labels.iat[i, 1] = td[i + v2.HORIZON_SESSIONS]
        mdd_frame.iloc[i, 0] = mdd[i]
        mdd_frame.iat[i, 1] = td[i + v2.HORIZON_SESSIONS]
    return td, features, labels, mdd_frame


def test_kpi_thresholds_are_hardcoded():
    assert v2.METHOD_VERSION == "mvi_daily_v2"
    assert v2.MIN_VAL_IC_BLOCK == -0.25
    assert v2.MIN_RISK_IC_BLOCK == -0.15
    assert v2.MIN_RISK_MDD_IC_BLOCK == 0.20
    assert v2.MIN_MVI_IC_BLOCK == 0.35
    assert v2.MIN_MVI_ICIR == 0.70
    assert v2.MAX_P_VALUE == 0.01
    assert v2.MVI_VALUATION_WEIGHT == 0.70 and v2.MVI_RISK_WEIGHT == 0.30
    assert v2.RISK_WEIGHTS == {"ma250_dev": 0.5, "ret120": 0.5}
    assert v2.THRESHOLDS["min_mvi_icir"] == 0.70
    assert v2.THRESHOLDS["max_p_value"] == 0.01


def test_validation_passes_when_frozen_gate_met():
    td, features, labels, mdd_frame = _synthetic_panel(noise=0.05)
    as_of = td[-1]
    validation = v2.evaluate_validation_v2(features, labels, mdd_frame, td, as_of, _diag())
    assert validation["passed"] is True, validation["reasons"]
    assert validation["reasons"] == []
    assert validation["blocks"] >= 4
    assert validation["val_rank_ic"] <= v2.MIN_VAL_IC_BLOCK
    assert validation["risk_rank_ic"] <= v2.MIN_RISK_IC_BLOCK
    assert validation["risk_mdd_rank_ic"] >= v2.MIN_RISK_MDD_IC_BLOCK
    assert validation["mvi_rank_ic"] >= v2.MIN_MVI_IC_BLOCK
    assert validation["mvi_icir"] >= v2.MIN_MVI_ICIR
    assert 0 <= validation["p_value"] < v2.MAX_P_VALUE
    assert validation["lookahead_free"] is True
    assert validation["pit_basis"] == v2.PIT_BASIS
    assert validation["pit_complete"] is False


def test_validation_fails_when_predictive_signal_removed():
    td, features, labels, mdd_frame = _synthetic_panel(noise=25.0)
    rng = np.random.default_rng(7)
    # 打乱未来收益标签，彻底破坏可预测性
    perm = rng.permutation(len(labels))
    labels["future_return"] = labels["future_return"].to_numpy()[perm]
    validation = v2.evaluate_validation_v2(
        features, labels, mdd_frame, td, td[-1], _diag()
    )
    assert validation["passed"] is False
    assert validation["reasons"]
    assert "mvi_ic_below_threshold" in validation["reasons"] or "valuation_ic_below_threshold" in validation["reasons"] or "bootstrap_interval" in validation["reasons"] or "block_sign_consistency" in validation["reasons"]


def test_validation_flags_insufficient_sample():
    td, features, labels, mdd_frame = _synthetic_panel(noise=0.05)
    cut = td[:200]
    validation = v2.evaluate_validation_v2(
        features.loc[cut], labels.loc[cut], mdd_frame.loc[cut], cut, cut[-1], _diag()
    )
    assert validation["passed"] is False
    assert "insufficient_validation_n" in validation["reasons"]


def _synthetic_inputs(n_days: int = 900):
    dates = pd.bdate_range("2018-01-02", periods=n_days)
    quote_rows: list[dict] = []
    valuation_rows: list[dict] = []
    for i, d in enumerate(dates):
        # 基准与宽基价格：缓慢上涨 + 周期
        bench_close = 1000.0 * (1 + 0.0001 * i + 0.05 * np.sin(i / 40.0))
        quote_rows.append(
            {"symbol": "000985", "trade_date": d.date(), "source": "csindex_perf", "adjust": "bfq", "close": bench_close, "updated_at": d}
        )
        for k, code in enumerate(v2.BROAD_INDICES):
            close = 100.0 * (1 + 0.00012 * i + 0.04 * np.sin((i + k) / 35.0))
            quote_rows.append(
                {"symbol": code, "trade_date": d.date(), "source": "csindex_perf", "adjust": "bfq", "close": close, "updated_at": d}
            )
            pe = 10.0 + 0.002 * i + 0.6 * np.sin((i + k) / 60.0) + 0.1 * k
            valuation_rows.append(
                {
                    "index_code": code,
                    "trade_date": d.date(),
                    "metric": "pe_ttm",
                    "calc_src": "csindex_perf",
                    "value": pe,
                    "is_weekly": False,
                    "captured_at": pd.Timestamp(d),
                }
            )
    return dates, valuation_rows, quote_rows


def test_features_no_lookahead_and_direction():
    dates, valuation_rows, quote_rows = _synthetic_inputs(900)
    as_of = dates[820].date()
    result = v2.compute_daily_mvi_v2(valuation_rows, quote_rows, dates, as_of)
    features = result["features"]
    assert features["valuation_score"].notna().any()
    assert features["risk_score"].notna().any()
    assert features["mvi"].notna().any()
    assert features["valuation_score"].dropna().between(0, 100).all()
    assert features["risk_score"].dropna().between(0, 100).all()
    assert features["mvi"].dropna().between(0, 100).all()

    # 篡改 as_of 之后的全部输入数据 → 结果不变（严格无未来函数）
    cut = pd.Timestamp(as_of)
    v_mut = []
    for row in valuation_rows:
        r = dict(row)
        if pd.Timestamp(r["trade_date"]) > cut:
            r["value"] = 9999.0
        v_mut.append(r)
    q_mut = []
    for row in quote_rows:
        r = dict(row)
        if pd.Timestamp(r["trade_date"]) > cut:
            r["close"] = r["close"] * 50.0
        q_mut.append(r)
    result2 = v2.compute_daily_mvi_v2(v_mut, q_mut, dates, as_of)
    pd.testing.assert_frame_equal(result["features"], result2["features"])
    assert result["validation"] == result2["validation"]
    assert result["evidence_hash"] == result2["evidence_hash"]


def test_valuation_score_direction_tracks_pe_percentile():
    dates = pd.bdate_range("2018-01-02", periods=800)
    quote_rows = [
        {"symbol": "000985", "trade_date": d.date(), "source": "csindex_perf", "adjust": "bfq", "close": 100.0}
        for d in dates
    ]
    valuation_rows = []
    for k, code in enumerate(v2.BROAD_INDICES):
        for i, d in enumerate(dates):
            # PE 单调上升 → 估值分应接近 100（昂贵）
            pe = 10.0 + 0.02 * i + k
            valuation_rows.append(
                {"index_code": code, "trade_date": d.date(), "metric": "pe_ttm", "calc_src": "csindex_perf", "value": pe, "is_weekly": False, "captured_at": pd.Timestamp(d)}
            )
    score, comp, diag = v2.compute_valuation_panel_v2(valuation_rows, dates, dates[-1].date())
    last = score.dropna()
    assert len(last) > 0
    assert last.iloc[-1] > 90.0  # 单调上升序列的末值应是高分位（昂贵）


def test_hac_spearman_is_finite_and_detects_relationship():
    rng = np.random.default_rng(1)
    x = rng.standard_normal(300)
    y = -x + 0.5 * rng.standard_normal(300)
    out = v2.hac_spearman(x, y, lag=20)
    assert out["rank_ic"] < -0.5
    assert out["t_stat"] is not None and out["t_stat"] < 0
    assert 0 <= out["p_value"] < 0.01
    assert out["n"] == 300


def test_persist_research_v2_noop_without_apply():
    assert v2.persist_research_v2(None, {}, apply=False) == {"applied": False}
    assert v2.PUBLICATION_APPROVER == "auto_gate:mvi_daily_v2"
