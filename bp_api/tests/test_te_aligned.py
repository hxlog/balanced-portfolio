# -*- coding: utf-8 -*-
"""scripts/sync_tracking_error.py：日期/区间对齐、分红拆分、别名 as-of、无泄漏回归。"""
from __future__ import annotations

import importlib.util
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "sync_tracking_error", ROOT / "scripts" / "sync_tracking_error.py"
)
te = importlib.util.module_from_spec(_SPEC)
sys.modules["sync_tracking_error"] = te
_SPEC.loader.exec_module(te)  # type: ignore[union-attr]


def _obs(symbol, d, growth=None, *, nav=None, acc_nav=None, distribution=None, observed=None):
    return {
        "symbol": symbol,
        "effective_date": d,
        "observed_at": observed,
        "payload": {
            "growth_pct": growth,
            "nav": nav,
            "acc_nav": acc_nav,
            "distribution": distribution,
        },
    }


def _quote(d, close, source="csindex_perf", adjust="bfq", symbol="931743"):
    return {"symbol": symbol, "trade_date": d, "close": close, "source": source, "adjust": adjust}


def _fund_intervals(obs, aliases=(), as_of_ts=None):
    return te.build_fund_intervals(obs, aliases=aliases, as_of_ts=as_of_ts)


# ---------------------------------------------------------------------------
# 日期时区 / 周末 / 未审计源
# ---------------------------------------------------------------------------
def test_exchange_local_dates_weekend_and_no_blanket_shift():
    # UTC 2026-01-04 16:00 对应上海 2026-01-05 00:00（周一），不是简单 blanket +1
    assert te.to_exchange_date(datetime(2026, 1, 4, 16, 0, tzinfo=timezone.utc)) == date(2026, 1, 5)
    # 无时区日期必须保持原日期，禁止 blanket shift
    assert te.to_exchange_date(date(2026, 1, 3)) == date(2026, 1, 3)

    rows = [
        _quote(date(2026, 1, 2), 100.0),  # 周五
        _quote(date(2026, 1, 3), 999.0),  # 周六，必须过滤
        _quote(datetime(2026, 1, 4, 16, 0, tzinfo=timezone.utc), 101.0),  # 上海周一
    ]
    df, err = te.build_index_intervals(rows)
    assert err is None
    assert list(zip(df.start_date, df.end_date)) == [(date(2026, 1, 2), date(2026, 1, 5))]
    assert df.bench_ret.iloc[0] == pytest.approx(0.01)


def test_unaudited_xueqiu_excluded_from_benchmark_priority():
    rows = [
        _quote(date(2026, 1, 2), 100.0, source="cn_index_xueqiu"),
        _quote(date(2026, 1, 5), 101.0, source="cn_index_xueqiu"),
    ]
    df, err = te.build_index_intervals(rows)
    assert df.empty and err == "missing_benchmark_series"


# ---------------------------------------------------------------------------
# 双日期对齐：缺失/停牌不能把不同时间跨度伪装成同日收益
# ---------------------------------------------------------------------------
def test_overlapping_missing_and_irregular_gap_not_joined_on_end_date_only():
    d = [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7), date(2026, 1, 8)]
    bench = [_quote(x, 100 + i) for i, x in enumerate(d)]
    # 基金缺 1/7：下一收益区间是 (1/6, 1/8)，跨度两天，不能和基准单日区间匹配
    fund_obs = [
        _obs("560780", d[0], 0.0),
        _obs("560780", d[1], 1.0),
        _obs("560780", d[3], 1.0),
    ]
    fund = _fund_intervals(fund_obs)
    bdf, err = te.build_index_intervals(bench)
    assert err is None
    aligned = te.align_intervals(fund, bdf)
    assert list(zip(aligned.start_date, aligned.end_date)) == [(d[0], d[1])]
    assert not any(end == d[3] for _, end in zip(aligned.start_date, aligned.end_date))


def test_insufficient_alignment_omits_te_and_reports_reason():
    empty = te.align_intervals(pd.DataFrame(), pd.DataFrame())
    metrics = te.compute_tracking_error(empty)
    assert metrics["tracking_error_1y"] is None
    assert metrics["missing_status"] == "missing_aligned_obs"
    assert metrics["reason"]


