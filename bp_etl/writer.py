"""幂等写入 + pct 补全 + 增量覆盖快照。

设计 §5/§8：
- 原始行情表保留 source 维度（审计 + 多源聚合）；写入按主键 UPSERT；
- 源未提供 pct_change 时按库内 prev_close 本地计算（与既有 ingest 规则一致）；
- bp_asset_coverage 改为增量 UPSERT（不再 TRUNCATE 全量重建）。
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Any, Iterable, Sequence

from bp_etl.adapters.base import Bar, NavRow
from bp_etl.adapters.base import AdapterError
from bp_etl.registry import DatasetSpec

_BARE_CODE = re.compile(r"[0-9]{6}")

_BAR_UPSERT: dict[str, str] = {
    "bp_stock_quote_daily": (
        "INSERT INTO bp_stock_quote_daily"
        " (symbol, trade_date, source, adjust, open, high, low, close, volume, amount, pct_change)"
        " VALUES (%(key)s, %(trade_date)s, %(source)s, %(adjust)s, %(open)s, %(high)s,"
        " %(low)s, %(close)s, %(volume)s, %(amount)s, %(pct_change)s)"
        " ON CONFLICT (symbol, trade_date, source, adjust) DO UPDATE SET"
        " open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low, close=EXCLUDED.close,"
        " volume=EXCLUDED.volume, amount=EXCLUDED.amount, pct_change=EXCLUDED.pct_change"
    ),
    "bp_index_quote_daily": (
        "INSERT INTO bp_index_quote_daily"
        " (symbol, trade_date, source, adjust, open, high, low, close, volume, amount, pct_change)"
        " VALUES (%(key)s, %(trade_date)s, %(source)s, %(adjust)s, %(open)s, %(high)s,"
        " %(low)s, %(close)s, %(volume)s, %(amount)s, %(pct_change)s)"
        " ON CONFLICT (symbol, source, adjust, trade_date) DO UPDATE SET"
        " open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low, close=EXCLUDED.close,"
        " volume=EXCLUDED.volume, amount=EXCLUDED.amount, pct_change=EXCLUDED.pct_change"
    ),
    "bp_etf_quote_daily": (
        "INSERT INTO bp_etf_quote_daily"
        " (etf_code, trade_date, source, adjust, open, high, low, close, volume, amount, pct_change)"
        " VALUES (%(key)s, %(trade_date)s, %(source)s, %(adjust)s, %(open)s, %(high)s,"
        " %(low)s, %(close)s, %(volume)s, %(amount)s, %(pct_change)s)"
        " ON CONFLICT (etf_code, trade_date, source, adjust) DO UPDATE SET"
        " open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low, close=EXCLUDED.close,"
        " volume=EXCLUDED.volume, amount=EXCLUDED.amount, pct_change=EXCLUDED.pct_change"
    ),
}

_NAV_UPSERT = (
    "INSERT INTO bp_fund_nav_daily (fund_code, trade_date, nav, acc_nav, source)"
    " VALUES (%s, %s, %s, %s, %s)"
    " ON CONFLICT (fund_code, trade_date) DO UPDATE SET"
    " nav=EXCLUDED.nav, acc_nav=COALESCE(EXCLUDED.acc_nav, bp_fund_nav_daily.acc_nav),"
    " source=EXCLUDED.source"
)

_COVERAGE_UPSERT = (
    "INSERT INTO bp_asset_coverage (kind, code, adjust, last_date, updated_at)"
    " VALUES (%s, %s, %s, %s, now())"
    " ON CONFLICT (kind, code, adjust) DO UPDATE SET"
    " last_date=GREATEST(bp_asset_coverage.last_date, EXCLUDED.last_date),"
    " updated_at=now()"
)

_OBSERVATION_INSERT = (
    "INSERT INTO bp_etl_observation (dataset, symbol, source, effective_date, payload)"
    " VALUES (%s, %s, %s, %s, %s::jsonb)"
)


class WriterError(AdapterError):
    """写入/覆盖刷新失败。"""


def _prev_close(
    conn, dataset: DatasetSpec, key: str, before: date, adjust: str, source: str
) -> float | None:
    """取同口径前收：同 adjust+source 优先，其次同 adjust（回退）。

    必须带 adjust 过滤：同一标的在表内有 bfq/hfq 多口径行，跨口径取前收会得到
    错误 pct_change（绝对价基准不同，曾导致 numeric(10,4) 溢出）。
    """
    same_series_sql = (
        f"SELECT close FROM {dataset.table}"
        f" WHERE {dataset.key_column} = %s AND trade_date < %s AND adjust = %s"
        f" AND source = %s ORDER BY trade_date DESC LIMIT 1"
    )
    same_adjust_sql = (
        f"SELECT close FROM {dataset.table}"
        f" WHERE {dataset.key_column} = %s AND trade_date < %s AND adjust = %s"
        " ORDER BY trade_date DESC LIMIT 1"
    )
    with conn.cursor() as cur:
        if adjust == "bfq":
            # bfq 原始价跨源一致（新浪/腾讯/东财原始价无复权差异）：优先同 adjust 全来源
            # 最近收盘。港股 bfq 在新浪与腾讯源之间轮换，若按 source 查会把前收落到多年前
            # 旧价（2026-12-24 实测 00810 等 112 只 pct_change 出现 +2542% 假涨幅）。
            cur.execute(same_adjust_sql, (key, before, adjust))
            row = cur.fetchone()
            if row is not None and row[0] is not None:
                return float(row[0])
            cur.execute(same_series_sql, (key, before, adjust, source))
            row = cur.fetchone()
        else:
            # hfq：各源复权基准不同 → 先同 source+adjust，无历史才退化同 adjust。
            cur.execute(same_series_sql, (key, before, adjust, source))
            row = cur.fetchone()
            if row is not None and row[0] is not None:
                return float(row[0])
            cur.execute(same_adjust_sql, (key, before, adjust))
            row = cur.fetchone()
    return float(row[0]) if row and row[0] is not None else None


def fill_pct_change(conn, dataset: DatasetSpec, bars: Sequence[Bar]) -> list[Bar]:
    """补全 pct_change（源缺失时按库内前收 + 本批前一行计算）。"""
    if not bars:
        return []
    grouped: dict[str, list[Bar]] = {}
    for bar in bars:
        grouped.setdefault(bar.symbol, []).append(bar)
    filled: list[Bar] = []
    for symbol, group in grouped.items():
        ordered = sorted(group, key=lambda item: item.trade_date)
        if any(bar.pct_change is not None for bar in ordered):
            filled.extend(ordered)
            continue
        first = ordered[0]
        base = _prev_close(
            conn, dataset, symbol, first.trade_date, first.adjust, first.source
        )
        previous: float | None = base
        for bar in ordered:
            pct: float | None = None
            if previous is not None and previous > 0:
                candidate = (bar.close / previous - 1.0) * 100.0
                # 防御：跨口径/脏前收导致的荒谬涨跌幅不入库（numeric(10,4) 上限约 10^6）
                pct = candidate if abs(candidate) < 10000.0 else None
            filled.append(
                Bar(
                    symbol=bar.symbol, trade_date=bar.trade_date, open=bar.open,
                    high=bar.high, low=bar.low, close=bar.close, volume=bar.volume,
                    amount=bar.amount, pct_change=pct, source=bar.source, adjust=bar.adjust,
                )
            )
            previous = bar.close
    return filled


def write_bars(conn, dataset: DatasetSpec, bars: Sequence[Bar]) -> int:
    """写 bar 数据集（幂等）；返回处理行数。"""
    if dataset.value_kind != "bar":
        raise WriterError(f"{dataset.name}: 非 bar 数据集")
    sql = _BAR_UPSERT.get(dataset.table)
    if sql is None:
        raise WriterError(f"{dataset.name}: 未知表 {dataset.table}")
    rows = fill_pct_change(conn, dataset, bars)
    if not rows:
        return 0
    payload = []
    for bar in rows:
        # OHLC 归一化：部分免费源（新浪港股等）会出现 close 略高于 high / 低于 low，
        # 直接落库会让质量门/审计长期报 high_lt_close（2026-12-05 实测 8 万行）。
        # 用 max/min 把 high/low 夹到包含 open/close 的范围，close 不变（回测只读 close）。
        ohlc = [v for v in (bar.open, bar.high, bar.low, bar.close) if v is not None]
        payload.append(
            {
                "key": bar.symbol,
                "trade_date": bar.trade_date,
                "source": bar.source,
                "adjust": bar.adjust,
                "open": bar.open,
                "high": max(ohlc) if ohlc else bar.high,
                "low": min(ohlc) if ohlc else bar.low,
                "close": bar.close,
                "volume": bar.volume,
                "amount": bar.amount,
                "pct_change": bar.pct_change,
            }
        )
    with conn.cursor() as cur:
        cur.executemany(sql, payload)
    return len(payload)


def _observation_json(payload: dict[str, object]) -> str:
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    )


def _fund_return_fields(row: NavRow) -> dict[str, object]:
    return {
        "growth_pct": row.growth_pct,
        "distribution": row.distribution,
        "nav": row.nav,
        "acc_nav": row.acc_nav,
    }


def write_fund_returns(conn, rows: Iterable[NavRow]) -> int:
    """把 em_lsjz 的增长率/分红拆分/单位与累计净值写入观测表（触发器负责去重）。"""
    payload = []
    for row in rows:
        symbol = str(row.fund_code or "")
        if row.source != "em_lsjz" or not _BARE_CODE.fullmatch(symbol):
            continue
        payload.append((
            "fund_return", symbol, "em_lsjz", row.trade_date,
            _observation_json(_fund_return_fields(row)),
        ))
    if not payload:
        return 0
    with conn.cursor() as cur:
        cur.executemany(_OBSERVATION_INSERT, payload)
    return len(payload)


def write_money_yields(conn, rows: Iterable[Any]) -> int:
    """货币基金万份收益/7日年化独立写入，绝不进入单位净值表。"""
    payload = []
    for row in rows:
        symbol = str(getattr(row, "fund_code", "") or "")
        effective = getattr(row, "effective_date", None)
        source = str(getattr(row, "source", "em_lsjz") or "em_lsjz")
        if not _BARE_CODE.fullmatch(symbol) or not isinstance(effective, date):
            continue
        body: dict[str, object] = {
            "ten_thousand_yield": getattr(row, "ten_thousand_yield", None),
            "seven_day_annualized_pct": getattr(row, "seven_day_annualized_pct", None),
        }
        if getattr(row, "supported", True) is False:
            body["supported"] = False
            body["reason"] = str(getattr(row, "reason", None) or "unsupported")
        payload.append((
            "fund_money_yield", symbol, source, effective, _observation_json(body),
        ))
    if not payload:
        return 0
    with conn.cursor() as cur:
        cur.executemany(_OBSERVATION_INSERT, payload)
    return len(payload)


def write_navs(conn, rows: Iterable[NavRow], *, write_returns: bool = True) -> int:
    materialized = list(rows)
    payload = [
        (row.fund_code, row.trade_date, row.nav, row.acc_nav, row.source)
        for row in materialized
    ]
    if not payload:
        return 0
    with conn.cursor() as cur:
        cur.executemany(_NAV_UPSERT, payload)
    if write_returns:
        write_fund_returns(conn, materialized)
    return len(payload)


#: 覆盖率刷新只回看最近 N 天（配合超表 trade_date 分块裁剪）。
#: 旧 SQL 对 2 万+ fund_code 做 `= ANY(%s)` 全表聚合：bp_fund_nav_daily 3,400 万行被
#: 规划成整表扫描，单个 postgres backend 涨到 3.1GB 被 cgroup OOM kill（2026-12-27
#: 18:41 事故，PG 崩溃恢复）。加 `trade_date >= 表内最新日 - N 天` 后只扫最新分块。
COVERAGE_WINDOW_DAYS = 45


def refresh_coverage(conn, dataset: DatasetSpec, codes: Sequence[str]) -> int:
    """按受影响标的增量刷新 bp_asset_coverage（不删除其它 kind 行）。

    `last_date` upsert 用 GREATEST（只进不退），因此只统计最近 COVERAGE_WINDOW_DAYS
    天内的 max(trade_date) 足够：长期无新数据的标的保留旧 last_date 是对的。
    """
    if not codes:
        return 0
    with conn.cursor() as cur:
        cur.execute(f"SELECT max(trade_date) FROM {dataset.table}")
        max_row = cur.fetchone()
    table_max = max_row[0] if max_row else None
    if table_max is None:
        return 0
    window_start = table_max - timedelta(days=COVERAGE_WINDOW_DAYS)
    if dataset.value_kind == "nav":
        sql = (
            "SELECT fund_code, '' AS adjust, max(trade_date) FROM bp_fund_nav_daily"
            " WHERE fund_code = ANY(%s) AND trade_date >= %s GROUP BY fund_code"
        )
        with conn.cursor() as cur:
            cur.execute(sql, (list(codes), window_start))
            rows = cur.fetchall()
        payload = [(dataset.coverage_kind, code, "", last) for code, _, last in rows]
    else:
        sql = (
            f"SELECT {dataset.key_column}, adjust, max(trade_date) FROM {dataset.table}"
            f" WHERE {dataset.key_column} = ANY(%s) AND trade_date >= %s GROUP BY 1, 2"
        )
        with conn.cursor() as cur:
            cur.execute(sql, (list(codes), window_start))
            rows = cur.fetchall()
        payload = [(dataset.coverage_kind, code, adjust, last) for code, adjust, last in rows]
    payload = [row for row in payload if row[3] is not None]
    if not payload:
        return 0
    with conn.cursor() as cur:
        cur.executemany(_COVERAGE_UPSERT, payload)
    return len(payload)
