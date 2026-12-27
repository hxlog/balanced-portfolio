"""scripts/index_quotes_free.py：多源解析/降级链/时间口径/覆盖统计（纯 mock，不触网不连库）。"""
from __future__ import annotations

import importlib.util
import sys
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "index_quotes_free", ROOT / "scripts" / "index_quotes_free.py"
)
iqf = importlib.util.module_from_spec(_SPEC)
sys.modules["index_quotes_free"] = iqf  # dataclass 需要 cls.__module__ 可在 sys.modules 找到
_SPEC.loader.exec_module(iqf)  # type: ignore[union-attr]

CN = timezone(timedelta(hours=8))
TARGET = date(2026, 11, 27)


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------
def test_parse_tencent_kline_order_is_open_close_high_low() -> None:
    payload = {
        "data": {
            "sh000300": {
                "day": [
                    ["2026-11-26", "3918.020", "3900.550", "3922.290", "3877.820", "159947235.000"],
                    ["2026-11-27", "3909.080", "4063.060", "4067.010", "3883.800", "256763815.000"],
                ]
            }
        }
    }
    bars = iqf.parse_tencent_kline(payload, "sh000300")
    assert len(bars) == 2
    assert bars[-1]["trade_date"] == TARGET
    assert bars[-1]["open"] == pytest.approx(3909.08)
    assert bars[-1]["close"] == pytest.approx(4063.06)
    assert bars[-1]["high"] == pytest.approx(4067.01)
    assert bars[-1]["low"] == pytest.approx(3883.80)


def test_parse_tencent_ignores_missing_and_dirty_nodes() -> None:
    assert iqf.parse_tencent_kline({"data": {}}, "sh000300") == []
    payload = {"data": {"sh000300": {"day": [["bad-date", "1", "2", "1", "1", "1"],
                                             ["2026-11-27", "1", "0", "1", "1", "1"]]}}}
    assert iqf.parse_tencent_kline(payload, "sh000300") == []


def test_parse_sina_and_csindex_and_em() -> None:
    sina = iqf.parse_sina_kline([
        {"day": "2026-11-27", "open": "3909.077", "high": "4067.014",
         "low": "3883.797", "close": "4063.064", "volume": "25676381500"},
        "not-a-dict",
    ])
    assert len(sina) == 1 and sina[0]["close"] == pytest.approx(4063.064)

    csindex = iqf.parse_csindex_perf({"data": [{
        "tradeDate": "20261127", "open": 3909.08, "high": 4067.01,
        "low": 3883.8, "close": 4063.06, "tradingVol": 2.5e8, "tradingValue": 6143.37,
    }]})
    assert csindex[0]["trade_date"] == TARGET and csindex[0]["volume"] == 250000000

    em = iqf.parse_em_kline({"data": {"klines": [
        "2026-11-27,3909.08,4063.06,4067.01,3883.80,256763815,614337436130.30,4.70"
    ]}})
    assert em[0]["close"] == pytest.approx(4063.06)
    assert em[0]["amount"] == pytest.approx(614337436130.30)


def test_fetch_tencent_hk_falls_back_to_ifzq(monkeypatch) -> None:
    calls: list[str] = []

    def fake_get_json(url, params, *, timeout=20.0):
        calls.append(url)
        if url == iqf.TENCENT_HK_KLINE_URL:
            raise iqf.SourceError("waf_501")
        return {
            "data": {
                "hkHSI": {
                    "day": [["2026-11-27", "22800.0", "22902.4", "23000.0", "22700.0", "100"]]
                }
            }
        }

    monkeypatch.setattr(iqf, "_http_get_json", fake_get_json)
    bars = iqf.fetch_tencent_hk("HSI", "HK", date(2026, 11, 1), date(2026, 11, 27))
    assert len(bars) == 1
    assert bars[0]["close"] == pytest.approx(22902.4)
    assert calls == [iqf.TENCENT_HK_KLINE_URL, iqf.TENCENT_KLINE_URL]


def test_fetch_tencent_hk_both_endpoints_fail(monkeypatch) -> None:
    def fake_get_json(url, params, *, timeout=20.0):
        raise iqf.SourceError("blocked")

    monkeypatch.setattr(iqf, "_http_get_json", fake_get_json)
    with pytest.raises(iqf.SourceError):
        iqf.fetch_tencent_hk("HSI", "HK", date(2026, 11, 1), date(2026, 11, 27))


def test_market_prefixes_and_em_secids() -> None:
    assert iqf.market_prefixes("000300", "SH") == ["sh000300"]
    assert iqf.market_prefixes("399006", "SZ") == ["sz399006"]
    assert iqf.market_prefixes("000985", "CSI") == ["sh000985"]
    # 中证系 930/931/932/H3/950 无腾讯/新浪等价代码
    assert iqf.market_prefixes("930641", "CSI") == []
    assert iqf.market_prefixes("H30007", "CSI") == []
    assert iqf.market_prefixes("950049", "CSI") == []
    assert iqf.em_secid_candidates("930641", "CSI") == ["2.930641"]
    assert iqf.em_secid_candidates("000985", "CSI") == ["1.000985", "2.000985"]
    assert iqf.em_secid_candidates("HSI", "HK") == ["100.HSI", "124.HSI", "116.HSI"]


