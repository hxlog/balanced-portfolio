# -*- coding: utf-8 -*-
"""日频 MVI 研究模块的简洁回归测试（纯函数，不依赖数据库）。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from bp_api.quant import mvi_daily as m


def _validation_fixture(signal: str = "strong"):
    td = pd.bdate_range(start="2010-01-04", periods=2600)
    start, end = 300, 1900
    feature_index = td[start:end]
    rng = np.random.default_rng(12345)
    latent = rng.normal(0.0, 1.0, len(feature_index))
    valuation = 50.0 + 15.0 * latent + rng.normal(0.0, 0.3, len(feature_index))
    risk = 50.0 + 12.0 * latent + rng.normal(0.0, 0.3, len(feature_index))
    valuation = np.clip(valuation, 0.0, 100.0)
    risk = np.clip(risk, 0.0, 100.0)
    mvi = 0.70 * (100.0 - valuation) + 0.30 * (100.0 - risk)

    if signal == "strong":
        future = -0.02 * latent + rng.normal(0.0, 0.0005, len(feature_index))
    elif signal == "zero":
        future = np.zeros(len(feature_index))
    elif signal == "reversed":
        future = 0.02 * latent + rng.normal(0.0, 0.0005, len(feature_index))
    else:
        future = rng.normal(0.0, 0.02, len(feature_index))

    positions = np.arange(start, end)
    matured = td[positions + m.HORIZON_SESSIONS]
    features = pd.DataFrame(
        {
            "valuation_score": valuation,
            "risk_score": risk,
            "mvi": mvi,
        },
        index=feature_index,
    )
    labels = pd.DataFrame(
        {"future_return": future, "matured_at": matured},
        index=feature_index,
    )
    as_of = td[2200].date()
    return features, labels, td, as_of


def _coverage_diag(retrospective: bool = False):
    return {
        "retrospective": retrospective,
        "retrospective_reasons": ["late_captured_at"] if retrospective else [],
        "pit_complete": not retrospective,
        "defects": {},
        "material_defects": [],
        "missing_companions": [],
        "coverage": {
            "active_days": 1600,
            "valuation_ready_days": 1600,
            "risk_ready_days": 1600,
            "mvi_ready_days": 1600,
            "valuation_coverage": 1.0,
            "risk_coverage": 1.0,
            "mvi_coverage": 1.0,
            "benchmark_coverage": 1.0,
            "label_eligible_days": 1600,
            "valuation_indices": 4,
            "risk_indices": 4,
        },
    }


def test_validation_pass_and_purged_time_blocks():
    features, labels, td, as_of = _validation_fixture("strong")
    diag = _coverage_diag()
    base = m.evaluate_validation(features, labels, td, as_of, diag)
    assert base["passed"] is True, base["reasons"]
    assert isinstance(base["passed"], bool)
    assert base["retrospective"] is False
    assert base["pit_complete"] is True
    assert base["n"] == 1600
    assert base["blocks"] >= m.MIN_BLOCKS
    assert len(set(base["block_years"])) == len(base["block_years"])
    assert base["nonoverlap"]["n"] >= m.MIN_NONOVERLAP_N
    assert base["block_sign_consistency"] >= m.MIN_BLOCK_SIGN_CONSISTENCY

    # 未成熟标签严格剔除：成熟的标签才进入检验样本
    labels_unmatured = labels.copy()
    labels_unmatured.loc[
        labels_unmatured.index[-300:], "matured_at"
    ] = pd.Timestamp(as_of) + pd.Timedelta(days=30)
    purged = m.evaluate_validation(
        features, labels_unmatured, td, as_of, diag
    )
    assert purged["n"] == base["n"] - 300


def test_insufficient_poor_and_retrospective_fail_gate():
    features, labels, td, as_of = _validation_fixture("strong")
    diag = _coverage_diag()
    baseline = m.evaluate_validation(features, labels, td, as_of, diag)
    assert baseline["passed"] is True, baseline["reasons"]

    insufficient = m.evaluate_validation(
        features.iloc[:100], labels.iloc[:100], td, as_of, diag
    )
    assert insufficient["passed"] is False
    assert "insufficient_validation_n" in insufficient["reasons"]

    poor_labels = labels.copy()
    poor_labels["future_return"] = 0.0
    poor = m.evaluate_validation(features, poor_labels, td, as_of, diag)
    assert poor["passed"] is False

    reversed_labels = labels.copy()
    reversed_labels["future_return"] = (
        labels["future_return"] * -1.0
    )
    reversed_result = m.evaluate_validation(
        features, reversed_labels, td, as_of, diag
    )
    assert reversed_result["passed"] is False

    retrospective = m.evaluate_validation(
        features, labels, td, as_of, _coverage_diag(retrospective=True)
    )
    assert retrospective["passed"] is False
    assert "retrospective_pit" in retrospective["reasons"]


def test_source_priority_excludes_xueqiu_and_never_commingles():
    td = pd.bdate_range("2020-01-01", periods=5)
    rows: list[dict] = []
    for i, day in enumerate(td):
        rows.append(
            {
                "symbol": "000300",
                "trade_date": day,
                "source": "cn_index_xueqiu",
                "adjust": "bfq",
                "close": 1.0 + i,
            }
        )
        rows.append(
            {
                "symbol": "000300",
                "trade_date": day,
                "source": "cn_index_sina",
                "adjust": "bfq",
                "close": 100.0 + i,
            }
        )
    # 周末样本必须被丢弃，不能形成重复周末点
    rows.append(
        {
            "symbol": "000300",
            "trade_date": td[2] + pd.Timedelta(days=1),
            "source": "cn_index_sina",
            "adjust": "bfq",
            "close": 999.0,
        }
    )
    series, diag = m.select_quote_series(rows, "000300", td, td[-1])
    assert diag["selected_source"] == "cn_index_sina"
    assert diag["excluded_xueqiu_rows"] >= 5
    assert diag["non_trading_rows"] >= 1
    assert series.notna().sum() == 5

    # csindex_perf 一旦存在就优先；稀疏时不从其他来源补齐，绝不混源
    rows.append(
        {
            "symbol": "000300",
            "trade_date": td[0],
            "source": "csindex_perf",
            "adjust": "bfq",
            "close": 200.0,
        }
    )
    rows.append(
        {
            "symbol": "000300",
            "trade_date": td[1],
            "source": "csindex_perf",
            "adjust": "bfq",
            "close": 201.0,
        }
    )
    series2, diag2 = m.select_quote_series(rows, "000300", td, td[-1])
    assert diag2["selected_source"] == "csindex_perf"
    assert series2.notna().sum() == 2
    assert float(series2.loc[td[0]]) == 200.0
    assert pd.isna(series2.loc[td[2]])


def test_forward_mutation_invariance():
    n_days = 820
    td = pd.bdate_range("2019-01-02", periods=n_days)
    as_of_ts = td[720]
    i = np.arange(n_days, dtype=float)
    symbols = list(m.BROAD_INDICES) + [m.BENCHMARK_CODE]
    valuation_rows: list[dict] = []
    quote_rows: list[dict] = []

    for position, code in enumerate(symbols):
        phase = 0.5 * position
        pe = 12.0 + 2.0 * np.sin(i / 35.0 + phase) + 0.001 * i + 0.1 * position
        pb = 1.5 + 0.25 * np.cos(i / 28.0 + phase) + 0.0002 * i
        div = 2.0 + 0.5 * np.sin(i / 22.0 + phase + 1.0) + 0.0001 * i
        erp = 3.0 + 0.6 * np.cos(i / 40.0 + phase + 2.0) + 0.0001 * i

        if code in m.BROAD_INDICES:
            for j, day in enumerate(td):
                for metric, array in (
                    ("pe_ttm", pe),
                    ("pb", pb),
                    ("dividend_yield_ttm", div),
                    ("erp", erp),
                ):
                    valuation_rows.append(
                        {
                            "index_code": code,
                            "trade_date": day,
                            "metric": metric,
                            "calc_src": "csindex_value",
                            "value": float(array[j]),
                            "is_weekly": False,
                            "captured_at": day + pd.Timedelta(hours=16),
                        }
                    )

        returns = 0.0002 + 0.006 * np.sin(i / 19.0 + phase)
        close = 1000.0 + np.cumsum(returns * 1000.0) + 50.0 * position
        close = np.maximum(close, 100.0)
        for j, day in enumerate(td):
            quote_rows.append(
                {
                    "symbol": code,
                    "trade_date": day,
                    "source": "csindex_perf",
                    "adjust": "bfq",
                    "close": float(close[j]),
                    "updated_at": day + pd.Timedelta(hours=16),
                }
            )

    valuation_df = pd.DataFrame(valuation_rows)
    quote_df = pd.DataFrame(quote_rows)
    result_before = m.compute_daily_mvi(
        valuation_df, quote_df, td, as_of_ts.date()
    )

    # 篡改 as_of 之后的估值与行情：不得影响 as_of 及历史特征/证据
    valuation_mutated = valuation_df.copy()
    quote_mutated = quote_df.copy()
    valuation_after = valuation_mutated["trade_date"] > as_of_ts
    quote_after = quote_mutated["trade_date"] > as_of_ts
    valuation_mutated.loc[valuation_after, "value"] = (
        valuation_mutated.loc[valuation_after, "value"] * 100.0
    )
    valuation_mutated.loc[valuation_after, "calc_src"] = "cn_index_xueqiu"
    quote_mutated.loc[quote_after, "close"] = (
        quote_mutated.loc[quote_after, "close"] * 100.0
    )
    quote_mutated.loc[quote_after, "source"] = "cn_index_xueqiu"
    quote_mutated.loc[quote_after, "adjust"] = "hfq"

    result_after = m.compute_daily_mvi(
        valuation_mutated, quote_mutated, td, as_of_ts.date()
    )
    pd.testing.assert_frame_equal(
        result_before["features"],
        result_after["features"],
        check_freq=False,
        atol=1e-12,
        rtol=1e-12,
    )
    assert result_before["evidence_hash"] == result_after["evidence_hash"]
    assert (
        result_before["evidence"]["latest"]
        == result_after["evidence"]["latest"]
    )


def test_forward_labels_use_252_valid_sessions_and_old_labels_are_separate():
    td = pd.bdate_range("2021-01-04", periods=300)
    rows = [
        {
            "symbol": m.BENCHMARK_CODE,
            "trade_date": day,
            "source": "csindex_perf",
            "adjust": "bfq",
            "close": 100.0 + i,
        }
        for i, day in enumerate(td)
    ]
    labels, diag = m.build_forward_labels(rows, td, td[-1].date())
    assert diag["selected_source"] == "csindex_perf"
    assert labels.loc[td[0], "matured_at"] == td[m.HORIZON_SESSIONS]
    expected_return = (
        (100.0 + m.HORIZON_SESSIONS) / 100.0 - 1.0
    )
    assert np.isclose(
        float(labels.loc[td[0], "future_return"]), expected_return
    )
    assert pd.isna(labels.loc[td[-1], "future_return"])
    assert m.METHOD_VERSION == "mvi_daily_v1"
    assert "bp_market_valuation_index" not in m.LABEL_SOURCE
    assert m.LEGACY_WEEKLY_LABELS_USED is False
