"""Public valuation charts must never read weekly or unapproved research scores."""

from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from bp_api import repositories_valuation as repo
from bp_api import valuation


@pytest.fixture()
def client(monkeypatch):
    app = FastAPI()
    valuation.register_routes(app)
    monkeypatch.setattr(valuation.db, "get_conn", lambda: nullcontext(None))
    monkeypatch.setattr(valuation.cache, "get_json", lambda _: None)
    monkeypatch.setattr(valuation.cache, "set_json", lambda *a, **kw: None)
    return TestClient(app)


def test_overview_does_not_publish_or_cache_legacy_scores(client, monkeypatch):
    monkeypatch.setattr(repo, "get_market_overview", lambda *_: [])
    monkeypatch.setattr(repo, "get_broad_proxies", lambda *_: [])
    monkeypatch.setattr(repo, "get_market_valuation_index", lambda *_: {"latest": {"mvi": 91.2}})
    body = client.get("/api/valuation/overview").json()
    assert "mvi" not in body["meta"]
    assert body["meta"]["as_of"] is None


def test_mvi_unavailable_without_publication_view():
    class Cursor:
        def execute(self, sql, params=()):
            assert "bp_market_valuation_index" not in sql
            assert "bp_mvi_daily" not in sql
            assert "bp_mvi_published" in sql

        def fetchone(self):
            return (None,)

    conn = SimpleNamespace(cursor=lambda: nullcontext(Cursor()))
    data = repo.get_market_valuation_index_range(conn, "3y")
    assert data["history"] == [] and data["latest"] is None
    assert data["validation"] is None


def test_publication_fails_closed_and_never_reads_stale_cache(client, monkeypatch):
    monkeypatch.setattr(valuation.cache, "get_json", lambda _: {"meta": {}, "data": {"mvi": 99}})
    monkeypatch.setattr(repo, "get_market_valuation_index_range", lambda *a, **kw: {
        "latest": {"mvi": 99}, "history": [{"mvi": 99}], "validation": {"passed": False},
    })
    response = client.get("/api/valuation/published-mvi?range=3y")
    assert response.status_code == 200
    body = response.json()
    assert body["data"] == {"latest": None, "history": [], "validation": None, "overlay": None}
    assert body["meta"]["as_of"] is None
    assert body["meta"]["rows"] == 0


def test_published_scores_retain_zero_and_validation_version(client, monkeypatch):
    validation = {
        "passed": True, "method_version": "v3", "benchmark": "000985",
        "horizon_days": 252, "rank_ic": 0.23, "icir": 0.8, "n": 382, "as_of": "2026-12-24",
    }
    latest = {
        "as_of": "2026-12-25", "method_version": "v3", "mvi": 0,
        "risk_score": 0, "valuation_score": 0, "regime": "普通",
    }
    monkeypatch.setattr(repo, "get_market_valuation_index_range", lambda *a, **kw: {
        "latest": latest, "history": [latest], "validation": validation,
    })
    response = client.get("/api/valuation/published-mvi?range=3y")
    assert response.status_code == 200
    body = response.json()
    assert body["data"]["latest"]["mvi"] == 0
    assert body["data"]["validation"]["method_version"] == "v3"
    assert body["meta"]["as_of"] == "2026-12-25"
    assert body["meta"]["rows"] == 1
    latest["method_version"] = "v2"
    assert client.get("/api/valuation/published-mvi").json()["data"]["latest"] is None


def test_dashboard_snapshot_includes_fixed_three_year_percentiles():
    class Cursor:
        description = [SimpleNamespace(name=key) for key in (
            "index_code", "pe_ttm", "pb", "price_trade_date", "percentiles",
        )]

        def execute(self, query):
            pass

        def fetchall(self):
            return [("000300", 14, 1.5, date(2026, 12, 23), {
                "pe_ttm": {"5y": 42, "3y": 0}, "pb": {"5y": 60},
            })]

    conn = SimpleNamespace(cursor=lambda: nullcontext(Cursor()))
    row = repo.get_valuation_latest_list(conn, "5y")[0]
    assert row["pe_percentile"] == 42
    assert row["pb_percentile"] == 60
    assert row["pe_percentile_3y"] == 0
    assert row["pb_percentile_3y"] is None


def test_history_stats_match_metric_and_window():
    match = {"metric": "pb", "window_key": "3y", "pct": 44}
    detail = {"pb_stats": {"window_key": "5y", "pct": 17}, "percentiles": [match]}
    assert valuation._history_stats(detail, "pb", "3y") == match
    assert valuation._history_stats(detail, "pb", "1y") is None


def test_history_returns_only_same_day_closes(client, monkeypatch):
    monkeypatch.setattr(repo, "get_index_detail", lambda *_: {"index_code": "000300"})
    monkeypatch.setattr(repo, "get_index_history", lambda *_: [
        {"trade_date": date(2026, 12, 23), "value": 1.5},
        {"trade_date": date(2026, 12, 25), "value": 1.6},
    ])
    monkeypatch.setattr(repo, "get_index_price_series", lambda *a, **kw: [
        {"trade_date": date(2026, 12, 23), "close": 4100},
        {"trade_date": date(2026, 12, 24), "close": 4110},
    ])
    body = client.get("/api/valuation/000300/history?window=3y&metric=pb").json()
    assert body["data"]["series"] == [
        {"trade_date": "2026-12-23", "value": 1.5, "close": 4100},
        {"trade_date": "2026-12-25", "value": 1.6, "close": None},
    ]


def test_bands_are_one_bounded_response_for_all_four_metrics(client, monkeypatch):
    monkeypatch.setattr(repo, "get_index_detail", lambda *_: {
        "index_code": "000300", "raw": {"hidden": 1}, "calc_src": "src",
        "percentiles": [{"metric": "pb", "window_key": "3y", "pct": 44}],
    })
    monkeypatch.setattr(repo, "get_index_band_series", lambda *a, **kw: [
        {"trade_date": date(2026, 12, 23), "pb": 1.5, "pe_ttm": None, "erp": 0,
         "dividend_yield_ttm": 3, "close": 4100}
    ], raising=False)
    response = client.get("/api/valuation/000300/bands?window=3y")
    assert response.status_code == 200
    body = response.json()
    assert body["data"]["series"][0]["erp"] == 0
    assert body["data"]["series"][0]["close"] == 4100
    assert body["data"]["stats"]["pb"]["pct"] == 44
    assert body["data"]["stats"]["pe_ttm"] is None
    assert "raw" not in body["data"]
    assert body["meta"]["window"] == "3y"
    assert client.get("/api/valuation/000300/bands?window=2y").status_code == 422
