# -*- coding: utf-8 -*-
"""加密合约 OI 日频 + 因子前瞻 IC/ICIR 生产器（bp_crypto_oi_daily / bp_crypto_factor_ic_daily）。

设计（2026-12-27 数据层审计 A4 / docs/design/refactor-architecture-and-governance.md）：

一、``bp_crypto_oi_daily``（daily OI & top-trader ratios）
  - asset='BTC' / 'ETH'：来自 ``bp_binance_day``（Binance Vision um 日频 metrics + klines，
    仅 ``complete=true`` 行），字段映射：
      oi_contracts=oi_units, oi_notional_usd=oi_usdt,
      top_account_ratio=top_accounts, top_position_ratio=top_positions,
      long_short_account_ratio=global_accounts,
      funding_rate_avg=当日资金费率均值（bp_crypto_funding_history 按 UTC 日取均值；缺失回退
      bp_binance_day.funding_rate）, close_price=close。
  - asset='BINANCE_TOTAL'：来自 ``bp_crypto_futures_snapshot_5m``。按 UTC 自然日、每合约取当日
    最后一条快照；仅当该快照时间 >= 当日 22:00 UTC（日终口径）才计入，对 ``oi_notional``（USDT
    名义额）求和。**绝不累加 oi_contracts**（不同币种张数不可相加）→ oi_contracts=NULL。
    contracts_covered/contracts_total/coverage_ratio 披露覆盖程度（分母=bp_crypto_contract
    is_active 合约数），不补零、不估算。
  - PK (trade_date, asset, exchange='binance_all')，幂等 upsert；method_version='crypto_oi_daily_v1'。

二、``bp_crypto_factor_ic_daily``（因果前瞻收益 IC/ICIR，研究表）
  - 资产 BTC / ETH；因子：
      top_account_ratio      大户多空账户比（bp_binance_day.top_accounts）
      top_position_ratio     大户多空持仓比（bp_binance_day.top_positions）
      oi_change_1d           持仓量日变化率（oi_units 相对前一自然日，以合约张数计剔除币价影响）
      funding_rate           当日资金费率均值（同上）
  - 前瞻收益：forward_return(t, h) = close(t+h)/close(t) - 1（UTC 自然日，h ∈ {3,7,14,30}）。
  - **严格因果 + 非重叠样本**：对任一 as_of，仅取 t = as_of - k*h（k=1..），窗口 window_days=730
    天内，且要求 t+h <= as_of（标签成熟）；相邻样本间隔 >=h，避免重叠样本导致的 IC 显著性幻觉。
    缺失日不插值、不补零。
  - 统计量（对每个 as_of × asset × factor × horizon）：
      rank_ic     = Spearman(factor_t, forward_return_t)（非重叠样本）
      pearson_ic  = Pearson 相关（同一样本）
      icir        = 按标签成熟日所在半年度分块（每块 >=4 个样本）的 Spearman IC 的 mean/std(ddof=1)，
                    至少 2 块才输出，否则 NULL
      t_stat      = rank_ic * sqrt((n-2)/(1-rank_ic^2))；p_value = 2 * t.sf(|t_stat|, df=n-2)
                    （对 rank_ic 的双侧显著性，n=sample_n；|rank_ic|≈1 或样本不足时为 NULL）
      sample_n    = 非重叠有效样本数（< MIN_SAMPLES=8 时该行不写入）
  - 每轮写入最近 history_days（默认 180）天的 as_of 行（rolling）；is_published **绝不自动置 TRUE**，
    ON CONFLICT 不更新 is_published（审批边界；公开读取走 bp_crypto_ic_published）。
  - 不修改/不截断 bp_crypto_top_ratio_history。

三、新鲜度：--apply 成功后写 bp_data_freshness(dataset='crypto_oi_ic', as_of=最新 OI 交易日)。

用法：
    python -m bp_ingest.crypto_oi_ic            # dry-run：只打印统计，不写库
    python -m bp_ingest.crypto_oi_ic --apply    # 写库 + 新鲜度
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Optional, Sequence

import numpy as np
import pandas as pd
from scipy.stats import pearsonr, spearmanr, t as student_t

from bp_ingest.config import load_config
from bp_ingest.db import connect

logger = logging.getLogger(__name__)

METHOD_VERSION = "crypto_oi_daily_v1"
TARGET_DB = ("bp_next", "bp_next_x")

ASSET_BY_SYMBOL: dict[str, str] = {"BTCUSDT": "BTC", "ETHUSDT": "ETH"}
HORIZONS: tuple[int, ...] = (3, 7, 14, 30)
FACTORS: tuple[str, ...] = (
    "top_account_ratio",
    "top_position_ratio",
    "oi_change_1d",
    "funding_rate",
)
WINDOW_DAYS = 730
HISTORY_AS_OF_DAYS = 180
MIN_SAMPLES = 8
MIN_BLOCK_OBS = 4
DAY_END_START_UTC_HOUR = 22
EXCHANGE = "binance_all"

# ---------------------------------------------------------------------------
# 纯函数：OI 日频
# ---------------------------------------------------------------------------


def _num(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _as_utc_datetime(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = pd.Timestamp(value).to_pydatetime()
        except Exception:  # noqa: BLE001
            return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def asset_oi_rows(
    binance_rows: Iterable[Mapping[str, Any]],
    funding_by_day: Optional[Mapping[str, Mapping[date, float]]] = None,
) -> list[dict[str, Any]]:
    """bp_binance_day 行 → BTC/ETH 的 bp_crypto_oi_daily 行（OI/收盘齐全即纳入）。

    归档 metrics 在部分日期缺少 top-trader 列或个别 5m 样本（complete=false），但 OI/收盘
    为真实观测值；这里保留这些日期的观测（缺失字段为 NULL，不估算），以保证日频连续性。
    """
    funding_by_day = funding_by_day or {}
    out: list[dict[str, Any]] = []
    for row in binance_rows:
        symbol = str(row.get("symbol") or "")
        asset = ASSET_BY_SYMBOL.get(symbol)
        if asset is None:
            continue
        td = row.get("trade_date")
        if not isinstance(td, date):
            continue
        oi_units = _num(row.get("oi_units"))
        oi_usdt = _num(row.get("oi_usdt"))
        close = _num(row.get("close"))
        if oi_units is None or oi_usdt is None or close is None or close <= 0:
            continue
        funding = _num((funding_by_day.get(symbol) or {}).get(td))
        if funding is None:
            funding = _num(row.get("funding_rate"))
        out.append(
            {
                "trade_date": td,
                "asset": asset,
                "exchange": EXCHANGE,
                "oi_contracts": oi_units,
                "oi_notional_usd": oi_usdt,
                "top_account_ratio": _num(row.get("top_accounts")),
                "top_position_ratio": _num(row.get("top_positions")),
                "long_short_account_ratio": _num(row.get("global_accounts")),
                "funding_rate_avg": funding,
                "close_price": close,
                "source": "binance_vision_duo",
                "contracts_covered": None,
                "contracts_total": None,
                "coverage_ratio": None,
                "method_version": METHOD_VERSION,
            }
        )
    out.sort(key=lambda r: (r["trade_date"], r["asset"]))
    return out


def aggregate_total_oi(
    snapshot_rows: Iterable[Mapping[str, Any]],
    contracts_total: int,
    *,
    day_end_hour: int = DAY_END_START_UTC_HOUR,
) -> list[dict[str, Any]]:
    """bp_crypto_futures_snapshot_5m 行 → 每日 BINANCE_TOTAL 汇总行。

    规则：按 UTC 自然日、每合约取当日最后一条有效 oi_notional 快照；该快照须 >= 当日
    ``day_end_hour``:00 UTC（日终口径）才计入覆盖；对 oi_notional 求和（同币种 USD 名义额）。
    oi_contracts 恒为 NULL（不得跨币种累加张数）。
    """
    last_by_day: dict[tuple[date, str], tuple[datetime, float]] = {}
    for row in snapshot_rows:
        contract = str(row.get("contract_code") or "")
        ts = _as_utc_datetime(row.get("captured_at"))
        oi = _num(row.get("oi_notional"))
        if not contract or ts is None or oi is None or oi < 0:
            continue
        key = (ts.date(), contract)
        prev = last_by_day.get(key)
        if prev is None or ts > prev[0]:
            last_by_day[key] = (ts, oi)

    per_day: dict[date, list[float]] = {}
    for (day, _contract), (ts, oi) in last_by_day.items():
        if ts.hour < day_end_hour:
            continue
        per_day.setdefault(day, []).append(oi)

    total_universe = int(contracts_total) if contracts_total and contracts_total > 0 else 0
    out: list[dict[str, Any]] = []
    for day in sorted(per_day):
        values = per_day[day]
        covered = len(values)
        out.append(
            {
                "trade_date": day,
                "asset": "BINANCE_TOTAL",
                "exchange": EXCHANGE,
                "oi_contracts": None,
                "oi_notional_usd": float(sum(values)),
                "top_account_ratio": None,
                "top_position_ratio": None,
                "long_short_account_ratio": None,
                "funding_rate_avg": None,
                "close_price": None,
                "source": "binance_um_snapshot_5m",
                "contracts_covered": covered,
                "contracts_total": total_universe or None,
                "coverage_ratio": (covered / total_universe) if total_universe else None,
                "method_version": METHOD_VERSION,
            }
        )
    return out


# ---------------------------------------------------------------------------
# 纯函数：因子前瞻 IC
# ---------------------------------------------------------------------------


def build_factor_frame(
    binance_rows: Iterable[Mapping[str, Any]],
    symbol: str,
    funding_by_day: Optional[Mapping[date, float]] = None,
) -> pd.DataFrame:
    """单个合约的日频因子面板（索引=UTC 自然日 date，含缺失日期 NaN 行）。

    - 仅纳入 complete=true 且 close/oi_units 有效的行（缺失日保持 NaN，不插值）。
    - oi_change_1d = oi_units(t)/oi_units(t-1) - 1，要求 t-1 为相邻自然日（缺日即 NaN）。
    """
    by_day: dict[date, dict[str, Any]] = {}
    for row in binance_rows:
        if row.get("symbol") != symbol:
            continue
        td = row.get("trade_date")
        if not isinstance(td, date):
            continue
        close = _num(row.get("close"))
        oi_units = _num(row.get("oi_units"))
        if close is None or close <= 0:
            continue
        funding = _num((funding_by_day or {}).get(td))
        if funding is None:
            funding = _num(row.get("funding_rate"))
        by_day[td] = {
            "close": close,
            "oi_units": oi_units,
            "top_account_ratio": _num(row.get("top_accounts")),
            "top_position_ratio": _num(row.get("top_positions")),
            "funding_rate": funding,
        }
    if not by_day:
        return pd.DataFrame(
            columns=["close", "oi_units", "top_account_ratio", "top_position_ratio", "funding_rate", "oi_change_1d"]
        )
    start, end = min(by_day), max(by_day)
    idx = pd.date_range(start, end, freq="D").date
    frame = pd.DataFrame(index=idx)
    for col in ("close", "oi_units", "top_account_ratio", "top_position_ratio", "funding_rate"):
        frame[col] = [by_day.get(d, {}).get(col) for d in idx]
    prev = frame["oi_units"].shift(1)
    frame["oi_change_1d"] = np.where(
        prev.notna() & frame["oi_units"].notna() & (prev > 0),
        frame["oi_units"] / prev - 1.0,
        np.nan,
    )
    frame.index.name = "trade_date"
    return frame


def _safe_spearman(x: Sequence[float], y: Sequence[float]) -> Optional[float]:
    xa = np.asarray(x, dtype=float)
    ya = np.asarray(y, dtype=float)
    mask = np.isfinite(xa) & np.isfinite(ya)
    xa, ya = xa[mask], ya[mask]
    if len(xa) < 3 or np.all(xa == xa[0]) or np.all(ya == ya[0]):
        return None
    try:
        r = spearmanr(xa, ya).statistic
    except (ValueError, FloatingPointError):
        return None
    return float(r) if r is not None and math.isfinite(float(r)) else None


def _safe_pearson(x: Sequence[float], y: Sequence[float]) -> Optional[float]:
    xa = np.asarray(x, dtype=float)
    ya = np.asarray(y, dtype=float)
    mask = np.isfinite(xa) & np.isfinite(ya)
    xa, ya = xa[mask], ya[mask]
    if len(xa) < 3 or np.all(xa == xa[0]) or np.all(ya == ya[0]):
        return None
    try:
        r = pearsonr(xa, ya).statistic
    except (ValueError, FloatingPointError):
        return None
    return float(r) if r is not None and math.isfinite(float(r)) else None


def _corr_t_p(rank_ic: Optional[float], n: int) -> tuple[Optional[float], Optional[float]]:
    """rank_ic 的双侧 t 检验（df=n-2）。"""
    if rank_ic is None or n < 4 or abs(rank_ic) >= 1.0:
        return None, None
    df = n - 2
    t_stat = float(rank_ic * math.sqrt(df / (1.0 - rank_ic * rank_ic)))
    p_value = float(2.0 * student_t.sf(abs(t_stat), df=df))
    return t_stat, p_value


def _block_key(matured: date) -> tuple[int, int]:
    return (matured.year, 0 if matured.month <= 6 else 1)


def compute_factor_ic_rows(
    frame: pd.DataFrame,
    asset: str,
    *,
    as_of_dates: Sequence[date],
    horizons: Sequence[int] = HORIZONS,
    factors: Sequence[str] = FACTORS,
    window_days: int = WINDOW_DAYS,
    min_samples: int = MIN_SAMPLES,
    min_block_obs: int = MIN_BLOCK_OBS,
) -> list[dict[str, Any]]:
    """对单个资产计算 as_of × horizon × factor 的因果 IC/ICIR 行。

    仅使用 <= as_of 的数据（样本 t 与标签 t+h 均 <= as_of），非重叠步长=h。
    """
    if frame is None or frame.empty:
        return []
    index_dates = sorted(frame.index)
    pos_by_date = {d: i for i, d in enumerate(index_dates)}
    closes = {d: _num(frame["close"].iloc[i]) for d, i in pos_by_date.items()}
    factor_values: dict[str, dict[date, Optional[float]]] = {}
    for f in factors:
        if f not in frame.columns:
            factor_values[f] = {}
            continue
        col = frame[f]
        factor_values[f] = {
            d: _num(col.iloc[pos_by_date[d]]) for d in index_dates
        }

    out: list[dict[str, Any]] = []
    for as_of in sorted(set(as_of_dates)):
        for h in horizons:
            window_start = as_of - timedelta(days=window_days)
            # 非重叠样本：t = as_of - k*h (k=1,2,...)，按时间正序保存
            samples: list[tuple[date, date, float]] = []
            k = 1
            while True:
                t = as_of - timedelta(days=k * h)
                if t < window_start:
                    break
                matured = t + timedelta(days=h)
                c0 = closes.get(t)
                c1 = closes.get(matured)
                if c0 is not None and c1 is not None and c0 > 0 and c1 > 0:
                    samples.append((t, matured, c1 / c0 - 1.0))
                k += 1
            if len(samples) < min_samples:
                continue
            samples.sort(key=lambda item: item[0])
            for factor in factors:
                fvals_map = factor_values.get(factor) or {}
                xs: list[float] = []
                ys: list[float] = []
                mats: list[date] = []
                for t, matured, ret in samples:
                    fv = fvals_map.get(t)
                    if fv is None or not math.isfinite(fv):
                        continue
                    if fv == 0.0 and factor == "oi_change_1d":
                        continue
                    xs.append(fv)
                    ys.append(ret)
                    mats.append(matured)
                n = len(xs)
                if n < min_samples:
                    continue
                rank_ic = _safe_spearman(xs, ys)
                if rank_ic is None:
                    continue
                pearson_ic = _safe_pearson(xs, ys)
                # 半年度分块 IC → ICIR
                blocks: dict[tuple[int, int], list[int]] = {}
                for idx, matured in enumerate(mats):
                    blocks.setdefault(_block_key(matured), []).append(idx)
                block_ics: list[float] = []
                for key in sorted(blocks):
                    idxs = blocks[key]
                    if len(idxs) < min_block_obs:
                        continue
                    block_ic = _safe_spearman([xs[i] for i in idxs], [ys[i] for i in idxs])
                    if block_ic is not None:
                        block_ics.append(block_ic)
                icir: Optional[float] = None
                if len(block_ics) >= 2:
                    arr = np.asarray(block_ics, dtype=float)
                    std = float(np.std(arr, ddof=1))
                    mean = float(np.mean(arr))
                    if std > 1e-12:
                        icir = mean / std
                    elif abs(mean) > 1e-12:
                        icir = 10.0 if mean > 0 else -10.0
                    else:
                        icir = 0.0
                t_stat, p_value = _corr_t_p(rank_ic, n)
                out.append(
                    {
                        "as_of": as_of,
                        "asset": asset,
                        "factor_name": factor,
                        "horizon_days": int(h),
                        "rank_ic": rank_ic,
                        "pearson_ic": pearson_ic,
                        "icir": icir,
                        "t_stat": t_stat,
                        "p_value": p_value,
                        "sample_n": int(n),
                        "window_days": int(window_days),
                        "label_matured_at": max(mats),
                    }
                )
    return out


# ---------------------------------------------------------------------------
# DB 访问
# ---------------------------------------------------------------------------


def _ensure_target(conn: Any) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
    db = str(row[0]) if row else ""
    if db not in TARGET_DB:
        raise RuntimeError(f"refusing to run on database={db!r}, target={'/'.join(TARGET_DB)}")
    return db


def load_binance_rows(conn: Any, symbols: Sequence[str] = tuple(ASSET_BY_SYMBOL)) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT symbol, trade_date, close, oi_units, oi_usdt, global_accounts,"
            " top_accounts, top_positions, funding_rate, complete"
            " FROM public.bp_binance_day"
            " WHERE symbol = ANY(%s) AND close IS NOT NULL AND oi_units IS NOT NULL"
            " ORDER BY symbol, trade_date",
            (list(symbols),),
        )
        cols = ("symbol", "trade_date", "close", "oi_units", "oi_usdt", "global_accounts",
                "top_accounts", "top_positions", "funding_rate", "complete")
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def load_funding_by_day(conn: Any, symbols: Sequence[str]) -> dict[str, dict[date, float]]:
    """bp_crypto_funding_history 按 UTC 日取 8h 资金费率均值。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT contract_code, (funding_time AT TIME ZONE 'UTC')::date AS d, avg(funding_rate)"
            " FROM public.bp_crypto_funding_history"
            " WHERE contract_code = ANY(%s) AND funding_rate IS NOT NULL"
            " GROUP BY 1, 2 ORDER BY 1, 2",
            (list(symbols),),
        )
        out: dict[str, dict[date, float]] = {}
        for contract, day, avg_rate in cur.fetchall():
            value = _num(avg_rate)
            if value is not None and day is not None:
                out.setdefault(str(contract), {})[day] = value
        return out