# ---------------------------------------------------------------------------
# 时间口径
# ---------------------------------------------------------------------------
def test_close_confirm_filters_intraday_today() -> None:
    day = date(2026, 11, 27)
    assert iqf.is_close_confirmed(day, datetime(2026, 11, 27, 14, 0, tzinfo=CN)) is False
    assert iqf.is_close_confirmed(day, datetime(2026, 11, 27, 15, 20, tzinfo=CN)) is True
    assert iqf.is_close_confirmed(date(2026, 11, 26), datetime(2026, 11, 27, 9, 0, tzinfo=CN)) is True
    assert iqf.is_close_confirmed(date(2026, 11, 28), datetime(2026, 11, 27, 16, 0, tzinfo=CN)) is False


class _CalendarCursor:
    def __init__(self, conn: "_CalendarConn") -> None:
        self.conn = conn

    def execute(self, sql: str, params: object = None) -> None:
        self.conn.queries.append((sql, params))

    def fetchone(self):
        return self.conn.rows.pop(0) if self.conn.rows else None

    def __enter__(self):
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class _CalendarConn:
    def __init__(self, rows: list) -> None:
        self.rows = list(rows)
        self.queries: list = []

    def cursor(self):
        return _CalendarCursor(self)


def test_resolve_target_date_rolls_back_before_close() -> None:
    conn = _CalendarConn([(TARGET,), (date(2026, 11, 26),)])
    resolved = iqf.resolve_target_date(conn, datetime(2026, 11, 27, 14, 0, tzinfo=CN))
    assert resolved == date(2026, 11, 26)
    conn2 = _CalendarConn([(TARGET,)])
    resolved2 = iqf.resolve_target_date(conn2, datetime(2026, 11, 27, 16, 0, tzinfo=CN))
    assert resolved2 == TARGET


# ---------------------------------------------------------------------------
# 核心 run：降级链 / 覆盖统计 / dry-run / 当日过滤
# ---------------------------------------------------------------------------
class _FakeFetcher:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.result = result or []
        self.error = error
        self.calls: list = []

    def __call__(self, symbol: str, market: str, start: date, end: date):
        self.calls.append((symbol, market, start, end))
        if self.error is not None:
            raise self.error
        return list(self.result)


def _bar(day: date, close: float = 10.0) -> dict:
    return {"trade_date": day, "open": close - 1, "high": close + 1,
            "low": close - 2, "close": close, "volume": 100, "amount": None}


def _wire_run(monkeypatch: pytest.MonkeyPatch, universe, fetchers, writer):
    monkeypatch.setattr(
        iqf, "load_universe",
        lambda conn, symbols=None, include_hk=True, markets=None: list(universe),
    )
    monkeypatch.setattr(iqf, "load_registered_sources", lambda conn: set(fetchers))
    monkeypatch.setattr(iqf, "load_last_dates", lambda conn, adjust, **kw: {})
    monkeypatch.setattr(iqf, "previous_close", lambda conn, symbol, adjust, before: None)
    monkeypatch.setattr(iqf, "count_covered", lambda conn, symbols, trade_date, adjust: len(symbols))
    recorded: list = []
    monkeypatch.setattr(iqf, "_record_freshness", lambda target, payload: recorded.append((target, payload)))
    # 收尾（健康表/clean）需要真实 DB，纯 mock 单测里跳过（单独测 _postprocess）
    monkeypatch.setattr(iqf, "_postprocess", lambda *args, **kwargs: {"health_rows": 0})
    return recorded


def test_run_falls_back_through_sources_and_records_actual_source(monkeypatch: pytest.MonkeyPatch) -> None:
    universe = [iqf.IndexMeta("000300", "SH"), iqf.IndexMeta("930641", "CSI")]

    def tx(symbol, market, start, end):
        if market == "CSI":
            raise iqf.SourceError("no_tencent_prefix")  # 930+ 无腾讯等价代码
        raise RuntimeError("tx down")

    def sina(symbol, market, start, end):
        if market == "CSI":
            raise iqf.SourceError("no_sina_prefix")
        return [_bar(date(2026, 11, 26)), _bar(TARGET, 101.0)]

    def csindex(symbol, market, start, end):
        return [_bar(TARGET, 88.0)]

    def em(symbol, market, start, end):
        raise RuntimeError("em blocked")

    fetchers = {
        "cn_index_tx": tx,
        "cn_index_sina": sina,
        "csindex_perf": csindex,
        "cn_index_em": em,
    }
    writes: list = []
    recorded = _wire_run(monkeypatch, universe, fetchers, writes)

    def writer(conn, rows):
        writes.append(rows)
        return len(rows)

    result = iqf.run(target_date=TARGET, now=datetime(2026, 11, 27, 16, 0, tzinfo=CN),
            conn_factory=lambda: object(),
                     fetchers=fetchers, writer=writer, sleep_seconds=0)
    assert result["target_date"] == TARGET.isoformat()
    assert result["coverage"] == pytest.approx(1.0)
    assert result["covered"] == 2
    # 000300 腾讯失败后新浪成功；930641 腾讯/新浪均无前缀失败后中证官网成功
    assert result["by_source"] == {"cn_index_sina": 1, "csindex_perf": 1}
    flat = [row for batch in writes for row in batch]
    assert {(row.symbol, row.source, row.adjust) for row in flat} == {
        ("000300", "cn_index_sina", "bfq"),
        ("930641", "csindex_perf", "bfq"),
    }
    assert recorded and recorded[0][0] == TARGET


