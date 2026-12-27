# -*- coding: utf-8 -*-
"""日频 MVI 研究模块（锁定版本 ``mvi_daily_v1``）。

中文口径说明
------------
1. 估值分（0=便宜，100=昂贵）：
   固定 000016 / 000300 / 000905 / 000852 四个宽基等权；每个指数只选一个
   ``bp_index_valuation_series.calc_src``（或同源的 ``bp_index_valuation_daily``
   主口径），绝不按日期混源。PE/PB 取正向滚动分位，股息率/ERP 取反向滚动分位，
   窗口为最近 756 个交易日、最少 252 个有效交易日；排名使用平均秩处理并列，
   输出 0-100 分位。四个指数、四个因子全部齐全才生成估值分，缺失不补零。
2. 风险分（0=安全，100=危险）：
   四个宽基等权收益构造市场组合，计算 20/60 日已实现波动率、252 日历史
   VaR95 损失幅度、252 日回撤幅度；各指标在最近 756 交易日、最少 252 个有效
   交易日上取滚动分位，再等权合成。缺失不插补。
3. 机会 MVI（高分更好）：
   ``MVI = 0.70 * (100 - valuation_score) + 0.30 * (100 - risk_score)``。
4. 未来标签：
   固定使用 000985（中证全指）bfq 收盘，在真实交易日历上向后第 252 个有效
   交易日收益；旧周频标签表不参与本模块。特征与标签严格分离，未来价格/标签
   变化不影响当日及历史特征。
5. 样本外检验：
   - 按标签成熟年份分块（purged time folds，成熟年份互不重叠）；
   - 估值方向为负、风险方向为负、MVI 方向为正；
   - 同时要求绝对 IC、分块 ICIR、分块符号一致性、区块 bootstrap 区间、
     非重叠独立样本复核、覆盖率、最少 4 个成熟年块；
   - 历史 PIT 不完整（captured_at 晚于交易日、缺失 captured_at、使用周频
     估值等）标记 retrospective，自动门禁永不通过；
   - 没有拟合/调参步骤，阈值全部硬编码并写入证据，避免测试集校准与事后优化。
6. 发布边界：
   本模块只生成后台研究证据；写入 ``bp_mvi_daily`` 与
   ``bp_mvi_research_evidence``，绝不自行审批。公开读取只走
   ``bp_mvi_published``，其已校验严格布尔、审批人/时间、无撤销、证据哈希与
   日表一致、数值有限、基准/期限/最低阈值；旧周频分数永不兜底。
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime
from typing import Any, Mapping

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

# ---------------------------------------------------------------------------
# 固定方法版本与注册阈值（硬编码，禁止运行时覆盖）
# ---------------------------------------------------------------------------

METHOD_VERSION = "mvi_daily_v1"
BROAD_INDICES = ("000016", "000300", "000905", "000852")
BENCHMARK_CODE = "000985"
HORIZON_SESSIONS = 252

VALUATION_WINDOW = 756
VALUATION_MIN_PERIODS = 252
RISK_RANK_WINDOW = 756
RISK_RANK_MIN_PERIODS = 252
VOL_SHORT = 20
VOL_LONG = 60
VAR_WINDOW = 252
DRAWDOWN_WINDOW = 252

VALUATION_WEIGHTS: dict[str, float] = {
    "pe_ttm": 0.35,
    "pb": 0.35,
    "dividend_yield_ttm": 0.15,
    "erp": 0.15,
}
RISK_WEIGHTS: dict[str, float] = {
    "vol20": 0.25,
    "vol60": 0.25,
    "var95": 0.25,
    "drawdown": 0.25,
}
MVI_VALUATION_WEIGHT = 0.70
MVI_RISK_WEIGHT = 0.30

VALUATION_METRICS = tuple(VALUATION_WEIGHTS.keys())
VALUATION_FEATURE_COLUMNS = (
    "pe_rank",
    "pb_rank",
    "dividend_rank_inv",
    "erp_rank_inv",
)
RISK_FEATURE_COLUMNS = (
    "vol20_rank",
    "vol60_rank",
    "var95_rank",
    "drawdown_rank",
)

# 行情来源固定优先级；明确排除被污染的 cn_index_xueqiu。
QUOTE_SOURCE_PRIORITY = (
    "csindex_perf",
    "cn_index_sina",
    "cn_index_tx",
    "cn_index_em",
)
# 估值来源固定优先级；排除 cn_index_xueqiu，且每个指数只选一个来源。
VALUATION_SOURCE_PRIORITY = (
    "csindex_value",
    "csindex_perf",
    "cni_index",
    "cn_index_em",
    "cn_index_sina",
    "cn_index_tx",
    "pingan_index",
)
EXCLUDED_SOURCES = frozenset({"cn_index_xueqiu"})

LABEL_SOURCE = "bp_index_quote_daily:000985:bfq:+252_trading_sessions"
LEGACY_WEEKLY_LABELS_USED = False

# 自动门禁阈值：与 ddl/96_mvi_evidence.sql 中 bp_mvi_published 最低边界保持同步。
MIN_VALIDATION_N = 252
MIN_BLOCKS = 4
MIN_BLOCK_OBS = 20
MIN_IC_ABS = 0.05
MIN_ICIR_ABS = 0.15
MIN_BLOCK_SIGN_CONSISTENCY = 0.75
BOOTSTRAP_SAMPLES = 500
BOOTSTRAP_SEED = 20260101
MIN_BOOTSTRAP_IC_LOWER = 0.0
MIN_NONOVERLAP_N = 4
MIN_NONOVERLAP_IC_ABS = 0.02
MIN_COVERAGE = 0.80
MIN_ACTIVE_DAYS = 252

THRESHOLDS: dict[str, Any] = {
    "min_validation_n": MIN_VALIDATION_N,
    "min_blocks": MIN_BLOCKS,
    "min_block_obs": MIN_BLOCK_OBS,
    "min_rank_ic_abs": MIN_IC_ABS,
    "min_icir_abs": MIN_ICIR_ABS,
    "min_block_sign_consistency": MIN_BLOCK_SIGN_CONSISTENCY,
    "bootstrap_samples": BOOTSTRAP_SAMPLES,
    "bootstrap_seed": BOOTSTRAP_SEED,
    "min_bootstrap_ic_lower": MIN_BOOTSTRAP_IC_LOWER,
    "min_nonoverlap_n": MIN_NONOVERLAP_N,
    "min_nonoverlap_ic_abs": MIN_NONOVERLAP_IC_ABS,
    "min_coverage": MIN_COVERAGE,
    "min_active_days": MIN_ACTIVE_DAYS,
    "horizon_days": HORIZON_SESSIONS,
    "valuation_window_sessions": VALUATION_WINDOW,
    "valuation_min_sessions": VALUATION_MIN_PERIODS,
    "risk_rank_window_sessions": RISK_RANK_WINDOW,
    "risk_rank_min_sessions": RISK_RANK_MIN_PERIODS,
}

WEIGHTS_PAYLOAD: dict[str, Any] = {
    "valuation": VALUATION_WEIGHTS,
    "risk": RISK_WEIGHTS,
    "index_equal_weight": 1.0 / len(BROAD_INDICES),
    "mvi": {
        "valuation": MVI_VALUATION_WEIGHT,
        "risk": MVI_RISK_WEIGHT,
    },
}


# ---------------------------------------------------------------------------
# 基础清洗与序列工具
# ---------------------------------------------------------------------------


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _json_safe(value: Any) -> Any:
    if value is None or value is pd.NaT:
        return None
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (pd.Timestamp, datetime, date, np.datetime64)):
        try:
            ts = pd.Timestamp(value)
            return None if pd.isna(ts) else ts.isoformat()
        except (TypeError, ValueError):
            return None
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (int, bool, str)):
        return value
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return number if math.isfinite(number) else None


def _date_only(value: Any) -> pd.Timestamp | None:
    if value is None:
        return None
    try:
        ts = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(ts):
        return None
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return ts.normalize()


def _prepare_trading_days(values: Any) -> pd.DatetimeIndex:
    if values is None:
        return pd.DatetimeIndex([])
    if isinstance(values, pd.DatetimeIndex):
        series = pd.Series(values)
    elif isinstance(values, pd.Series):
        series = values.copy()
    else:
        vals = list(values)
        if not vals:
            return pd.DatetimeIndex([])
        series = pd.Series(vals)
    series = pd.to_datetime(series, errors="coerce")
    if series.dt.tz is not None:
        series = series.dt.tz_convert("UTC").dt.tz_localize(None)
    series = series.dt.normalize().dropna().drop_duplicates().sort_values()
    return pd.DatetimeIndex(series)


def _normalize_datetime_series(values: Any) -> pd.Series:
    series = values.copy() if isinstance(values, pd.Series) else pd.Series(values)
    series = pd.to_datetime(series, errors="coerce")
    if series.dt.tz is not None:
        series = series.dt.tz_convert("UTC").dt.tz_localize(None)
    return series


def _normalize_date_series(values: Any) -> pd.Series:
    series = _normalize_datetime_series(values)
    return series.dt.normalize()


def _ensure_dataframe(rows: Any) -> pd.DataFrame:
    if rows is None:
        return pd.DataFrame()
    if isinstance(rows, pd.DataFrame):
        return rows.copy()
    if isinstance(rows, (list, tuple)):
        if not rows:
            return pd.DataFrame()
        return pd.DataFrame(rows)
    try:
        return pd.DataFrame(rows)
    except (TypeError, ValueError):
        return pd.DataFrame()


def trailing_centile(
    series: pd.Series,
    window: int = VALUATION_WINDOW,
    min_periods: int = VALUATION_MIN_PERIODS,
) -> pd.Series:
    """最近 ``window`` 个交易日的稳健滚动分位（0-100，平均秩处理并列）。

    - 当前值为缺失 → 输出 NaN，不伪造；
    - 窗口内有效样本 < ``min_periods`` → 输出 NaN；
    - 并列值使用平均秩，再线性映射到 0-100。
    """
    s = pd.to_numeric(series, errors="coerce").astype(float)
    if s.empty:
        return s.copy()
    s = s[~s.index.duplicated(keep="last")].sort_index()
    values = s.to_numpy(dtype=float)
    out = np.full(len(values), np.nan, dtype=float)
    for index in range(len(values)):
        current = values[index]
        if not np.isfinite(current):
            continue
        start = max(0, index - window + 1)
        window_values = values[start : index + 1]
        valid_values = window_values[np.isfinite(window_values)]
        if len(valid_values) < min_periods:
            continue
        less = int(np.sum(valid_values < current))
        equal = int(np.sum(valid_values == current))
        count = len(valid_values)
        avg_rank = less + (equal + 1.0) / 2.0
        out[index] = (
            (avg_rank - 1.0) / (count - 1.0) * 100.0 if count > 1 else 50.0
        )
    return pd.Series(out, index=s.index)


# ---------------------------------------------------------------------------
# 来源选择：固定优先级、绝不按日期混源
# ---------------------------------------------------------------------------


def _quote_diag() -> dict[str, Any]:
    return {
        "selected_source": None,
        "source_fallback": False,
        "rows": 0,
        "first_date": None,
        "last_date": None,
        "excluded_xueqiu_rows": 0,
        "non_bfq_rows": 0,
        "nonpositive_close_rows": 0,
        "non_trading_rows": 0,
        "duplicate_conflict_dates": 0,
        "defects": {},
        "material_defects": [],
    }


def select_quote_series(
    rows: Any,
    symbol: str,
    trading_days: Any,
    as_of: Any,
) -> tuple[pd.Series, dict[str, Any]]:
    """按固定优先级为单个标的选一个行情来源，绝不跨源拼接。

    优先级：csindex_perf(bfq) → cn_index_sina → cn_index_tx → cn_index_em。
    排除 cn_index_xueqiu、非 bfq、非正收盘、非真实交易日。
    """
    td = _prepare_trading_days(trading_days)
    as_of_ts = _date_only(as_of)
    if as_of_ts is not None:
        td = td[td <= as_of_ts]
    diag = _quote_diag()
    empty = pd.Series(np.nan, index=td, dtype=float)
    df = _ensure_dataframe(rows)
    if df.empty or td.empty:
        return empty, diag
    required = {"symbol", "trade_date", "source", "adjust", "close"}
    if not required.issubset(df.columns):
        return empty, diag

    df = df.copy()
    df["symbol"] = df["symbol"].astype(str)
    df = df[df["symbol"] == str(symbol)].copy()
    if df.empty:
        return empty, diag

    df["trade_date"] = _normalize_date_series(df["trade_date"])
    df = df[df["trade_date"].notna() & (df["trade_date"] <= as_of_ts)].copy()
    if df.empty:
        return empty, diag

    df["source"] = df["source"].astype(str)
    df["adjust"] = df["adjust"].astype(str).str.lower()
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    if "updated_at" in df.columns:
        df["_updated_at"] = _normalize_datetime_series(df["updated_at"])
    else:
        df["_updated_at"] = pd.NaT

    diag["non_bfq_rows"] = int((df["adjust"] != "bfq").sum())
    df = df[df["adjust"] == "bfq"].copy()

    diag["excluded_xueqiu_rows"] = int(df["source"].isin(EXCLUDED_SOURCES).sum())
    df = df[df["source"].isin(QUOTE_SOURCE_PRIORITY)].copy()

    close_values = df["close"].to_numpy(dtype=float)
    valid_close = np.isfinite(close_values) & (close_values > 0)
    diag["nonpositive_close_rows"] = int((~valid_close).sum())
    df = df.iloc[np.where(valid_close)[0]].copy()
    if df.empty:
        return empty, diag

    in_calendar = df["trade_date"].isin(td)
    diag["non_trading_rows"] = int((~in_calendar).sum())
    df = df.loc[in_calendar].copy()
    if df.empty:
        return empty, diag

    selected = None
    for source in QUOTE_SOURCE_PRIORITY:
        if (df["source"] == source).any():
            selected = source
            break
    if selected is None:
        return empty, diag

    sub = df[df["source"] == selected].copy()
    conflicts = int((sub.groupby("trade_date")["close"].nunique() > 1).sum())
    diag["duplicate_conflict_dates"] = conflicts
    sub["_updated_sort"] = sub["_updated_at"].fillna(pd.Timestamp.min)
    sub = sub.sort_values(["trade_date", "_updated_sort"], kind="mergesort")
    sub = sub.drop_duplicates("trade_date", keep="last")

    series = pd.Series(
        sub["close"].to_numpy(dtype=float),
        index=pd.DatetimeIndex(sub["trade_date"]),
    ).reindex(td)
    diag["selected_source"] = selected
    diag["source_fallback"] = selected != QUOTE_SOURCE_PRIORITY[0]
    diag["rows"] = int(series.notna().sum())
    nonna = series.dropna().index
    if len(nonna):
        diag["first_date"] = nonna[0].date().isoformat()
        diag["last_date"] = nonna[-1].date().isoformat()
    diag["defects"] = {
        "excluded_xueqiu_rows": diag["excluded_xueqiu_rows"],
        "non_bfq_rows": diag["non_bfq_rows"],
        "nonpositive_close_rows": diag["nonpositive_close_rows"],
        "non_trading_rows": diag["non_trading_rows"],
        "duplicate_conflict_dates": diag["duplicate_conflict_dates"],
    }
    if conflicts > 0:
        diag["material_defects"].append(f"quote_conflict:{symbol}:{selected}")
    return series, diag


def _valuation_diag() -> dict[str, Any]:
    return {
        "selected_source": None,
        "source_fallback": False,
        "rows": 0,
        "first_date": None,
        "last_date": None,
        "excluded_xueqiu_rows": 0,
        "nonpositive_or_invalid_rows": 0,
        "nontrading_daily_dropped": 0,
        "nontrading_weekly_dropped": 0,
        "nontrading_rows_dropped": 0,
        "late_capture_rows": 0,
        "missing_capture_rows": 0,
        "weekly_used_rows": 0,
        "duplicate_conflict_keys": 0,
        "missing_metrics_by_source": {},
        "missing_companions": [],
        "retrospective_reasons": [],
        "defects": {},
        "material_defects": [],
    }


def select_valuation_source(
    rows: Any,
    index_code: str,
    trading_days: Any,
    as_of: Any,
) -> tuple[pd.DataFrame | None, dict[str, Any]]:
    """为单个指数选一个估值来源并输出交易日历对齐的宽表。

    只允许固定优先级中的一个 calc_src（同一来源的日频/主口径行可合并），
    不跨源补缺失；非交易日不留下周末重复样本；周频点若映射到最近交易日会
    被标记 retrospective。captured_at 晚于交易日或缺失同样标记 retrospective。
    """
    td = _prepare_trading_days(trading_days)
    as_of_ts = _date_only(as_of)
    if as_of_ts is not None:
        td = td[td <= as_of_ts]
    diag = _valuation_diag()
    df = _ensure_dataframe(rows)
    if df.empty or td.empty:
        return None, diag
    required = {"index_code", "trade_date", "metric", "calc_src", "value"}
    if not required.issubset(df.columns):
        return None, diag

    df = df.copy()
    df["index_code"] = df["index_code"].astype(str)
    df = df[df["index_code"] == str(index_code)].copy()
    if df.empty:
        return None, diag

    df["trade_date"] = _normalize_date_series(df["trade_date"])
    df = df[df["trade_date"].notna() & (df["trade_date"] <= as_of_ts)].copy()
    if df.empty:
        return None, diag

    df["metric"] = df["metric"].astype(str)
    df["calc_src"] = df["calc_src"].astype(str)
    df = df[df["metric"].isin(VALUATION_METRICS)].copy()
    if df.empty:
        return None, diag

    diag["excluded_xueqiu_rows"] = int(df["calc_src"].isin(EXCLUDED_SOURCES).sum())
    df = df[~df["calc_src"].isin(EXCLUDED_SOURCES)].copy()
    df = df[df["calc_src"].isin(VALUATION_SOURCE_PRIORITY)].copy()
    if df.empty:
        return None, diag

    if "is_weekly" in df.columns:
        df["is_weekly"] = df["is_weekly"].fillna(False).astype(bool)
    else:
        df["is_weekly"] = False
    if "captured_at" in df.columns:
        df["captured_at"] = _normalize_datetime_series(df["captured_at"])
    else:
        df["captured_at"] = pd.NaT

    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    values = df["value"].to_numpy(dtype=float)
    valid_value = np.isfinite(values) & (values > 0)
    diag["nonpositive_or_invalid_rows"] = int((~valid_value).sum())
    df = df.iloc[np.where(valid_value)[0]].copy()
    if df.empty:
        return None, diag

    td_values = td.to_numpy(dtype="datetime64[ns]")
    original_dates = df["trade_date"].to_numpy(dtype="datetime64[ns]")
    in_calendar = np.isin(original_dates, td_values)
    mapped = np.full(len(df), np.datetime64("NaT", "ns"), dtype="datetime64[ns]")
    weekly_used = np.zeros(len(df), dtype=bool)
    mapped[in_calendar] = original_dates[in_calendar]
    weekly_flags = df["is_weekly"].to_numpy(dtype=bool)
    weekly_used[in_calendar] = weekly_flags[in_calendar]

    weekly_mask = (~in_calendar) & weekly_flags
    if weekly_mask.any():
        for row_index in np.where(weekly_mask)[0]:
            orig_date = original_dates[row_index]
            if pd.Timestamp(orig_date).dayofweek != 6:
                diag["nontrading_weekly_dropped"] += 1
                continue
            position = int(np.searchsorted(td_values, orig_date, side="right"))
            if position >= len(td_values):
                diag["nontrading_weekly_dropped"] += 1
                continue
            next_date = td_values[position]
            mapped[row_index] = next_date
            weekly_used[row_index] = True

    daily_nontrading = (~in_calendar) & (~weekly_flags)
    diag["nontrading_daily_dropped"] = int(daily_nontrading.sum())
    on_calendar = ~np.isnat(mapped)
    diag["nontrading_rows_dropped"] = int((~on_calendar).sum())
    if not on_calendar.any():
        return None, diag

    selected_index = np.where(on_calendar)[0]
    df = df.iloc[selected_index].copy()
    df["mapped_date"] = pd.to_datetime(mapped[selected_index])
    df["weekly_used"] = weekly_used[selected_index]

    chosen = None
    for source in VALUATION_SOURCE_PRIORITY:
        sub = df[df["calc_src"] == source]
        if sub.empty:
            continue
        present = set(sub["metric"].unique())
        missing = sorted(set(VALUATION_METRICS) - present)
        if missing:
            diag["missing_metrics_by_source"][source] = missing
            continue
        chosen = source
        break
    if chosen is None:
        diag["missing_companions"] = ["all_metrics_missing"]
        return None, diag

    sub = df[df["calc_src"] == chosen].copy()
    conflicts = int(
        (sub.groupby(["mapped_date", "metric"])["value"].nunique() > 1).sum()
    )
    diag["duplicate_conflict_keys"] = conflicts
    sub["_captured_sort"] = sub["captured_at"].fillna(pd.Timestamp.min)
    sub = sub.sort_values(
        ["mapped_date", "metric", "trade_date", "_captured_sort"],
        kind="mergesort",
    )
    sub = sub.drop_duplicates(["mapped_date", "metric"], keep="last")

    captured = pd.to_datetime(sub["captured_at"], errors="coerce")
    missing_capture = captured.isna()
    diag["missing_capture_rows"] = int(missing_capture.sum())
    captured_norm = captured.dt.normalize()
    late = captured_norm.notna() & (captured_norm > sub["trade_date"])
    diag["late_capture_rows"] = int(late.sum())
    diag["weekly_used_rows"] = int(sub["weekly_used"].sum())

    wide = sub.pivot_table(
        index="mapped_date",
        columns="metric",
        values="value",
        aggfunc="last",
    ).sort_index()
    for metric in VALUATION_METRICS:
        if metric not in wide.columns:
            wide[metric] = np.nan
    wide = wide[list(VALUATION_METRICS)].apply(pd.to_numeric, errors="coerce")
    wide = wide.reindex(td)

    diag["selected_source"] = chosen
    diag["source_fallback"] = chosen != VALUATION_SOURCE_PRIORITY[0]
    diag["rows"] = int(sub.shape[0])
    if not sub.empty:
        diag["first_date"] = sub["mapped_date"].min().date().isoformat()
        diag["last_date"] = sub["mapped_date"].max().date().isoformat()

    reasons: list[str] = []
    if diag["late_capture_rows"] > 0:
        reasons.append("late_captured_at")
    if diag["missing_capture_rows"] > 0:
        reasons.append("missing_captured_at")
    if diag["weekly_used_rows"] > 0:
        reasons.append("weekly_valuation_used")
    diag["retrospective_reasons"] = reasons
    diag["defects"] = {
        "excluded_xueqiu_rows": diag["excluded_xueqiu_rows"],
        "nonpositive_or_invalid_rows": diag["nonpositive_or_invalid_rows"],
        "nontrading_daily_dropped": diag["nontrading_daily_dropped"],
        "nontrading_weekly_dropped": diag["nontrading_weekly_dropped"],
        "nontrading_rows_dropped": diag["nontrading_rows_dropped"],
        "late_capture_rows": diag["late_capture_rows"],
        "missing_capture_rows": diag["missing_capture_rows"],
        "weekly_used_rows": diag["weekly_used_rows"],
        "duplicate_conflict_keys": diag["duplicate_conflict_keys"],
    }
    if conflicts > 0:
        diag["material_defects"].append(
            f"valuation_conflict:{index_code}:{chosen}"
        )
    return wide, diag


# ---------------------------------------------------------------------------
# 估值分 / 风险分 / 日频 MVI
# ---------------------------------------------------------------------------


def compute_valuation_panel(
    valuation_rows: Any,
    trading_days: Any,
    as_of: Any,
) -> tuple[pd.Series, pd.DataFrame, dict[str, Any]]:
    td = _prepare_trading_days(trading_days)
    as_of_ts = _date_only(as_of)
    if as_of_ts is not None:
        td = td[td <= as_of_ts]
    diag: dict[str, Any] = {
        "indices": {},
        "defects": {},
        "material_defects": [],
        "retrospective_reasons": [],
        "missing_companions": [],
    }
    empty_comp = pd.DataFrame(
        index=td, columns=list(VALUATION_FEATURE_COLUMNS), dtype=float
    )
    if td.empty:
        return pd.Series(np.nan, index=td, dtype=float), empty_comp, diag

    index_scores: list[pd.Series] = []
    component_frames: dict[str, pd.DataFrame] = {}
    for code in BROAD_INDICES:
        wide, source_diag = select_valuation_source(
            valuation_rows, code, td, as_of
        )
        diag["indices"][code] = source_diag
        diag["defects"][code] = source_diag.get("defects", {})
        for reason in source_diag.get("retrospective_reasons", []):
            if reason not in diag["retrospective_reasons"]:
                diag["retrospective_reasons"].append(reason)
        diag["material_defects"].extend(source_diag.get("material_defects", []))
        for missing in source_diag.get("missing_companions", []):
            diag["missing_companions"].append(f"{code}:{missing}")
        if wide is None:
            diag["missing_companions"].append(code)
            continue

        components: dict[str, pd.Series] = {}
        for metric in VALUATION_METRICS:
            raw_rank = trailing_centile(
                wide[metric], VALUATION_WINDOW, VALUATION_MIN_PERIODS
            )
            invert = metric in ("dividend_yield_ttm", "erp")
            components[metric] = 100.0 - raw_rank if invert else raw_rank
        comp_df = pd.DataFrame(components, index=td)
        if "pe_ttm" not in comp_df or "pb" not in comp_df:
            diag["missing_companions"].append(code)
            continue
        comp_df = comp_df.rename(
            columns={
                "pe_ttm": "pe_rank",
                "pb": "pb_rank",
                "dividend_yield_ttm": "dividend_rank_inv",
                "erp": "erp_rank_inv",
            }
        )
        comp_df = comp_df.reindex(columns=list(VALUATION_FEATURE_COLUMNS))
        valid = comp_df.notna().all(axis=1)
        index_score = pd.Series(np.nan, index=td, dtype=float)
        if valid.any():
            weighted = (
                comp_df.loc[valid, "pe_rank"] * VALUATION_WEIGHTS["pe_ttm"]
                + comp_df.loc[valid, "pb_rank"] * VALUATION_WEIGHTS["pb"]
                + comp_df.loc[valid, "dividend_rank_inv"]
                * VALUATION_WEIGHTS["dividend_yield_ttm"]
                + comp_df.loc[valid, "erp_rank_inv"]
                * VALUATION_WEIGHTS["erp"]
            )
            index_score.loc[valid] = weighted
        index_scores.append(index_score)
        component_frames[code] = comp_df

    if len(index_scores) < len(BROAD_INDICES):
        valuation_score = pd.Series(np.nan, index=td, dtype=float)
    else:
        matrix = pd.concat(index_scores, axis=1)
        valuation_score = matrix.mean(axis=1, skipna=False)

    avg_components = pd.DataFrame(
        index=td, columns=list(VALUATION_FEATURE_COLUMNS), dtype=float
    )
    for column in VALUATION_FEATURE_COLUMNS:
        parts = [
            component_frames[code][column]
            for code in BROAD_INDICES
            if code in component_frames
        ]
        if len(parts) == len(BROAD_INDICES):
            avg_components[column] = pd.concat(parts, axis=1).mean(
                axis=1, skipna=False
            )
    diag["retrospective_reasons"] = sorted(set(diag["retrospective_reasons"]))
    diag["missing_companions"] = list(dict.fromkeys(diag["missing_companions"]))
    return valuation_score, avg_components, diag


def compute_risk_panel(
    quote_rows: Any,
    trading_days: Any,
    as_of: Any,
) -> tuple[pd.Series, pd.DataFrame, dict[str, Any]]:
    td = _prepare_trading_days(trading_days)
    as_of_ts = _date_only(as_of)
    if as_of_ts is not None:
        td = td[td <= as_of_ts]
    diag: dict[str, Any] = {
        "indices": {},
        "defects": {},
        "material_defects": [],
        "retrospective_reasons": [],
        "missing_companions": [],
    }
    empty_score = pd.Series(np.nan, index=td, dtype=float)
    empty_comp = pd.DataFrame(
        index=td, columns=list(RISK_FEATURE_COLUMNS), dtype=float
    )
    if td.empty:
        return empty_score, empty_comp, diag

    series_map: dict[str, pd.Series] = {}
    for code in BROAD_INDICES:
        series, source_diag = select_quote_series(
            quote_rows, code, td, as_of
        )
        diag["indices"][code] = source_diag
        diag["defects"][code] = source_diag.get("defects", {})
        diag["material_defects"].extend(source_diag.get("material_defects", []))
        if source_diag.get("selected_source") is None or series.isna().all():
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
    returns = level.pct_change(fill_method=None)

    raw = pd.DataFrame(index=td, dtype=float)
    raw["vol20"] = (
        returns.rolling(VOL_SHORT, min_periods=VOL_SHORT).std(ddof=1)
        * np.sqrt(252.0)
        * 100.0
    )
    raw["vol60"] = (
        returns.rolling(VOL_LONG, min_periods=VOL_LONG).std(ddof=1)
        * np.sqrt(252.0)
        * 100.0
    )
    raw["var95"] = -returns.rolling(
        VAR_WINDOW, min_periods=VAR_WINDOW
    ).quantile(0.05)
    rolling_max = level.rolling(
        DRAWDOWN_WINDOW, min_periods=DRAWDOWN_WINDOW
    ).max()
    raw["drawdown"] = 1.0 - level / rolling_max
    raw = raw.replace([np.inf, -np.inf], np.nan)

    metric_to_rank_column = {
        "vol20": "vol20_rank",
        "vol60": "vol60_rank",
        "var95": "var95_rank",
        "drawdown": "drawdown_rank",
    }
    rank_frames: dict[str, pd.Series] = {}
    for metric, rank_column in metric_to_rank_column.items():
        rank_frames[rank_column] = trailing_centile(
            raw[metric], RISK_RANK_WINDOW, RISK_RANK_MIN_PERIODS
        )
    rank_df = pd.DataFrame(rank_frames, index=td).reindex(
        columns=list(RISK_FEATURE_COLUMNS)
    )
    valid = rank_df.notna().all(axis=1)
    risk_score = pd.Series(np.nan, index=td, dtype=float)
    if valid.any():
        weighted = (
            rank_df.loc[valid, "vol20_rank"] * RISK_WEIGHTS["vol20"]
            + rank_df.loc[valid, "vol60_rank"] * RISK_WEIGHTS["vol60"]
            + rank_df.loc[valid, "var95_rank"] * RISK_WEIGHTS["var95"]
            + rank_df.loc[valid, "drawdown_rank"] * RISK_WEIGHTS["drawdown"]
        )
        risk_score.loc[valid] = weighted
    diag["missing_companions"] = list(dict.fromkeys(diag["missing_companions"]))
    return risk_score, rank_df, diag


def compute_features(
    valuation_rows: Any,
    quote_rows: Any,
    trading_days: Any,
    as_of: Any,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    td = _prepare_trading_days(trading_days)
    as_of_ts = _date_only(as_of)
    if as_of_ts is not None:
        td = td[td <= as_of_ts]

    valuation_score, valuation_components, valuation_diag = (
        compute_valuation_panel(valuation_rows, td, as_of)
    )
    risk_score, risk_components, risk_diag = compute_risk_panel(
        quote_rows, td, as_of
    )

    features = pd.DataFrame(index=td)
    features["valuation_score"] = valuation_score.reindex(td)
    features["risk_score"] = risk_score.reindex(td)
    for column in VALUATION_FEATURE_COLUMNS:
        features[column] = (
            valuation_components[column].reindex(td)
            if column in valuation_components
            else np.nan
        )
    for column in RISK_FEATURE_COLUMNS:
        features[column] = (
            risk_components[column].reindex(td)
            if column in risk_components
            else np.nan
        )

    both_ready = (
        features["valuation_score"].notna() & features["risk_score"].notna()
    )
    mvi = pd.Series(np.nan, index=td, dtype=float)
    if both_ready.any():
        mvi.loc[both_ready] = (
            MVI_VALUATION_WEIGHT
            * (100.0 - features.loc[both_ready, "valuation_score"])
            + MVI_RISK_WEIGHT
            * (100.0 - features.loc[both_ready, "risk_score"])
        )
        mvi.loc[both_ready] = mvi.loc[both_ready].clip(0.0, 100.0)
    features["mvi"] = mvi
    features = features[
        ["valuation_score", "risk_score", "mvi"]
        + list(VALUATION_FEATURE_COLUMNS)
        + list(RISK_FEATURE_COLUMNS)
    ]

    retrospective_reasons = sorted(
        set(valuation_diag.get("retrospective_reasons", []))
        | set(risk_diag.get("retrospective_reasons", []))
    )
    material_defects = list(valuation_diag.get("material_defects", [])) + list(
        risk_diag.get("material_defects", [])
    )
    missing_companions = list(
        dict.fromkeys(
            list(valuation_diag.get("missing_companions", []))
            + list(risk_diag.get("missing_companions", []))
        )
    )
    diagnostics = {
        "trading_days": int(len(td)),
        "valuation": valuation_diag,
        "risk": risk_diag,
        "retrospective_reasons": retrospective_reasons,
        "retrospective": bool(retrospective_reasons),
        "pit_complete": not bool(retrospective_reasons),
        "defects": {
            "valuation": valuation_diag.get("defects", {}),
            "risk": risk_diag.get("defects", {}),
        },
        "material_defects": material_defects,
        "missing_companions": missing_companions,
    }
    return features, diagnostics


def _select_nonoverlap(
    eligible: pd.DataFrame, trading_days: pd.DatetimeIndex
) -> pd.DataFrame:
    """按交易日间隔 >= 252 贪心抽独立非重叠样本。"""
    if eligible.empty or len(trading_days) == 0:
        return eligible.iloc[0:0]
    td_values = trading_days.to_numpy(dtype="datetime64[ns]")
    eligible_values = eligible.index.to_numpy(dtype="datetime64[ns]")
    positions = np.searchsorted(td_values, eligible_values)
    selected: list[int] = []
    last_position: int | None = None
    for row_index, position in enumerate(positions):
        if (
            last_position is None
            or int(position) >= last_position + HORIZON_SESSIONS
        ):
            selected.append(row_index)
            last_position = int(position)
    return eligible.iloc[selected]


def _spearman(x: Any, y: Any) -> float | None:
    x_arr = np.asarray(x, dtype=float)
    y_arr = np.asarray(y, dtype=float)
    mask = np.isfinite(x_arr) & np.isfinite(y_arr)
    x_arr = x_arr[mask]
    y_arr = y_arr[mask]
    if len(x_arr) < 3:
        return None
    if np.all(x_arr == x_arr[0]) or np.all(y_arr == y_arr[0]):
        return None
    try:
        result = spearmanr(x_arr, y_arr)
    except (ValueError, FloatingPointError):
        return None
    return _finite(getattr(result, "correlation", None))


def _icir(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    arr = np.asarray(values, dtype=float)
    arr = arr[np.isfinite(arr)]
    if len(arr) < 2:
        return None
    mean = float(np.mean(arr))
    std = float(np.std(arr, ddof=1))
    if std < 1e-12:
        if abs(mean) < 1e-12:
            return 0.0
        return 10.0 if mean > 0 else -10.0
    return float(mean / std)


def build_forward_labels(
    quote_rows: Any,
    trading_days: Any,
    as_of: Any,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """000985 bfq 在未来第 252 个真实交易日收益；不足 252 日不生成标签。"""
    td = _prepare_trading_days(trading_days)
    as_of_ts = _date_only(as_of)
    if as_of_ts is not None:
        td = td[td <= as_of_ts]
    labels = pd.DataFrame(index=td, columns=["future_return", "matured_at"])
    labels["future_return"] = np.nan
    labels["matured_at"] = pd.NaT
    series, diag = select_quote_series(quote_rows, BENCHMARK_CODE, td, as_of)
    diag["benchmark_code"] = BENCHMARK_CODE
    if td.empty or series.isna().all() or len(td) <= HORIZON_SESSIONS:
        return labels, diag

    close_values = series.to_numpy(dtype=float)
    future = np.full(len(td), np.nan, dtype=float)
    matured = np.full(len(td), np.datetime64("NaT", "ns"), dtype="datetime64[ns]")
    td_values = td.to_numpy(dtype="datetime64[ns]")
    for index in range(len(td) - HORIZON_SESSIONS):
        start_close = close_values[index]
        end_close = close_values[index + HORIZON_SESSIONS]
        if (
            np.isfinite(start_close)
            and np.isfinite(end_close)
            and start_close > 0
            and end_close > 0
        ):
            future[index] = end_close / start_close - 1.0
            matured[index] = td_values[index + HORIZON_SESSIONS]
    labels["future_return"] = future
    labels["matured_at"] = pd.to_datetime(matured)
    return labels, diag


def _compute_coverage(
    features: pd.DataFrame,
    trading_days: pd.DatetimeIndex,
    diagnostics: Mapping[str, Any],
    labels: pd.DataFrame | None,
) -> dict[str, Any]:
    valuation_ready = features["valuation_score"].notna()
    risk_ready = features["risk_score"].notna()
    mvi_ready = features["mvi"].notna()

    def first_ready(series: pd.Series) -> pd.Timestamp | None:
        if series.empty or not bool(series.any()):
            return None
        return pd.Timestamp(series[series].index[0])

    first_val = first_ready(valuation_ready)
    first_risk = first_ready(risk_ready)
    if first_val is not None and first_risk is not None:
        active_start = max(first_val, first_risk)
        active = trading_days[trading_days >= active_start]
    else:
        active_start = None
        active = pd.DatetimeIndex([])

    active_days = int(len(active))
    active_end = active[-1] if active_days else None

    def count_ready(series: pd.Series) -> int:
        if active_days == 0:
            return 0
        return int(
            series.reindex(active).fillna(False).astype(bool).sum()
        )

    def ratio(series: pd.Series) -> float:
        if active_days == 0:
            return 0.0
        return count_ready(series) / float(active_days)

    eligible = trading_days[: max(0, len(trading_days) - HORIZON_SESSIONS)]
    if active_start is not None:
        eligible = eligible[eligible >= active_start]
    benchmark_ready = 0
    if (
        len(eligible)
        and labels is not None
        and not labels.empty
        and "future_return" in labels.columns
    ):
        future = pd.to_numeric(
            labels["future_return"].reindex(eligible), errors="coerce"
        )
        benchmark_ready = int(future.notna().sum())
    benchmark_coverage = (
        benchmark_ready / float(len(eligible)) if len(eligible) else 0.0
    )

    valuation_indices = sum(
        1
        for item in diagnostics.get("valuation", {}).get("indices", {}).values()
        if item.get("selected_source")
    )
    risk_indices = sum(
        1
        for item in diagnostics.get("risk", {}).get("indices", {}).values()
        if item.get("selected_source")
    )
    return {
        "trading_days": int(len(trading_days)),
        "active_days": active_days,
        "active_start": active_start.date().isoformat() if active_start else None,
        "active_end": active_end.date().isoformat() if active_end else None,
        "valuation_ready_days": count_ready(valuation_ready),
        "risk_ready_days": count_ready(risk_ready),
        "mvi_ready_days": count_ready(mvi_ready),
        "valuation_coverage": ratio(valuation_ready),
        "risk_coverage": ratio(risk_ready),
        "mvi_coverage": ratio(mvi_ready),
        "benchmark_coverage": float(benchmark_coverage),
        "label_eligible_days": int(len(eligible)),
        "benchmark_ready_days": int(benchmark_ready),
        "valuation_indices": int(valuation_indices),
        "risk_indices": int(risk_indices),
        "missing_companions": list(diagnostics.get("missing_companions", [])),
    }


def _base_validation(as_of_ts: pd.Timestamp, diag: Mapping[str, Any]) -> dict[str, Any]:
    retrospective = bool(diag.get("retrospective", False))
    pit_complete = bool(diag.get("pit_complete", not retrospective))
    return {
        "passed": False,
        "method_version": METHOD_VERSION,
        "benchmark": BENCHMARK_CODE,
        "horizon_days": HORIZON_SESSIONS,
        "as_of": as_of_ts.strftime("%Y-%m-%d"),
        "n": 0,
        "rank_ic": None,
        "icir": None,
        "mvi_rank_ic": None,
        "val_rank_ic": None,
        "risk_rank_ic": None,
        "mvi_icir": None,
        "val_icir": None,
        "risk_icir": None,
        "blocks": 0,
        "block_years": [],
        "block_sizes": {},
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
        },
        "retrospective": retrospective,
        "retrospective_reasons": list(diag.get("retrospective_reasons") or []),
        "pit_complete": pit_complete,
        "coverage": _json_safe(diag.get("coverage") or {}),
        "defects": _json_safe(diag.get("defects") or {}),
        "material_defects": list(diag.get("material_defects") or []),
        "missing_companions": list(diag.get("missing_companions") or []),
        "label_source": LABEL_SOURCE,
        "legacy_weekly_labels_used": LEGACY_WEEKLY_LABELS_USED,
        "thresholds": THRESHOLDS,
        "reasons": [],
    }


def evaluate_validation(
    features: pd.DataFrame,
    labels: pd.DataFrame,
    trading_days: Any,
    as_of: Any,
    diagnostics: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """只读冻结特征的样本外检验；不使用未来标签拟合或选择参数。"""
    diag = diagnostics or {}
    as_of_ts = _date_only(as_of)
    if as_of_ts is None:
        raise ValueError("as_of is required")
    td = _prepare_trading_days(trading_days)
    td = td[td <= as_of_ts]
    base = _base_validation(as_of_ts, diag)
    reasons: list[str] = []

    coverage = diag.get("coverage") if isinstance(diag.get("coverage"), dict) else {}
    retrospective = bool(diag.get("retrospective", False))
    pit_complete = bool(diag.get("pit_complete", not retrospective))

    if features is None or len(features) == 0:
        reasons.append("insufficient_features")
        base["reasons"] = list(dict.fromkeys(reasons))
        return _json_safe(base)

    feat = features.copy()
    feature_index = pd.DatetimeIndex(
        pd.to_datetime(feat.index, errors="coerce")
    )
    if feature_index.tz is not None:
        feature_index = feature_index.tz_convert("UTC").tz_localize(None)
    feat.index = feature_index.normalize()
    feat = feat[
        feat.index.notna() & (feat.index <= as_of_ts)
    ]
    feat = feat[~feat.index.duplicated(keep="last")].sort_index()
    for column in ("valuation_score", "risk_score", "mvi"):
        if column not in feat.columns:
            feat[column] = np.nan
        feat[column] = pd.to_numeric(feat[column], errors="coerce")

    lab = _ensure_dataframe(labels)
    if not lab.empty:
        label_index = pd.DatetimeIndex(
            pd.to_datetime(lab.index, errors="coerce")
        )
        if label_index.tz is not None:
            label_index = label_index.tz_convert("UTC").tz_localize(None)
        lab.index = label_index.normalize()
        lab = lab[~lab.index.duplicated(keep="last")]
    if "future_return" not in lab.columns:
        lab["future_return"] = np.nan
    if "matured_at" not in lab.columns:
        lab["matured_at"] = pd.NaT
    future_return = pd.to_numeric(
        lab["future_return"], errors="coerce"
    ).reindex(feat.index)
    matured_at = _normalize_date_series(lab["matured_at"]).reindex(feat.index)

    valuation_values = feat["valuation_score"].to_numpy(dtype=float)
    risk_values = feat["risk_score"].to_numpy(dtype=float)
    mvi_values = feat["mvi"].to_numpy(dtype=float)
    future_values = future_return.to_numpy(dtype=float)
    matured_values = matured_at.to_numpy(dtype="datetime64[ns]")
    valid = (
        np.isfinite(valuation_values)
        & np.isfinite(risk_values)
        & np.isfinite(mvi_values)
        & np.isfinite(future_values)
        & ~np.isnat(matured_values)
        & (matured_values <= np.datetime64(as_of_ts))
    )
    eligible = pd.DataFrame(
        {
            "valuation_score": feat["valuation_score"],
            "risk_score": feat["risk_score"],
            "mvi": feat["mvi"],
            "future_return": future_return,
            "matured_at": matured_at,
        },
        index=feat.index,
    )
    eligible = eligible.loc[valid].copy()
    n = int(len(eligible))
    base["n"] = n
    if n < MIN_VALIDATION_N:
        reasons.append("insufficient_validation_n")
    if n == 0:
        reasons.append("no_matured_validation_samples")

    val_ic = _spearman(
        eligible.get("valuation_score", []),
        eligible.get("future_return", []),
    )
    risk_ic = _spearman(
        eligible.get("risk_score", []),
        eligible.get("future_return", []),
    )
    mvi_ic = _spearman(
        eligible.get("mvi", []),
        eligible.get("future_return", []),
    )
    base["val_rank_ic"] = val_ic
    base["risk_rank_ic"] = risk_ic
    base["mvi_rank_ic"] = mvi_ic
    base["rank_ic"] = mvi_ic

    block_years: list[int] = []
    block_sizes: dict[int, int] = {}
    block_ics: dict[str, list[float]] = {
        "valuation": [],
        "risk": [],
        "mvi": [],
    }
    if n:
        eligible["block_year"] = (
            eligible["matured_at"].dt.year.astype(int)
        )
        for year, group in eligible.groupby("block_year", sort=True):
            year_int = int(year)
            if len(group) < MIN_BLOCK_OBS:
                continue
            ic_val = _spearman(
                group["valuation_score"], group["future_return"]
            )
            ic_risk = _spearman(
                group["risk_score"], group["future_return"]
            )
            ic_mvi = _spearman(group["mvi"], group["future_return"])
            if ic_val is None or ic_risk is None or ic_mvi is None:
                continue
            block_years.append(year_int)
            block_sizes[year_int] = int(len(group))
            block_ics["valuation"].append(ic_val)
            block_ics["risk"].append(ic_risk)
            block_ics["mvi"].append(ic_mvi)

    blocks = len(block_years)
    base["block_years"] = block_years
    base["block_sizes"] = block_sizes
    base["blocks"] = blocks
    if blocks < MIN_BLOCKS:
        reasons.append("insufficient_blocks")

    val_icir = _icir(block_ics["valuation"])
    risk_icir = _icir(block_ics["risk"])
    mvi_icir = _icir(block_ics["mvi"])
    base["val_icir"] = val_icir
    base["risk_icir"] = risk_icir
    base["mvi_icir"] = mvi_icir
    base["icir"] = mvi_icir

    sign_by_predictor: dict[str, float | None] = {}
    for name, expected_sign in (
        ("valuation", -1),
        ("risk", -1),
        ("mvi", 1),
    ):
        values = block_ics[name]
        if not values:
            sign_by_predictor[name] = None
        else:
            if expected_sign > 0:
                count = sum(1 for value in values if value > 0)
            else:
                count = sum(1 for value in values if value < 0)
            sign_by_predictor[name] = count / float(len(values))
    base["block_sign_consistency_by_predictor"] = sign_by_predictor
    valid_signs = [
        value for value in sign_by_predictor.values() if value is not None
    ]
    base["block_sign_consistency"] = (
        min(valid_signs) if valid_signs else None
    )

    bootstrap = base["bootstrap"]
    if blocks >= 2:
        rng = np.random.default_rng(BOOTSTRAP_SEED)
        indices = rng.integers(
            0, blocks, size=(BOOTSTRAP_SAMPLES, blocks)
        )
        for name in ("valuation", "risk", "mvi"):
            arr = np.asarray(block_ics[name], dtype=float)
            resampled = arr[indices]
            means = resampled.mean(axis=1)
            lo, hi = np.percentile(means, [2.5, 97.5])
            bootstrap[f"{name}_mean_ic_lo"] = float(lo)
            bootstrap[f"{name}_mean_ic_hi"] = float(hi)
            stds = resampled.std(axis=1, ddof=1)
            with np.errstate(divide="ignore", invalid="ignore"):
                icirs = np.where(
                    stds > 1e-12,
                    means / stds,
                    np.where(
                        np.abs(means) < 1e-12,
                        0.0,
                        np.sign(means) * 10.0,
                    ),
                )
            lo_icir, hi_icir = np.percentile(icirs, [2.5, 97.5])
            bootstrap[f"{name}_icir_lo"] = float(lo_icir)
            bootstrap[f"{name}_icir_hi"] = float(hi_icir)

    nonoverlap = _select_nonoverlap(eligible, td)
    nonoverlap_n = int(len(nonoverlap))
    non_val_ic = _spearman(
        nonoverlap.get("valuation_score", []),
        nonoverlap.get("future_return", []),
    )
    non_risk_ic = _spearman(
        nonoverlap.get("risk_score", []),
        nonoverlap.get("future_return", []),
    )
    non_mvi_ic = _spearman(
        nonoverlap.get("mvi", []),
        nonoverlap.get("future_return", []),
    )
    base["nonoverlap"] = {
        "n": nonoverlap_n,
        "min_session_gap": HORIZON_SESSIONS,
        "valuation_rank_ic": non_val_ic,
        "risk_rank_ic": non_risk_ic,
        "mvi_rank_ic": non_mvi_ic,
    }

    def ok_le(value: float | None, bound: float) -> bool:
        return value is not None and value <= bound

    def ok_ge(value: float | None, bound: float) -> bool:
        return value is not None and value >= bound

    if not ok_le(val_ic, -MIN_IC_ABS):
        reasons.append("valuation_ic_direction_or_magnitude")
    if not ok_le(risk_ic, -MIN_IC_ABS):
        reasons.append("risk_ic_direction_or_magnitude")
    if not ok_ge(mvi_ic, MIN_IC_ABS):
        reasons.append("mvi_ic_direction_or_magnitude")
    if not ok_le(val_icir, -MIN_ICIR_ABS):
        reasons.append("valuation_icir_direction_or_magnitude")
    if not ok_le(risk_icir, -MIN_ICIR_ABS):
        reasons.append("risk_icir_direction_or_magnitude")
    if not ok_ge(mvi_icir, MIN_ICIR_ABS):
        reasons.append("mvi_icir_direction_or_magnitude")

    if any(
        sign_by_predictor.get(name) is None
        or sign_by_predictor[name] < MIN_BLOCK_SIGN_CONSISTENCY
        for name in ("valuation", "risk", "mvi")
    ):
        reasons.append("block_sign_consistency")

    boot_ok = (
        ok_ge(_finite(bootstrap.get("mvi_mean_ic_lo")), 0.0)
        and bootstrap.get("mvi_mean_ic_lo") is not None
        and float(bootstrap["mvi_mean_ic_lo"]) > 0.0
        and _finite(bootstrap.get("mvi_mean_ic_hi")) is not None
        and float(bootstrap["mvi_mean_ic_hi"])
        >= float(bootstrap["mvi_mean_ic_lo"])
        and _finite(bootstrap.get("valuation_mean_ic_hi")) is not None
        and float(bootstrap["valuation_mean_ic_hi"]) < 0.0
        and _finite(bootstrap.get("risk_mean_ic_hi")) is not None
        and float(bootstrap["risk_mean_ic_hi"]) < 0.0
        and _finite(bootstrap.get("mvi_icir_lo")) is not None
        and float(bootstrap["mvi_icir_lo"]) > 0.0
        and _finite(bootstrap.get("valuation_icir_hi")) is not None
        and float(bootstrap["valuation_icir_hi"]) < 0.0
        and _finite(bootstrap.get("risk_icir_hi")) is not None
        and float(bootstrap["risk_icir_hi"]) < 0.0
    )
    if not boot_ok:
        reasons.append("bootstrap_interval")

    nonoverlap_ok = (
        nonoverlap_n >= MIN_NONOVERLAP_N
        and ok_le(non_val_ic, -MIN_NONOVERLAP_IC_ABS)
        and ok_le(non_risk_ic, -MIN_NONOVERLAP_IC_ABS)
        and ok_ge(non_mvi_ic, MIN_NONOVERLAP_IC_ABS)
    )
    if not nonoverlap_ok:
        reasons.append("nonoverlap_check")

    def coverage_number(key: str) -> float | None:
        if not isinstance(coverage, dict):
            return None
        return _finite(coverage.get(key))

    coverage_ok = (
        ok_ge(coverage_number("mvi_coverage"), MIN_COVERAGE)
        and ok_ge(coverage_number("valuation_coverage"), MIN_COVERAGE)
        and ok_ge(coverage_number("risk_coverage"), MIN_COVERAGE)
        and ok_ge(coverage_number("benchmark_coverage"), MIN_COVERAGE)
        and int(coverage.get("valuation_indices") or 0) == len(BROAD_INDICES)
        and int(coverage.get("risk_indices") or 0) == len(BROAD_INDICES)
        and ok_ge(coverage_number("active_days"), MIN_ACTIVE_DAYS)
    )
    if not coverage_ok:
        reasons.append("coverage_below_min")

    if retrospective:
        reasons.append("retrospective_pit")
    if not pit_complete:
        reasons.append("pit_incomplete")
    if diag.get("material_defects"):
        reasons.append("material_data_defects")
    if diag.get("missing_companions"):
        reasons.append("missing_companions")
    if diag.get("benchmark_missing"):
        reasons.append("missing_benchmark")

    reasons = list(dict.fromkeys(reasons))
    base["reasons"] = reasons
    base["passed"] = len(reasons) == 0
    return _json_safe(base)


def regime_of(mvi: float) -> str:
    """机会 MVI 高分为更好，regime 使用机会强弱标签。"""
    if mvi < 20:
        return "低机会"
    if mvi < 40:
        return "机会偏低"
    if mvi < 60:
        return "中性"
    if mvi < 80:
        return "机会偏高"
    return "高机会"


def evidence_hash_of(validation: Mapping[str, Any]) -> str:
    payload = json.dumps(
        _json_safe(dict(validation)),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def compute_daily_mvi(
    valuation_rows: Any,
    quote_rows: Any,
    trading_days: Any,
    as_of: Any,
) -> dict[str, Any]:
    """纯函数入口：读取截断到 as_of 的数据，输出日频特征与完整研究证据。"""
    as_of_ts = _date_only(as_of)
    if as_of_ts is None:
        raise ValueError("as_of is required")
    td = _prepare_trading_days(trading_days)
    td = td[td <= as_of_ts]

    features, diagnostics = compute_features(
        valuation_rows, quote_rows, td, as_of_ts
    )
    labels, benchmark_diag = build_forward_labels(
        quote_rows, td, as_of_ts
    )
    coverage = _compute_coverage(features, td, diagnostics, labels)
    diagnostics["coverage"] = coverage
    diagnostics.setdefault("defects", {})
    diagnostics["defects"]["benchmark"] = benchmark_diag.get("defects", {})
    diagnostics["benchmark_diag"] = benchmark_diag
    if benchmark_diag.get("selected_source") is None:
        diagnostics["benchmark_missing"] = True
        diagnostics.setdefault("missing_companions", []).append("benchmark")
        diagnostics["missing_companions"] = list(
            dict.fromkeys(diagnostics["missing_companions"])
        )
    diagnostics.setdefault("material_defects", []).extend(
        benchmark_diag.get("material_defects", [])
    )

    validation = evaluate_validation(
        features, labels, td, as_of_ts, diagnostics
    )
    complete = features.dropna(
        subset=["valuation_score", "risk_score", "mvi"]
    )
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
        for column in list(VALUATION_FEATURE_COLUMNS) + list(
            RISK_FEATURE_COLUMNS
        ):
            factors[column] = _finite(row.get(column))
        factors["valuation_score"] = _finite(row.get("valuation_score"))
        factors["risk_score"] = _finite(row.get("risk_score"))
        latest = {
            "trade_date": ts.date().isoformat(),
            "mvi": round(float(row["mvi"]), 4),
            "valuation_score": round(float(row["valuation_score"]), 4),
            "risk_score": round(float(row["risk_score"]), 4),
            "regime": regime_of(float(row["mvi"])),
            "factors": _json_safe(factors),
            "label_matured_at": matured_at,
        }

    evidence_hash = evidence_hash_of(validation)
    evidence = {
        "method_version": METHOD_VERSION,
        "locked": True,
        "as_of": as_of_ts.strftime("%Y-%m-%d"),
        "benchmark": BENCHMARK_CODE,
        "horizon_days": HORIZON_SESSIONS,
        "label_source": LABEL_SOURCE,
        "legacy_weekly_labels_used": LEGACY_WEEKLY_LABELS_USED,
        "benchmark_source": benchmark_diag.get("selected_source"),
        "weights": WEIGHTS_PAYLOAD,
        "thresholds": THRESHOLDS,
        "coverage": coverage,
        "defects": _json_safe(diagnostics.get("defects", {})),
        "retrospective": bool(diagnostics.get("retrospective", False)),
        "retrospective_reasons": list(
            diagnostics.get("retrospective_reasons", [])
        ),
        "pit_complete": bool(diagnostics.get("pit_complete", True)),
        "material_defects": list(
            diagnostics.get("material_defects", [])
        ),
        "missing_companions": list(
            diagnostics.get("missing_companions", [])
        ),
        "validation": validation,
        "latest": latest,
        "rows": int(len(complete)),
        "evidence_hash": evidence_hash,
    }
    return {
        "features": features,
        "labels": labels,
        "validation": validation,
        "evidence": _json_safe(evidence),
        "diagnostics": diagnostics,
        "evidence_hash": evidence_hash,
    }


# ---------------------------------------------------------------------------
# 数据库读取（仅显式连接；不在模块内读取 .env）
# ---------------------------------------------------------------------------


def load_trading_days(conn: Any, as_of: date) -> list[date]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT DISTINCT cal_date
              FROM bp_trading_calendar
             WHERE market = 'CN' AND is_trading
               AND cal_date <= %s
             ORDER BY cal_date
            """,
            (as_of,),
        )
        return [
            row[0]
            for row in cur.fetchall()
            if row and row[0] is not None
        ]