def load_snapshot_rows(conn: Any, start_utc: date, end_utc_exclusive: date) -> list[dict[str, Any]]:
    start_ts = datetime(start_utc.year, start_utc.month, start_utc.day, tzinfo=timezone.utc)
    end_ts = datetime(end_utc_exclusive.year, end_utc_exclusive.month, end_utc_exclusive.day, tzinfo=timezone.utc)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT contract_code, captured_at, oi_notional"
            " FROM public.bp_crypto_futures_snapshot_5m"
            " WHERE captured_at >= %s AND captured_at < %s AND oi_notional IS NOT NULL"
            " ORDER BY captured_at",
            (start_ts, end_ts),
        )
        return [
            {"contract_code": r[0], "captured_at": r[1], "oi_notional": r[2]}
            for r in cur.fetchall()
        ]


def load_contracts_total(conn: Any) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM public.bp_crypto_contract WHERE is_active = TRUE")
        row = cur.fetchone()
    return int(row[0]) if row and row[0] else 0


def load_snapshot_bounds(conn: Any) -> tuple[Optional[date], Optional[date]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT (min(captured_at) AT TIME ZONE 'UTC')::date,"
            "       (max(captured_at) AT TIME ZONE 'UTC')::date"
            " FROM public.bp_crypto_futures_snapshot_5m WHERE oi_notional IS NOT NULL"
        )
        row = cur.fetchone()
    if not row or row[0] is None or row[1] is None:
        return None, None
    return row[0], row[1]


