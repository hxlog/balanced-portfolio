# -*- coding: utf-8 -*-
"""bp_ingest/crypto_oi_ic.py：OI 日频 / 因子前瞻 IC 纯函数单测（不触网不连库）。"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from bp_ingest import crypto_oi_ic as mod
from bp_api.freshness import EXTRA_SPECS, expected_trade_date


def test_asset_oi_rows_maps_symbols_and_funding():
    rows = [
        {
            "symbol": "BTCUSDT", "trade_date": date(2026, 12, 25), "close": 90000.0,
            "oi_units": 123.4, "oi_usdt": 1.1e10, "global_accounts": 1.2,
            "top_accounts": 1.5, "top_positions": 2.1, "funding_rate": None, "complete": True,
        },
        {
            "symbol": "ETHUSDT", "trade_date": date(2026, 12, 25), "close": 3000.0,
            "oi_units": 456.7, "oi_usdt": 1.3e9, "global_accounts": 0.9,
            "top_accounts": 1.1, "top_positions": 1.3, "funding_rate": 0.0002, "complete": True,
        },
        {
            "symbol": "BTCUSDT", "trade_date": date(2026, 12, 24), "close": 89000.0,
            "oi_units": 120.0, "oi_usdt": 1.0e10, "global_accounts": 1.1,
            "top_accounts": 1.4, "top_positions": 2.0, "funding_rate": 0.0001, "complete": False,
        },
    ]
    funding = {"BTCUSDT": {date(2026, 12, 25): 0.0003}}
    out = mod.asset_oi_rows(rows, funding)
    # 非 complete 但 OI/收盘齐全的日期也保留真实观测（缺失字段 NULL，不估算）
    assert [(r["asset"], r["trade_date"]) for r in out] == [
        ("BTC", date(2026, 12, 24)),
        ("BTC", date(2026, 12, 25)),
        ("ETH", date(2026, 12, 25)),
    ]
    btc = next(r for r in out if r["asset"] == "BTC" and r["trade_date"] == date(2026, 12, 25))
    assert btc["exchange"] == "binance_all"
    assert btc["oi_contracts"] == 123.4
    assert btc["oi_notional_usd"] == 1.1e10
    assert btc["top_account_ratio"] == 1.5
    assert btc["top_position_ratio"] == 2.1
    assert btc["long_short_account_ratio"] == 1.2
    assert btc["funding_rate_avg"] == 0.0003  # 来自 funding_history 日均值
    assert btc["source"] == "binance_vision_duo"
    assert btc["method_version"] == mod.METHOD_VERSION
    eth = next(r for r in out if r["asset"] == "ETH")
    assert eth["funding_rate_avg"] == 0.0002  # 回退 bp_binance_day.funding_rate


def test_aggregate_total_oi_day_end_and_coverage():
    day = date(2026, 12, 25)
    rows = [
        {"contract_code": "A", "captured_at": datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc), "oi_notional": 50.0},
        {"contract_code": "A", "captured_at": datetime(2026, 12, 25, 23, 55, tzinfo=timezone.utc), "oi_notional": 100.0},
        {"contract_code": "B", "captured_at": datetime(2026, 12, 25, 15, 0, tzinfo=timezone.utc), "oi_notional": 70.0},
        {"contract_code": "C", "captured_at": datetime(2026, 12, 25, 22, 0, tzinfo=timezone.utc), "oi_notional": 30.0},
        {"contract_code": "C", "captured_at": datetime(2026, 12, 26, 0, 5, tzinfo=timezone.utc), "oi_notional": 35.0},
        {"contract_code": "D", "captured_at": datetime(2026, 12, 25, 23, 50, tzinfo=timezone.utc), "oi_notional": None},
    ]
    out = mod.aggregate_total_oi(rows, contracts_total=10)
    assert len(out) == 1
    row = out[0]
    assert row["trade_date"] == day
    assert row["asset"] == "BINANCE_TOTAL"
    assert row["oi_notional_usd"] == pytest.approx(130.0)
    assert row["oi_contracts"] is None  # 不同币种张数不可累加
    assert row["top_account_ratio"] is None and row["close_price"] is None
    assert row["contracts_covered"] == 2
    assert row["contracts_total"] == 10
    assert row["coverage_ratio"] == pytest.approx(0.2)
    assert row["source"] == "binance_um_snapshot_5m"


def _synthetic_binance_rows(symbol: str, start: date, days: int) -> list[dict]:
    rows = []
    for i in range(days):
        d = start + timedelta(days=i)
        close = 100.0 * math.exp(0.001 * i + 0.08 * math.sin(i / 9.0))
        oi = 50.0 + 5.0 * math.sin(i / 13.0) + i * 0.1
        rows.append(
            {
                "symbol": symbol,
                "trade_date": d,
                "close": close,
                "oi_units": oi,
                "oi_usdt": oi * close,
                "global_accounts": 1.0 + 0.3 * math.sin(i / 7.0),
                "top_accounts": 1.2 + 0.5 * math.sin(i / 11.0),
                "top_positions": 1.4 + 0.4 * math.cos(i / 11.0),
                "funding_rate": 0.0001 * math.sin(i / 5.0),
                "complete": True,
            }
        )
    return rows


def test_build_factor_frame_missing_day_breaks_oi_change():
    rows = _synthetic_binance_rows("BTCUSDT", date(2024, 1, 1), 5)
    rows = [r for r in rows if r["trade_date"] != date(2024, 1, 3)]  # 缺一日
    frame = mod.build_factor_frame(rows, "BTCUSDT")
    assert len(frame) == 5  # 1/1..1/5 含缺失日 NaN 行
    assert pd.isna(frame.loc[date(2024, 1, 3), "close"])
    assert frame.loc[date(2024, 1, 2), "oi_change_1d"] == pytest.approx(
        rows[1]["oi_units"] / rows[0]["oi_units"] - 1.0
    )
    # 1/3 缺失 → 1/4 的日变化 NaN；1/5 相对 1/4 正常
    assert pd.isna(frame.loc[date(2024, 1, 4), "oi_change_1d"])
    assert frame.loc[date(2024, 1, 5), "oi_change_1d"] == pytest.approx(
        rows[3]["oi_units"] / rows[2]["oi_units"] - 1.0
    )


def test_compute_factor_ic_nonoverlap_matured_and_no_lookahead():
    start = date(2023, 12, 1)
    rows = _synthetic_binance_rows("BTCUSDT", start, 130)
    frame = mod.build_factor_frame(rows, "BTCUSDT")
    as_of = date(2024, 3, 1)
    kwargs = dict(
        as_of_dates=[as_of],
        horizons=(7,),
        factors=("top_account_ratio", "oi_change_1d"),
        window_days=60,
        min_samples=8,
    )
    out = mod.compute_factor_ic_rows(frame, "BTC", **kwargs)
    assert len(out) == 2  # 每个因子一行
    for row in out:
        # 60 天内 k=1..8（t = as_of-7k >= as_of-60），步长严格=7 天 → 非重叠 8 个样本
        assert row["sample_n"] == 8
        assert row["window_days"] == 60
        assert row["horizon_days"] == 7
        assert row["label_matured_at"] == as_of
        assert row["as_of"] == as_of
        assert -1.0 <= row["rank_ic"] <= 1.0
        assert -1.0 <= row["pearson_ic"] <= 1.0
        if row["t_stat"] is not None:
            df = row["sample_n"] - 2
            r = row["rank_ic"]
            assert row["t_stat"] == pytest.approx(r * math.sqrt(df / (1 - r * r)))
            assert 0.0 <= row["p_value"] <= 1.0

    # 篡改 as_of 之后的数据不得改变结果（无未来函数）
    mutated = frame.copy()
    after = mutated.index > as_of
    mutated.loc[after, "close"] = mutated.loc[after, "close"] * 1000.0
    mutated.loc[after, "top_account_ratio"] = mutated.loc[after, "top_account_ratio"] * -7.0
    mutated.loc[after, "oi_change_1d"] = 0.0
    out_mutated = mod.compute_factor_ic_rows(mutated, "BTC", **kwargs)
    assert out_mutated == out

    # as_of 当日的数据也不得作为因子样本或标签（样本最晚 t = as_of-7，标签成熟日=as_of）
    edge = frame.copy()
    edge.loc[as_of, "top_account_ratio"] = float("nan")
    assert mod.compute_factor_ic_rows(edge, "BTC", **kwargs) == out


def test_compute_factor_ic_insufficient_samples_and_icir():
    start = date(2023, 1, 1)
    rows = _synthetic_binance_rows("ETHUSDT", start, 900)
    frame = mod.build_factor_frame(rows, "ETHUSDT")
    as_of = date(2025, 4, 1)
    out = mod.compute_factor_ic_rows(
        frame, "ETH", as_of_dates=[as_of], horizons=(7,), factors=("top_account_ratio",),
        window_days=730, min_samples=8, min_block_obs=4,
    )
    assert len(out) == 1
    row = out[0]
    # floor(730/7)=104 个非重叠样本（数据覆盖完整）
    assert row["sample_n"] == 104
    assert row["icir"] is not None
    assert row["label_matured_at"] == as_of

    # 样本不足 min_samples 时不产出行
    short = mod.compute_factor_ic_rows(
        frame, "ETH", as_of_dates=[as_of], horizons=(30,), factors=("top_account_ratio",),
        window_days=120, min_samples=8,
    )
    assert short == []  # floor(120/30)=4 < 8


def test_freshness_crypto_expected_utc_day():
    spec = EXTRA_SPECS["crypto_oi_ic"]
    cn = timezone(timedelta(hours=8))
    # 2026-12-27 10:00 CST = 02:00 UTC：上一完整 UTC 日 12-26 已过 01:00 UTC
    now1 = datetime(2026, 12, 27, 10, 0, tzinfo=cn)
    assert expected_trade_date(spec, now1, []) == date(2026, 12, 26)
    # 2026-12-28 08:30 CST = 00:30 UTC（未到 01:00 UTC）→ 仍 12-26
    now2 = datetime(2026, 12, 28, 8, 30, tzinfo=cn)
    assert expected_trade_date(spec, now2, []) == date(2026, 12, 26)
    # 2026-12-28 09:30 CST = 01:30 UTC → 12-27
    now3 = datetime(2026, 12, 28, 9, 30, tzinfo=cn)
    assert expected_trade_date(spec, now3, []) == date(2026, 12, 27)