def load_valuation_rows(conn: Any, as_of: date) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    codes = list(BROAD_INDICES)
    metrics = list(VALUATION_METRICS)
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT index_code, trade_date, metric, calc_src, value,
                   is_weekly, captured_at
              FROM bp_index_valuation_series
             WHERE index_code = ANY(%s)
               AND trade_date <= %s
               AND metric = ANY(%s)
            """,
            (codes, as_of, metrics),
        )
        for (
            index_code,
            trade_date,
            metric,
            calc_src,
            value,
            is_weekly,
            captured_at,
        ) in cur.fetchall():
            rows.append(
                {
                    "index_code": index_code,
                    "trade_date": trade_date,
                    "metric": metric,
                    "calc_src": calc_src,
                    "value": value,
                    "is_weekly": bool(is_weekly),
                    "captured_at": captured_at,
                }
            )

        cur.execute(
            """
            SELECT index_code, trade_date, calc_src, captured_at,
                   pe_ttm, pb, dividend_yield_ttm, erp
              FROM bp_index_valuation_daily
             WHERE index_code = ANY(%s)
               AND trade_date <= %s
               AND is_primary
            """,
            (codes, as_of),
        )
        for (
            index_code,
            trade_date,
            calc_src,
            captured_at,
            pe_ttm,
            pb,
            dividend_yield_ttm,
            erp,
        ) in cur.fetchall():
            for metric, value in (
                ("pe_ttm", pe_ttm),
                ("pb", pb),
                ("dividend_yield_ttm", dividend_yield_ttm),
                ("erp", erp),
            ):
                if value is None:
                    continue
                rows.append(
                    {
                        "index_code": index_code,
                        "trade_date": trade_date,
                        "metric": metric,
                        "calc_src": calc_src,
                        "value": value,
                        "is_weekly": False,
                        "captured_at": captured_at,
                    }
                )
    return rows


def load_quote_rows(conn: Any, as_of: date) -> list[dict[str, Any]]:
    symbols = list(BROAD_INDICES) + [BENCHMARK_CODE]
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT symbol, trade_date, source, adjust, close, updated_at
              FROM bp_index_quote_daily
             WHERE symbol = ANY(%s)
               AND adjust = 'bfq'
               AND trade_date <= %s
            """,
            (symbols, as_of),
        )
        return [
            {
                "symbol": symbol,
                "trade_date": trade_date,
                "source": source,
                "adjust": adjust,
                "close": close,
                "updated_at": updated_at,
            }
            for (
                symbol,
                trade_date,
                source,
                adjust,
                close,
                updated_at,
            ) in cur.fetchall()
        ]