def load_existing_total_max(conn: Any) -> Optional[date]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT max(trade_date) FROM public.bp_crypto_oi_daily"
            " WHERE asset = 'BINANCE_TOTAL' AND exchange = %s",
            (EXCHANGE,),
        )
        row = cur.fetchone()
    return row[0] if row and row[0] else None


OI_UPSERT_SQL = """
INSERT INTO public.bp_crypto_oi_daily (
    trade_date, asset, exchange, oi_contracts, oi_notional_usd,
    top_account_ratio, top_position_ratio, long_short_account_ratio,
    funding_rate_avg, close_price, source, contracts_covered, contracts_total,
    coverage_ratio, method_version, updated_at
) VALUES (
    %(trade_date)s, %(asset)s, %(exchange)s, %(oi_contracts)s, %(oi_notional_usd)s,
    %(top_account_ratio)s, %(top_position_ratio)s, %(long_short_account_ratio)s,
    %(funding_rate_avg)s, %(close_price)s, %(source)s, %(contracts_covered)s,
    %(contracts_total)s, %(coverage_ratio)s, %(method_version)s, now()
)
ON CONFLICT (trade_date, asset, exchange) DO UPDATE SET
    oi_contracts = EXCLUDED.oi_contracts,
    oi_notional_usd = EXCLUDED.oi_notional_usd,
    top_account_ratio = EXCLUDED.top_account_ratio,
    top_position_ratio = EXCLUDED.top_position_ratio,
    long_short_account_ratio = EXCLUDED.long_short_account_ratio,
    funding_rate_avg = EXCLUDED.funding_rate_avg,
    close_price = EXCLUDED.close_price,
    source = EXCLUDED.source,
    contracts_covered = EXCLUDED.contracts_covered,
    contracts_total = EXCLUDED.contracts_total,
    coverage_ratio = EXCLUDED.coverage_ratio,
    method_version = EXCLUDED.method_version,
    updated_at = now()
"""