def test_run_missing_when_all_sources_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    universe = [iqf.IndexMeta("000300", "SH")]
    fetchers = {
        "cn_index_tx": _FakeFetcher(error=RuntimeError("tx down")),
        "cn_index_sina": _FakeFetcher([]),
        "csindex_perf": _FakeFetcher(error=RuntimeError("cs down")),
        "cn_index_em": _FakeFetcher(error=RuntimeError("em down")),
    }
    writes: list = []
    _wire_run(monkeypatch, universe, fetchers, writes)
    result = iqf.run(target_date=TARGET, now=datetime(2026, 11, 27, 16, 0, tzinfo=CN),
            conn_factory=lambda: object(),
                     fetchers=fetchers, writer=lambda conn, rows: writes.append(rows) or len(rows),
                     sleep_seconds=0)
    assert result["missing"] == ["000300"]
    assert writes == []
    assert result["by_source"] == {}


def test_run_filters_unconfirmed_future_rows_and_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    universe = [iqf.IndexMeta("000300", "SH")]
    fetchers = {
        "cn_index_tx": _FakeFetcher([_bar(date(2026, 11, 26)), _bar(TARGET), _bar(date(2026, 11, 30))]),
        "cn_index_sina": _FakeFetcher(error=RuntimeError("no need")),
        "csindex_perf": _FakeFetcher([]),
        "cn_index_em": _FakeFetcher([]),
    }
    writes: list = []
    _wire_run(monkeypatch, universe, fetchers, writes)
    result = iqf.run(target_date=TARGET, now=datetime(2026, 11, 27, 16, 0, tzinfo=CN),
            conn_factory=lambda: object(), fetchers=fetchers,
                     writer=lambda conn, rows: writes.append(rows) or len(rows),
                     dry_run=True, sleep_seconds=0)
    assert result["dry_run"] is True
    assert writes == [], "dry-run 不得写库"
    assert result["covered"] == 1
    assert result["db_covered"] == 1


def test_run_pct_change_uses_previous_close_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    universe = [iqf.IndexMeta("000300", "SH")]
    fetchers = {
        "cn_index_tx": _FakeFetcher([_bar(TARGET, 110.0)]),
        "cn_index_sina": _FakeFetcher([]),
        "csindex_perf": _FakeFetcher([]),
        "cn_index_em": _FakeFetcher([]),
    }
    _wire_run(monkeypatch, universe, fetchers, [])
    monkeypatch.setattr(iqf, "previous_close", lambda conn, symbol, adjust, before: 100.0)
    captured: list = []
    iqf.run(target_date=TARGET, now=datetime(2026, 11, 27, 16, 0, tzinfo=CN),
            conn_factory=lambda: object(), fetchers=fetchers,
            writer=lambda conn, rows: captured.append(rows) or len(rows), sleep_seconds=0)
    assert captured and captured[0][0].pct_change == pytest.approx(10.0)


def test_source_filter_restricts_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    universe = [iqf.IndexMeta("000300", "SH")]
    fetchers = {
        "cn_index_tx": _FakeFetcher(error=RuntimeError("tx down")),
        "cn_index_sina": _FakeFetcher([_bar(TARGET)]),
        "csindex_perf": _FakeFetcher([_bar(TARGET)]),
        "cn_index_em": _FakeFetcher([_bar(TARGET)]),
    }
    _wire_run(monkeypatch, universe, fetchers, [])
    result = iqf.run(target_date=TARGET, now=datetime(2026, 11, 27, 16, 0, tzinfo=CN),
            conn_factory=lambda: object(), fetchers=fetchers,
                     source_filter=["cn_index_sina"], writer=lambda conn, rows: len(rows),
                     sleep_seconds=0)
    assert result["by_source"] == {"cn_index_sina": 1}

