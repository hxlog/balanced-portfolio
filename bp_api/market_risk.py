"""资产风险指标 API（GET /api/v1/market/risk）。

面向 Excel/BI：一次请求返回一组资产（A股/港股/ETF）的：
- vol_1y：最近 252 个日收益的年化波动率（std(ddof=1) * sqrt(252) * 100，百分数）；
- beta：与市场匹配基准的 Beta（A股/ETF -> 沪深300；港股 -> 恒生）；
- vol_n / beta_n：实际样本数；short_sample 标记不足 252；
- as_of / benchmark_as_of / basis / status，便于调用方判断数据新鲜度与口径。

口径：本币、hfq 为主（hfq 落后 bfq >5 个交易日时降级 bfq）、ETF hfq 可拼接 ETL 的
":factor" 增量行；跨源拼接必须先通过重叠日价格校验（详见 bp_api.quant.risk）。
只读端点，不写库；scope 复用 quotes。
"""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd
from fastapi import Depends, FastAPI, Query, Request

from . import auth, db, quote_store
from .public_api import (
    MAX_CODES,
    ApiError,
    _api_error_handler,
    _build_auth_dependency,
    _csv_response,
    _envelope,
    _parse_codes,
    _wants_csv,
)
from .quant import risk as risk_quant

BENCHMARK_NAMES = {"000300": "沪深300", "HSI": "恒生指数"}
WINDOW_MIN = 60
WINDOW_MAX = 504
SUPPORTED_KINDS = (risk_quant.KIND_STOCK, risk_quant.KIND_ETF)

CSV_COLUMNS = (
    "code",
    "code_raw",
    "market",
    "currency",
    "kind",
    "name",
    "vol_1y",
    "vol_n",
    "beta",
    "beta_n",
    "benchmark",
    "benchmark_name",
    "as_of",
    "benchmark_as_of",
    "basis",
    "status",
    "short_sample",
    "needs_attention",
)


def _benchmark_for(info: dict[str, Any]) -> str:
    return "HSI" if str(info.get("market") or "").upper() == "HK" else "000300"


_QUOTE_SQL_BY_KIND = {
    risk_quant.KIND_STOCK: (
        "SELECT symbol, adjust, source, trade_date, close FROM bp_stock_quote_daily"
        " WHERE symbol = ANY(%s) AND adjust IN ('bfq', 'hfq')"
        " ORDER BY symbol, trade_date"
    ),
    risk_quant.KIND_ETF: (
        "SELECT etf_code, adjust, source, trade_date, close FROM bp_etf_quote_daily"
        " WHERE etf_code = ANY(%s) AND adjust IN ('bfq', 'hfq')"
        " ORDER BY etf_code, trade_date"
    ),
}


def _load_quote_rows(
    conn: Any, resolved: dict[str, dict[str, Any]]
) -> dict[tuple[str, str], list[tuple]]:
    """批量读取资产日线（bfq/hfq 全源），键为 (kind, code)。"""
    grouped: dict[str, list[str]] = {}
    for info in resolved.values():
        kind = info.get("kind")
        if kind in SUPPORTED_KINDS:
            grouped.setdefault(kind, []).append(info["code"])
    out: dict[tuple[str, str, str], list[tuple]] = {}
    for kind, codes in grouped.items():
        unique = list(dict.fromkeys(codes))
        if not unique:
            continue
        sql = _QUOTE_SQL_BY_KIND.get(kind)
        if sql is None:
            continue
        with conn.cursor() as cur:
            cur.execute(sql, (unique,))
            for code, adjust, source, trade_date, close in cur.fetchall():
                out.setdefault((kind, code, adjust), []).append((source, trade_date, close))
    return out


def _load_index_rows(conn: Any, symbols: list[str]) -> dict[str, list[tuple]]:
    out: dict[str, list[tuple]] = {symbol: [] for symbol in symbols}
    if not symbols:
        return out
    with conn.cursor() as cur:
        cur.execute(
            "SELECT symbol, source, trade_date, close FROM bp_index_quote_daily"
            " WHERE symbol = ANY(%s) AND adjust = 'bfq' ORDER BY symbol, trade_date",
            (symbols,),
        )
        for symbol, source, trade_date, close in cur.fetchall():
            out.setdefault(symbol, []).append((source, trade_date, close))
    return out