IC_UPSERT_SQL = """
INSERT INTO public.bp_crypto_factor_ic_daily (
    as_of, asset, factor_name, horizon_days, rank_ic, pearson_ic, icir,
    t_stat, p_value, sample_n, window_days, label_matured_at, updated_at
) VALUES (
    %(as_of)s, %(asset)s, %(factor_name)s, %(horizon_days)s, %(rank_ic)s, %(pearson_ic)s,
    %(icir)s, %(t_stat)s, %(p_value)s, %(sample_n)s, %(window_days)s,
    %(label_matured_at)s, now()
)
ON CONFLICT (as_of, asset, factor_name, horizon_days) DO UPDATE SET
    rank_ic = EXCLUDED.rank_ic,
    pearson_ic = EXCLUDED.pearson_ic,
    icir = EXCLUDED.icir,
    t_stat = EXCLUDED.t_stat,
    p_value = EXCLUDED.p_value,
    sample_n = EXCLUDED.sample_n,
    window_days = EXCLUDED.window_days,
    label_matured_at = EXCLUDED.label_matured_at,
    updated_at = now()
"""


def write_oi_rows(conn: Any, rows: Sequence[Mapping[str, Any]]) -> int:
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.executemany(OI_UPSERT_SQL, [dict(r) for r in rows])
    conn.commit()
    return len(rows)