# ---------------------------------------------------------------------------
# 大额真实收益不被误删；大 TE 不被百分比阈值压制
# ---------------------------------------------------------------------------
def test_large_true_return_not_removed():
    assert te.is_valid_growth_pct(45.0)
    d = [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)]
    fund_obs = [
        _obs("560780", d[0], 0.0),
        _obs("560780", d[1], 45.0, nav=1.45, acc_nav=1.45),
        _obs("560780", d[2], 0.0, nav=1.45, acc_nav=1.45),
    ]
    bench = [_quote(d[0], 100.0), _quote(d[1], 145.0), _quote(d[2], 145.0)]
    aligned = te.align_intervals(_fund_intervals(fund_obs), te.build_index_intervals(bench)[0])
    assert len(aligned) == 2
    metrics = te.compute_tracking_error(aligned, min_obs=2, window=2)
    assert metrics["missing_status"] == "ok"
    assert metrics["n_obs"] == 2
    assert metrics["tracking_error_1y"] == pytest.approx(0.0, abs=1e-6)


def test_large_te_not_suppressed_by_threshold():
    idx = pd.bdate_range("2026-01-01", periods=61).date
    rows = [
        {"fund_code": "560780", "start_date": idx[i - 1], "end_date": idx[i],
         "fund_ret": 0.05 if i % 2 else -0.05, "bench_ret": 0.0}
        for i in range(1, 61)
    ]
    metrics = te.compute_tracking_error(pd.DataFrame(rows), min_obs=60, window=60)
    assert metrics["missing_status"] == "ok"
    assert metrics["tracking_error_1y"] is not None and metrics["tracking_error_1y"] > 50.0


# ---------------------------------------------------------------------------
# 拆分 / 分红
# ---------------------------------------------------------------------------
def test_split_and_dividend_handling():
    # 报告增长率已含分红：直接采用
    p = {"nav": 1.0, "acc_nav": 1.0}
    c = {"nav": 1.0, "acc_nav": 1.012, "distribution": "分红", "growth_pct": 1.2}
    assert te.derive_fund_return(p, c) == pytest.approx(1.2)

    # 报告增长率缺失：用累计净值回退
    c2 = {"nav": 1.0, "acc_nav": 1.01, "growth_pct": None}
    assert te.derive_fund_return(p, c2) == pytest.approx(1.0)

    # 份额拆分坏值：单位净值 -50%，累计净值连续，应纠正为累计收益 0
    ps = {"nav": 2.0, "acc_nav": 1.0}
    cs = {"nav": 1.0, "acc_nav": 1.0, "growth_pct": -50.0, "distribution": "份额拆分"}
    assert te.derive_fund_return(ps, cs) == pytest.approx(0.0)

    # 大额真实收益：累计净值同步变化，不按阈值删除
    pl = {"nav": 1.0, "acc_nav": 1.0}
    cl = {"nav": 1.45, "acc_nav": 1.45, "growth_pct": 45.0}
    assert te.derive_fund_return(pl, cl) == pytest.approx(45.0)


# ---------------------------------------------------------------------------
# as-of 无泄漏 / 修订去重 / 已验证别名窗口
# ---------------------------------------------------------------------------
def test_no_leak_asof_duplicate_revisions_and_alias_window():
    rows = [
        {"symbol": "560780", "effective_date": date(2026, 1, 5),
         "observed_at": datetime(2026, 1, 5, 10, tzinfo=timezone.utc), "payload": {"growth_pct": 1.0}},
        {"symbol": "560780", "effective_date": date(2026, 1, 5),
         "observed_at": datetime(2026, 1, 10, 10, tzinfo=timezone.utc), "payload": {"growth_pct": 2.0}},
        {"symbol": "560780", "effective_date": date(2026, 1, 5),
         "observed_at": datetime(2026, 1, 20, 10, tzinfo=timezone.utc), "payload": {"growth_pct": 9.0}},
        {"symbol": "560780", "effective_date": date(2026, 1, 6),
         "observed_at": datetime(2026, 1, 6, 10, tzinfo=timezone.utc), "payload": {"growth_pct": 3.0}},
    ]
    as_of_date = date(2026, 1, 5)
    as_of_ts = datetime(2026, 1, 15, 23, 59, tzinfo=timezone.utc)
    chosen = te.latest_observations_asof(rows, as_of_date, as_of_ts)
    by_date = {te.to_exchange_date(x["effective_date"]): x for x in chosen}
    assert set(by_date) == {date(2026, 1, 5)}
    assert by_date[date(2026, 1, 5)]["payload"]["growth_pct"] == 2.0  # 不用未来 1/20 修订

    aliases = [
        {"alias": "560780", "fund_code": "159516", "valid_from": date(2026, 1, 5),
         "valid_to": date(2026, 1, 31), "verified_at": datetime(2026, 1, 2, tzinfo=timezone.utc)},
        {"alias": "999999", "fund_code": "159516", "valid_from": date(2026, 1, 1),
         "valid_to": None, "verified_at": None},
    ]
    assert te.resolve_fund_symbol("560780", date(2026, 1, 4), aliases, as_of_ts) == "560780"
    assert te.resolve_fund_symbol("560780", date(2026, 1, 6), aliases, as_of_ts) == "159516"
    assert te.resolve_fund_symbol("560780", date(2026, 2, 1), aliases, as_of_ts) == "560780"
    assert te.resolve_fund_symbol("999999", date(2026, 1, 6), aliases, as_of_ts) == "999999"


