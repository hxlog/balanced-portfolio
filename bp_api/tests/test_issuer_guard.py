from __future__ import annotations

from datetime import date

import pytest

from bp_ingest import issuer_indices as issuer
from bp_ingest.issuer_indices import (
    Checkpoint,
    CircuitBreaker,
    CircuitOpenError,
    HttpClient,
    RateLimiter,
    UpstreamError,
    run_sync,
)


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


class FakeResponse:
    def __init__(self, status_code: int, payload=None, headers=None) -> None:
        self.status_code = int(status_code)
        self._payload = payload
        self.headers = dict(headers or {})

    def json(self):
        if self._payload is None:
            raise ValueError("no json payload")
        return self._payload


class ScriptedSession:
    def __init__(self, responses=None) -> None:
        self.headers = {}
        self.responses = list(responses or [])
        self.calls = []

    def get(self, url, params=None, timeout=None, allow_redirects=False):
        self.calls.append((url, dict(params or {})))
        if not self.responses:
            raise AssertionError("unexpected network call")
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _advancing_sleeper(clock: FakeClock, sleeps: list[float]):
    def sleep(seconds: float) -> None:
        sleeps.append(float(seconds))
        clock.advance(float(seconds))

    return sleep


def _perf_payload(code: str) -> dict:
    return {
        "data": [
            {
                "tradeDate": "20261102",
                "indexCode": code,
                "indexNameCnAll": "测试指数",
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "tradingVol": 1000,
                "tradingValue": 1.0,
                "peg": 10.0,
            }
        ]
    }


@pytest.mark.parametrize("status", [401, 403, 429])
def test_refusal_status_trips_shared_breaker_and_blocks_until_cooldown(status):
    clock = FakeClock()
    sleeps: list[float] = []
    headers = {"Retry-After": "120"} if status == 429 else {}
    session = ScriptedSession([FakeResponse(status, headers=headers)])
    breaker = CircuitBreaker(clock=clock, default_cooldown=900, rate_limit_cooldown=30)
    client = HttpClient(
        session=session,
        limiter=RateLimiter(min_interval=0, clock=clock, sleep=sleeps.append),
        breaker=breaker,
        sleep=sleeps.append,
        max_retries=3,
    )

    with pytest.raises(UpstreamError) as exc:
        client.get_json("https://www.csindex.com.cn/csindex-home/perf/index-perf")
    assert f"http_{status}" in str(exc.value)
    assert len(session.calls) == 1
    assert breaker.is_open()
    expected = 120.0 if status == 429 else 900.0
    assert breaker.remaining() == pytest.approx(expected)

    with pytest.raises(CircuitOpenError):
        client.get_json(
            "https://www.csindex.com.cn/csindex-home/index-list/queryByIndexCode/931743"
        )
    assert len(session.calls) == 1

    clock.advance(expected)
    session.responses.append(FakeResponse(200, {"data": []}))
    assert client.get_json("https://www.csindex.com.cn/csindex-home/perf/index-perf") == {
        "data": []
    }
    assert len(session.calls) == 2


def test_unexpected_server_error_retries_with_backoff_not_breaker():
    clock = FakeClock()
    sleeps: list[float] = []
    sleeper = _advancing_sleeper(clock, sleeps)
    session = ScriptedSession(
        [
            FakeResponse(503, headers={"Retry-After": "2"}),
            FakeResponse(502),
            FakeResponse(200, {"data": []}),
        ]
    )
    breaker = CircuitBreaker(clock=clock)
    client = HttpClient(
        session=session,
        limiter=RateLimiter(min_interval=1.0, clock=clock, sleep=sleeper),
        breaker=breaker,
        sleep=sleeper,
        max_retries=2,
    )

    assert client.get_json("https://www.csindex.com.cn/csindex-home/perf/index-perf") == {
        "data": []
    }
    assert len(session.calls) == 3
    assert 2.0 in sleeps
    assert not breaker.is_open()