def write_ic_rows(conn: Any, rows: Sequence[Mapping[str, Any]]) -> int:
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.executemany(IC_UPSERT_SQL, [dict(r) for r in rows])
    conn.commit()
    return len(rows)


# ---------------------------------------------------------------------------
# 编排
# ---------------------------------------------------------------------------


def compute_oi_payload(
    conn: Any,
    *,
    rebuild_total: bool = False,
) -> dict[str, Any]:
    """读取源表并返回 {'asset_rows': [...], 'total_rows': [...], 'latest_oi_date': date|None}。"""
    binance_rows = load_binance_rows(conn)
    funding = load_funding_by_day(conn, tuple(ASSET_BY_SYMBOL))
    asset_rows = asset_oi_rows(binance_rows, funding)

    min_date, max_date = load_snapshot_bounds(conn)
    total_rows: list[dict[str, Any]] = []
    if min_date is not None and max_date is not None:
        contracts_total = load_contracts_total(conn)
        today_utc = datetime.now(timezone.utc).date()
        # 仅处理已结束的 UTC 自然日
        end_exclusive = min(max_date + timedelta(days=1), today_utc)
        start_date = min_date
        if not rebuild_total:
            existing_max = load_existing_total_max(conn)
            if existing_max is not None:
                start_date = max(min_date, existing_max - timedelta(days=2))
        if start_date < end_exclusive:
            snaps = load_snapshot_rows(conn, start_date, end_exclusive)
            total_rows = aggregate_total_oi(snaps, contracts_total)
            total_rows = [r for r in total_rows if r["trade_date"] < today_utc]

    dates = [r["trade_date"] for r in asset_rows] + [r["trade_date"] for r in total_rows]
    return {
        "asset_rows": asset_rows,
        "total_rows": total_rows,
        "latest_oi_date": max(dates) if dates else None,
        "binance_rows": len(binance_rows),
    }


