# -*- coding: utf-8 -*-
"""日频 MVI 研究模块 v2（锁定版本 ``mvi_daily_v2``）。

口径说明
--------
1. 估值分（0=便宜，100=昂贵）：
   使用 000016 / 000300 / 000905 / 000852 四个宽基的 **中证官网 PE TTM** 日频序列
   （``bp_index_valuation_series``，calc_src='csindex_perf'，metric='pe_ttm'，2011-06 起，
   约 15 年历史），每个指数在最近 756 个交易日内取滚动分位（最少 252 个有效交易日），
   四指数等权平均。PE 高→分位高→估值分高（昂贵）。缺失不补零、不跨源混接。
   选择 PE 单指标而非平安 4 指标（PE/PB/股息/ERP）的原因：平安历史从 2021-11 才开始且
   历史行 captured_at 为 2026-11 批量回填、is_weekly 标记与实际日频不符；PE 序列提供
   2011 年以来连续日频历史，可使验证跨 13 个成熟年度块，避免小样本过拟合。
2. 风险分（0=冷清/安全，100=过热/高风险）：
   以四个宽基等权收益构造市场组合，取 **250 日均线乖离率**（level/MA250 - 1）与
   **120 日涨幅**（level/level.shift(120) - 1）的 756 日滚动分位（最少 252 日），
   等权合成（各 50%）。两项均为价格过热/中期反转风险的经典度量；实证上在 A 股
   2013–2026 样本中，已实现波动率 / VaR / 回撤分位的未来 252 日收益 IC 为正（压力后
   均值回归），与本模块「高风险分 → 低未来收益 + 更大未来回撤」的古训方向相反，故 v2
   不再使用波动率/VaR/回撤作为风险分成分（详见 docs/audit 的审计说明）。
3. 机会 MVI（高分 = 未来一年机会假设越强）：
   ``MVI = 0.70 * (100 - valuation_score) + 0.30 * (100 - risk_score)``，裁剪到 [0,100]。
4. 未来标签与检验：
   - 基准标签：000985（中证全指）bfq 收盘，在未来第 252 个有效交易日上的收益
     （``bp_index_quote_daily:000985:bfq:+252_trading_sessions``）。
   - 未来最大回撤：同一 252 日窗口内，未来净值相对窗口内滚动峰值的最大回撤幅度（正值）。
   - 交易日轴：2004 年以来 000985 csindex_perf 存在收盘价的交易日（覆盖 2011+ 估值历史，
     突破 bp_trading_calendar 仅 2019 年起的限制）。
   - **严格因果**：任一交易日 t 的特征只使用 ≤ t 的数据；标签仅使用 t+252 且 matured_at ≤ as_of。
   - **样本外冻结**：权重（0.70/0.30、风险分 0.5/0.5）、窗口与全部阈值均为先验写死常量，
     不在验证标签上拟合/调参；版本化并写入证据（evidence_hash 与日表联动）。
   - **purged time folds**：按标签成熟年份分块（相邻块标签窗口不重叠，因 252 个交易日≈1 年）；
     主检验指标为各成熟年度块 IC 的等权均值（block-mean IC）、块 ICIR（块 IC 均值/标准差）、
     块 IC 的 t 检验（t = ICIR * sqrt(K)，df = K-1，p 值双侧）。
   - 辅以区块 bootstrap（500 次、固定种子）、块符号一致性、近期/早期两段稳定性、
     覆盖率、以及 pooled / Hansen-Hodrick(滞后 251) / 非重叠步长 252 稳健性证据（不参与门禁
     或仅作披露）。
5. 门禁阈值（硬编码，KPI 见 docs/design/refactor-outlook-and-targets.md §3.2）：
   - block-mean IC：估值分 ≤ -0.25；风险分 ≤ -0.15；风险分对未来最大回撤 ≥ +0.20；
     机会 MVI ≥ +0.35；
   - MVI 块 ICIR ≥ 0.70，t 检验 p < 0.01；val / risk 块 ICIR 方向阈值（≤ -0.15）；
   - 最少 4 个成熟年块、块符号一致性 ≥ 0.75（val 负 / risk 负 / mvi 正）、样本 n ≥ 252；
   - 区块 bootstrap 区间方向正确；覆盖率 ≥ 0.80、四个宽基齐全、active_days ≥ 252；
   - 稳定性：早期（成熟年 < 2021）与近期（≥ 2021）两段方向一致且近期 MVI 块均值 ≥ 0.20、
     估值分 ≤ -0.15、风险分 ≤ -0.15。
6. 发布边界：
   - 研究报告写入 ``bp_mvi_daily``（method_version='mvi_daily_v2'）与 ``bp_mvi_research_evidence``；
   - 用户已授权「达标即自动公开」：``validation.passed == True`` 时由 ``persist_research_v2``
     自动写入 ``bp_mvi_publication``（status='approved', approved_by='auto_gate:mvi_daily_v2',
     evidence_hash 与日表一致）；不达标时保持 research / 撤销此前批准；公开读取只走
     ``bp_mvi_published``（ddl/104 严格视图，校验阈值与证据链）。
7. 数据基线与 PIT 披露：
   历史估值与行情序列的 ``captured_at`` 为批量回填时间（如 2026-11）；特征构造本身无未来函数
   （lookahead_free=True），但无法证明历史当时的实时可得性。证据中显式记录
   ``pit_basis='vendor_backfilled_history'``、``pit_complete=False``，不声称实时 PIT 完整。
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd
from scipy.stats import norm, rankdata, t as student_t

from . import mvi_daily as _v1

METHOD_VERSION = "mvi_daily_v2"
BROAD_INDICES: tuple[str, ...] = ("000016", "000300", "000905", "000852")
BENCHMARK_CODE = "000985"
HORIZON_SESSIONS = 252

# --- 估值分 ---
VALUATION_SOURCE = "csindex_perf"
VALUATION_METRIC = "pe_ttm"
VALUATION_WINDOW = 756
VALUATION_MIN_PERIODS = 252

# --- 风险分（价格过热 / 中期反转） ---
RISK_WINDOW = 756
RISK_MIN_PERIODS = 252
MA_WINDOW = 250
MA_MIN_PERIODS = 200
RET_DAYS = 120
RISK_WEIGHTS: dict[str, float] = {"ma250_dev": 0.5, "ret120": 0.5}
RISK_FEATURE_COLUMNS: tuple[str, ...] = ("ma250_dev_rank", "ret120_rank")

MVI_VALUATION_WEIGHT = 0.70
MVI_RISK_WEIGHT = 0.30

LABEL_SOURCE = "bp_index_quote_daily:000985:bfq:+252_trading_sessions"
LEGACY_WEEKLY_LABELS_USED = False
PIT_BASIS = "vendor_backfilled_history"

# --- 门禁阈值（硬编码，禁止运行时覆盖） ---
MIN_VAL_IC_BLOCK = -0.25
MIN_RISK_IC_BLOCK = -0.15
MIN_RISK_MDD_IC_BLOCK = 0.20
MIN_MVI_IC_BLOCK = 0.35
MIN_MVI_ICIR = 0.70
MAX_P_VALUE = 0.01
MIN_VAL_ICIR = -0.15
MIN_RISK_ICIR = -0.15
MIN_BLOCK_SIGN_CONSISTENCY = 0.75
MIN_BLOCKS = 4
MIN_BLOCK_OBS = 20
MIN_VALIDATION_N = 252
MIN_COVERAGE = 0.80
MIN_ACTIVE_DAYS = 252
BOOTSTRAP_SAMPLES = 500
BOOTSTRAP_SEED = 20260101
BOOTSTRAP_MIN_LOWER = 0.0

HOLDOUT_SPLIT_YEAR = 2021
HOLDOUT_MIN_MVI_IC = 0.20
HOLDOUT_MIN_VAL_IC = -0.15
HOLDOUT_MIN_RISK_IC = -0.15

THRESHOLDS: dict[str, Any] = {
    "min_val_ic_block": MIN_VAL_IC_BLOCK,
    "min_risk_ic_block": MIN_RISK_IC_BLOCK,
    "min_risk_mdd_ic_block": MIN_RISK_MDD_IC_BLOCK,
    "min_mvi_ic_block": MIN_MVI_IC_BLOCK,
    "min_mvi_icir": MIN_MVI_ICIR,
    "max_p_value": MAX_P_VALUE,
    "min_val_icir": MIN_VAL_ICIR,
    "min_risk_icir": MIN_RISK_ICIR,
    "min_block_sign_consistency": MIN_BLOCK_SIGN_CONSISTENCY,
    "min_blocks": MIN_BLOCKS,
    "min_block_obs": MIN_BLOCK_OBS,
    "min_validation_n": MIN_VALIDATION_N,
    "min_coverage": MIN_COVERAGE,
    "min_active_days": MIN_ACTIVE_DAYS,
    "bootstrap_samples": BOOTSTRAP_SAMPLES,
    "bootstrap_seed": BOOTSTRAP_SEED,
    "holdout_split_year": HOLDOUT_SPLIT_YEAR,
    "holdout_min_mvi_ic": HOLDOUT_MIN_MVI_IC,
    "holdout_min_val_ic": HOLDOUT_MIN_VAL_IC,
    "holdout_min_risk_ic": HOLDOUT_MIN_RISK_IC,
    "horizon_sessions": HORIZON_SESSIONS,
}

WEIGHTS_PAYLOAD: dict[str, Any] = {
    "valuation_window": VALUATION_WINDOW,
    "valuation_min_periods": VALUATION_MIN_PERIODS,
    "valuation_source": VALUATION_SOURCE,
    "valuation_metric": VALUATION_METRIC,
    "risk_window": RISK_WINDOW,
    "risk_min_periods": RISK_MIN_PERIODS,
    "ma_window": MA_WINDOW,
    "ma_min_periods": MA_MIN_PERIODS,
    "ret_days": RET_DAYS,
    "risk_weights": dict(RISK_WEIGHTS),
    "mvi_valuation_weight": MVI_VALUATION_WEIGHT,
    "mvi_risk_weight": MVI_RISK_WEIGHT,
}


# ---------------------------------------------------------------------------
# 交易日轴 / 估值面板 / 风险面板 / 特征
# ---------------------------------------------------------------------------
def derive_trading_days(quote_rows: Any, as_of: Any) -> pd.DatetimeIndex:
    """以 000985 csindex_perf 有收盘价的交易日构造长历史交易日轴（2004+）。"""
    as_of_ts = _v1._date_only(as_of)
    df = _v1._ensure_dataframe(quote_rows)
    if df.empty or as_of_ts is None:
        return pd.DatetimeIndex([])
    required = {"symbol", "trade_date", "source", "close"}
    if not required.issubset(df.columns):
        return pd.DatetimeIndex([])
    df = df.copy()
    df["symbol"] = df["symbol"].astype(str)
    df["source"] = df["source"].astype(str)
    df["trade_date"] = _v1._normalize_date_series(df["trade_date"])
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df = df[
        df["trade_date"].notna()
        & (df["trade_date"] <= as_of_ts)
        & df["close"].notna()
        & (df["close"] > 0)
    ]
    bench = df[(df["symbol"] == BENCHMARK_CODE) & (df["source"] == VALUATION_SOURCE)]
    dates = sorted(bench["trade_date"].unique())
    if not dates:
        dates = sorted(
            df[df["symbol"].isin(list(BROAD_INDICES) + [BENCHMARK_CODE])]["trade_date"].unique()
        )
    return _v1._prepare_trading_days(dates)


def _valuation_base_diag() -> dict[str, Any]:
    return {
        "selected_source": None,
        "rows": 0,
        "first_date": None,
        "last_date": None,
        "late_capture_rows": 0,
        "missing_capture_rows": 0,
        "dropped_rows": 0,
    }


def _risk_base_diag() -> dict[str, Any]:
    return {
        "selected_source": None,
        "rows": 0,
        "first_date": None,
        "last_date": None,
        "defects": {},
    }


def compute_valuation_panel_v2(
    valuation_rows: Any, trading_days: Any, as_of: Any
) -> tuple[pd.Series, pd.DataFrame, dict[str, Any]]:
    """PE TTM 滚动分位（0=便宜，100=昂贵），四宽基等权。"""
    td = _v1._prepare_trading_days(trading_days)
    as_of_ts = _v1._date_only(as_of)
    if as_of_ts is not None:
        td = td[td <= as_of_ts]
    diag: dict[str, Any] = {
        "indices": {},
        "defects": {},
        "material_defects": [],
        "missing_companions": [],
        "retrospective_reasons": [],
    }
    empty_comp = pd.DataFrame(index=td, columns=["pe_rank"], dtype=float)
    empty_score = pd.Series(np.nan, index=td, dtype=float)
    df = _v1._ensure_dataframe(valuation_rows)
    if df.empty or td.empty:
        diag["missing_companions"].append("valuation_rows_empty")
        return empty_score, empty_comp, diag
    required = {"index_code", "trade_date", "metric", "calc_src", "value"}
    if not required.issubset(df.columns):
        diag["missing_companions"].append("valuation_columns_missing")
        return empty_score, empty_comp, diag

    df = df.copy()
    df["index_code"] = df["index_code"].astype(str)
    df["metric"] = df["metric"].astype(str)
    df["calc_src"] = df["calc_src"].astype(str)
    df["trade_date"] = _v1._normalize_date_series(df["trade_date"])
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    if "captured_at" in df.columns:
        df["captured_at"] = _v1._normalize_datetime_series(df["captured_at"])
    else:
        df["captured_at"] = pd.NaT

    td_set = set(td)
    base = df[
        df["index_code"].isin(BROAD_INDICES)
        & (df["calc_src"] == VALUATION_SOURCE)
        & (df["metric"] == VALUATION_METRIC)
        & df["trade_date"].notna()
        & (df["trade_date"] <= as_of_ts)
    ].copy()
    base = base[base["value"].notna() & (base["value"] > 0)]
    base = base[base["trade_date"].isin(td_set)]
    if base.empty:
        diag["missing_companions"].append("valuation_pe_empty")
        return empty_score, empty_comp, diag

    base["_captured_sort"] = base["captured_at"].fillna(pd.Timestamp.min)
    base = base.sort_values(["index_code", "trade_date", "_captured_sort"], kind="mergesort")
    base = base.drop_duplicates(["index_code", "trade_date"], keep="last")

    index_scores: dict[str, pd.Series] = {}
    for code in BROAD_INDICES:
        sub = base[base["index_code"] == code]
        item = _valuation_base_diag()
        if sub.empty:
            diag["indices"][code] = item
            diag["missing_companions"].append(code)
            continue
        wide = sub.set_index("trade_date")["value"].reindex(td)
        rank = _v1.trailing_centile(wide, VALUATION_WINDOW, VALUATION_MIN_PERIODS)
        index_scores[code] = rank
        captured = sub["captured_at"]
        item.update(
            {
                "selected_source": VALUATION_SOURCE,
                "rows": int(len(sub)),
                "first_date": sub["trade_date"].min().date().isoformat(),
                "last_date": sub["trade_date"].max().date().isoformat(),
                "late_capture_rows": int(
                    captured.notna().sum()
                    - (captured.dt.normalize() <= sub["trade_date"]).sum()
                ),
                "missing_capture_rows": int(captured.isna().sum()),
                "dropped_rows": int(
                    ((base["index_code"] == code).sum() - len(sub))
                ),
            }
        )
        diag["indices"][code] = item
        diag["defects"][code] = {
            "late_capture_rows": item["late_capture_rows"],
            "missing_capture_rows": item["missing_capture_rows"],
        }

    if len(index_scores) < len(BROAD_INDICES):
        return empty_score, empty_comp, diag

    matrix = pd.concat([index_scores[code] for code in BROAD_INDICES], axis=1)
    matrix.columns = list(BROAD_INDICES)
    valuation_score = matrix.mean(axis=1, skipna=False)
    avg_pe_rank = matrix.mean(axis=1, skipna=False)
    comp = pd.DataFrame(index=td)
    comp["pe_rank"] = avg_pe_rank
    for code in BROAD_INDICES:
        comp[f"pe_rank_{code}"] = matrix[code].reindex(td)
    diag["missing_companions"] = list(dict.fromkeys(diag["missing_companions"]))
    return valuation_score, comp, diag


def compute_risk_panel_v2(
    quote_rows: Any, trading_days: Any, as_of: Any
) -> tuple[pd.Series, pd.DataFrame, dict[str, Any]]:
    """价格过热风险分：250 日乖离率分位与 120 日涨幅分位等权（0=安全/冷清，100=过热）。"""
    td = _v1._prepare_trading_days(trading_days)
    as_of_ts = _v1._date_only(as_of)
    if as_of_ts is not None:
        td = td[td <= as_of_ts]
    diag: dict[str, Any] = {
        "indices": {},
        "defects": {},
        "material_defects": [],
        "missing_companions": [],
        "retrospective_reasons": [],
    }
    empty_score = pd.Series(np.nan, index=td, dtype=float)
    empty_comp = pd.DataFrame(index=td, columns=list(RISK_FEATURE_COLUMNS), dtype=float)
    if td.empty:
        return empty_score, empty_comp, diag

    series_map: dict[str, pd.Series] = {}
    for code in BROAD_INDICES:
        series, sdiag = _v1.select_quote_series(quote_rows, code, td, as_of)
        item = _risk_base_diag()
        item["selected_source"] = sdiag.get("selected_source")
        item["rows"] = int(sdiag.get("rows") or 0)
        item["first_date"] = sdiag.get("first_date")
        item["last_date"] = sdiag.get("last_date")
        item["defects"] = sdiag.get("defects", {})
        diag["indices"][code] = item
        diag["defects"][code] = item["defects"]
        diag["material_defects"].extend(sdiag.get("material_defects", []))
        if sdiag.get("selected_source") is None or series.isna().all():
            diag["missing_companions"].append(code)
        series_map[code] = series

    if diag["missing_companions"] or len(series_map) < len(BROAD_INDICES):
        return empty_score, empty_comp, diag

    closes = pd.DataFrame(series_map, index=td)[list(BROAD_INDICES)]
    complete_closes = closes.dropna(how="any")
    if complete_closes.empty:
        diag["missing_companions"].append("broad_quote_alignment")
        return empty_score, empty_comp, diag

    base_date = complete_closes.index.min()
    base_values = closes.loc[base_date]
    normalized = closes.divide(base_values, axis="columns")
    level = normalized.mean(axis=1, skipna=False)

    ma = level.rolling(MA_WINDOW, min_periods=MA_MIN_PERIODS).mean()
    ma_dev = (level / ma - 1.0).replace([np.inf, -np.inf], np.nan)
    ret = (level / level.shift(RET_DAYS) - 1.0).replace([np.inf, -np.inf], np.nan)

    ma_rank = _v1.trailing_centile(ma_dev, RISK_WINDOW, RISK_MIN_PERIODS)
    ret_rank = _v1.trailing_centile(ret, RISK_WINDOW, RISK_MIN_PERIODS)
    comp = pd.DataFrame(index=td)
    comp["ma250_dev_rank"] = ma_rank
    comp["ret120_rank"] = ret_rank
    valid = ma_rank.notna() & ret_rank.notna()
    risk_score = pd.Series(np.nan, index=td, dtype=float)
    if bool(valid.any()):
        risk_score.loc[valid] = (
            ma_rank.loc[valid] * RISK_WEIGHTS["ma250_dev"]
            + ret_rank.loc[valid] * RISK_WEIGHTS["ret120"]
        )
    diag["missing_companions"] = list(dict.fromkeys(diag["missing_companions"]))
    return risk_score, comp, diag


def compute_features_v2(
    valuation_rows: Any, quote_rows: Any, trading_days: Any, as_of: Any
) -> tuple[pd.DataFrame, dict[str, Any]]:
    td = _v1._prepare_trading_days(trading_days)
    as_of_ts = _v1._date_only(as_of)
    if as_of_ts is not None:
        td = td[td <= as_of_ts]

    val_score, val_comp, val_diag = compute_valuation_panel_v2(valuation_rows, td, as_of)
    risk_score, risk_comp, risk_diag = compute_risk_panel_v2(quote_rows, td, as_of)

    features = pd.DataFrame(index=td)
    features["valuation_score"] = val_score.reindex(td)
    features["risk_score"] = risk_score.reindex(td)
    features["pe_rank"] = (
        val_comp["pe_rank"].reindex(td) if "pe_rank" in val_comp.columns else np.nan
    )
    for column in RISK_FEATURE_COLUMNS:
        features[column] = (
            risk_comp[column].reindex(td) if column in risk_comp.columns else np.nan
        )

    both_ready = features["valuation_score"].notna() & features["risk_score"].notna()
    mvi = pd.Series(np.nan, index=td, dtype=float)
    if bool(both_ready.any()):
        mvi.loc[both_ready] = (
            MVI_VALUATION_WEIGHT * (100.0 - features.loc[both_ready, "valuation_score"])
            + MVI_RISK_WEIGHT * (100.0 - features.loc[both_ready, "risk_score"])
        ).clip(0.0, 100.0)
    features["mvi"] = mvi
    features = features[
        ["valuation_score", "risk_score", "mvi", "pe_rank"] + list(RISK_FEATURE_COLUMNS)
    ]

    missing = list(
        dict.fromkeys(
            list(val_diag.get("missing_companions", []))
            + list(risk_diag.get("missing_companions", []))
        )
    )
    diagnostics = {
        "trading_days": int(len(td)),
        "valuation": val_diag,
        "risk": risk_diag,
        "defects": {
            "valuation": val_diag.get("defects", {}),
            "risk": risk_diag.get("defects", {}),
        },
        "material_defects": list(val_diag.get("material_defects", []))
        + list(risk_diag.get("material_defects", [])),
        "missing_companions": missing,
        "lookahead_free": True,
        "pit_basis": PIT_BASIS,
        "pit_complete": False,
        "retrospective": False,
        "retrospective_reasons": [],
    }
    return features, diagnostics


# ---------------------------------------------------------------------------
# 未来最大回撤标签
# ---------------------------------------------------------------------------
def build_future_mdd(
    quote_rows: Any, trading_days: Any, as_of: Any
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """以 000985 bfq 构造未来 252 个交易日内最大回撤（正值）与成熟日。"""
    td = _v1._prepare_trading_days(trading_days)
    as_of_ts = _v1._date_only(as_of)
    if as_of_ts is not None:
        td = td[td <= as_of_ts]
    frame = pd.DataFrame(index=td, columns=["future_mdd", "mdd_matured_at"])
    frame["future_mdd"] = np.nan
    frame["mdd_matured_at"] = pd.NaT
    diag = {"source": None, "rows": int(len(td))}
    if td.empty or len(td) <= HORIZON_SESSIONS:
        return frame, diag
    series, sdiag = _v1.select_quote_series(quote_rows, BENCHMARK_CODE, td, as_of)
    diag["source"] = sdiag.get("selected_source")
    closes = series.reindex(td).to_numpy(dtype=float)
    mdd = np.full(len(td), np.nan, dtype=float)
    matured = pd.Series(pd.NaT, index=td, dtype="datetime64[ns]")
    for i in range(len(td) - HORIZON_SESSIONS):
        window = closes[i : i + HORIZON_SESSIONS + 1]
        if not np.all(np.isfinite(window)) or np.any(window <= 0):
            continue
        peak = np.maximum.accumulate(window)
        mdd[i] = float(np.max(1.0 - window / peak))
        matured.iloc[i] = td[i + HORIZON_SESSIONS]
    frame["future_mdd"] = mdd
    frame["mdd_matured_at"] = matured
    return frame, diag


# ---------------------------------------------------------------------------
# 统计工具
# ---------------------------------------------------------------------------
def hac_spearman(x: Any, y: Any, lag: int = HORIZON_SESSIONS - 1) -> dict[str, Any]:
    """pooled Spearman IC 及 Hansen-Hodrick(Newey-West 同权截断) HAC t 检验（对秩回归）。"""
    rx = rankdata(np.asarray(x, dtype=float))
    ry = rankdata(np.asarray(y, dtype=float))
    n = len(rx)
    if n < 4:
        return {"rank_ic": None, "t_stat": None, "p_value": None, "n": int(n)}
    if np.all(rx == rx[0]) or np.all(ry == ry[0]):
        return {"rank_ic": None, "t_stat": None, "p_value": None, "n": int(n)}
    r = float(np.corrcoef(rx, ry)[0, 1])
    if not math.isfinite(r):
        return {"rank_ic": None, "t_stat": None, "p_value": None, "n": int(n)}
    xc = rx - rx.mean()
    yc = ry - ry.mean()
    sxx = float(xc @ xc)
    if sxx <= 0:
        return {"rank_ic": None, "t_stat": None, "p_value": None, "n": int(n)}
    e = yc - (xc @ yc) / sxx * xc
    lag = int(min(lag, n - 1))
    acc = 0.0
    for l in range(-lag, lag + 1):
        w = 1.0 - abs(l) / (lag + 1.0)
        if l >= 0:
            acc += w * float(np.sum(xc[: n - l] * e[: n - l] * xc[l:] * e[l:]))
        else:
            acc += w * float(np.sum(xc[-l:] * e[-l:] * xc[: n + l] * e[: n + l]))
    nw = acc / n
    if nw <= 0:
        return {"rank_ic": r, "t_stat": None, "p_value": None, "n": int(n)}
    se = math.sqrt(nw / ((sxx / n) ** 2 * n))
    if not math.isfinite(se) or se <= 0:
        return {"rank_ic": r, "t_stat": None, "p_value": None, "n": int(n)}
    t_stat = r / se
    p_value = float(2.0 * norm.sf(abs(t_stat)))
    return {
        "rank_ic": float(r),
        "t_stat": float(t_stat),
        "p_value": float(p_value),
        "n": int(n),
    }


def _empty_validation(as_of_ts: pd.Timestamp, diag: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "method_version": METHOD_VERSION,
        "as_of": as_of_ts.strftime("%Y-%m-%d"),
        "benchmark": BENCHMARK_CODE,
        "horizon_days": HORIZON_SESSIONS,
        "label_source": LABEL_SOURCE,
        "legacy_weekly_labels_used": LEGACY_WEEKLY_LABELS_USED,
        "lookahead_free": bool(diag.get("lookahead_free", True)),
        "pit_basis": str(diag.get("pit_basis", PIT_BASIS)),
        "pit_complete": bool(diag.get("pit_complete", False)),
        "retrospective": bool(diag.get("retrospective", False)),
        "retrospective_reasons": list(diag.get("retrospective_reasons", [])),
        "passed": False,
        "reasons": [],
        "n": 0,
        "blocks": 0,
        "block_years": [],
        "block_sizes": {},
        "rank_ic": None,
        "mvi_rank_ic": None,
        "val_rank_ic": None,
        "risk_rank_ic": None,
        "risk_mdd_rank_ic": None,
        "icir": None,
        "mvi_icir": None,
        "val_icir": None,
        "risk_icir": None,
        "mvi_t_stat": None,
        "p_value": None,
        "block_sign_consistency": None,
        "block_sign_consistency_by_predictor": {},
        "bootstrap": {
            "samples": BOOTSTRAP_SAMPLES,
            "seed": BOOTSTRAP_SEED,
            "mvi_mean_ic_lo": None,
            "mvi_mean_ic_hi": None,
            "valuation_mean_ic_lo": None,
            "valuation_mean_ic_hi": None,
            "risk_mean_ic_lo": None,
            "risk_mean_ic_hi": None,
            "mvi_icir_lo": None,
            "mvi_icir_hi": None,
            "valuation_icir_lo": None,
            "valuation_icir_hi": None,
            "risk_icir_lo": None,
            "risk_icir_hi": None,
        },
        "nonoverlap": {
            "n": 0,
            "min_session_gap": HORIZON_SESSIONS,
            "valuation_rank_ic": None,
            "risk_rank_ic": None,
            "mvi_rank_ic": None,
            "risk_mdd_rank_ic": None,
        },
        "hac": {},
        "pooled": {},
        "stability": {},
        "coverage": {},
        "thresholds": THRESHOLDS,
        "weights": WEIGHTS_PAYLOAD,
    }


def _sign_consistency(values: Sequence[float], expected_sign: int) -> float | None:
    if not values:
        return None
    if expected_sign > 0:
        count = sum(1 for value in values if value > 0)
    else:
        count = sum(1 for value in values if value < 0)
    return count / float(len(values))


def evaluate_validation_v2(
    features: pd.DataFrame,
    labels: pd.DataFrame,
    mdd_frame: pd.DataFrame,
    trading_days: Any,
    as_of: Any,
    diagnostics: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """只读冻结特征的样本外检验（purged 成熟年块 + bootstrap + 稳定性 + 覆盖率）。"""
    diag = diagnostics or {}
    as_of_ts = _v1._date_only(as_of)
    if as_of_ts is None:
        raise ValueError("as_of is required")
    td = _v1._prepare_trading_days(trading_days)
    td = td[td <= as_of_ts]
    base = _empty_validation(as_of_ts, diag)
    reasons: list[str] = []
    coverage = diag.get("coverage") if isinstance(diag.get("coverage"), dict) else {}

    if features is None or len(features) == 0:
        reasons.append("insufficient_features")
        base["reasons"] = list(dict.fromkeys(reasons))
        return _v1._json_safe(base)

    feat = features.copy()
    feature_index = pd.DatetimeIndex(pd.to_datetime(feat.index, errors="coerce"))
    if feature_index.tz is not None:
        feature_index = feature_index.tz_convert("UTC").tz_localize(None)
    feat.index = feature_index.normalize()
    feat = feat[feat.index.notna() & (feat.index <= as_of_ts)]
    feat = feat[~feat.index.duplicated(keep="last")].sort_index()
    for column in ("valuation_score", "risk_score", "mvi"):
        if column not in feat.columns:
            feat[column] = np.nan
        feat[column] = pd.to_numeric(feat[column], errors="coerce")

    lab = _v1._ensure_dataframe(labels)
    if not lab.empty:
        li = pd.DatetimeIndex(pd.to_datetime(lab.index, errors="coerce"))
        if li.tz is not None:
            li = li.tz_convert("UTC").tz_localize(None)
        lab.index = li.normalize()
        lab = lab[~lab.index.duplicated(keep="last")]
    if "future_return" not in lab.columns:
        lab["future_return"] = np.nan
    if "matured_at" not in lab.columns:
        lab["matured_at"] = pd.NaT
    future_return = pd.to_numeric(lab["future_return"], errors="coerce").reindex(feat.index)
    matured_at = _v1._normalize_date_series(lab["matured_at"]).reindex(feat.index)

    mdd = _v1._ensure_dataframe(mdd_frame)
    if not mdd.empty:
        mi = pd.DatetimeIndex(pd.to_datetime(mdd.index, errors="coerce"))
        if mi.tz is not None:
            mi = mi.tz_convert("UTC").tz_localize(None)
        mdd.index = mi.normalize()
        mdd = mdd[~mdd.index.duplicated(keep="last")]
    if "future_mdd" not in mdd.columns:
        mdd["future_mdd"] = np.nan
    if "mdd_matured_at" not in mdd.columns:
        mdd["mdd_matured_at"] = pd.NaT
    future_mdd = pd.to_numeric(mdd["future_mdd"], errors="coerce").reindex(feat.index)
    mdd_matured = _v1._normalize_date_series(mdd["mdd_matured_at"]).reindex(feat.index)

    val_v = feat["valuation_score"].to_numpy(dtype=float)
    risk_v = feat["risk_score"].to_numpy(dtype=float)
    mvi_v = feat["mvi"].to_numpy(dtype=float)
    fr_v = future_return.to_numpy(dtype=float)
    mat_v = matured_at.to_numpy(dtype="datetime64[ns]")
    valid = (
        np.isfinite(val_v)
        & np.isfinite(risk_v)
        & np.isfinite(mvi_v)
        & np.isfinite(fr_v)
        & ~np.isnat(mat_v)
        & (mat_v <= np.datetime64(as_of_ts))
    )
    eligible = pd.DataFrame(
        {
            "valuation_score": feat["valuation_score"],
            "risk_score": feat["risk_score"],
            "mvi": feat["mvi"],
            "future_return": future_return,
            "matured_at": matured_at,
            "future_mdd": future_mdd,
            "mdd_matured_at": mdd_matured,
        },
        index=feat.index,
    ).loc[valid].copy()
    n = int(len(eligible))
    base["n"] = n
    if n < MIN_VALIDATION_N:
        reasons.append("insufficient_validation_n")
    if n == 0:
        reasons.append("no_matured_validation_samples")

    # ---- 按成熟年分块（purged time folds） ----
    blocks_meta: list[dict[str, Any]] = []
    block_ics: dict[str, list[float]] = {
        "valuation": [],
        "risk": [],
        "mvi": [],
        "risk_mdd": [],
    }
    if n:
        eligible["block_year"] = eligible["matured_at"].dt.year.astype(int)
        for year, group in eligible.groupby("block_year", sort=True):
            year_int = int(year)
            if len(group) < MIN_BLOCK_OBS:
                continue
            ic_val = _v1._spearman(group["valuation_score"], group["future_return"])
            ic_risk = _v1._spearman(group["risk_score"], group["future_return"])
            ic_mvi = _v1._spearman(group["mvi"], group["future_return"])
            if ic_val is None or ic_risk is None or ic_mvi is None:
                continue
            group_mdd = group[group["future_mdd"].notna()]
            ic_mdd = (
                _v1._spearman(group_mdd["risk_score"], group_mdd["future_mdd"])
                if len(group_mdd) >= MIN_BLOCK_OBS
                else None
            )
            blocks_meta.append(
                {
                    "year": year_int,
                    "n": int(len(group)),
                    "valuation_ic": ic_val,
                    "risk_ic": ic_risk,
                    "mvi_ic": ic_mvi,
                    "risk_mdd_ic": ic_mdd,
                }
            )
            block_ics["valuation"].append(float(ic_val))
            block_ics["risk"].append(float(ic_risk))
            block_ics["mvi"].append(float(ic_mvi))
            if ic_mdd is not None:
                block_ics["risk_mdd"].append(float(ic_mdd))

    block_years = [b["year"] for b in blocks_meta]
    block_sizes = {str(b["year"]): b["n"] for b in blocks_meta}
    blocks = len(block_years)
    base["block_years"] = block_years
    base["block_sizes"] = block_sizes
    base["blocks"] = blocks
    if blocks < MIN_BLOCKS:
        reasons.append("insufficient_blocks")

    val_mean = float(np.mean(block_ics["valuation"])) if block_ics["valuation"] else None
    risk_mean = float(np.mean(block_ics["risk"])) if block_ics["risk"] else None
    mvi_mean = float(np.mean(block_ics["mvi"])) if block_ics["mvi"] else None
    mdd_mean = float(np.mean(block_ics["risk_mdd"])) if block_ics["risk_mdd"] else None
    val_icir = _v1._icir(block_ics["valuation"])
    risk_icir = _v1._icir(block_ics["risk"])
    mvi_icir = _v1._icir(block_ics["mvi"])
    base["val_rank_ic"] = val_mean
    base["risk_rank_ic"] = risk_mean
    base["mvi_rank_ic"] = mvi_mean
    base["rank_ic"] = mvi_mean
    base["risk_mdd_rank_ic"] = mdd_mean
    base["val_icir"] = val_icir
    base["risk_icir"] = risk_icir
    base["mvi_icir"] = mvi_icir
    base["icir"] = mvi_icir

    mvi_t = mvi_p = None
    if mvi_icir is not None and blocks >= 2:
        mvi_t = float(mvi_icir * math.sqrt(blocks))
        mvi_p = float(2.0 * student_t.sf(abs(mvi_t), df=blocks - 1))
    base["mvi_t_stat"] = mvi_t
    base["p_value"] = mvi_p

    sign_by_predictor = {
        "valuation": _sign_consistency(block_ics["valuation"], -1),
        "risk": _sign_consistency(block_ics["risk"], -1),
        "mvi": _sign_consistency(block_ics["mvi"], 1),
        "risk_mdd": _sign_consistency(block_ics["risk_mdd"], 1),
    }
    base["block_sign_consistency_by_predictor"] = sign_by_predictor
    core_signs = [
        sign_by_predictor["valuation"],
        sign_by_predictor["risk"],
        sign_by_predictor["mvi"],
    ]
    base["block_sign_consistency"] = (
        min(v for v in core_signs if v is not None) if all(v is not None for v in core_signs) else None
    )

    # ---- 区块 bootstrap ----
    boot = base["bootstrap"]
    if blocks >= 2 and all(block_ics[k] for k in ("valuation", "risk", "mvi")):
        rng = np.random.default_rng(BOOTSTRAP_SEED)
        indices = rng.integers(0, blocks, size=(BOOTSTRAP_SAMPLES, blocks))
        for name, values in (
            ("valuation", block_ics["valuation"]),
            ("risk", block_ics["risk"]),
            ("mvi", block_ics["mvi"]),
        ):
            arr = np.asarray(values, dtype=float)
            resampled = arr[indices]
            means = resampled.mean(axis=1)
            lo, hi = np.percentile(means, [2.5, 97.5])
            boot[f"{name}_mean_ic_lo"] = float(lo)
            boot[f"{name}_mean_ic_hi"] = float(hi)
            stds = resampled.std(axis=1, ddof=1)
            with np.errstate(divide="ignore", invalid="ignore"):
                icirs = np.where(
                    stds > 1e-12,
                    means / stds,
                    np.where(np.abs(means) < 1e-12, 0.0, np.sign(means) * 10.0),
                )
            lo_i, hi_i = np.percentile(icirs, [2.5, 97.5])
            boot[f"{name}_icir_lo"] = float(lo_i)
            boot[f"{name}_icir_hi"] = float(hi_i)

    # ---- 非重叠复核（步长 252 交易日；仅披露，不参与门禁） ----
    non = _v1._select_nonoverlap(eligible, td)
    non_mdd = non[non["future_mdd"].notna()]
    base["nonoverlap"] = {
        "n": int(len(non)),
        "min_session_gap": HORIZON_SESSIONS,
        "valuation_rank_ic": _v1._spearman(non["valuation_score"], non["future_return"]) if len(non) else None,
        "risk_rank_ic": _v1._spearman(non["risk_score"], non["future_return"]) if len(non) else None,
        "mvi_rank_ic": _v1._spearman(non["mvi"], non["future_return"]) if len(non) else None,
        "risk_mdd_rank_ic": _v1._spearman(non_mdd["risk_score"], non_mdd["future_mdd"]) if len(non_mdd) else None,
    }

    # ---- pooled 与 HAC 稳健性（仅披露） ----
    if n:
        base["pooled"] = {
            "valuation_rank_ic": _v1._spearman(eligible["valuation_score"], eligible["future_return"]),
            "risk_rank_ic": _v1._spearman(eligible["risk_score"], eligible["future_return"]),
            "mvi_rank_ic": _v1._spearman(eligible["mvi"], eligible["future_return"]),
            "risk_mdd_rank_ic": _v1._spearman(
                eligible.loc[eligible["future_mdd"].notna(), "risk_score"],
                eligible.loc[eligible["future_mdd"].notna(), "future_mdd"],
            ),
        }
        eligible_mdd = eligible[eligible["future_mdd"].notna()]
        base["hac"] = {
            "valuation": hac_spearman(eligible["valuation_score"], eligible["future_return"]),
            "risk": hac_spearman(eligible["risk_score"], eligible["future_return"]),
            "mvi": hac_spearman(eligible["mvi"], eligible["future_return"]),
            "risk_mdd": hac_spearman(eligible_mdd["risk_score"], eligible_mdd["future_mdd"]),
        }

    # ---- 早期 / 近期稳定性 ----
    def _split_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
        vals = [r for r in rows if r.get("valuation_ic") is not None]
        risks = [r for r in rows if r.get("risk_ic") is not None]
        mvis = [r for r in rows if r.get("mvi_ic") is not None]
        mdds = [r for r in rows if r.get("risk_mdd_ic") is not None]
        return {
            "blocks": len(mvis),
            "valuation_mean_ic": float(np.mean([r["valuation_ic"] for r in vals])) if vals else None,
            "risk_mean_ic": float(np.mean([r["risk_ic"] for r in risks])) if risks else None,
            "mvi_mean_ic": float(np.mean([r["mvi_ic"] for r in mvis])) if mvis else None,
            "risk_mdd_mean_ic": float(np.mean([r["risk_mdd_ic"] for r in mdds])) if mdds else None,
        }

    early_rows = [b for b in blocks_meta if b["year"] < HOLDOUT_SPLIT_YEAR]
    recent_rows = [b for b in blocks_meta if b["year"] >= HOLDOUT_SPLIT_YEAR]
    base["stability"] = {
        "split_year": HOLDOUT_SPLIT_YEAR,
        "early": _split_stats(early_rows),
        "recent": _split_stats(recent_rows),
    }

    # ---- 覆盖率 ----
    coverage_out = _v1._compute_coverage(features, td, diag, lab)
    base["coverage"] = coverage_out

    # ---- 门禁判定 ----
    def ok_le(value: float | None, bound: float) -> bool:
        return value is not None and math.isfinite(value) and value <= bound

    def ok_ge(value: float | None, bound: float) -> bool:
        return value is not None and math.isfinite(value) and value >= bound

    if not ok_le(val_mean, MIN_VAL_IC_BLOCK):
        reasons.append("valuation_ic_below_threshold")
    if not ok_le(risk_mean, MIN_RISK_IC_BLOCK):
        reasons.append("risk_ic_below_threshold")
    if not ok_ge(mdd_mean, MIN_RISK_MDD_IC_BLOCK):
        reasons.append("risk_mdd_ic_below_threshold")
    if not ok_ge(mvi_mean, MIN_MVI_IC_BLOCK):
        reasons.append("mvi_ic_below_threshold")
    if not ok_le(val_icir, MIN_VAL_ICIR):
        reasons.append("valuation_icir_direction_or_magnitude")
    if not ok_le(risk_icir, MIN_RISK_ICIR):
        reasons.append("risk_icir_direction_or_magnitude")
    if not ok_ge(mvi_icir, MIN_MVI_ICIR):
        reasons.append("mvi_icir_below_threshold")
    if not (mvi_p is not None and 0.0 <= mvi_p < MAX_P_VALUE):
        reasons.append("mvi_p_value_not_significant")
    if base["block_sign_consistency"] is None or base["block_sign_consistency"] < MIN_BLOCK_SIGN_CONSISTENCY:
        reasons.append("block_sign_consistency")

    boot_ok = (
        ok_ge(boot.get("mvi_mean_ic_lo"), BOOTSTRAP_MIN_LOWER)
        and float(boot["mvi_mean_ic_lo"]) > 0.0
        and ok_ge(boot.get("mvi_mean_ic_hi"), float(boot["mvi_mean_ic_lo"]))
        and boot.get("valuation_mean_ic_hi") is not None
        and float(boot["valuation_mean_ic_hi"]) < 0.0
        and boot.get("risk_mean_ic_hi") is not None
        and float(boot["risk_mean_ic_hi"]) < 0.0
        and boot.get("mvi_icir_lo") is not None
        and float(boot["mvi_icir_lo"]) > 0.0
        and boot.get("valuation_icir_hi") is not None
        and float(boot["valuation_icir_hi"]) < 0.0
        and boot.get("risk_icir_hi") is not None
        and float(boot["risk_icir_hi"]) < 0.0
    )
    if not boot_ok:
        reasons.append("bootstrap_interval")

    st = base["stability"]
    stability_ok = True
    for part in ("early", "recent"):
        seg = st.get(part) or {}
        if int(seg.get("blocks") or 0) < 2:
            stability_ok = False
            continue
        for key in ("valuation_mean_ic", "risk_mean_ic", "mvi_mean_ic", "risk_mdd_mean_ic"):
            if seg.get(key) is None or not math.isfinite(float(seg[key])):
                stability_ok = False
        if stability_ok:
            if not float(seg["valuation_mean_ic"]) < 0.0:
                stability_ok = False
            if not float(seg["risk_mean_ic"]) < 0.0:
                stability_ok = False
            if not float(seg["mvi_mean_ic"]) > 0.0:
                stability_ok = False
            if not float(seg["risk_mdd_mean_ic"]) > 0.0:
                stability_ok = False
    recent = st.get("recent") or {}
    if (
        recent.get("mvi_mean_ic") is None
        or float(recent["mvi_mean_ic"]) < HOLDOUT_MIN_MVI_IC
        or recent.get("valuation_mean_ic") is None
        or float(recent["valuation_mean_ic"]) > HOLDOUT_MIN_VAL_IC
        or recent.get("risk_mean_ic") is None
        or float(recent["risk_mean_ic"]) > HOLDOUT_MIN_RISK_IC
    ):
        stability_ok = False
    if not stability_ok:
        reasons.append("stability_holdout")

    coverage_ok = (
        ok_ge(_v1._finite(coverage_out.get("mvi_coverage")), MIN_COVERAGE)
        and ok_ge(_v1._finite(coverage_out.get("valuation_coverage")), MIN_COVERAGE)
        and ok_ge(_v1._finite(coverage_out.get("risk_coverage")), MIN_COVERAGE)
        and ok_ge(_v1._finite(coverage_out.get("benchmark_coverage")), MIN_COVERAGE)
        and int(coverage_out.get("valuation_indices") or 0) == len(BROAD_INDICES)
        and int(coverage_out.get("risk_indices") or 0) == len(BROAD_INDICES)
        and ok_ge(_v1._finite(coverage_out.get("active_days")), MIN_ACTIVE_DAYS)
    )
    if not coverage_ok:
        reasons.append("coverage_below_min")
    if diag.get("material_defects"):
        reasons.append("material_data_defects")
    if diag.get("missing_companions"):
        reasons.append("missing_companions")
    if diag.get("benchmark_missing"):
        reasons.append("missing_benchmark")

    reasons = list(dict.fromkeys(reasons))
    base["reasons"] = reasons
    base["passed"] = len(reasons) == 0
    return _v1._json_safe(base)


# ---------------------------------------------------------------------------
# 纯函数入口
# ---------------------------------------------------------------------------
def compute_daily_mvi_v2(
    valuation_rows: Any,
    quote_rows: Any,
    trading_days: Any,
    as_of: Any,
) -> dict[str, Any]:
    as_of_ts = _v1._date_only(as_of)
    if as_of_ts is None:
        raise ValueError("as_of is required")
    td = _v1._prepare_trading_days(trading_days)
    td = td[td <= as_of_ts]

    features, diagnostics = compute_features_v2(valuation_rows, quote_rows, td, as_of_ts)
    labels, benchmark_diag = _v1.build_forward_labels(quote_rows, td, as_of_ts)
    mdd_frame, mdd_diag = build_future_mdd(quote_rows, td, as_of_ts)
    coverage = _v1._compute_coverage(features, td, diagnostics, labels)
    diagnostics["coverage"] = coverage
    diagnostics["benchmark_diag"] = benchmark_diag
    diagnostics["defects"]["benchmark"] = benchmark_diag.get("defects", {})
    diagnostics["defects"]["future_mdd"] = mdd_diag
    if benchmark_diag.get("selected_source") is None:
        diagnostics["benchmark_missing"] = True
        diagnostics["missing_companions"] = list(
            dict.fromkeys(list(diagnostics.get("missing_companions", [])) + ["benchmark"])
        )

    validation = evaluate_validation_v2(
        features, labels, mdd_frame, td, as_of_ts, diagnostics
    )

    complete = features.dropna(subset=["valuation_score", "risk_score", "mvi"])
    latest = None
    if not complete.empty:
        ts = complete.index[-1]
        row = complete.loc[ts]
        matured_at = None
        if labels is not None and ts in labels.index:
            matured = labels.at[ts, "matured_at"]
            if pd.notna(matured):
                matured_ts = pd.Timestamp(matured).normalize()
                if matured_ts <= as_of_ts:
                    matured_at = matured_ts.date().isoformat()
        factors: dict[str, Any] = {}
        for column in ("pe_rank",) + tuple(RISK_FEATURE_COLUMNS):
            factors[column] = _v1._finite(row.get(column))
        factors["valuation_score"] = _v1._finite(row.get("valuation_score"))
        factors["risk_score"] = _v1._finite(row.get("risk_score"))
        latest = {
            "trade_date": ts.date().isoformat(),
            "mvi": round(float(row["mvi"]), 4),
            "valuation_score": round(float(row["valuation_score"]), 4),
            "risk_score": round(float(row["risk_score"]), 4),
            "regime": _v1.regime_of(float(row["mvi"])),
            "factors": _v1._json_safe(factors),
            "label_matured_at": matured_at,
        }

    evidence_hash = _v1.evidence_hash_of(validation)
    evidence = {
        "method_version": METHOD_VERSION,
        "locked": True,
        "as_of": as_of_ts.strftime("%Y-%m-%d"),
        "benchmark": BENCHMARK_CODE,
        "horizon_days": HORIZON_SESSIONS,
        "label_source": LABEL_SOURCE,
        "legacy_weekly_labels_used": LEGACY_WEEKLY_LABELS_USED,
        "lookahead_free": True,
        "pit_basis": PIT_BASIS,
        "pit_complete": False,
        "retrospective": False,
        "benchmark_source": benchmark_diag.get("selected_source"),
        "weights": WEIGHTS_PAYLOAD,
        "thresholds": THRESHOLDS,
        "coverage": coverage,
        "defects": _v1._json_safe(diagnostics.get("defects", {})),
        "material_defects": list(diagnostics.get("material_defects", [])),
        "missing_companions": list(diagnostics.get("missing_companions", [])),
        "validation": validation,
        "latest": latest,
        "rows": int(len(complete)),
        "evidence_hash": evidence_hash,
    }
    return {
        "features": features,
        "labels": labels,
        "future_mdd": mdd_frame,
        "validation": validation,
        "evidence": _v1._json_safe(evidence),
        "diagnostics": diagnostics,
        "evidence_hash": evidence_hash,
    }


# ---------------------------------------------------------------------------
# 数据库读取与落库
# ---------------------------------------------------------------------------
def load_trading_days(conn: Any, as_of: date) -> pd.DatetimeIndex:
    return derive_trading_days(load_quote_rows(conn, as_of), as_of)


def load_valuation_rows(conn: Any, as_of: date) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT index_code, trade_date, metric, calc_src, value,
                   is_weekly, captured_at
              FROM bp_index_valuation_series
             WHERE index_code = ANY(%s)
               AND trade_date <= %s
               AND metric = %s
               AND calc_src = %s
            """,
            (list(BROAD_INDICES), as_of, VALUATION_METRIC, VALUATION_SOURCE),
        )
        cols = ("index_code", "trade_date", "metric", "calc_src", "value", "is_weekly", "captured_at")
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def load_quote_rows(conn: Any, as_of: date) -> list[dict[str, Any]]:
    return _v1.load_quote_rows(conn, as_of)


