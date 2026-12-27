"""历史压力窗口与逐项亏损归因。

口径:
  - 窗口首日 V0 = 前一交易日收盘（真实建仓首日为 1）；
  - 资产贡献 = Σ_t (V(t-1)/V0) * w_i(t) * r_i(t)；
  - 费用贡献 = -Σ_t (V(t-1)/V0) * (1+gross_t) * costRate_t；
  - residual = 窗口净值收益 - 所有资产贡献 - 费用贡献。
百分比均为百分点，asset contribution 保留正负号，fee_pct 为负。
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

STRESS_SCENARIOS: tuple[dict[str, str], ...] = (
    {"label": "2015年股灾", "start_date": "2015-06-12", "end_date": "2015-08-26"},
    {"label": "2020年疫情冲击", "start_date": "2020-01-23", "end_date": "2020-03-23"},
    {"label": "2022年下跌", "start_date": "2022-01-04", "end_date": "2022-04-26"},
    {"label": "2024年1月回撤", "start_date": "2024-01-02", "end_date": "2024-02-05"},
)


def _ts(value) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.tzinfo is not None:
        ts = ts.tz_localize(None)
    return ts.normalize()


def _prepare(
    daily_weights: pd.DataFrame,
    asset_returns: Optional[pd.DataFrame],
    nav: pd.Series,
    daily_costs: Optional[pd.Series],
):
    if daily_weights is None or nav is None:
        return None
    nav_s = pd.Series(nav, dtype=float).dropna()
    if nav_s.empty:
        return None
    nav_index = pd.DatetimeIndex(pd.to_datetime(nav_s.index)).normalize()
    nav_s = pd.Series(nav_s.to_numpy(dtype=float), index=nav_index)
    if nav_s.index.has_duplicates:
        nav_s = nav_s[~nav_s.index.duplicated(keep="last")]
    nav_s = nav_s.sort_index()

    weights = daily_weights.copy()
    weights.index = pd.DatetimeIndex(pd.to_datetime(weights.index)).normalize()
    if weights.index.has_duplicates:
        weights = weights[~weights.index.duplicated(keep="last")]
    weights = weights.reindex(nav_s.index).fillna(0.0)
    assets = list(weights.columns)
    if not assets:
        return None

    if asset_returns is None:
        returns = pd.DataFrame(0.0, index=nav_s.index, columns=assets)
    else:
        returns = asset_returns.copy()
        returns.index = pd.DatetimeIndex(pd.to_datetime(returns.index)).normalize()
        if returns.index.has_duplicates:
            returns = returns[~returns.index.duplicated(keep="last")]
        returns = (
            returns.reindex(index=nav_s.index, columns=assets)
            .replace([np.inf, -np.inf], np.nan)
            .fillna(0.0)
        )

    if daily_costs is None:
        costs = pd.Series(0.0, index=nav_s.index, dtype=float)
    else:
        costs = pd.Series(daily_costs, dtype=float)
        costs.index = pd.DatetimeIndex(pd.to_datetime(costs.index)).normalize()
        if costs.index.has_duplicates:
            costs = costs[~costs.index.duplicated(keep="last")]
        costs = costs.reindex(nav_s.index).fillna(0.0)

    return nav_s, weights, returns, costs, assets


def _window_result(prep, label: str, start_date, end_date) -> Optional[dict]:
    nav_s, weights, returns, costs, assets = prep
    start_ts, end_ts = _ts(start_date), _ts(end_date)
    if end_ts < start_ts:
        return None
    idx = nav_s.index
    mask = (idx >= start_ts) & (idx <= end_ts)
    dates = idx[mask]
    if len(dates) == 0:
        return None

    first_pos = int(idx.get_indexer([dates[0]])[0])
    last_pos = int(idx.get_indexer([dates[-1]])[0])
    v0 = 1.0 if first_pos == 0 else float(nav_s.iloc[first_pos - 1])
    vt = float(nav_s.iloc[last_pos])
    if not np.isfinite(v0) or v0 <= 0.0 or not np.isfinite(vt):
        return None

    contrib = np.zeros(len(assets), dtype=float)
    fee_amount = 0.0
    for pos in range(first_pos, last_pos + 1):
        v_before = 1.0 if pos == 0 else float(nav_s.iloc[pos - 1])
        scale = v_before / v0
        cost = float(costs.iloc[pos])
        if pos == 0:
            # 建仓首日持仓不参与当日收益：只计费用，资产贡献为 0。
            gross = 0.0
        else:
            w = weights.iloc[pos].to_numpy(dtype=float)
            r = returns.iloc[pos].to_numpy(dtype=float)
            gross = float(np.dot(w, r))
            contrib += scale * w * r
        if cost:
            fee_amount += scale * (1.0 + gross) * cost

    contributions = [
        {"symbol": str(asset), "contribution_pct": float(value * 100.0)}
        for asset, value in zip(assets, contrib)
    ]
    contributions.sort(key=lambda item: -item["contribution_pct"])

    total_pct = float((vt / v0 - 1.0) * 100.0)
    fee_pct = float(-fee_amount * 100.0) if fee_amount else 0.0
    explained = sum(item["contribution_pct"] for item in contributions) + fee_pct
    residual_pct = float(total_pct - explained)
    return {
        "label": label,
        "start_date": dates[0].date().isoformat(),
        "end_date": dates[-1].date().isoformat(),
        "return_pct": total_pct,
        "fee_pct": fee_pct,
        "residual_pct": residual_pct,
        "contributions": contributions,
    }


def compute_stress_window(
    daily_weights: pd.DataFrame,
    asset_returns: Optional[pd.DataFrame],
    nav: pd.Series,
    daily_costs: Optional[pd.Series] = None,
    *,
    label: str = "",
    start_date,
    end_date,
) -> Optional[dict]:
    """计算单个用户指定窗口的逐项压力归因。"""
    prep = _prepare(daily_weights, asset_returns, nav, daily_costs)
    if prep is None:
        return None
    return _window_result(prep, label, start_date, end_date)


def _max_drawdown_window(prep) -> Optional[dict]:
    nav_s, _weights, _returns, _costs, _assets = prep
    values = nav_s.to_numpy(dtype=float)
    idx = nav_s.index
    peak_value = 1.0
    peak_pos = -1
    best_peak_pos = -1
    trough_pos = -1
    max_dd = 0.0
    for pos, value in enumerate(values):
        if value > peak_value:
            peak_value = value
            peak_pos = pos
        if peak_value > 0.0:
            drawdown = value / peak_value - 1.0
            if drawdown < max_dd - 1e-15:
                max_dd = drawdown
                best_peak_pos = peak_pos
                trough_pos = pos
    if trough_pos < 0 or max_dd >= -1e-15:
        return None
    start_pos = best_peak_pos + 1
    if start_pos > trough_pos:
        start_pos = trough_pos
    return _window_result(prep, "最大回撤", idx[start_pos], idx[trough_pos])


def compute_stress_windows(
    daily_weights: pd.DataFrame,
    asset_returns: Optional[pd.DataFrame],
    nav: pd.Series,
    daily_costs: Optional[pd.Series] = None,
    *,
    scenarios: Optional[tuple[dict, ...] | list[dict]] = None,
    include_max_drawdown: bool = True,
) -> list[dict]:
    """预计算全部已覆盖的固定历史压力窗口及最大回撤窗口。"""
    prep = _prepare(daily_weights, asset_returns, nav, daily_costs)
    if prep is None:
        return []
    nav_s = prep[0]
    idx = nav_s.index
    range_start, range_end = idx[0], idx[-1]
    out: list[dict] = []
    specs = STRESS_SCENARIOS if scenarios is None else scenarios
    for spec in specs:
        label = str(spec["label"])
        start_ts, end_ts = _ts(spec["start_date"]), _ts(spec["end_date"])
        if end_ts < range_start or start_ts > range_end:
            continue
        actual_start = max(start_ts, range_start)
        actual_end = min(end_ts, range_end)
        if not ((idx >= actual_start) & (idx <= actual_end)).any():
            continue
        partial = start_ts < range_start or end_ts > range_end
        window_label = f"{label}（部分覆盖）" if partial else label
        result = _window_result(prep, window_label, actual_start, actual_end)
        if result is not None:
            out.append(result)
    if include_max_drawdown:
        result = _max_drawdown_window(prep)
        if result is not None:
            out.append(result)
    return out
