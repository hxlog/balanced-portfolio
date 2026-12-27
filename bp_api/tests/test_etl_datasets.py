"""四类 dataset runner + CLI 测试（T10，离线 fixture）。"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

import bp_etl.adapters.eastmoney as em
import bp_etl.adapters.sina as sina
import bp_etl.adapters.tencent as tencent
from bp_etl.adapters.base import Bar, NavRow
import bp_etl.datasets.a_stock as a_stock_mod
import bp_etl.datasets.etf as etf_mod
import bp_etl.datasets.hk_stock as hk_mod
from bp_etl.datasets import get_runners
from bp_etl.datasets.a_stock import AStockRunner
from bp_etl.datasets.etf import ETFRunner
from bp_etl.datasets.fund_nav import FundNavRunner
from bp_etl.datasets.hk_stock import HKStockRunner
from bp_etl.cli import build_parser

D1 = date(2026, 11, 20)
D2 = date(2026, 11, 23)


class FakeCursor:
    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: object = None) -> None:
        self.conn.queries.append((sql, params))

    def fetchall(self) -> list:
        if self.conn.fetchall_queue:
            return self.conn.fetchall_queue.pop(0)
        return self.conn.rows

    def fetchone(self) -> object:
        return self.conn.one


class FakeConn:
    def __init__(
        self, rows: list | None = None, one: object = None, fetchall_queue: list | None = None
    ) -> None:
        self.rows = rows or []
        self.one = one
        self.fetchall_queue = list(fetchall_queue or [])
        self.queries: list[tuple[str, object]] = []
        self.committed = 0

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def commit(self) -> None:
        self.committed += 1


class FakeChannel:
    def __init__(self, kind: str = "direct") -> None:
        self.channel_kind = kind

    def throttle(self) -> float:
        return 0.0

    def get(self, url: str, **kw: object) -> object:
        raise AssertionError("adapter 已被打桩，不应真实请求")


class FakeManager:
    def __init__(self, kind: str = "direct") -> None:
        self.kind = kind
        self.spawned: list[str] = []
        self.got: list[str] = []

    def get(self, source: str) -> FakeChannel:
        self.got.append(source)
        return FakeChannel(self.kind)

    def spawn(self, source: str) -> FakeChannel:
        self.spawned.append(source)
        return FakeChannel(self.kind)


@pytest.fixture(autouse=True)
def _isolate_existing_symbols(monkeypatch: pytest.MonkeyPatch) -> None:
    """runner 的「跳过已落库标的」会查真实库；测试统一打桩为空集。"""
    for module in (a_stock_mod, hk_mod, etf_mod):
        monkeypatch.setattr(module, "existing_symbols", lambda *a, **kw: set())
    # 回退源重锚需要 DB 锚定历史；测试里按原样返回
    monkeypatch.setattr(hk_mod, "reanchor_fallback_bars", lambda bars, **kw: list(bars))
    monkeypatch.setattr(etf_mod, "reanchor_fallback_bars", lambda bars, **kw: list(bars))


def _bar(symbol: str, d: date = D2, close: float = 10.0, adjust: str = "bfq") -> Bar:
    return Bar(symbol=symbol, trade_date=d, open=close - 1, high=close + 1,
               low=close - 2, close=close, volume=100, source="x", adjust=adjust)


def test_get_runners_registers_four_datasets() -> None:
    runners = get_runners()
    assert set(runners) == {"a_stock", "hk_stock", "etf", "fund_nav", "legacy_index"}
    for runner in runners.values():
        assert runner.spec.name in runners


def test_a_stock_runner_bfq(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConn(rows=[("600036",), ("000001",)])
    monkeypatch.setattr(tencent, "fetch_qt_batch", lambda channel, codes: [_bar(c) for c in codes])
    bars = AStockRunner().fetch("bfq", ["600036", "000001"], D2, FakeManager())
    assert [b.symbol for b in bars] == ["600036", "000001"]


def test_a_stock_runner_hfq_uses_sina_factor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tencent, "fetch_qt_batch", lambda channel, codes: [_bar("600036", close=10.0)])
    monkeypatch.setattr(sina, "fetch_hfq_factor", lambda channel, symbol: [(date(2020, 1, 1), 2.0)])
    bars = AStockRunner().fetch("hfq", ["600036"], D2, FakeManager())
    assert len(bars) == 1
    assert bars[0].adjust == "hfq"
    assert bars[0].close == pytest.approx(20.0)


def test_hk_runner_bfq_parallel(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_fetch(channel: object, code: str, start: date, end: date) -> list[Bar]:
        return [_bar(code)]

    monkeypatch.setattr(sina, "fetch_hk_bfq", fake_fetch)
    manager = FakeManager()
    bars = HKStockRunner().fetch("bfq", ["00700", "09988"], D2, manager)
    assert {b.symbol for b in bars} == {"00700", "09988"}
    assert manager.spawned and all(source == "sina_hk_kline" for source in manager.spawned)


def test_hk_runner_hfq_em_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tencent, "fetch_kline", lambda *a, **kw: [])
    monkeypatch.setattr(sina, "fetch_hk_hfq", lambda *a, **kw: [])
    called: list[str] = []

    def fake_em(channel: object, code: str, adjust: str, start: date, end: date, **kw: object) -> list[Bar]:
        called.append(code)
        return [_bar(code, adjust="hfq")]

    monkeypatch.setattr(em, "fetch_kline", fake_em)
    manager = FakeManager(kind="relay_sg")
    bars = HKStockRunner().fetch("hfq", ["00700"], D2, manager)
    assert bars and bars[0].adjust == "hfq"
    assert called == ["00700"]
    assert "em_kline" in manager.got


def test_etf_runner_bfq(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tencent, "fetch_qt_batch", lambda channel, codes: [_bar(c) for c in codes])
    bars = ETFRunner().fetch("bfq", ["510300"], D2, FakeManager())
    assert bars[0].symbol == "510300"


def test_fund_nav_uses_one_canonical_code_only_for_verified_aliases() -> None:
    conn = FakeConn(rows=[
        ("510300", None), ("SH510300", "510300"), ("SH510301", None),
        ("SZ159915", "159915"), ("SZ159916", "159916"), ("SZ159916", "123456"),
    ])
    assert FundNavRunner().universe_on(conn, D2) == ["159915", "510300"]


def test_fund_nav_history_does_not_consult_today_rank_or_write_nearby_dates(monkeypatch) -> None:
    def lsjz(ch, code, **kwargs):
        if kwargs.get("start") != D1 or kwargs.get("end") != D1:
            return []
        return [NavRow(code, D2, 9.9), NavRow(code, D1, 1.1, 1.2, "em_lsjz")]

    monkeypatch.setattr(em, "fetch_lsjz", lsjz)
    monkeypatch.setattr(em, "fetch_rankhandler", lambda *a, **k: pytest.fail("不应访问今日排名"))
    rows = FundNavRunner().fetch("nav", ["510300"], D1, FakeManager(), today=D2)
    assert [(r.fund_code, r.trade_date, r.nav) for r in rows] == [("510300", D1, 1.1)]


def test_legacy_index_expected_count_filters_by_adjust() -> None:
    """hfq 分母只算声明了 hfq 的配置（287 universe 中仅 124 只），否则永不追平。"""
    from bp_etl.datasets.legacy_index import LegacyIndexRunner

    conn = FakeConn(one=(124,))
    assert LegacyIndexRunner().expected_count(conn, D2, "hfq") == 124
    sql, params = conn.queries[-1]
    assert "ANY(adjust_modes)" in sql
    assert params[0] == "hfq"
    # bfq 口径分母仍是同一条 SQL，仅参数不同
    conn2 = FakeConn(one=(287,))
    assert LegacyIndexRunner().expected_count(conn2, D2, "bfq") == 287


def test_a_stock_expected_count_excludes_hk_and_uses_previous_day() -> None:
    """A 股分母 = 上一交易日同口径 A 股数（排除 5 位港股代码）；停牌/新股不拉低覆盖率。"""
    from bp_etl.datasets.a_stock import AStockRunner

    conn = FakeConn(one=(5211,))
    assert AStockRunner().expected_count(conn, D2, "hfq") == 5211
    sql, params = conn.queries[-1]
    assert "length(symbol)<>5" in sql
    assert "trade_date < %s" in sql
    assert params == ("hfq", "hfq", D2)
    assert AStockRunner().expected_count(FakeConn(one=(None,)), D2, "bfq") == 0


def test_fund_nav_runner_rank_plus_gap_fill(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_rank(channel: object, page: int = 1, **kw: object):
        if page == 1:
            return [NavRow("000001", D2, 1.1, None, "em_rankhandler")], 2
        return [NavRow("000003", D2, 1.2, None, "em_rankhandler")], 2

    def fake_lsjz(channel: object, code: str, **kw: object) -> list[NavRow]:
        return [NavRow(code, D2, 2.0, None, "em_lsjz")]

    monkeypatch.setattr(em, "fetch_rankhandler", fake_rank)
    monkeypatch.setattr(em, "fetch_lsjz", fake_lsjz)
    rows = FundNavRunner().fetch("nav", ["000001", "000002", "000003"], D2, FakeManager(), today=D2)
    codes = {row.fund_code for row in rows}
    assert {"000001", "000002", "000003"} <= codes


def test_fund_nav_uses_rankhandler_for_latest_trading_day_even_on_weekend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """周日补周五：trade_date 是最新 CN 交易日时 rankhandler 仍可批量取当日净值。"""
    rank_calls: list[int] = []

    def fake_rank(channel: object, page: int = 1, **kw: object):
        rank_calls.append(page)
        return [NavRow("000001", D2, 1.1, None, "em_rankhandler")], 1

    monkeypatch.setattr(em, "fetch_rankhandler", fake_rank)
    monkeypatch.setattr(em, "fetch_lsjz", lambda channel, code, **kw: [])
    # 第 1 次 fetchall = tracked 查询（空）；第 2 次 = 交易日历（最近 2 个 CN 交易日）
    conn = FakeConn(fetchall_queue=[[], [(D2,), (D1,)]])
    rows = FundNavRunner().fetch(
        "nav", ["000001", "000002"], D2, FakeManager(),
        today=date(2026, 11, 25), conn=conn,
    )
    assert rank_calls == [1]
    assert [r.fund_code for r in rows] == ["000001"]
    # 更早的历史缺口日（非最近交易日）：rankhandler 只给最新，必须逐只走 lsjz
    rank_calls.clear()
    conn2 = FakeConn(fetchall_queue=[[], [(D2,), (D1,)]])
    FundNavRunner().fetch(
        "nav", ["000001"], D1, FakeManager(),
        today=date(2026, 11, 25), conn=conn2,
    )
    assert rank_calls == []
    # 周一盘中（基金 20:00 净值披露前）：最近已确认净值日 = 上一交易日（周五 D2）
    rank_calls.clear()
    monday_1000 = datetime(2026, 11, 24, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    conn3 = FakeConn(fetchall_queue=[[], [(D1,), (D2,)]])
    FundNavRunner().fetch(
        "nav", ["000001"], D2, FakeManager(),
        today=D1, now=monday_1000, conn=conn3,
    )
    assert rank_calls == [1], "周一 20:00 前补周五净值应走 rankhandler 批量"
    # 周一 21:00（披露后）：最近交易日 = 当天，不再用 rankhandler 给周五
    rank_calls.clear()
    monday_2100 = datetime(2026, 11, 24, 21, 0, tzinfo=timezone(timedelta(hours=8)))
    conn4 = FakeConn(fetchall_queue=[[], [(D1,), (D2,)]])
    FundNavRunner().fetch(
        "nav", ["000001"], D2, FakeManager(),
        today=D1, now=monday_2100, conn=conn4,
    )
    assert rank_calls == []


def test_cli_parser_run_args() -> None:
    parser = build_parser()
    args = parser.parse_args(["run", "--dataset", "a_stock", "--adjust", "hfq", "--waves", "2", "--json"])
    assert args.command == "run"
    assert args.dataset == "a_stock" and args.adjust == "hfq" and args.waves == 2
    args2 = parser.parse_args(["service"])
    assert args2.command == "service"