def test_run_explicit_today_before_close_skips_without_writing(monkeypatch: pytest.MonkeyPatch) -> None:
    """P2：显式 --date=today 时若未过收盘确认，必须直接跳过（不写盘中快照）。"""
    _wire_run(monkeypatch, [], {}, [])
    writes: list = []
    called: list = []
    monkeypatch.setattr(iqf, "load_universe", lambda *a, **kw: called.append(1) or [])
    result = iqf.run(
        target_date=TARGET,
        now=datetime(2026, 11, 27, 14, 0, tzinfo=CN),
        conn_factory=lambda: object(),
        fetchers={},
        writer=lambda conn, rows: writes.append(rows) or len(rows),
    )
    assert result["status"] == "not_closed"
    assert result["reason"] == "before_close_confirm"
    assert writes == []
    assert called == [], "未收盘确认时不应进入抓取/写库流程"


def test_run_explicit_today_after_close_proceeds(monkeypatch: pytest.MonkeyPatch) -> None:
    fetchers = {"cn_index_tx": _FakeFetcher([_bar(TARGET)])}
    writes: list = []
    _wire_run(monkeypatch, [iqf.IndexMeta("000300", "SH")], fetchers, writes)
    result = iqf.run(
        target_date=TARGET,
        now=datetime(2026, 11, 27, 15, 20, tzinfo=CN),
        conn_factory=lambda: object(),
        fetchers=fetchers,
        writer=lambda conn, rows: writes.append(rows) or len(rows),
        sleep_seconds=0,
    )
    assert result["status"] == "ok"
    assert writes and writes[0][0].trade_date == TARGET


class _LastDateCursor:
    def __init__(self, conn: "_LastDateConn") -> None:
        self.conn = conn

    def execute(self, sql: str, params: object = None) -> None:
        self.conn.queries.append((sql, params))

    def fetchall(self) -> list:
        return [("000300", TARGET)]

    def __enter__(self):
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class _LastDateConn:
    def __init__(self) -> None:
        self.queries: list = []

    def cursor(self) -> _LastDateCursor:
        return _LastDateCursor(self)


def test_load_last_dates_uses_date_window() -> None:
    """P2：max(trade_date) 查询必须带日期窗口，避免大表全量 GROUP BY。"""
    conn = _LastDateConn()
    dates = iqf.load_last_dates(conn, "bfq", reference=TARGET, window_days=30)
    assert dates == {"000300": TARGET}
    sql, params = conn.queries[-1]
    assert "trade_date >=" in sql
    assert params[0] == "bfq"
    assert params[1] == TARGET - timedelta(days=30)


# ---------------------------------------------------------------------------
# 第二轮：中证 OSS perf.xls 兜底 / 显式 --start 补全历史 / 收尾健康表+clean
# ---------------------------------------------------------------------------
def _xlsx_bytes(frame) -> bytes:
    import io

    import pandas as pd

    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        frame.to_excel(writer, index=False)
    return buffer.getvalue()


def test_parse_csindex_perf_xls_oss() -> None:
    import pandas as pd

    frame = pd.DataFrame(
        {
            "日期Date": ["2026-11-26", "2026-11-27"],
            "指数代码Index Code": ["930641", "930641"],
            "指数中文简称Index Chinese Name": ["中证芯片", "中证芯片"],
            "开盘Open": [1000.0, 1010.0],
            "最高High": [1015.0, 1025.0],
            "最低Low": [995.0, 1005.0],
            "收盘Close": [1010.0, 1020.0],
            "涨跌幅(%)Change(%)": [1.0, 0.99],
            "成交量（股）Volume(share)": [1e8, 1.1e8],
            "成交金额（元）Turnover": [1e10, 1.2e10],
        }
    )
    bars = iqf.parse_csindex_perf_xls(_xlsx_bytes(frame))
    assert [bar["trade_date"] for bar in bars] == [date(2026, 11, 26), TARGET]
    assert bars[-1]["close"] == pytest.approx(1020.0)
    assert bars[-1]["high"] == pytest.approx(1025.0)
    assert bars[-1]["volume"] == 110000000
    # 缺列/空内容不抛异常
    assert iqf.parse_csindex_perf_xls(b"not-an-xls") == []


def test_fetch_csindex_oss_uses_waf_immune_file(monkeypatch: pytest.MonkeyPatch) -> None:
    import pandas as pd
    import requests

    frame = pd.DataFrame(
        {
            "日期Date": ["2026-11-25", "2026-11-26"],
            "收盘Close": [100.0, 101.0],
        }
    )
    content = _xlsx_bytes(frame)
    calls: list = []

    class _Resp:
        status_code = 200

        def __init__(self, payload: bytes) -> None:
            self.content = payload

        def raise_for_status(self) -> None:
            return None

    def fake_get(url, **kwargs):
        calls.append(url)
        return _Resp(content)

    monkeypatch.setattr(requests, "get", fake_get)
    bars = iqf.fetch_csindex_oss("930641", "CSI", date(2026, 11, 26), TARGET)
    assert calls and "perf/930641perf.xls" in calls[0]
    # start 过滤：只保留窗口内
    assert [bar["trade_date"] for bar in bars] == [date(2026, 11, 26)]