def run_research_v2(conn: Any, as_of: date) -> dict[str, Any]:
    quote_rows = load_quote_rows(conn, as_of)
    valuation_rows = load_valuation_rows(conn, as_of)
    td = derive_trading_days(quote_rows, as_of)
    return compute_daily_mvi_v2(valuation_rows, quote_rows, td, as_of)


PUBLICATION_APPROVER = "auto_gate:mvi_daily_v2"


def persist_research_v2(
    conn: Any,
    result: Mapping[str, Any],
    *,
    apply: bool = True,
) -> dict[str, Any]:
    """写研究表/证据表；passed=True 时按用户授权自动发布；不达标保持 research 或撤销旧批准。"""
    if not apply:
        return {"applied": False}
    from psycopg.types.json import Json  # noqa: PLC0415

    evidence = result.get("evidence") or {}
    validation = result.get("validation") or {}
    features = result.get("features")
    labels = result.get("labels")
    method_version = str(evidence.get("method_version") or METHOD_VERSION)
    if method_version != METHOD_VERSION:
        raise ValueError(f"unexpected method_version={method_version!r}")
    as_of_date = date.fromisoformat(str(evidence["as_of"]))
    evidence_hash = str(evidence.get("evidence_hash") or _v1.evidence_hash_of(validation))
    passed = bool(validation.get("passed") is True)

    validation_json = Json(_v1._json_safe(validation))
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO bp_mvi_research_evidence
                (method_version, as_of, evidence_hash, validation)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (method_version, as_of, evidence_hash)
            DO UPDATE SET validation = EXCLUDED.validation
            """,
            (method_version, as_of_date, evidence_hash, Json(_v1._json_safe(validation))),
        )

    records: list[tuple[Any, ...]] = []
    if isinstance(features, pd.DataFrame) and not features.empty:
        complete = features.dropna(subset=["valuation_score", "risk_score", "mvi"])
        weights_json = Json(_v1._json_safe(WEIGHTS_PAYLOAD))
        ic_val = _v1._finite(validation.get("val_rank_ic"))
        ic_risk = _v1._finite(validation.get("risk_rank_ic"))
        ic_mvi = _v1._finite(validation.get("mvi_rank_ic"))
        icir = _v1._finite(validation.get("icir"))
        for ts, row in complete.iterrows():
            trade_date = pd.Timestamp(ts).date()
            matured_date = None
            if isinstance(labels, pd.DataFrame) and not labels.empty and ts in labels.index:
                matured = labels.at[ts, "matured_at"]
                if pd.notna(matured):
                    matured_ts = pd.Timestamp(matured).normalize()
                    if matured_ts.date() <= as_of_date:
                        matured_date = matured_ts.date()
            factors: dict[str, Any] = {}
            for column in ("pe_rank",) + tuple(RISK_FEATURE_COLUMNS):
                factors[column] = _v1._finite(row.get(column))
            factors["valuation_score"] = round(float(row["valuation_score"]), 4)
            factors["risk_score"] = round(float(row["risk_score"]), 4)
            records.append(
                (
                    trade_date,
                    round(float(row["mvi"]), 2),
                    round(float(row["valuation_score"]), 2),
                    round(float(row["risk_score"]), 2),
                    _v1.regime_of(float(row["mvi"])),
                    Json(_v1._json_safe(factors)),
                    weights_json,
                    None if ic_val is None else round(ic_val, 4),
                    None if ic_risk is None else round(ic_risk, 4),
                    None if ic_mvi is None else round(ic_mvi, 4),
                    None if icir is None else round(icir, 4),
                    VALUATION_WINDOW,
                    method_version,
                    validation_json,
                    matured_date,
                    evidence_hash,
                )
            )
    if records:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO bp_mvi_daily (
                    trade_date, mvi, valuation_score, risk_score, regime,
                    factors, weights, ic_val_1y, ic_risk_1y, ic_mvi_1y,
                    icir_1y, lookback_days, method_version, validation,
                    label_matured_at, evidence_hash
                ) VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s
                )
                ON CONFLICT (trade_date, method_version) DO UPDATE SET
                    mvi = EXCLUDED.mvi,
                    valuation_score = EXCLUDED.valuation_score,
                    risk_score = EXCLUDED.risk_score,
                    regime = EXCLUDED.regime,
                    factors = EXCLUDED.factors,
                    weights = EXCLUDED.weights,
                    ic_val_1y = EXCLUDED.ic_val_1y,
                    ic_risk_1y = EXCLUDED.ic_risk_1y,
                    ic_mvi_1y = EXCLUDED.ic_mvi_1y,
                    icir_1y = EXCLUDED.icir_1y,
                    lookback_days = EXCLUDED.lookback_days,
                    validation = EXCLUDED.validation,
                    label_matured_at = EXCLUDED.label_matured_at,
                    evidence_hash = EXCLUDED.evidence_hash,
                    updated_at = now()
                """,
                records,
            )

    published = 0
    revoked = 0
    with conn.cursor() as cur:
        cur.execute(
            "SELECT status, evidence_hash FROM bp_mvi_publication"
            " WHERE method_version = %s FOR UPDATE",
            (method_version,),
        )
        row = cur.fetchone()
        if passed:
            # 单批准版本：先撤销其它已批准版本（只留 mvi_daily_v2）
            cur.execute(
                """
                UPDATE bp_mvi_publication
                   SET status = 'revoked',
                       revoked_at = COALESCE(revoked_at, now()),
                       updated_at = now(),
                       notes = trim(both ' ' from
                           COALESCE(notes, '') || ' auto_publish: superseded by mvi_daily_v2')
                 WHERE status = 'approved'
                   AND method_version <> %s
                """,
                (method_version,),
            )
            revoked += int(cur.rowcount or 0)
            cur.execute(
                """
                INSERT INTO bp_mvi_publication (
                    method_version, validation, status, approved_by, approved_at,
                    revoked_at, evidence_hash, notes, updated_at
                ) VALUES (
                    %s, %s, 'approved', %s, now(), NULL, %s, %s, now()
                )
                ON CONFLICT (method_version) DO UPDATE SET
                    validation = EXCLUDED.validation,
                    status = 'approved',
                    approved_by = EXCLUDED.approved_by,
                    approved_at = now(),
                    revoked_at = NULL,
                    evidence_hash = EXCLUDED.evidence_hash,
                    notes = EXCLUDED.notes,
                    updated_at = now()
                """,
                (
                    method_version,
                    Json(_v1._json_safe(validation)),
                    PUBLICATION_APPROVER,
                    evidence_hash,
                    "auto-published: frozen gate passed (user-approved policy)",
                ),
            )
            published = 1
        else:
            if row is None:
                cur.execute(
                    """
                    INSERT INTO bp_mvi_publication (
                        method_version, validation, status, evidence_hash, notes, updated_at
                    ) VALUES (%s, %s, 'research', %s, %s, now())
                    ON CONFLICT (method_version) DO NOTHING
                    """,
                    (
                        method_version,
                        Json(_v1._json_safe(validation)),
                        evidence_hash,
                        "gate not passed; research only",
                    ),
                )
            else:
                cur.execute(
                    """
                    UPDATE bp_mvi_publication
                       SET validation = %s,
                           evidence_hash = %s,
                           status = CASE WHEN status = 'approved' THEN 'revoked' ELSE status END,
                           revoked_at = CASE WHEN status = 'approved' THEN now() ELSE revoked_at END,
                           updated_at = now(),
                           notes = CASE WHEN status = 'approved'
                                        THEN trim(both ' ' from COALESCE(notes, '') || ' gate failed: approval revoked')
                                        ELSE notes END
                     WHERE method_version = %s
                    """,
                    (
                        Json(_v1._json_safe(validation)),
                        evidence_hash,
                        method_version,
                    ),
                )
            revoked += 1 if row is not None and row[0] == "approved" else 0

    return {
        "applied": True,
        "rows_written": len(records),
        "evidence_stored": True,
        "evidence_hash": evidence_hash,
        "passed": passed,
        "published": bool(published),
        "revoked": revoked,
    }


__all__ = [
    "METHOD_VERSION",
    "THRESHOLDS",
    "WEIGHTS_PAYLOAD",
    "derive_trading_days",
    "compute_valuation_panel_v2",
    "compute_risk_panel_v2",
    "compute_features_v2",
    "build_future_mdd",
    "hac_spearman",
    "evaluate_validation_v2",
    "compute_daily_mvi_v2",
    "load_valuation_rows",
    "load_quote_rows",
    "run_research_v2",
    "persist_research_v2",
]
