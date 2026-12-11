"""市场风险指标端点测试（FakeConn/monkeypatch，不连数据库）。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, timedelta

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from bp_api import market_risk, quote_store

ALL_SCOPES = ["quotes", "valuation", "percentile", "crypto", "portfolio"]


def _token_dep(scope):
    def dependency(
        authorization: str = Header(default=""),
        x_api_key: str = Header(default=""),
    ) -> dict:
        raw = ""
        if authorization.lower().startswith("bearer "):
            raw = authorization.split(" ", 1)[1].strip()
        elif x_api_key:
            raw = x_api_key.strip()
        if not raw:
            raise HTTPException(401, "缺少 API Token")
        return {"token_id": "t", "name": "pytest", "scopes": list(ALL_SCOPES)}

    return dependency


def _make_client(monkeypatch) -> TestClient:
    monkeypatch.setattr(market_risk.auth, "require_api_token", _token_dep)
    app = FastAPI()
    market_risk.register_routes(app)
    return TestClient(app)


@contextmanager
def _fake_conn():
    yield object()


def _rows(source: str, days: int, start_price: float = 100.0, start: date | None = None):
    start = start or date(2025, 1, 1)
    import math

    return [
        (
            source,
            start + timedelta(days=i),
            start_price * (1.0 + 0.02 * math.sin(i / 3.0)) * (1.0005 ** i),
        )
        for i in range(days)
    ]


def _info(code: str, market: str, kind: str = "stock") -> dict:
    return {
        "code": code,
        "kind": kind,
        "market": market,
        "currency": "HKD" if market == "HK" else "CNY",
        "name": code,
        "canonical": f"{code}.{market}",
    }


@pytest.fixture
def client(monkeypatch):
    return _make_client(monkeypatch)


def _patch_data(monkeypatch, resolved, quotes, index_rows, latest: date | None):
    monkeypatch.setattr(market_risk.db, "get_conn", _fake_conn)
    monkeypatch.setattr(market_risk.quote_store, "resolve_codes", lambda conn, codes, adjust="bfq": (resolved, []))
    monkeypatch.setattr(market_risk, "_load_quote_rows", lambda conn, res: quotes)
    monkeypatch.setattr(market_risk, "_load_index_rows", lambda conn, symbols: index_rows)
    monkeypatch.setattr(market_risk.quote_store, "latest_trade_date", lambda conn: latest)


BENCH = {
    "000300": _rows("cn_index_sina", 300, start_price=4000.0),
    "HSI": _rows("hk_index_tx", 300, start_price=20000.0),
}


def test_requires_token(monkeypatch):
    monkeypatch.setattr(market_risk.auth, "require_api_token", _token_dep)
    app = FastAPI()
    market_risk.register_routes(app)
    resp = TestClient(app).get("/api/v1/market/risk", params={"codes": "601318"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "unauthorized"


def test_missing_codes(client):
    resp = client.get("/api/v1/market/risk", headers={"Authorization": "Bearer x"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "missing_parameter"


def test_too_many_codes(client):
    codes = ",".join(str(600000 + i) for i in range(51))
    resp = client.get("/api/v1/market/risk", params={"codes": codes}, headers={"Authorization": "Bearer x"})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "too_many_codes"


def test_invalid_window(client):
    resp = client.get(
        "/api/v1/market/risk",
        params={"codes": "601318", "window": 10},
        headers={"Authorization": "Bearer x"},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_parameter"


def test_mixed_markets_and_benchmark_mapping(monkeypatch, client):
    resolved = {
        "601318": _info("601318", "SH"),
        "02020": _info("02020", "HK"),
        "159915": _info("159915", "SZ", "etf"),
    }
    quotes = {
        ("stock", "601318", "hfq"): _rows("sina_kline", 300),
        ("stock", "02020", "hfq"): _rows("tencent_hk_kline", 300),
        ("etf", "159915", "hfq"): _rows("tencent_etf_kline", 300),
    }
    _patch_data(monkeypatch, resolved, quotes, BENCH, date(2025, 10, 27))
    resp = client.get(
        "/api/v1/market/risk",
        params={"codes": "601318,02020,159915"},
        headers={"Authorization": "Bearer x"},
    )
    assert resp.status_code == 200
    body = resp.json()
    rows = {row["code_raw"]: row for row in body["data"]}
    assert rows["601318"]["benchmark"] == "000300"
    assert rows["02020"]["benchmark"] == "HSI"
    assert rows["159915"]["benchmark"] == "000300"
    assert rows["02020"]["currency"] == "HKD"
    assert rows["601318"]["vol_1y"] is not None
    assert rows["601318"]["beta"] is not None
    assert body["meta"]["window"] == 252
    assert body["meta"]["annualization"] == 252
    assert body["meta"]["benchmarks"]["000300"]["source"] == "cn_index_sina"


def test_short_sample_and_needs_attention(monkeypatch, client):
    resolved = {"601318": _info("601318", "SH")}
    quotes = {("stock", "601318", "hfq"): _rows("sina_kline", 100)}
    _patch_data(monkeypatch, resolved, quotes, BENCH, date(2025, 4, 10))
    resp = client.get("/api/v1/market/risk", params={"codes": "601318"}, headers={"Authorization": "Bearer x"})
    row = resp.json()["data"][0]
    assert row["status"] == "short_sample"
    assert row["short_sample"] is True
    assert row["needs_attention"] is True
    assert row["vol_n"] == 99


def test_hfq_stale_falls_back_to_bfq(monkeypatch, client):
    resolved = {"601318": _info("601318", "SH")}
    hfq = _rows("sina_kline", 200)
    bfq = _rows("sina_kline", 200) + [
        ("tencent_qt", date(2025, 7, 19) + timedelta(days=i), hfq[-1][2] + i * 0.1) for i in range(60)
    ]
    quotes = {("stock", "601318", "hfq"): hfq, ("stock", "601318", "bfq"): bfq}
    _patch_data(monkeypatch, resolved, quotes, BENCH, date(2025, 9, 17))
    resp = client.get("/api/v1/market/risk", params={"codes": "601318"}, headers={"Authorization": "Bearer x"})
    row = resp.json()["data"][0]
    assert row["basis"] == "bfq_fallback"
    assert row["as_of"] is not None


def test_no_data_row_and_unknown(monkeypatch, client):
    resolved = {"601318": _info("601318", "SH")}
    _patch_data(monkeypatch, resolved, {}, BENCH, date(2025, 10, 27))
    resp = client.get("/api/v1/market/risk", params={"codes": "601318"}, headers={"Authorization": "Bearer x"})
    body = resp.json()
    row = body["data"][0]
    assert row["status"] == "no_data"
    assert row["vol_1y"] is None
    assert "601318.SH" in body["meta"]["unknown"]


def test_unsupported_index_code(monkeypatch, client):
    resolved = {"IDX:000300": _info("000300", "SH", "index")}
    _patch_data(monkeypatch, resolved, {}, BENCH, date(2025, 10, 27))
    resp = client.get("/api/v1/market/risk", params={"codes": "IDX:000300"}, headers={"Authorization": "Bearer x"})
    body = resp.json()
    assert body["data"] == []
    assert "IDX:000300" in body["meta"]["unsupported"]


def test_csv_has_bom(monkeypatch, client):
    resolved = {"601318": _info("601318", "SH")}
    quotes = {("stock", "601318", "hfq"): _rows("sina_kline", 300)}
    _patch_data(monkeypatch, resolved, quotes, BENCH, date(2025, 10, 27))
    resp = client.get(
        "/api/v1/market/risk",
        params={"codes": "601318", "format": "csv"},
        headers={"Authorization": "Bearer x"},
    )
    assert resp.status_code == 200
    assert resp.content.startswith(b"\xef\xbb\xbf")
    assert b"vol_1y" in resp.content