def test_run_sync_stops_after_403_and_reports_resume_and_persistence(tmp_path, monkeypatch):
    monkeypatch.setitem(issuer.KNOWN_MARKETS, "000300", "CSI")
    clock = FakeClock()
    session = ScriptedSession(
        [
            FakeResponse(200, _perf_payload("000300")),
            FakeResponse(403),
        ]
    )
    breaker = CircuitBreaker(clock=clock, default_cooldown=900)
    client = HttpClient(
        session=session,
        limiter=RateLimiter(min_interval=0, clock=clock, sleep=lambda _: None),
        breaker=breaker,
        sleep=lambda _: None,
        max_retries=3,
    )
    cp_path = tmp_path / "cp.json"

    result = run_sync(
        None,
        ["000300", "000985", "931743"],
        all_codes=False,
        start=date(2026, 11, 2),
        end=date(2026, 11, 3),
        apply=False,
        history_only=True,
        checkpoint_path=cp_path,
        today=date(2026, 11, 3),
        client=client,
    )

    assert result["status"] == "partial"
    assert len(session.calls) == 2
    by_code = {item["code"]: item for item in result["codes"]}
    assert by_code["000300"]["status"] == "ok"
    assert by_code["000985"]["status"] == "failed"
    assert by_code["931743"]["status"] == "failed"
    assert by_code["931743"].get("skipped") is True
    assert "CIRCUIT_OPEN" in by_code["931743"]["failure_codes"]
    assert result["resume_codes"] == ["000985", "931743"]
    assert "403" in (result["batch_reason"] or "")
    assert result["circuit_breaker"]["open"] is True
    assert result["counts"]["codes_ok"] == 1
    assert result["counts"]["codes_failed"] == 2

    persisted = Checkpoint(cp_path).load().get_breaker_state()
    assert persisted is not None
    assert "403" in persisted["reason"]

    before = len(session.calls)
    paused = run_sync(
        None,
        ["000985", "931743"],
        all_codes=False,
        start=date(2026, 11, 2),
        end=date(2026, 11, 3),
        apply=False,
        history_only=True,
        checkpoint_path=cp_path,
        today=date(2026, 11, 3),
        client=client,
    )
    assert len(session.calls) == before
    assert paused["status"] == "partial"
    assert paused["resume_codes"] == ["000985", "931743"]
    assert "403" in (paused["batch_reason"] or "")

    clock.advance(901)
    session.responses.append(FakeResponse(200, _perf_payload("000985")))
    recovered = run_sync(
        None,
        ["000985"],
        all_codes=False,
        start=date(2026, 11, 2),
        end=date(2026, 11, 3),
        apply=False,
        history_only=True,
        checkpoint_path=cp_path,
        today=date(2026, 11, 3),
        client=client,
    )
    assert recovered["status"] == "ok"
    assert len(session.calls) == before + 1
    assert Checkpoint(cp_path).load().get_breaker_state() is None


def test_403_during_enrichment_blocks_remaining_endpoints_and_codes(tmp_path, monkeypatch):
    monkeypatch.setitem(issuer.KNOWN_MARKETS, "000300", "CSI")
    clock = FakeClock()
    session = ScriptedSession(
        [
            FakeResponse(200, _perf_payload("000300")),
            FakeResponse(403),
        ]
    )
    breaker = CircuitBreaker(clock=clock)
    client = HttpClient(
        session=session,
        limiter=RateLimiter(min_interval=0, clock=clock, sleep=lambda _: None),
        breaker=breaker,
        sleep=lambda _: None,
        max_retries=2,
    )

    result = run_sync(
        None,
        ["000300", "000985"],
        all_codes=False,
        start=date(2026, 11, 2),
        end=date(2026, 11, 3),
        apply=False,
        history_only=False,
        checkpoint_path=tmp_path / "cp.json",
        today=date(2026, 11, 3),
        client=client,
    )

    assert len(session.calls) == 2
    assert session.calls[0][0].endswith("/perf/index-perf")
    assert session.calls[1][0].endswith("/indexInfo/index-basic-info/000300")
    assert not any("index-details-data" in url for url, _ in session.calls)
    assert not any("queryByIndexCode" in url for url, _ in session.calls)
    by_code = {item["code"]: item for item in result["codes"]}
    assert by_code["000300"]["status"] == "partial"
    assert by_code["000300"]["fetched"]["quotes"] == 1
    assert by_code["000985"].get("skipped") is True
    assert result["status"] == "partial"
    assert result["resume_codes"] == ["000300", "000985"]


def test_run_sync_trips_on_custom_client_refusal_without_http_client(tmp_path, monkeypatch):
    monkeypatch.setitem(issuer.KNOWN_MARKETS, "000300", "CSI")

    class RefusingClient:
        def __init__(self) -> None:
            self.calls = 0

        def get_json(self, url, params=None):
            self.calls += 1
            raise UpstreamError("http_403")

    client = RefusingClient()
    result = run_sync(
        None,
        ["000300", "000985"],
        all_codes=False,
        start=date(2026, 11, 2),
        end=date(2026, 11, 3),
        apply=False,
        history_only=True,
        checkpoint_path=tmp_path / "cp.json",
        today=date(2026, 11, 3),
        client=client,
    )

    assert client.calls == 1
    assert result["status"] == "partial"
    assert result["resume_codes"] == ["000300", "000985"]
    assert result["circuit_breaker"]["open"] is True
    assert (result["batch_reason"] or "").startswith("circuit_open:http_403")