def test_source_chain_includes_csindex_oss_before_em() -> None:
    meta = iqf.IndexMeta("930641", "CSI")
    chain = iqf._source_chain(
        meta, {"cn_index_tx", "cn_index_sina", "csindex_perf", "csindex_oss", "cn_index_em"},
        None,
    )
    assert chain.index("csindex_oss") < chain.index("cn_index_em")
    assert iqf.FETCHERS["csindex_oss"] is iqf.fetch_csindex_oss


def test_explicit_start_backfills_even_if_symbol_already_current(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """显式 --start 是回填语义：库内已有最新日期也不能跳过（000985 全史补全）。"""
    universe = [iqf.IndexMeta("000985", "CSI")]
    fetcher = _FakeFetcher([_bar(date(2017, 1, 3), 100.0), _bar(TARGET, 101.0)])
    fetchers = {"cn_index_tx": fetcher}
    writes: list = []
    _wire_run(monkeypatch, universe, fetchers, writes)
    monkeypatch.setattr(iqf, "load_last_dates", lambda conn, adjust, **kw: {"000985": TARGET})

    result = iqf.run(
        target_date=TARGET,
        start_date=date(2017, 1, 1),
        now=datetime(2026, 11, 27, 23, 30, tzinfo=CN),
        conn_factory=lambda: object(),
        fetchers=fetchers,
        writer=lambda conn, rows: writes.append(rows) or len(rows),
        sleep_seconds=0,
    )
    assert result["covered"] == 1
    assert fetcher.calls, "显式 --start 不得因 last>=target 跳过抓取"
    assert fetcher.calls[0][2] == date(2017, 1, 1)
    flat = [row for batch in writes for row in batch]
    assert {row.trade_date for row in flat} == {date(2017, 1, 3), TARGET}


def test_quote_health_rows_status_and_lag() -> None:
    universe = [
        iqf.IndexMeta("000300", "SH"),
        iqf.IndexMeta("930641", "CSI"),
        iqf.IndexMeta("000985", "CSI"),
    ]
    trading_days = [date(2026, 11, 24), date(2026, 11, 25), date(2026, 11, 26), TARGET]
    latest = {"000300": TARGET, "930641": date(2026, 11, 25)}
    rows = iqf._quote_health_rows(universe, latest, TARGET, trading_days)
    by_symbol = {row["symbol"]: row for row in rows}
    assert by_symbol["000300"]["status"] == "ok"
    assert by_symbol["930641"]["status"] == "stale"
    assert by_symbol["930641"]["lag_trading_days"] == 2
    assert by_symbol["000985"]["status"] == "missing"
    assert by_symbol["000985"]["has_quote"] is False


def test_postprocess_upserts_quote_health_and_rebuilds_clean(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import bp_api.daily_update as daily
    import bp_api.quant.cleaning as cleaning
    import bp_api.repositories_valuation as rv
    import bp_etl.cleaning_hook as cleaning_hook

    recorded: dict = {}

    class _Conn:
        def commit(self) -> None:
            recorded["commits"] = recorded.get("commits", 0) + 1

    def _upsert(conn, rows):
        recorded["health_rows"] = list(rows)
        return len(rows)

    def _rebuild(conn, symbols, cal):
        recorded["clean_symbols"] = list(symbols)
        return 1

    monkeypatch.setattr(rv, "upsert_quote_health", _upsert)
    monkeypatch.setattr(iqf, "_load_recent_trading_days", lambda conn, end, limit=120: [TARGET])
    monkeypatch.setattr(cleaning, "rebuild_clean", _rebuild)
    monkeypatch.setattr(cleaning_hook, "DbTradingCalendar", lambda conn: None)
    monkeypatch.setattr(
        daily, "refresh_all_asset_status", lambda conn, with_count=False: 0
    )

    universe = [iqf.IndexMeta("000300", "SH"), iqf.IndexMeta("930641", "CSI")]
    outcomes = [
        iqf.SymbolOutcome("000300", "SH", "covered", latest_date=TARGET, rows=2),
        iqf.SymbolOutcome("930641", "CSI", "missing"),
    ]
    summary = iqf._postprocess(_Conn(), TARGET, universe, {}, outcomes)
    assert summary["health_rows"] == 2
    assert summary["health_ok"] == 1
    health = {row["symbol"]: row for row in recorded["health_rows"]}
    assert health["000300"]["status"] == "ok"
    assert health["930641"]["status"] == "missing"
    # 只有本轮有新行情的 symbol 需要 rebuild clean
    assert recorded["clean_symbols"] == ["000300"]


def test_postprocess_failure_does_not_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(iqf, "_load_recent_trading_days", boom)
    summary = iqf._postprocess(
        object(), TARGET, [iqf.IndexMeta("000300", "SH")], {},
        [iqf.SymbolOutcome("000300", "SH", "covered", latest_date=TARGET, rows=1)],
    )
    assert summary["health_rows"] == 0


# ---------------------------------------------------------------------------
# 港股公众假期：2026-12-25 港股休市（A 股交易日）不得把港股指数算作缺失/stale
# ---------------------------------------------------------------------------
HK_CHRISTMAS = date(2026, 12, 25)
HK_EVE = date(2026, 12, 24)


def test_hk_holiday_run_uses_hk_expected_date_and_skips_covered(monkeypatch: pytest.MonkeyPatch) -> None:
    universe = [iqf.IndexMeta("000300", "SH"), iqf.IndexMeta("HSI", "HK")]
    writes: list = []
    _wire_run(monkeypatch, universe, {}, writes)
    monkeypatch.setattr(
        iqf, "load_last_dates", lambda conn, adjust, **kw: {"000300": HK_CHRISTMAS, "HSI": HK_EVE}
    )
    monkeypatch.setattr(
        iqf, "_load_recent_trading_days",
        lambda conn, end, limit=120: [HK_CHRISTMAS, HK_EVE, date(2026, 12, 23)],
    )
    seen_targets: dict = {}
    monkeypatch.setattr(
        iqf, "count_covered_targets",
        lambda conn, symbols, adjust, targets: seen_targets.update(targets) or len(symbols),
    )
    result = iqf.run(
        target_date=HK_CHRISTMAS,
        now=datetime(2026, 12, 27, 17, 0, tzinfo=CN),
        conn_factory=lambda: object(),
        fetchers={}, writer=lambda conn, rows: len(rows), sleep_seconds=0,
    )
    assert result["missing"] == []
    assert result["skipped"] == 2
    assert seen_targets == {"000300": HK_CHRISTMAS, "HSI": HK_EVE}
    assert result["coverage"] == pytest.approx(1.0)


def test_hk_holiday_run_fetches_hk_only_through_hk_expected_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    universe = [iqf.IndexMeta("HSI", "HK")]
    fetcher = _FakeFetcher([_bar(HK_EVE, 20000.0)])
    fetchers = {"hk_index_tx": fetcher}
    writes: list = []
    _wire_run(monkeypatch, universe, fetchers, writes)
    monkeypatch.setattr(iqf, "load_last_dates", lambda conn, adjust, **kw: {"HSI": date(2026, 12, 21)})
    monkeypatch.setattr(
        iqf, "_load_recent_trading_days",
        lambda conn, end, limit=120: [HK_CHRISTMAS, HK_EVE, date(2026, 12, 23)],
    )
    monkeypatch.setattr(
        iqf, "count_covered_targets", lambda conn, symbols, adjust, targets: len(symbols)
    )
    result = iqf.run(
        target_date=HK_CHRISTMAS,
        now=datetime(2026, 12, 27, 17, 0, tzinfo=CN),
        conn_factory=lambda: object(),
        fetchers=fetchers, writer=lambda conn, rows: writes.append(rows) or len(rows),
        sleep_seconds=0,
    )
    assert fetcher.calls == [("HSI", "HK", date(2026, 12, 22), HK_EVE)]
    assert result["covered"] == 1 and result["missing"] == []


def test_quote_health_rows_hk_holiday_expected_date() -> None:
    universe = [iqf.IndexMeta("000300", "SH"), iqf.IndexMeta("HSI", "HK")]
    trading_days = [date(2026, 12, 23), HK_EVE, HK_CHRISTMAS]
    rows = iqf._quote_health_rows(universe, {"000300": HK_CHRISTMAS, "HSI": HK_EVE}, HK_CHRISTMAS, trading_days)
    by_symbol = {row["symbol"]: row for row in rows}
    assert by_symbol["000300"]["expected_trade_date"] == HK_CHRISTMAS
    assert by_symbol["000300"]["status"] == "ok"
    assert by_symbol["HSI"]["expected_trade_date"] == HK_EVE
    assert by_symbol["HSI"]["status"] == "ok"
    assert by_symbol["HSI"]["lag_trading_days"] == 0


def test_fetch_eastmoney_uses_relay_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """服务器直连 push2his 被拒：配置 BP_ETL_RELAY_SG 后 EM 兜底经 relay，否则直连。"""
    calls: list[dict] = []

    def fake_get_json(url, params, *, timeout=20.0, proxies=None):
        calls.append({"url": url, "proxies": proxies})
        return {"data": {"klines": ["2026-12-25,1,2,3,0.5,10,100,1"]}}

    monkeypatch.setattr(iqf, "_http_get_json", fake_get_json)
    monkeypatch.setenv("BP_ETL_RELAY_SG", "http://127.0.0.1:10809")
    bars = iqf.fetch_eastmoney("930641", "CSI", date(2026, 12, 24), date(2026, 12, 25))
    assert bars and calls[0]["proxies"] == {
        "http": "http://127.0.0.1:10809", "https": "http://127.0.0.1:10809",
    }
    monkeypatch.delenv("BP_ETL_RELAY_SG")
    monkeypatch.delenv("BP_HTTP_PROXY", raising=False)
    calls.clear()
    iqf.fetch_eastmoney("930641", "CSI", date(2026, 12, 24), date(2026, 12, 25))
    assert calls[0]["proxies"] is None


def test_run_circuits_conn_failed_source_within_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """EM 直连连接级失败一次即熔断本轮；普通源连续 5 次才熔断。"""
    universe = [iqf.IndexMeta(f"{930000 + i}", "CSI") for i in range(10)]
    em_calls: list[str] = []
    oss_calls: list[str] = []

    def csindex(symbol, market, start, end):
        return []  # 官方源尚未发布该日 → 落到 oss → 再落到 EM

    def oss(symbol, market, start, end):
        oss_calls.append(symbol)
        raise iqf.SourceError("Timeout: read timed out")

    def em(symbol, market, start, end):
        em_calls.append(symbol)
        raise iqf.SourceError("ConnectionError: Failed to perform")

    fetchers = {"csindex_perf": csindex, "csindex_oss": oss, "cn_index_em": em}
    writes: list = []
    _wire_run(monkeypatch, universe, fetchers, writes)
    result = iqf.run(
        target_date=TARGET, now=datetime(2026, 11, 27, 16, 0, tzinfo=CN),
        conn_factory=lambda: object(), fetchers=fetchers,
        writer=lambda conn, rows: len(rows), sleep_seconds=0,
    )
    assert len(em_calls) == iqf.EM_SOURCE_CIRCUIT_THRESHOLD == 1
    assert len(oss_calls) == iqf.SOURCE_CIRCUIT_THRESHOLD
    assert result["circuit_open"] == ["cn_index_em", "csindex_oss"]
    assert result["missing_total"] == 10


def test_is_conn_failure_matches_requests_and_urllib_5xx() -> None:
    assert iqf._is_conn_failure(iqf.SourceError("HTTPError: 501 Server Error: Not Implemented for url: x"))
    assert iqf._is_conn_failure(iqf.SourceError("ConnectionError: Failed to perform"))
    assert iqf._is_conn_failure(iqf.SourceError("Timeout: timed out"))
    assert not iqf._is_conn_failure(iqf.SourceError("HTTPError: 403 Forbidden"))
    assert not iqf._is_conn_failure(iqf.SourceError("no_sina_prefix"))
    assert not iqf._is_conn_failure(iqf.SourceError("oss_perf_empty"))


def test_expected_hk_target_and_lag_use_hk_calendar() -> None:
    """12-25 圣诞：期望日 12-24；12-24→12-28 港股 lag=1（12-25 不计）。"""
    assert iqf._expected_hk_target(date(2026, 12, 25), []) == date(2026, 12, 24)
    assert iqf._expected_hk_target(date(2026, 12, 27), []) == date(2026, 12, 24)
    assert iqf._expected_hk_target(date(2026, 12, 28), []) == date(2026, 12, 28)
    rows = iqf._quote_health_rows(
        [iqf.IndexMeta("HSI", "HK"), iqf.IndexMeta("000300", "SH")],
        {"HSI": date(2026, 12, 24), "000300": date(2026, 12, 25)},
        date(2026, 12, 28),
        [date(2026, 12, 23), date(2026, 12, 24), date(2026, 12, 25), date(2026, 12, 28)],
    )
    by = {r["symbol"]: r for r in rows}
    assert by["HSI"]["lag_trading_days"] == 1
    assert by["HSI"]["expected_trade_date"] == date(2026, 12, 28)
    assert by["000300"]["lag_trading_days"] == 1


def test_run_hk_only_uses_hk_calendar_target(monkeypatch: pytest.MonkeyPatch) -> None:
    """--markets HK 在 A 股休市而港股开市的日子（2026-10-05）目标日 = 10-05。"""
    universe = [iqf.IndexMeta("HSI", "HK")]
    fetcher = _FakeFetcher([_bar(date(2026, 10, 5), 25000.0)])
    fetchers = {"hk_index_tx": fetcher}
    writes: list = []
    _wire_run(monkeypatch, universe, fetchers, writes)
    monkeypatch.setattr(iqf, "load_last_dates", lambda conn, adjust, **kw: {"HSI": date(2026, 9, 30)})
    monkeypatch.setattr(iqf, "_load_recent_trading_days", lambda conn, end, limit=120: [date(2026, 9, 30)])
    monkeypatch.setattr(iqf, "count_covered_targets", lambda conn, symbols, adjust, targets: len(symbols))
    result = iqf.run(
        markets=["HK"],
        now=datetime(2026, 10, 5, 17, 0, tzinfo=CN),
        conn_factory=lambda: object(), fetchers=fetchers,
        writer=lambda conn, rows: writes.append(rows) or len(rows), sleep_seconds=0,
    )
    assert result["target_date"] == "2026-10-05"
    assert result["covered"] == 1


def test_index_slo_coverage_uses_free_coverable_t1_denominator() -> None:
    class _Cur:
        def __init__(self):
            self.rows = [(428,), (date(2026, 12, 24),), (426,)]
            self.sqls: list[str] = []

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=None):
            self.sqls.append(sql)

        def fetchone(self):
            return self.rows.pop(0)

    class _Conn:
        def __init__(self):
            self.cur = _Cur()

        def cursor(self):
            return self.cur

    conn = _Conn()
    slo = iqf._index_slo_coverage(conn, date(2026, 12, 25))
    assert slo == {"covered": 426, "total": 428, "ratio": 0.9953, "prev_expected": "2026-12-24"}
    assert "NOT LIKE '%%_em'" in conn.cur.sqls[0] and "NOT LIKE '%%_em'" in conn.cur.sqls[2]
    assert "bp_trading_calendar" in conn.cur.sqls[1]


def test_record_freshness_prefers_slo_ratio(monkeypatch: pytest.MonkeyPatch) -> None:
    from bp_api import freshness as freshness_mod

    seen: list = []
    monkeypatch.setattr(
        freshness_mod, "record_freshness_standalone",
        lambda key, target, **kw: seen.append((key, target, kw)),
    )
    iqf._record_freshness(
        TARGET,
        {"coverage": 0.9153, "universe": 484, "db_covered": 443,
         "slo": {"covered": 426, "total": 428, "ratio": 0.9953}},
    )
    key, target, kw = seen[0]
    assert key == "index_quotes" and target == TARGET
    assert kw["status"] == "ok" and kw["meta"]["ratio"] == pytest.approx(0.9953)
    assert kw["meta"]["covered"] == 426 and kw["meta"]["total"] == 428
    assert kw["meta"]["same_day_coverage"] == pytest.approx(0.9153)


def test_csindex_perf_drops_weekend_bogus_rows() -> None:
    """中证 index-perf 对周末 startDate 会回一行以该日期标注、值=最近交易日的伪数据。"""
    payload = {"data": [
        {"tradeDate": "20261218", "open": 1, "high": 2, "low": 0.5, "close": 1.5},
        {"tradeDate": "20261219", "open": 1, "high": 2, "low": 0.5, "close": 1.5},  # Sat 伪行
        {"tradeDate": "20261221", "open": 1, "high": 2, "low": 0.5, "close": 1.6},
    ]}
    bars = iqf.parse_csindex_perf(payload)
    assert [b["trade_date"] for b in bars] == [date(2026, 12, 18), date(2026, 12, 21)]


def test_name_compatible_guards_code_collision() -> None:
    assert iqf.name_compatible("湾创100(CNI)", "中华半导体芯片全收益") is False
    assert iqf.name_compatible("湾创100指数(CNI)", "中华半导体芯片指数") is False
    assert iqf.name_compatible("沪深300", "沪深300") is True
    assert iqf.name_compatible("上证50指数", "上证50") is True
    # 真实存在的简称/全称差异必须放行（280 个 csindex_perf 符号全量核对 0 误杀）
    assert iqf.name_compatible("科创50", "上证科创板50成份指数") is True
    assert iqf.name_compatible("中证500", "中证小盘500指数") is True
    assert iqf.name_compatible("半导体材料设备", "中证半导体材料设备主题指数") is True
    # 缺名不拦截
    assert iqf.name_compatible("湾创100(CNI)", "") is True


def test_parse_csindex_attaches_returned_name() -> None:
    bars = iqf.parse_csindex_perf({"data": [{
        "tradeDate": "20261127", "open": 1, "high": 2, "low": 0.5, "close": 1.5,
        "indexNameCn": "沪深300",
    }]})
    assert bars[0]["index_name"] == "沪深300"


def test_run_rejects_csindex_name_mismatch_and_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """代码撞号：980001 湾创100 查中证官网返回 中华半导体芯片全收益 -> 丢弃换源。"""
    universe = [iqf.IndexMeta("980001", "SZ", "湾创100(CNI)")]
    wrong = _bar(TARGET, 12710.96)
    wrong["index_name"] = "中华半导体芯片全收益"
    fetchers = {
        "csindex_perf": _FakeFetcher([wrong]),
        "cn_index_em": _FakeFetcher([_bar(TARGET, 1232.4)]),
    }
    writes: list = []
    _wire_run(monkeypatch, universe, fetchers, writes)
    result = iqf.run(target_date=TARGET, now=datetime(2026, 11, 27, 16, 0, tzinfo=CN),
                     conn_factory=lambda: object(), fetchers=fetchers,
                     writer=lambda conn, rows: writes.append(rows) or len(rows),
                     sleep_seconds=0)
    assert result["by_source"] == {"cn_index_em": 1}
    assert result["failure_reasons"].get("name_mismatch") == 1
    flat = [row for batch in writes for row in batch]
    assert flat and flat[0].source == "cn_index_em"
    assert flat[0].close == pytest.approx(1232.4)