# ---------------------------------------------------------------------------
# 931743 合同映射 / 证据版本 / 缺失不发布旧 TE
# ---------------------------------------------------------------------------
def test_931743_contract_mapping_and_close_index_separation():
    for code in ("560780", "562590", "159327", "159516", "159558"):
        assert te.resolve_benchmark(code, {}) == ("931743", "contract_benchmark", "csindex_perf")
    assert te.resolve_benchmark("000001", {"000001": "000300"}) == ("000300", "close_index", "csindex_perf")


def test_evidence_version_stable_and_missing_omits_public_te():
    metrics = {
        "missing_status": "ok", "tracking_error_1y": 0.5,
        "actual_start_date": date(2025, 1, 2), "actual_end_date": date(2026, 1, 5),
        "denominator_sample": 252, "n_obs": 252, "info_ratio_1y": 0.1, "ann_vol_1y": 10.0,
    }
    ev1 = te.build_evidence("560780", date(2026, 1, 5), "931743", te.BASIS_CONTRACT, metrics)
    ev2 = te.build_evidence("560780", date(2026, 1, 5), "931743", te.BASIS_CONTRACT, metrics)
    assert ev1["version"] == ev2["version"]
    assert ev1["as_of_date"] == date(2026, 1, 5)  # 对齐到匹配截止日
    assert ev1["tracking_error_1y"] == 0.5

    missing = {"missing_status": "missing_fund_returns", "reason": "no valid fund_return observations",
               "n_obs": 0, "denominator_sample": 0}
    ev3 = te.build_evidence("560780", date(2026, 1, 5), "931743", te.BASIS_CONTRACT, missing)
    assert ev3["tracking_error_1y"] is None
    assert ev3["missing_status"] == "missing_fund_returns"


def test_build_fund_intervals_alias_index_matches_resolver() -> None:
    """别名索引路径（性能修复）与逐行 resolve_fund_symbol 语义一致。"""
    aliases = [
        {"alias": "560780", "fund_code": "159516", "valid_from": date(2026, 1, 5),
         "valid_to": date(2026, 1, 31), "verified_at": datetime(2026, 1, 2, tzinfo=timezone.utc)},
        {"alias": "999999", "fund_code": "159516", "valid_from": date(2026, 1, 1),
         "valid_to": None, "verified_at": None},
    ]
    as_of_ts = datetime(2026, 1, 15, 23, 59, tzinfo=timezone.utc)
    obs = [
        {"symbol": "560780", "effective_date": date(2026, 1, 5), "payload": {"growth_pct": 1.0}},
        {"symbol": "560780", "effective_date": date(2026, 1, 6), "payload": {"growth_pct": 2.0}},
        {"symbol": "560780", "effective_date": date(2026, 2, 2), "payload": {"growth_pct": 1.5}},
        {"symbol": "560780", "effective_date": date(2026, 2, 3), "payload": {"growth_pct": 0.5}},
        {"symbol": "999999", "effective_date": date(2026, 1, 5), "payload": {"growth_pct": 1.0}},
        {"symbol": "999999", "effective_date": date(2026, 1, 6), "payload": {"growth_pct": 1.0}},
    ]
    df = te.build_fund_intervals(obs, aliases=aliases, as_of_ts=as_of_ts)
    assert set(df["fund_code"]) == {"159516", "560780", "999999"}
    counts = df["fund_code"].value_counts().to_dict()
    assert counts["159516"] == 1 and counts["560780"] == 1 and counts["999999"] == 1
