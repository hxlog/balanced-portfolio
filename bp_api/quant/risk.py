"""资产风险指标：252 日年化波动率 + 市场匹配 Beta。

纯计算模块，不连接数据库、不写库，便于单测。

口径（与用户 2026-12-12 决策一致）：
- 近一年 = 最近 252 个日收益；波动率 = std(ddof=1) * sqrt(252) * 100；
- Beta = cov(asset, bench, ddof=1) / var(bench, ddof=1)，按共同交易日对齐后取最后 252 个收益；
- 本币口径：A 股/ETF 对沪深300（CNY），港股对恒生（HKD），不做汇率折算；
- hfq 后复权为主；hfq 落后 bfq 超过 5 个交易日时降级 bfq；
- ETF hfq 允许拼接 ETL 维护的 :factor 增量行；跨源拼接必须先通过重叠日价格校验。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Optional

import numpy as np
import pandas as pd

TRADING_DAYS = 252
DEFAULT_WINDOW = 252
MIN_OBS = 60
STALE_TRADING_DAYS = 5
OVERLAP_TOL = 0.001

KIND_STOCK = "stock"
KIND_ETF = "etf"
KIND_INDEX = "index"


@dataclass(frozen=True)
class SeriesResult:
    """一条价格序列及其来源/口径元信息。"""

    series: pd.Series
    sources: tuple[str, ...] = ()
    basis: str = "hfq"

    @property
    def last_date(self) -> Optional[date]:
        if self.series.empty:
            return None
        return self.series.index[-1]


def _frame(rows: Iterable[tuple]) -> pd.DataFrame:
    """(source, trade_date, close) -> 清洗后的 DataFrame。"""
    cleaned: list[tuple[str, date, float]] = []
    for row in rows:
        try:
            source, trade_date, close = row
        except (TypeError, ValueError):
            continue
        if close is None:
            continue
        try:
            value = float(close)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value) or value <= 0:
            continue
        cleaned.append((str(source or ""), trade_date, value))
    if not cleaned:
        return pd.DataFrame(columns=["source", "trade_date", "close"])
    frame = pd.DataFrame(cleaned, columns=["source", "trade_date", "close"])
    frame = frame[frame["source"] != ""]
    frame["trade_date"] = pd.to_datetime(frame["trade_date"]).dt.date
    frame = frame.drop_duplicates(["source", "trade_date"], keep="last")
    return frame.sort_values(["trade_date", "source"]).reset_index(drop=True)


def _series_of(frame: pd.DataFrame, source: str) -> pd.Series:
    part = frame[frame["source"] == source]
    if part.empty:
        return pd.Series(dtype=float)
    series = part.drop_duplicates("trade_date").set_index("trade_date")["close"]
    return series.sort_index().astype(float)


def _overlap_ok(
    primary: pd.Series, extra: pd.Series, tol: float = OVERLAP_TOL, tail: int = 5
) -> bool:
    """最近若干重叠日价格是否一致（相对差 <= tol）。

    跨源历史修订（如 HSI 东财 vs 腾讯个别日期差 0.14%）不应阻止「补最新几天」；
    拼接只依赖交界处连续性，故只校验最近的 tail 个共同交易日。
    """
    if primary.empty or extra.empty:
        return False
    common = primary.index.intersection(extra.index)
    if len(common) == 0:
        return False
    common = sorted(common)[-max(1, tail):]
    left = primary.loc[common].astype(float).to_numpy()
    right = extra.loc[common].astype(float).to_numpy()
    scale = np.maximum(np.abs(left), 1e-9)
    return bool(np.all(np.abs(left - right) <= tol * scale))


def _append_newer(series: pd.Series, extra: pd.Series) -> pd.Series:
    newer = extra[extra.index > series.index[-1]] if not series.empty else extra
    if newer.empty:
        return series
    merged = pd.concat([series, newer])
    return merged[~merged.index.duplicated(keep="last")].sort_index()


def _splice_pending(
    series: pd.Series,
    sources: list[str],
    regular: pd.DataFrame,
    stats: pd.DataFrame,
    *,
    exclude: set[str],
) -> tuple[pd.Series, list[str]]:
    """按末尾日期从近到远迭代，重叠日校验通过后把更晚的行拼到序列末尾。"""
    pending = {src for src in stats.index if src not in exclude}
    changed = True
    while changed and pending:
        changed = False
        for source in sorted(pending, key=lambda s: stats.loc[s, "last"]):
            part = _series_of(regular, source)
            if part.empty or (not series.empty and part.index[-1] <= series.index[-1]):
                pending.discard(source)
                continue
            if _overlap_ok(series, part):
                series = _append_newer(series, part)
                sources.append(source)
                pending.discard(source)
                changed = True
                break
    return series, sources


def select_series(rows: Iterable[tuple], kind: str, adjust: str) -> SeriesResult:
    """按项目口径选择一条价格序列。

    - 股票：取行数最多的常规源（不含 ":"）；bfq 兜底时允许按重叠日校验后拼接更新的源。
    - ETF hfq：常规源基数 + ":factor" 增量行（ETL 维护）；无 factor 时退化为常规源拼接。
    - 指数：常规源主序列 + 重叠日校验后的更新行（如 HSI 东财历史 + 腾讯近期）。
    """
    frame = _frame(rows)
    if frame.empty:
        return SeriesResult(pd.Series(dtype=float), (), adjust)

    is_special = frame["source"].str.contains(":", regex=False)
    regular = frame[~is_special]
    special = frame[is_special]
    if regular.empty:
        regular = frame.copy()

    stats = regular.groupby("source").agg(last=("trade_date", "max"), n=("trade_date", "count"))
    primary = sorted(stats.index, key=lambda s: (stats.loc[s, "n"], stats.loc[s, "last"]), reverse=True)[0]
    series = _series_of(regular, primary)
    sources: list[str] = [primary]

    if kind == KIND_ETF and adjust == "hfq":
        factor = special[special["source"].str.endswith(":factor", na=False)]
        for source in factor["source"].unique():
            part = _series_of(factor, source)
            if part.empty:
                continue
            cutoff = series.index[-1] if not series.empty else part.index[0]
            if part.index[-1] <= cutoff:
                continue
            series = _append_newer(series, part)
            sources.append(source)
        if len(sources) == 1:
            series, sources = _splice_pending(series, sources, regular, stats, exclude=set(sources))
    elif kind == KIND_INDEX or adjust == "bfq":
        series, sources = _splice_pending(series, sources, regular, stats, exclude=set(sources))

    series = series[~series.index.duplicated(keep="last")].sort_index().astype(float)
    return SeriesResult(series, tuple(sources), adjust)


def annualized_vol(returns: pd.Series, trading_days: int = TRADING_DAYS) -> Optional[float]:
    """年化波动率（百分数）。样本 < 2 返回 None。"""
    values = pd.to_numeric(returns, errors="coerce").dropna()
    if len(values) < 2:
        return None
    std = float(values.std(ddof=1))
    if not math.isfinite(std):
        return None
    return std * math.sqrt(trading_days) * 100.0


def beta(asset_returns: pd.Series, bench_returns: pd.Series) -> Optional[float]:
    """Beta = cov / var（ddof=1）。样本 < 2 或基准方差为 0 返回 None。"""
    frame = pd.concat(
        [
            pd.to_numeric(asset_returns, errors="coerce").rename("asset"),
            pd.to_numeric(bench_returns, errors="coerce").rename("bench"),
        ],
        axis=1,
        join="inner",
    ).dropna()
    if len(frame) < 2:
        return None
    x = frame["asset"].to_numpy(dtype=float)
    y = frame["bench"].to_numpy(dtype=float)
    var = float(np.var(y, ddof=1))
    if not math.isfinite(var) or var <= 1e-12:
        return None
    cov = float(np.cov(x, y, ddof=1)[0][1])
    value = cov / var
    return value if math.isfinite(value) else None


def aligned_returns(asset: pd.Series, bench: pd.Series) -> pd.DataFrame:
    """共同交易日上的日收益（内连接后 pct_change）。"""
    if asset.empty or bench.empty:
        return pd.DataFrame(columns=["asset", "bench"])
    common = asset.index.intersection(bench.index)
    if len(common) < 2:
        return pd.DataFrame(columns=["asset", "bench"])
    frame = pd.concat(
        [asset.loc[common].rename("asset"), bench.loc[common].rename("bench")], axis=1
    ).sort_index()
    return frame.pct_change().dropna()


def trading_days_between(calendar: Iterable[date], start: Optional[date], end: Optional[date]) -> int:
    """calendar 中 start < d <= end 的交易日数。"""
    if start is None or end is None or end <= start:
        return 0
    return sum(1 for day in calendar if start < day <= end)


def compute_asset_risk(
    asset: pd.Series,
    bench: pd.Series,
    *,
    window: int = DEFAULT_WINDOW,
    trading_days: int = TRADING_DAYS,
) -> dict:
    """计算单只资产的波动率与市场匹配 Beta（不含状态判断）。"""
    asset_returns = asset.pct_change().dropna() if not asset.empty else pd.Series(dtype=float)
    vol_n = min(window, len(asset_returns))
    vol_value = annualized_vol(asset_returns.iloc[-window:], trading_days) if vol_n >= MIN_OBS else None
    frame = aligned_returns(asset, bench)
    beta_n = min(window, len(frame))
    beta_value = None
    if beta_n >= MIN_OBS:
        beta_value = beta(frame["asset"].iloc[-window:], frame["bench"].iloc[-window:])
    return {
        "vol_1y": None if vol_value is None else round(vol_value, 4),
        "vol_n": int(vol_n),
        "beta": None if beta_value is None else round(beta_value, 4),
        "beta_n": int(beta_n),
        "as_of": asset.index[-1] if not asset.empty else None,
        "benchmark_as_of": bench.index[-1] if not bench.empty else None,
    }
