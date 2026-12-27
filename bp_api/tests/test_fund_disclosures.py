"""公募净值、增长、分红与货币基金收益写入测试（离线 fixture）。"""
from __future__ import annotations

import json
from datetime import date

import pytest

from bp_etl.adapters.base import NavRow, SourceParseError
from bp_etl.adapters.eastmoney import (
    MoneyYieldRow,
    parse_lsjz_page,
    parse_lsjz_payload,
    parse_money_yield_payload,
)
from bp_etl.writer import write_money_yields, write_navs
from scripts.sync_fund_history import (
    FundTarget,
    HttpChannel,
    RateLimited,
    RateLimiter,
    UnsafeDatabaseError,
    database_is_writable,
    ensure_writable_database,
    load_checkpoint,
    resume_end_date,
    save_checkpoint,
    sync_one_fund,
)

D1 = date(2026, 11, 20)
D2 = date(2026, 11, 23)


class FakeResponse:
    def __init__(self, payload: object = None, *, status_code: int = 200, headers: dict | None = None) -> None:
        self.status_code = status_code
        self.headers = headers or {}
        self._payload = payload
        self.text = json.dumps(payload, ensure_ascii=False) if payload is not None else ""
        self.content = self.text.encode("utf-8")

    def json(self) -> object:
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeChannel:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def get(self, url: str, **kwargs: object) -> object:
        self.calls.append((url, dict(kwargs.get("params") or {})))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeSession:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def get(self, url: str, **kwargs: object) -> object:
        self.calls.append((url, dict(kwargs)))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeCursor:
    def __init__(self, conn: "FakeConn") -> None:
        self.conn = conn

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: object = None) -> None:
        self.conn.queries.append((sql, params))
        lowered = sql.lower()
        if "current_database" in lowered:
            self.conn._fetchone = (self.conn.dbname,)
        elif "select" in lowered:
            self.conn._fetchall = list(self.conn.select_rows)

    def executemany(self, sql: str, payload: list) -> None:
        self.conn.executed.append((sql, list(payload)))

    def fetchone(self) -> object:
        return self.conn._fetchone

    def fetchall(self) -> list:
        return self.conn._fetchall


class FakeConn:
    def __init__(self, *, dbname: str = "bp_next", select_rows: list | None = None) -> None:
        self.dbname = dbname
        self.select_rows = select_rows or []
        self.queries: list[tuple[str, object]] = []
        self.executed: list[tuple[str, list]] = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self._fetchone = None
        self._fetchall: list = []

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True


def test_parse_lsjz_fhfcz_growth_and_split_text() -> None:
    payload = {
        "ErrCode": 0,
        "Data": {
            "FundType": "混合型",
            "LSJZList": [
                {
                    "FSRQ": "2026-11-23", "DWJZ": "1.2340", "LJJZ": "3.4560",
                    "JZZZL": "0.55", "FHFCZ": "每份派现金0.1000元", "FHSP": "不应优先",
                },
                {
                    "FSRQ": "2026-11-20", "DWJZ": "1.2000", "LJJZ": "3.4220",
                    "JZZZL": "--", "FHFCZ": "", "FHSP": "每份基金份额分拆1.2000份",
                },
            ],
        },
    }
    rows = parse_lsjz_payload(payload, "110011")
    assert [(r.trade_date, r.nav, r.acc_nav, r.growth_pct, r.distribution) for r in rows] == [
        (D2, 1.234, 3.456, 0.55, "每份派现金0.1000元"),
        (D1, 1.2, 3.422, None, "每份基金份额分拆1.2000份"),
    ]


def test_parse_lsjz_rejects_response_code_and_error() -> None:
    with pytest.raises(SourceParseError, match="ErrCode"):
        parse_lsjz_payload({"ErrCode": -1, "Data": {}}, "110011")
    with pytest.raises(SourceParseError, match="不匹配"):
        parse_lsjz_payload({"ErrCode": 0, "Data": {"FundCode": "000001", "LSJZList": []}}, "110011")
    with pytest.raises(SourceParseError, match="PageIndex"):
        parse_lsjz_page({"Data": {"LSJZList": []}, "PageIndex": 2}, "110011", page=1)


def test_money_fund_yields_never_parse_as_nav() -> None:
    payload = {
        "ErrCode": 0,
        "Data": {
            "FundType": "货币型",
            "LSJZList": [{"FSRQ": "2026-11-23", "DWJZ": "0.5823", "LJJZ": "2.0730", "JZZZL": ""}],
        },
    }
    assert parse_lsjz_payload(payload, "000001") == []
    money = parse_money_yield_payload(payload, "000001")
    assert len(money) == 1
    row = money[0]
    assert row.fund_code == "000001"
    assert row.effective_date == D2
    assert row.ten_thousand_yield == pytest.approx(0.5823)
    assert row.seven_day_annualized_pct == pytest.approx(2.073)
    assert row.supported is True

    page = parse_lsjz_page(
        {"Data": {"LSJZList": [{"FSRQ": "2026-11-23", "DWJZ": "0.5", "LJJZ": "2.0"}]}},
        "000001",
        money=True,
    )
    assert page.is_money and not page.rows
    assert page.money_rows[0].fund_code == "000001"