def _build_rows(
    code_list: list[str],
    resolved: dict[str, dict[str, Any]],
    quote_rows: dict[tuple[str, str, str], list[tuple]],
    benchmarks: dict[str, risk_quant.SeriesResult],
    *,
    window: int,
    latest_trade_date: Any,
) -> tuple[list[dict[str, Any]], list[str]]:
    rows: list[dict[str, Any]] = []
    unknown: list[str] = []
    for raw in code_list:
        info = resolved.get(raw)
        if info is None or info.get("kind") not in SUPPORTED_KINDS:
            continue
        code = info["code"]
        hfq_rows = quote_rows.get((info["kind"], code, "hfq"), [])
        bfq_rows = quote_rows.get((info["kind"], code, "bfq"), [])
        hfq = risk_quant.select_series(hfq_rows, info["kind"], "hfq")
        bfq = risk_quant.select_series(bfq_rows, info["kind"], "bfq")

        basis = "hfq"
        asset = hfq
        if hfq.series.empty:
            asset = bfq
            basis = "bfq_fallback"
        elif not bfq.series.empty and hfq.last_date is not None and bfq.last_date is not None:
            gap = risk_quant.trading_days_between(bfq.series.index, hfq.last_date, bfq.last_date)
            if gap > risk_quant.STALE_TRADING_DAYS:
                asset = bfq
                basis = "bfq_fallback"

        benchmark_code = _benchmark_for(info)
        bench = benchmarks.get(
            benchmark_code, risk_quant.SeriesResult(pd.Series(dtype=float), (), "bfq")
        )

        if asset.series.empty:
            unknown.append(info["canonical"])
            rows.append(
                {
                    "code": info["canonical"],
                    "code_raw": code,
                    "market": info.get("market"),
                    "currency": info.get("currency"),
                    "kind": info["kind"],
                    "name": info.get("name"),
                    "vol_1y": None,
                    "vol_n": 0,
                    "beta": None,
                    "beta_n": 0,
                    "benchmark": benchmark_code,
                    "benchmark_name": BENCHMARK_NAMES[benchmark_code],
                    "as_of": None,
                    "benchmark_as_of": bench.last_date,
                    "basis": basis,
                    "status": "no_data",
                    "short_sample": True,
                    "needs_attention": True,
                }
            )
            continue

        metrics = risk_quant.compute_asset_risk(asset.series, bench.series, window=window)
        asset_last = metrics["as_of"]
        bench_last = metrics["benchmark_as_of"]

        calendar = sorted(
            set(asset.series.index)
            | set(bfq.series.index)
            | set(bench.series.index)
        )
        stale = (
            latest_trade_date is not None
            and risk_quant.trading_days_between(calendar, asset_last, latest_trade_date)
            > risk_quant.STALE_TRADING_DAYS
        )
        bench_stale = False
        if asset_last is not None and bench_last is not None:
            bench_calendar = sorted(set(asset.series.index) | set(bench.series.index))
            bench_stale = (
                risk_quant.trading_days_between(bench_calendar, bench_last, asset_last)
                > risk_quant.STALE_TRADING_DAYS
            )

        short_sample = metrics["vol_n"] < window or metrics["beta_n"] < window
        if metrics["vol_1y"] is None or metrics["beta"] is None:
            status = "insufficient_data"
        elif stale:
            status = "stale_series"
        elif short_sample:
            status = "short_sample"
        else:
            status = "ok"

        rows.append(
            {
                "code": info["canonical"],
                "code_raw": code,
                "market": info.get("market"),
                "currency": info.get("currency"),
                "kind": info["kind"],
                "name": info.get("name"),
                "vol_1y": metrics["vol_1y"],
                "vol_n": metrics["vol_n"],
                "beta": metrics["beta"],
                "beta_n": metrics["beta_n"],
                "benchmark": benchmark_code,
                "benchmark_name": BENCHMARK_NAMES[benchmark_code],
                "as_of": asset_last,
                "benchmark_as_of": bench_last,
                "basis": basis,
                "status": status,
                "short_sample": bool(short_sample),
                "needs_attention": bool(short_sample or stale or bench_stale),
            }
        )
    return rows, unknown


def register_routes(app: FastAPI) -> None:
    """注册 /api/v1/market/risk（由 main.py 调用）。"""
    app.add_exception_handler(ApiError, _api_error_handler)
    quotes_dep = _build_auth_dependency("quotes")

    @app.get("/api/v1/market/risk", tags=["public-api"])
    def market_risk(
        request: Request,
        codes: Optional[str] = Query(
            None, description="逗号分隔代码，最多 50 个；支持 601318 / 02020.HK / 510300"
        ),
        window: int = Query(risk_quant.DEFAULT_WINDOW, description="收益窗口，默认 252，范围 60~504"),
        output_format: Optional[str] = Query(None, alias="format", description="json 或 csv"),
        _token: Any = Depends(quotes_dep),
    ):
        code_list = _parse_codes(codes, max_codes=MAX_CODES)
        if window < WINDOW_MIN or window > WINDOW_MAX:
            raise ApiError(
                422,
                "invalid_parameter",
                f"window 必须在 {WINDOW_MIN}..{WINDOW_MAX} 之间",
                field="window",
                min=WINDOW_MIN,
                max=WINDOW_MAX,
            )
        as_csv = _wants_csv(request, output_format)

        with db.get_conn() as conn:
            resolved, invalid = quote_store.resolve_codes(conn, code_list, "bfq")
            supported = {
                raw: info
                for raw, info in resolved.items()
                if info.get("kind") in SUPPORTED_KINDS
            }
            unsupported = [
                raw for raw, info in resolved.items() if info.get("kind") not in SUPPORTED_KINDS
            ]
            quote_rows = _load_quote_rows(conn, supported)
            benchmark_symbols = sorted({_benchmark_for(info) for info in supported.values()})
            index_rows = _load_index_rows(conn, benchmark_symbols)
            latest_trade_date = quote_store.latest_trade_date(conn)

        benchmarks = {
            symbol: risk_quant.select_series(index_rows.get(symbol, []), risk_quant.KIND_INDEX, "bfq")
            for symbol in benchmark_symbols
        }
        rows, unknown = _build_rows(
            code_list,
            supported,
            quote_rows,
            benchmarks,
            window=window,
            latest_trade_date=latest_trade_date,
        )

        if as_csv:
            return _csv_response(rows, CSV_COLUMNS, "market_risk.csv")

        return _envelope(
            rows,
            rows=len(rows),
            requested=len(code_list),
            window=window,
            annualization=risk_quant.TRADING_DAYS,
            currency="native",
            beta_basis="market_matched",
            benchmarks={
                symbol: {
                    "name": BENCHMARK_NAMES.get(symbol, symbol),
                    "as_of": result.last_date,
                    "source": ",".join(result.sources),
                }
                for symbol, result in benchmarks.items()
            },
            latest_trade_date=latest_trade_date,
            invalid=invalid,
            unknown=unknown,
            unsupported=unsupported,
            method="std(ddof=1)*sqrt(252); beta=cov/var(ddof=1) on aligned returns",
            price_basis="hfq (bfq fallback when hfq stale >5 trading days)",
        )