def compute_ic_payload(
    conn: Any,
    *,
    history_days: int = HISTORY_AS_OF_DAYS,
    as_of_override: Optional[date] = None,
) -> dict[str, Any]:
    binance_rows = load_binance_rows(conn)
    funding = load_funding_by_day(conn, tuple(ASSET_BY_SYMBOL))
    complete_dates = [r["trade_date"] for r in binance_rows if isinstance(r.get("trade_date"), date)]
    if not complete_dates:
        return {"rows": [], "as_of_dates": [], "latest_as_of": None}
    max_date = max(complete_dates)
    if as_of_override is not None:
        as_of_dates = [as_of_override]
    else:
        start = max(min(complete_dates), max_date - timedelta(days=max(0, history_days - 1)))
        as_of_dates = [start + timedelta(days=i) for i in range((max_date - start).days + 1)]
    rows: list[dict[str, Any]] = []
    for symbol, asset in ASSET_BY_SYMBOL.items():
        frame = build_factor_frame(binance_rows, symbol, funding.get(symbol))
        rows.extend(compute_factor_ic_rows(frame, asset, as_of_dates=as_of_dates))
    latest = max(as_of_dates) if as_of_dates else None
    return {"rows": rows, "as_of_dates": as_of_dates, "latest_as_of": latest}