def test_money_fund_missing_yield_is_marked_unsupported() -> None:
    payload = {
        "Data": {
            "FundType": "货币型",
            "LSJZList": [{"FSRQ": "2026-11-23", "DWJZ": "", "LJJZ": ""}],
        },
    }
    rows = parse_money_yield_payload(payload, "000001")
    assert len(rows) == 1
    assert rows[0].supported is False
    assert rows[0].reason


def test_write_navs_writes_fund_return_observation() -> None:
    conn = FakeConn()
    row = NavRow("110011", D2, 1.234, 3.456, "em_lsjz", 0.71, "每份分红0.10元")
    assert write_navs(conn, [row]) == 1
    assert len(conn.executed) == 2

    nav_sql, nav_payload = conn.executed[0]
    assert "ON CONFLICT (fund_code, trade_date)" in nav_sql
    assert nav_payload[0] == ("110011", D2, 1.234, 3.456, "em_lsjz")

    obs_sql, obs_payload = conn.executed[1]
    assert "INSERT INTO bp_etl_observation" in obs_sql
    dataset, symbol, source, effective, text = obs_payload[0]
    assert (dataset, symbol, source, effective) == ("fund_return", "110011", "em_lsjz", D2)
    assert json.loads(text) == {
        "growth_pct": 0.71,
        "distribution": "每份分红0.10元",
        "nav": 1.234,
        "acc_nav": 3.456,
    }


def test_write_navs_skips_observation_for_non_bare_symbol() -> None:
    conn = FakeConn()
    row = NavRow("SH110011", D2, 1.234, None, "em_lsjz", 0.1, None)
    assert write_navs(conn, [row]) == 1
    assert len(conn.executed) == 1


def test_write_money_yields_observation() -> None:
    conn = FakeConn()
    row = MoneyYieldRow("000001", D2, 0.5823, 2.073, "em_lsjz", True, None)
    assert write_money_yields(conn, [row]) == 1
    sql, payload = conn.executed[0]
    assert "INSERT INTO bp_etl_observation" in sql
    dataset, symbol, source, effective, text = payload[0]
    assert (dataset, symbol, source, effective) == ("fund_money_yield", "000001", "em_lsjz", D2)
    body = json.loads(text)
    assert body["ten_thousand_yield"] == pytest.approx(0.5823)
    assert body["seven_day_annualized_pct"] == pytest.approx(2.073)


def test_database_write_guard() -> None:
    assert database_is_writable("bp_next")
    assert database_is_writable("bp_next_x")
    assert not database_is_writable("bp_prod")
    assert ensure_writable_database(FakeConn(dbname="bp_next_x")) == "bp_next_x"
    with pytest.raises(UnsafeDatabaseError):
        ensure_writable_database(FakeConn(dbname="bp_prod"))


def test_checkpoint_roundtrip_and_resume_boundary(tmp_path) -> None:
    path = tmp_path / "state.json"
    state = {
        "ranges": {
            "2026-11-01..2026-11-30": {
                "codes": {"110011": {"status": "partial", "oldest_date": "2026-11-20"}},
            },
        },
    }
    save_checkpoint(state, path)
    assert load_checkpoint(path) == state
    entry = state["ranges"]["2026-11-01..2026-11-30"]["codes"]["110011"]
    assert resume_end_date(entry, date(2026, 11, 1), date(2026, 11, 30)) == date(2026, 11, 19)
    assert resume_end_date(None, date(2026, 11, 1), date(2026, 11, 30)) == date(2026, 11, 30)


def test_http_channel_exponential_backoff_and_429_stop() -> None:
    sleeps: list[float] = []
    session = FakeSession([FakeResponse(status_code=503), FakeResponse(status_code=503), FakeResponse(payload={})])
    channel = HttpChannel(
        session, limiter=RateLimiter(0), retries=2, base_delay=1.0, sleep=sleeps.append,
    )
    assert channel.get("http://example.test").status_code == 200
    assert sleeps == [1.0, 2.0]

    session_429 = FakeSession([FakeResponse(status_code=429, headers={"Retry-After": "30"})])
    stopped = HttpChannel(
        session_429, limiter=RateLimiter(0), retries=2, base_delay=1.0, sleep=lambda _: None,
    )
    with pytest.raises(RateLimited) as err:
        stopped.get("http://example.test")
    assert err.value.retry_after == pytest.approx(30.0)
    assert len(session_429.calls) == 1