def run_research(conn: Any, as_of: date) -> dict[str, Any]:
    trading_days = load_trading_days(conn, as_of)
    valuation_rows = load_valuation_rows(conn, as_of)
    quote_rows = load_quote_rows(conn, as_of)
    return compute_daily_mvi(
        valuation_rows, quote_rows, trading_days, as_of
    )


# ---------------------------------------------------------------------------
# 后台研究证据落库（永不自动审批）
# ---------------------------------------------------------------------------


def persist_research(
    conn: Any,
    result: Mapping[str, Any],
    *,
    apply: bool = True,
) -> dict[str, Any]:
    """写入研究表与证据表；材料性重评变化时撤销已有批准。

    不插入/更新任何 status='approved' 记录，管理员审批必须另行执行。
    """
    if not apply:
        return {"applied": False}
    from psycopg.types.json import Json

    evidence = result.get("evidence") or {}
    validation = result.get("validation") or {}
    features = result.get("features")
    labels = result.get("labels")
    method_version = str(evidence.get("method_version") or METHOD_VERSION)
    as_of_date = date.fromisoformat(str(evidence["as_of"]))
    evidence_hash = str(
        evidence.get("evidence_hash") or evidence_hash_of(validation)
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO bp_mvi_research_evidence
                (method_version, as_of, evidence_hash, validation)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (method_version, as_of, evidence_hash)
            DO UPDATE SET validation = EXCLUDED.validation
            """,
            (
                method_version,
                as_of_date,
                evidence_hash,
                Json(_json_safe(validation)),
            ),
        )

    records: list[tuple[Any, ...]] = []
    if isinstance(features, pd.DataFrame) and not features.empty:
        complete = features.dropna(
            subset=["valuation_score", "risk_score", "mvi"]
        )
        validation_json = Json(_json_safe(validation))
        weights_json = Json(_json_safe(WEIGHTS_PAYLOAD))
        ic_val = _finite(validation.get("val_rank_ic"))
        ic_risk = _finite(validation.get("risk_rank_ic"))
        ic_mvi = _finite(validation.get("mvi_rank_ic"))
        icir = _finite(validation.get("icir"))
        for ts, row in complete.iterrows():
            trade_date = pd.Timestamp(ts).date()
            matured_date = None
            if (
                isinstance(labels, pd.DataFrame)
                and not labels.empty
                and ts in labels.index
            ):
                matured = labels.at[ts, "matured_at"]
                if pd.notna(matured):
                    matured_ts = pd.Timestamp(matured).normalize()
                    if matured_ts.date() <= as_of_date:
                        matured_date = matured_ts.date()
            factors: dict[str, Any] = {}
            for column in list(VALUATION_FEATURE_COLUMNS) + list(
                RISK_FEATURE_COLUMNS
            ):
                factors[column] = _finite(row.get(column))
            factors["valuation_score"] = round(
                float(row["valuation_score"]), 4
            )
            factors["risk_score"] = round(float(row["risk_score"]), 4)
            records.append(
                (
                    trade_date,
                    round(float(row["mvi"]), 2),
                    round(float(row["valuation_score"]), 2),
                    round(float(row["risk_score"]), 2),
                    regime_of(float(row["mvi"])),
                    Json(_json_safe(factors)),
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

    revoked = 0
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT status, evidence_hash
              FROM bp_mvi_publication
             WHERE method_version = %s
             FOR UPDATE
            """,
            (method_version,),
        )
        publication = cur.fetchone()
        if (
            publication is not None
            and publication[0] == "approved"
            and publication[1] != evidence_hash
        ):
            cur.execute(
                """
                UPDATE bp_mvi_publication
                   SET status = 'revoked',
                       revoked_at = COALESCE(revoked_at, now()),
                       updated_at = now(),
                       notes = trim(both ' ' from
                           COALESCE(notes, '') ||
                           ' 96 auto-revoke: material MVI re-evaluation')
                 WHERE method_version = %s
                   AND status = 'approved'
                """,
                (method_version,),
            )
            revoked = 1
    return {
        "applied": True,
        "rows_written": len(records),
        "evidence_stored": True,
        "evidence_hash": evidence_hash,
        "revoked": revoked,
    }


__all__ = [
    "METHOD_VERSION",
    "BROAD_INDICES",
    "BENCHMARK_CODE",
    "HORIZON_SESSIONS",
    "THRESHOLDS",
    "trailing_centile",
    "select_quote_series",
    "select_valuation_source",
    "compute_valuation_panel",
    "compute_risk_panel",
    "compute_features",
    "build_forward_labels",
    "evaluate_validation",
    "compute_daily_mvi",
    "regime_of",
    "evidence_hash_of",
    "load_trading_days",
    "load_valuation_rows",
    "load_quote_rows",
    "run_research",
    "persist_research",
]