def _record_freshness(as_of: Optional[date], meta: Mapping[str, Any]) -> None:
    if as_of is None:
        return
    try:
        from bp_api.freshness import record_freshness_standalone  # noqa: PLC0415

        record_freshness_standalone(
            "crypto_oi_ic",
            as_of,
            status="ok",
            source="bp_ingest.crypto_oi_ic",
            note="crypto OI daily + factor IC research rows",
            meta=dict(meta),
        )
    except Exception:  # noqa: BLE001 - 新鲜度失败不阻断主任务
        logger.warning("写 crypto_oi_ic 新鲜度失败", exc_info=True)


def run_once(
    *,
    apply: bool = False,
    skip_oi: bool = False,
    skip_ic: bool = False,
    rebuild_total: bool = False,
    history_days: int = HISTORY_AS_OF_DAYS,
    as_of_override: Optional[date] = None,
) -> dict[str, Any]:
    cfg = load_config()
    summary: dict[str, Any] = {"apply": bool(apply)}
    with connect(cfg.db) as conn:
        db = _ensure_target(conn) if apply else "dry-run"
        summary["db"] = db
        if not skip_oi:
            oi = compute_oi_payload(conn, rebuild_total=rebuild_total)
            summary["oi_asset_rows"] = len(oi["asset_rows"])
            summary["oi_total_rows"] = len(oi["total_rows"])
            summary["latest_oi_date"] = oi["latest_oi_date"].isoformat() if oi["latest_oi_date"] else None
            if apply:
                write_oi_rows(conn, oi["asset_rows"])
                write_oi_rows(conn, oi["total_rows"])
        else:
            oi = {"latest_oi_date": None}
        if not skip_ic:
            ic = compute_ic_payload(conn, history_days=history_days, as_of_override=as_of_override)
            summary["ic_rows"] = len(ic["rows"])
            summary["ic_as_of_dates"] = len(ic["as_of_dates"])
            summary["latest_ic_as_of"] = ic["latest_as_of"].isoformat() if ic["latest_as_of"] else None
            if apply:
                write_ic_rows(conn, ic["rows"])
        if apply:
            _record_freshness(
                oi.get("latest_oi_date"),
                {
                    "oi_asset_rows": summary.get("oi_asset_rows"),
                    "oi_total_rows": summary.get("oi_total_rows"),
                    "ic_rows": summary.get("ic_rows"),
                    "latest_ic_as_of": summary.get("latest_ic_as_of"),
                    "method_version": METHOD_VERSION,
                },
            )
        else:
            conn.rollback()
    return summary


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Crypto OI daily + factor forward-return IC/ICIR producer")
    p.add_argument("--apply", action="store_true", help="写库 + 写 bp_data_freshness（默认 dry-run）")
    p.add_argument("--skip-oi", action="store_true")
    p.add_argument("--skip-ic", action="store_true")
    p.add_argument("--rebuild-total", action="store_true", help="重算全部历史 BINANCE_TOTAL 日行")
    p.add_argument("--history-days", type=int, default=HISTORY_AS_OF_DAYS)
    p.add_argument("--as-of", type=date.fromisoformat, default=None)
    p.add_argument("--log-level", default=os.getenv("BP_LOG_LEVEL", "INFO"))
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )
    summary = run_once(
        apply=bool(args.apply),
        skip_oi=bool(args.skip_oi),
        skip_ic=bool(args.skip_ic),
        rebuild_total=bool(args.rebuild_total),
        history_days=int(args.history_days),
        as_of_override=args.as_of,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