def _page_payload(items: list[dict], *, total: int, page_size: int, page_index: int | None = None) -> dict:
    payload: dict = {
        "ErrCode": 0,
        "TotalCount": total,
        "PageSize": page_size,
        "Data": {"FundType": "混合型", "LSJZList": items},
    }
    if page_index is not None:
        payload["PageIndex"] = page_index
    return payload


def test_sync_one_fund_paginates_commits_once_and_writes_observations() -> None:
    page1 = _page_payload(
        [
            {"FSRQ": "2026-11-23", "DWJZ": "1.2", "LJJZ": "3.4", "JZZZL": "0.5", "FHFCZ": "每份派现金0.1元"},
            {"FSRQ": "2026-11-22", "DWJZ": "1.19", "LJJZ": "3.39", "JZZZL": "-0.2", "FHFCZ": ""},
        ],
        total=3, page_size=2, page_index=1,
    )
    page2 = _page_payload(
        [{"FSRQ": "2026-11-20", "DWJZ": "1.18", "LJJZ": "3.38", "JZZZL": "0.1", "FHFCZ": ""}],
        total=3, page_size=2, page_index=2,
    )
    channel = FakeChannel([FakeResponse(page1), FakeResponse(page2)])
    conn = FakeConn()
    outcome = sync_one_fund(
        conn, channel, FundTarget("110011", "混合型"),
        date(2026, 11, 1), date(2026, 11, 30), apply=True, page_size=2,
    )
    assert outcome.status == "done"
    assert (outcome.nav_rows, outcome.money_rows) == (3, 0)
    assert (outcome.oldest_date, outcome.newest_date) == (D1, D2)
    assert len(channel.calls) == 2
    assert conn.commits == 1
    assert conn.executed[0][0].startswith("INSERT INTO bp_fund_nav_daily")
    assert "bp_etl_observation" in conn.executed[1][0]
    assert len(conn.executed[0][1]) == 3
    assert len(conn.executed[1][1]) == 3


def test_sync_one_fund_rejects_duplicate_page_and_marks_partial() -> None:
    items = [
        {"FSRQ": "2026-11-23", "DWJZ": "1.2", "LJJZ": "3.4", "JZZZL": "0.5", "FHFCZ": ""},
        {"FSRQ": "2026-11-22", "DWJZ": "1.19", "LJJZ": "3.39", "JZZZL": "-0.2", "FHFCZ": ""},
    ]
    payload = _page_payload(items, total=4, page_size=2)
    channel = FakeChannel([FakeResponse(payload), FakeResponse(payload)])
    conn = FakeConn()
    outcome = sync_one_fund(
        conn, channel, FundTarget("110011", "混合型"),
        date(2026, 11, 1), date(2026, 11, 30), apply=True, page_size=2,
    )
    assert outcome.status == "partial"
    assert "重复" in (outcome.error or "")
    assert outcome.nav_rows == 2
    assert conn.commits == 1


def test_sync_one_fund_stops_on_429_without_writing() -> None:
    channel = FakeChannel([RateLimited(12.0)])
    conn = FakeConn()
    outcome = sync_one_fund(
        conn, channel, FundTarget("110011", "混合型"),
        date(2026, 11, 1), date(2026, 11, 30), apply=True, page_size=2,
    )
    assert outcome.stopped is True
    assert outcome.status == "failed"
    assert outcome.retry_after == pytest.approx(12.0)
    assert conn.commits == 0
    assert conn.executed == []


def test_sync_one_fund_money_fund_writes_only_money_observation() -> None:
    payload = {
        "ErrCode": 0,
        "TotalCount": 1,
        "PageSize": 20,
        "PageIndex": 1,
        "Data": {
            "FundType": "货币型",
            "LSJZList": [{"FSRQ": "2026-11-23", "DWJZ": "0.5823", "LJJZ": "2.0730", "JZZZL": ""}],
        },
    }
    channel = FakeChannel([FakeResponse(payload)])
    conn = FakeConn()
    outcome = sync_one_fund(
        conn, channel, FundTarget("000001", "货币型"),
        date(2026, 11, 1), date(2026, 11, 30), apply=True, page_size=20,
    )
    assert outcome.status == "done"
    assert (outcome.nav_rows, outcome.money_rows) == (0, 1)
    assert conn.commits == 1
    assert len(conn.executed) == 1
    dataset, symbol, source, effective, text = conn.executed[0][1][0]
    assert (dataset, symbol, source, effective) == ("fund_money_yield", "000001", "em_lsjz", D2)
    body = json.loads(text)
    assert body["ten_thousand_yield"] == pytest.approx(0.5823)
    assert body["seven_day_annualized_pct"] == pytest.approx(2.073)
