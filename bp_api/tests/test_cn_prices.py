from __future__ import annotations

import gzip
import hashlib
import json
import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bp_ingest import cn_price_archive as cpa  # noqa: E402
from bp_ingest.cn_price_archive import (  # noqa: E402
    ArchiveError,
    ArchiveRunner,
    CacheError,
    CacheStore,
    Candle,
    DatabaseGuardError,
    HostBlockedError,
    HostRateLimiter,
    HttpClient,
    InstrumentResult,
    IssueCollector,
    JsonResponse,
    ParseError,
    ProviderUnavailable,
    build_quote_upsert_sql,
    em_kline_params,
    make_instrument,
    normalize_code,
    parse_decimal,
    parse_em_payload,
    parse_iso_date,
    parse_retry_after,
    parse_tencent_payload,
    source_for,
    tencent_kline_params,
    verify_overlap,
    verify_target_database,
    write_instrument,
)


def _em_row(
    day: str,
    *,
    o: str = "10",
    c: str = "10.5",
    h: str = "10.8",
    l: str = "9.9",
    vol: str = "12.34",
    amt: str = "56789.12",
    pct: str = "3.5",
) -> str:
    return f"{day},{o},{c},{h},{l},{vol},{amt},0,{pct},0,0"


def _tx_row(
    day: str,
    *,
    o: str = "10",
    c: str = "10.5",
    h: str = "10.8",
    l: str = "9.9",
    vol: str = "12.34",
) -> list[str]:
    return [day, o, c, h, l, vol]


def _em_payload(code: str = "600000", rows=None) -> dict:
    return {"rc": 0, "data": {"code": code, "klines": list(rows or [])}}


def _tx_payload(symbol: str = "sh600000", key: str = "day", rows=None) -> dict:
    return {"code": 0, "data": {symbol: {key: list(rows or [])}}}


def _parse_em(payload, **overrides):
    opts = dict(
        code="600000",
        adjust="bfq",
        source="em_kline",
        start=date(2024, 1, 1),
        end=date(2024, 1, 31),
        as_of=date(2024, 2, 1),
    )
    opts.update(overrides)
    return parse_em_payload(payload, **opts)


def _parse_tx(payload, **overrides):
    opts = dict(
        code="600000",
        market="SH",
        adjust="bfq",
        source="tencent_kline",
        start=date(2024, 1, 1),
        end=date(2024, 1, 31),
        as_of=date(2024, 2, 1),
    )
    opts.update(overrides)
    return parse_tencent_payload(payload, **opts)


class _FakeHttp:
    def __init__(self, payloads=None):
        if isinstance(payloads, list):
            self.queue = list(payloads)
        else:
            self.queue = [payloads]
        self.calls: list[dict] = []

    def get_json(self, url, *, params=None, source="http"):
        self.calls.append({"url": url, "params": dict(params or {}), "source": source})
        if not self.queue:
            raise AssertionError("unexpected HTTP request")
        payload = self.queue.pop(0)
        raw = json.dumps(payload, ensure_ascii=False)
        return JsonResponse(url=url, status_code=200, payload=payload, raw_text=raw, headers={})


class _Resp:
    def __init__(self, status=200, payload=None, text=None, headers=None, url="https://example.test/api"):
        self.status_code = status
        if text is None and payload is not None:
            text = json.dumps(payload, ensure_ascii=False)
        self.text = text or ""
        self.content = self.text.encode("utf-8")
        self.headers = headers or {}
        self.url = url


class _Session:
    def __init__(self, *items):
        self.items = list(items)
        self.calls: list[tuple] = []
        self.headers: dict[str, str] = {}

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params, timeout))
        if not self.items:
            raise AssertionError("unexpected HTTP request")
        return self.items.pop(0)


def test_normalization_markets_params_and_sources():
    assert normalize_code(" sh600000 ") == ("600000", "SH")
    assert normalize_code("bj920001") == ("920001", "BJ")
    assert normalize_code("920001") == ("920001", None)

    inst_sh = make_instrument("stock", "sh600000")
    inst_sz = make_instrument("stock", "000001")
    inst_bj = make_instrument("stock", "bj920001")
    inst_etf = make_instrument("etf", "510300")
    assert (inst_sh.market, inst_sz.market, inst_bj.market, inst_etf.market) == ("SH", "SZ", "BJ", "SH")
    assert cpa.em_secid(inst_sh) == "1.600000"
    assert cpa.em_secid(inst_sz) == "0.000001"
    assert cpa.em_secid(inst_bj) == "0.920001"
    assert cpa.tencent_symbol(inst_bj) == "bj920001"

    assert source_for("stock", "em") == "em_kline"
    assert source_for("stock", "tx") == "tencent_kline"
    assert source_for("etf", "em") == "em_etf_kline"
    assert source_for("etf", "tx") == "tencent_etf_kline"

    params = em_kline_params(inst_sh, "hfq", date(2024, 1, 2), date(2024, 1, 5))
    assert params["secid"] == "1.600000"
    assert params["beg"] == "20240102" and params["end"] == "20240105"
    assert {a: em_kline_params(inst_sh, a, date(2024, 1, 2), date(2024, 1, 5))["fqt"] for a in ("bfq", "hfq")} == {
        "bfq": "0",
        "hfq": "2",
    }

    tx = tencent_kline_params(inst_sh, "hfq", date(2024, 1, 2), date(2024, 1, 5), 10)
    assert tx["param"] == "sh600000,day,2024-01-02,2024-01-05,10,hfq"
    assert tencent_kline_params(inst_sh, "bfq", date(2024, 1, 2), date(2024, 1, 5), 640)["param"].endswith(",640,")

    for call in (
        lambda: source_for("stock", "bad"),
        lambda: em_kline_params(inst_sh, "bad", date(2024, 1, 2), date(2024, 1, 5)),
        lambda: tencent_kline_params(inst_sh, "bad", date(2024, 1, 2), date(2024, 1, 5)),
        lambda: tencent_kline_params(inst_sh, "bfq", date(2024, 1, 2), date(2024, 1, 5), 0),
        lambda: normalize_code("60000"),
    ):
        with pytest.raises(ValueError):
            call()


def test_em_payload_parses_sorted_bars_and_hands_to_shares():
    rows = [_em_row("2024-01-03"), _em_row("2024-01-02")]
    bars, issues = _parse_em(_em_payload(rows=rows), adjust="hfq", start=date(2024, 1, 1), end=date(2024, 1, 31))
    assert not issues.counts and not issues.examples
    assert [b.trade_date for b in bars] == [date(2024, 1, 2), date(2024, 1, 3)]
    bar = bars[0]
    assert (bar.open, bar.close, bar.high, bar.low) == (
        Decimal("10"),
        Decimal("10.5"),
        Decimal("10.8"),
        Decimal("9.9"),
    )
    assert bar.volume == 1234  # EM hands -> shares
    assert bar.amount == Decimal("56789.12")
    assert bar.pct_change == Decimal("3.5")


@pytest.mark.parametrize(("adjust", "key"), [("bfq", "day"), ("hfq", "hfqday")])
def test_tencent_payload_adjustment_keys_scale_and_optional_fields(adjust, key):
    rows = [
        _tx_row("2024-01-03", vol="12.34"),
        _tx_row("2024-01-02", o="20", c="20.5", h="20.8", l="19.9", vol="1.5"),
    ]
    bars, issues = parse_tencent_payload(
        _tx_payload("sh600000", key, rows),
        code="600000",
        market="SH",
        adjust=adjust,
        source="tencent_kline",
        start=date(2024, 1, 1),
        end=date(2024, 1, 31),
        as_of=date(2024, 2, 1),
    )
    assert not issues.counts
    assert [b.trade_date for b in bars] == [date(2024, 1, 2), date(2024, 1, 3)]
    assert bars[0].volume == 150 and bars[1].volume == 1234
    assert bars[0].amount is None and bars[0].pct_change is None
    assert bars[1].close == Decimal("10.5")


@pytest.mark.parametrize(
    ("requested", "present"),
    [("hfq", "day"), ("bfq", "hfqday")],
)
def test_tencent_strict_adjustment_key_never_substitutes(requested, present):
    bars, issues = _parse_tx(
        _tx_payload("sh600000", present, [_tx_row("2024-01-02")]),
        adjust=requested,
    )
    assert bars == []
    assert issues.counts.get("adjust_data_missing") == 1


def test_calendar_validation_range_filtering_and_duplicate_days():
    assert parse_iso_date("2024-02-29") == date(2024, 2, 29)
    for bad in ("2023-02-29", "2024-1-02", "20240102"):
        with pytest.raises(ValueError):
            parse_iso_date(bad)

    rows = [
        _em_row("2024-01-03"),
        _em_row("2024-01-03"),
        _em_row("2024-01-04"),
        _em_row("2024-01-01"),
        _em_row("2024-01-05"),
        _em_row("2024-01-11"),
        "bad,row",
    ]
    bars, issues = _parse_em(
        _em_payload(rows=rows),
        start=date(2024, 1, 2),
        end=date(2024, 1, 4),
        as_of=date(2024, 1, 10),
    )
    assert [b.trade_date for b in bars] == [date(2024, 1, 4)]
    assert issues.counts == {
        "duplicate": 1,
        "malformed": 1,
        "outside_range": 2,
        "future_date": 1,
    }


def test_malformed_payloads_and_identity_checks():
    em_cases = [
        ([], "malformed"),
        ({"rc": 1, "data": {}}, "api_error"),
        ({"rc": 0, "data": None}, "empty_data"),
        ({"rc": 0, "data": {"code": "600000", "klines": "nope"}}, "malformed"),
        ({"rc": 0, "data": {"code": "600000", "klines": []}}, "empty_data"),
    ]
    for payload, issue in em_cases:
        bars, issues = _parse_em(payload)
        assert bars == [] and issues.counts.get(issue) == 1

    bars, issues = _parse_em(_em_payload(code="600001", rows=[_em_row("2024-01-02")]))
    assert bars == [] and issues.counts.get("misidentified") == 1

    for row in (123, "2024-01-02,1", "bad-date,10,10.5,10.8,9.9,1,1,0,0,0,0"):
        bars, issues = _parse_em(_em_payload(rows=[row]))
        assert bars == [] and issues.counts.get("malformed") == 1

    tx_cases = [
        ([], "malformed"),
        ({"code": 1, "data": {}}, "api_error"),
        ({"code": 0, "data": None}, "empty_data"),
        ({"code": 0, "data": {"sh600000": "bad"}}, "malformed"),
        ({"code": 0, "data": {"sh600000": {"day": "bad"}}}, "malformed"),
        ({"code": 0, "data": {"sh600000": {}}}, "empty_data"),
    ]
    for payload, issue in tx_cases:
        bars, issues = _parse_tx(payload)
        assert bars == [] and issues.counts.get(issue) == 1

    bars, issues = _parse_tx({"code": 0, "data": {"sz000001": {"day": [_tx_row("2024-01-02")]}}})
    assert bars == [] and issues.counts.get("misidentified") == 1

    for row in ("not-list", ["2024-01-02", "1"], ["bad-date", "10", "10.5", "10.8", "9.9", "1"]):
        bars, issues = _parse_tx(_tx_payload(rows=[row]))
        assert bars == [] and issues.counts.get("malformed") == 1


def test_decimal_ohlcv_volume_and_candle_validation():
    assert parse_decimal(" 10.500 ", field_name="p") == Decimal("10.500")
    assert parse_decimal("--") is None
    assert parse_decimal("nan") is None
    with pytest.raises(ValueError):
        parse_decimal(None, required=True)
    with pytest.raises(ValueError):
        parse_decimal(True)
    for bad in ("inf", "-inf", "abc"):
        with pytest.raises(ValueError):
            parse_decimal(bad)
    with pytest.raises(ValueError):
        parse_decimal("0", positive=True)
    with pytest.raises(ValueError):
        parse_decimal("-1", nonnegative=True)

    bad_specs = [
        dict(h="9.0", l="9.5"),
        dict(o="10", c="10.5", h="10.2", l="9.9"),
        dict(o="10", c="10.5", h="10.8", l="10.2"),
        dict(o="0", h="10.8", l="0"),
        dict(vol="-1"),
        dict(vol="1.234"),
        dict(amt="-0.01"),
        dict(pct="inf"),
    ]
    for spec in bad_specs:
        bars, issues = _parse_em(_em_payload(rows=[_em_row("2024-01-02", **spec)]))
        assert bars == [] and issues.counts.get("malformed") == 1, spec

    bars, issues = _parse_em(
        _em_payload(rows=[_em_row("2024-01-02", o="10", c="10", h="10", l="10", vol="1")])
    )
    assert len(bars) == 1 and bars[0].volume == 100 and not issues.counts
    assert Candle.from_dict(bars[0].to_dict()) == bars[0]
    with pytest.raises(ValueError):
        Candle.from_dict(dict(bars[0].to_dict(), high="9", low="11"))

    bars, issues = _parse_tx(_tx_payload(rows=[_tx_row("2024-01-02", h="9", l="9.5")]))
    assert bars == [] and issues.counts.get("malformed") == 1


def test_bj_market_and_tencent_symbol_payload():
    inst = make_instrument("stock", "920001")
    assert inst.market == "BJ"
    assert cpa.em_secid(inst) == "0.920001"
    assert cpa.tencent_symbol(inst) == "bj920001"

    payload = _tx_payload("bj920001", "day", [_tx_row("2024-01-02")])
    bars, issues = parse_tencent_payload(
        payload,
        code="920001",
        market="BJ",
        adjust="bfq",
        source="tencent_kline",
        start=date(2024, 1, 1),
        end=date(2024, 1, 31),
        as_of=date(2024, 2, 1),
    )
    assert len(bars) == 1 and not issues.counts

    for raw, market in (("sh920001", None), ("920001", "SH"), ("920001", "SZ")):
        with pytest.raises(ValueError):
            make_instrument("stock", raw, market=market)
    with pytest.raises(ValueError):
        make_instrument("stock", "200001")


def test_http_circuit_breaker_retries_parse_errors_and_retry_after(monkeypatch):
    monkeypatch.setattr(cpa.time, "sleep", lambda *_: None)
    limiter = HostRateLimiter(0.0)

    now = datetime(2024, 1, 1, tzinfo=timezone.utc)
    assert parse_retry_after(" 2.5 ", now=now) == 2.5
    assert parse_retry_after("Mon, 01 Jan 2024 00:00:07 GMT", now=now) == 7.0
    assert parse_retry_after("nonsense", now=now) is None
    assert parse_retry_after("-5") == 0.0

    session_403 = _Session(_Resp(403))
    client = HttpClient(session=session_403, limiter=limiter)
    with pytest.raises(HostBlockedError):
        client.get_json("https://push2his.eastmoney.com/x", source="em")
    assert "push2his.eastmoney.com" in client.blocked_hosts
    with pytest.raises(HostBlockedError):
        client.get_json("https://push2his.eastmoney.com/y", source="em")
    assert len(session_403.calls) == 1

    session_429 = _Session(_Resp(429, headers={"Retry-After": "0"}), _Resp(429, headers={"Retry-After": "0"}))
    client = HttpClient(session=session_429, limiter=limiter)
    with pytest.raises(HostBlockedError):
        client.get_json("https://web.ifzq.gtimg.cn/x", source="tx")
    assert len(session_429.calls) == 2 and "web.ifzq.gtimg.cn" in client.blocked_hosts

    session_long = _Session(_Resp(429, headers={"Retry-After": "999"}))
    client = HttpClient(session=session_long, limiter=limiter)
    with pytest.raises(HostBlockedError):
        client.get_json("https://push2his.eastmoney.com/too-long", source="em")
    assert len(session_long.calls) == 1

    session_500 = _Session(_Resp(500), _Resp(500), _Resp(500))
    client = HttpClient(session=session_500, limiter=limiter)
    with pytest.raises(ProviderUnavailable):
        client.get_json("https://example.test/retry", source="test")
    assert len(session_500.calls) == 3

    for bad in (_Resp(200, text="<html>waf</html>"), _Resp(200, text="not json"), _Resp(200, payload=[1, 2])):
        client = HttpClient(session=_Session(bad), limiter=limiter)
        with pytest.raises(ParseError):
            client.get_json("https://example.test/bad", source="test")

    ok_session = _Session(_Resp(200, payload={"ok": True}))
    client = HttpClient(session=ok_session, limiter=limiter)
    response = client.get_json("https://example.test/ok", params={"a": 1}, source="test")
    assert response.status_code == 200 and response.payload == {"ok": True}
    assert len(ok_session.calls) == 1


def test_host_rate_limiter_shared_host_spacing():
    clock = {"t": 0.0}
    sleeps: list[float] = []
    limiter = HostRateLimiter(1.0, clock=lambda: clock["t"], sleep=sleeps.append)
    limiter.wait("em.example")
    assert sleeps == []
    limiter.wait("EM.EXAMPLE")
    assert sleeps == [1.0]
    limiter.wait("tx.example")
    assert sleeps == [1.0]
    clock["t"] = 5.0
    limiter.wait("em.example")
    assert sleeps == [1.0]


def test_runner_full_em_default_cache_observation_replay_and_tamper(tmp_path):
    now = datetime(2024, 2, 1, 8, 0, tzinfo=timezone.utc)
    http = _FakeHttp([_em_payload(rows=[_em_row("2024-01-02"), _em_row("2024-01-03")])])
    runner = ArchiveRunner(tmp_path, http=http, as_of=date(2024, 2, 1), now_fn=lambda: now)
    inst = make_instrument("stock", "600000", listed_at=date(2000, 1, 1))

    result = runner.sync_provider(inst, "bfq", date(2024, 1, 1), date(2024, 1, 31), provider="em")
    assert result.mode == "full" and result.status == "ok" and result.should_write
    assert result.source == "em_kline" and result.provider == "em" and result.adjust == "bfq"
    assert result.fetched_rows == 2 and result.valid_rows == 2
    assert result.observed_start == date(2024, 1, 2) and result.observed_end == date(2024, 1, 3)
    assert result.archive_start == date(2024, 1, 2) and result.archive_end == date(2024, 1, 3)
    assert result.sha256 and len(result.sha256) == 64
    assert result.cache_path and result.cache_path.startswith("observations/stock/em_kline/bfq/600000/")
    assert len(http.calls) == 1

    manifest_path = tmp_path / "manifests" / "stock" / "em_kline" / "bfq" / "600000.json"
    assert manifest_path.is_file()
    manifest = runner.store.load_manifest("stock", "600000", "em_kline", "bfq")
    assert manifest is not None
    assert manifest.status == "ok" and manifest.latest_date == "2024-01-03"

    observation = runner.store.load_observation(manifest.observation_file)
    assert observation["format"] == cpa.ODS_FORMAT
    assert observation["observed_at"] == result.observed_at
    assert observation["requested_start"] == "2024-01-01"
    assert observation["requested_end"] == "2024-01-31"
    assert observation["archive_earliest"] == "2024-01-02"
    assert observation["archive_latest"] == "2024-01-03"
    assert observation["raw_bodies"] and len(observation["raw_sha256"]) == 64
    assert observation["validation_issues"]["counts"] == {}

    replay = runner.replay_cached(inst, "bfq", date(2024, 1, 2), date(2024, 1, 3), provider="em")
    assert len(replay) == 1 and replay[0].status == "ok" and replay[0].mode == "offline"
    assert [b.trade_date for b in replay[0].bars] == [date(2024, 1, 2), date(2024, 1, 3)]
    assert replay[0].archive_start == date(2024, 1, 2) and replay[0].archive_end == date(2024, 1, 3)
    assert replay[0].sha256 == result.sha256 and replay[0].should_write

    partial = runner.replay_cached(inst, "bfq", date(2024, 1, 3), date(2024, 1, 3), provider="em")[0]
    assert [b.trade_date for b in partial.bars] == [date(2024, 1, 3)]
    assert partial.observed_start == date(2024, 1, 3) and partial.observed_end == date(2024, 1, 3)
    assert partial.archive_start == date(2024, 1, 2) and partial.archive_end == date(2024, 1, 3)

    miss = runner.replay_cached(inst, "bfq", date(2024, 2, 1), date(2024, 2, 5), provider="em")
    assert len(miss) == 1 and miss[0].status == "empty_range" and miss[0].bars == []
    assert miss[0].archive_start == date(2024, 1, 2) and miss[0].archive_end == date(2024, 1, 3)
    assert miss[0].error == "缓存观测不覆盖请求日期范围"

    up_to_date = runner.sync_provider(inst, "bfq", date(2024, 1, 1), date(2024, 1, 3), provider="em")
    assert up_to_date.mode == "up_to_date" and up_to_date.status == "up_to_date" and up_to_date.up_to_date
    assert not up_to_date.should_write and len(http.calls) == 1

    obs_path = tmp_path / result.cache_path
    obj = json.loads(gzip.decompress(obs_path.read_bytes()).decode("utf-8"))
    obj["bars"][0]["close"] = "999"
    obs_path.write_bytes(gzip.compress(json.dumps(obj, ensure_ascii=False).encode("utf-8"), mtime=0))
    bad = runner.replay_cached(inst, "bfq", date(2024, 1, 2), date(2024, 1, 3), provider="em")
    assert len(bad) == 1 and bad[0].status == "failed"
    assert bad[0].issues.counts.get("cache_integrity") == 1
    assert "SHA256" in (bad[0].error or "")


def test_runner_tx_incremental_resumption_and_observation_retention(tmp_path):
    now = datetime(2024, 1, 10, 8, 0, tzinfo=timezone.utc)
    http = _FakeHttp(
        [
            _tx_payload(
                "sh600000",
                "day",
                [_tx_row("2024-01-01"), _tx_row("2024-01-02"), _tx_row("2024-01-03")],
            ),
            _tx_payload(
                "sh600000",
                "day",
                [
                    _tx_row("2024-01-01"),
                    _tx_row("2024-01-02"),
                    _tx_row("2024-01-03"),
                    _tx_row("2024-01-04"),
                    _tx_row("2024-01-05"),
                ],
            ),
        ]
    )
    runner = ArchiveRunner(tmp_path, http=http, as_of=date(2024, 1, 10), now_fn=lambda: now)
    inst = make_instrument("stock", "600000", listed_at=date(2000, 1, 1))

    first = runner.sync_provider(inst, "bfq", date(2024, 1, 1), date(2024, 1, 3), provider="tx")
    assert first.mode == "full" and first.status == "ok" and first.valid_rows == 3
    assert first.observed_start == date(2024, 1, 1) and first.observed_end == date(2024, 1, 3)
    assert first.archive_start == date(2024, 1, 1) and first.archive_end == date(2024, 1, 3)
    assert http.calls[0]["params"]["param"] == "sh600000,day,2024-01-01,2024-01-03,640,"

    second = runner.sync_provider(inst, "bfq", date(2024, 1, 1), date(2024, 1, 5), provider="tx")
    assert second.mode == "incremental" and second.status == "ok" and second.should_write
    assert second.fetched_rows == 5 and second.valid_rows == 5
    assert second.observed_start == date(2024, 1, 1) and second.observed_end == date(2024, 1, 5)
    assert second.archive_start == date(2024, 1, 1) and second.archive_end == date(2024, 1, 5)
    assert second.listing_known and not second.listing_unknown
    assert http.calls[1]["params"]["param"] == "sh600000,day,2024-01-01,2024-01-05,640,"

    manifest = runner.store.load_manifest("stock", "600000", "tencent_kline", "bfq")
    assert manifest is not None and manifest.earliest_date == "2024-01-01" and manifest.latest_date == "2024-01-05"
    assert len(manifest.last_rows) == 5 and manifest.last_rows[-1]["trade_date"] == "2024-01-05"

    path_first = tmp_path / first.cache_path
    path_second = tmp_path / second.cache_path
    assert path_first.is_file() and path_second.is_file() and path_first != path_second

    third = runner.sync_provider(inst, "bfq", date(2024, 1, 1), date(2024, 1, 5), provider="tx")
    assert third.mode == "up_to_date" and third.status == "up_to_date" and third.up_to_date
    assert not third.should_write and len(http.calls) == 2


def test_incremental_overlap_mismatch_forces_full_refresh(tmp_path):
    now = datetime(2024, 1, 10, 8, 0, tzinfo=timezone.utc)
    base_rows = [_em_row("2024-01-01"), _em_row("2024-01-02"), _em_row("2024-01-03")]
    changed_rows = [
        _em_row("2024-01-01"),
        _em_row("2024-01-02"),
        _em_row("2024-01-03", c="10.55", h="10.85"),
        _em_row("2024-01-04"),
    ]
    recovered_rows = [
        _em_row("2024-01-01"),
        _em_row("2024-01-02"),
        _em_row("2024-01-03"),
        _em_row("2024-01-04"),
    ]
    http = _FakeHttp(
        [
            _em_payload(rows=base_rows),
            _em_payload(rows=changed_rows),
            _em_payload(rows=recovered_rows),
        ]
    )
    runner = ArchiveRunner(tmp_path, http=http, as_of=date(2024, 1, 10), now_fn=lambda: now)
    inst = make_instrument("stock", "600000", listed_at=date(2000, 1, 1))

    first = runner.sync_provider(inst, "bfq", date(2024, 1, 1), date(2024, 1, 3), provider="em")
    assert first.mode == "full" and first.status == "ok"

    second = runner.sync_provider(inst, "bfq", date(2024, 1, 1), date(2024, 1, 5), provider="em")
    assert second.mode == "full" and second.status == "ok_with_issues"
    assert second.needs_full is False
    assert second.archive_start == date(2024, 1, 1) and second.archive_end == date(2024, 1, 4)
    assert second.observed_start == date(2024, 1, 1) and second.observed_end == date(2024, 1, 4)
    assert second.issues.counts.get("stale_alignment", 0) >= 1
    assert http.calls[1]["params"]["fqt"] == "0" and http.calls[2]["params"]["fqt"] == "0"
    assert len(http.calls) == 3

    manifest = runner.store.load_manifest("stock", "600000", "em_kline", "bfq")
    assert manifest is not None
    assert manifest.status == "ok_with_issues"


def test_cross_source_and_cross_adjust_cache_isolation(tmp_path):
    now = datetime(2024, 1, 10, 8, 0, tzinfo=timezone.utc)
    http = _FakeHttp(
        [
            _em_payload(rows=[_em_row("2024-01-02", o="5", c="5.5", h="5.8", l="4.9", vol="1")]),
            _tx_payload("sh600000", "day", [_tx_row("2024-01-02", o="10", c="10.5", h="10.8", l="9.9", vol="2")]),
            _em_payload(rows=[_em_row("2024-01-02", o="7", c="7.5", h="7.8", l="6.9", vol="3")]),
        ]
    )
    runner = ArchiveRunner(tmp_path, http=http, as_of=date(2024, 1, 10), now_fn=lambda: now)
    inst = make_instrument("stock", "600000", listed_at=date(2000, 1, 1))

    em_bfq = runner.sync_provider(inst, "bfq", date(2024, 1, 1), date(2024, 1, 5), provider="em")
    tx_bfq = runner.sync_provider(inst, "bfq", date(2024, 1, 1), date(2024, 1, 5), provider="tx")
    em_hfq = runner.sync_provider(inst, "hfq", date(2024, 1, 1), date(2024, 1, 5), provider="em")

    assert em_bfq.source == "em_kline" and tx_bfq.source == "tencent_kline"
    assert em_bfq.bars[0].close == Decimal("5.5")
    assert tx_bfq.bars[0].close == Decimal("10.5")
    assert em_bfq.bars[0].volume == 100 and tx_bfq.bars[0].volume == 200 and em_hfq.bars[0].volume == 300
    assert tx_bfq.bars[0].amount is None and em_bfq.bars[0].amount is not None
    assert em_bfq.cache_path != tx_bfq.cache_path
    assert em_bfq.cache_path != em_hfq.cache_path

    em_manifest = runner.store.load_manifest("stock", "600000", "em_kline", "bfq")
    tx_manifest = runner.store.load_manifest("stock", "600000", "tencent_kline", "bfq")
    hfq_manifest = runner.store.load_manifest("stock", "600000", "em_kline", "hfq")
    assert em_manifest is not None and tx_manifest is not None and hfq_manifest is not None
    assert Decimal(em_manifest.last_rows[0]["close"]) == Decimal("5.5")
    assert Decimal(tx_manifest.last_rows[0]["close"]) == Decimal("10.5")
    assert Decimal(hfq_manifest.last_rows[0]["close"]) == Decimal("7.5")

    replay = runner.replay_cached(inst, "bfq", date(2024, 1, 2), date(2024, 1, 2), provider="auto")
    assert len(replay) == 2
    assert {(r.provider, r.status) for r in replay} == {("em", "ok"), ("tx", "ok")}


def test_cache_observation_integrity_paths_and_candle_validation(tmp_path):
    store = CacheStore(tmp_path)
    candle = Candle(
        date(2024, 1, 2),
        Decimal("10"),
        Decimal("10.8"),
        Decimal("9.9"),
        Decimal("10.5"),
        1000,
        Decimal("1000"),
        Decimal("1"),
    ).to_dict()
    raw_bodies = ["raw-1"]
    raw_sha = hashlib.sha256(
        json.dumps(raw_bodies, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    observation = {
        "format": cpa.ODS_FORMAT,
        "observed_at": "2024-01-02T00:00:00.000000Z",
        "kind": "stock",
        "code": "600000",
        "source": "em_kline",
        "adjust": "bfq",
        "bars": [candle],
        "raw_bodies": raw_bodies,
        "raw_sha256": raw_sha,
    }
    rel, path, sha = store.write_observation(
        observation,
        stamp="20240102T000000000000Z",
        kind="stock",
        code="600000",
        source="em_kline",
        adjust="bfq",
    )
    assert path.suffix == ".gz" and rel.startswith("observations/stock/em_kline/bfq/600000/")
    loaded = store.load_observation(rel)
    assert loaded["sha256"] == sha and loaded["bars"] == [candle]
    bars = store.load_observation_bars(loaded)
    assert bars[0].volume == 1000 and bars[0].amount == Decimal("1000")

    with pytest.raises(CacheError):
        store.load_observation("../evil")
    with pytest.raises(CacheError):
        store.write_observation(
            observation,
            stamp="bad/stamp",
            kind="stock",
            code="600000",
            source="em_kline",
            adjust="bfq",
        )

    bad_raw = dict(observation, raw_sha256="0" * 64)
    rel_bad_raw, _, _ = store.write_observation(
        bad_raw,
        stamp="20240102T000000000001Z",
        kind="stock",
        code="600000",
        source="em_kline",
        adjust="bfq",
    )
    with pytest.raises(CacheError, match="raw_sha256"):
        store.load_observation(rel_bad_raw)

    bad_format = dict(observation, format="bad")
    rel_bad_format, _, _ = store.write_observation(
        bad_format,
        stamp="20240102T000000000002Z",
        kind="stock",
        code="600000",
        source="em_kline",
        adjust="bfq",
    )
    with pytest.raises(CacheError, match="format"):
        store.load_observation(rel_bad_format)

    bad_bars = dict(observation, bars=[dict(candle, high="1", low="2")])
    rel_bad_bars, _, _ = store.write_observation(
        bad_bars,
        stamp="20240102T000000000003Z",
        kind="stock",
        code="600000",
        source="em_kline",
        adjust="bfq",
    )
    with pytest.raises(CacheError, match="candle"):
        store.load_observation_bars(store.load_observation(rel_bad_bars))

    obj = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
    obj["bars"][0]["close"] = "99"
    path.write_bytes(gzip.compress(json.dumps(obj, ensure_ascii=False).encode("utf-8"), mtime=0))
    with pytest.raises(CacheError, match="SHA256"):
        store.load_observation(rel)


def test_database_target_quote_sql_and_write_guards():
    class _Cur:
        def __init__(self, row):
            self.row = row

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            self.sql = sql

        def fetchone(self):
            return self.row

    class _Conn:
        def __init__(self, row):
            self.row = row

        def cursor(self):
            return _Cur(self.row)

    assert verify_target_database(_Conn(("bp_next",))) == "bp_next"
    assert verify_target_database(_Conn(("bp_next_test",))) == "bp_next_test"
    for name in (None, "", "postgres", "bp_nextx"):
        with pytest.raises(DatabaseGuardError):
            verify_target_database(_Conn((name,)))

    stock_sql = build_quote_upsert_sql("stock", 2)
    assert "public.bp_stock_quote_daily" in stock_sql
    assert "ON CONFLICT (symbol, trade_date, source, adjust)" in stock_sql
    assert stock_sql.count("%s") == 22
    assert "RETURNING trade_date, (xmax = 0) AS inserted" in stock_sql

    etf_sql = build_quote_upsert_sql("etf", 1)
    assert "public.bp_etf_quote_daily" in etf_sql
    assert "ON CONFLICT (etf_code, trade_date, source, adjust)" in etf_sql

    for kind, count in (("bad", 1), ("stock", 0), ("stock", 1001)):
        with pytest.raises(ValueError):
            build_quote_upsert_sql(kind, count)

    base = dict(
        kind="stock",
        code="600000",
        market="SH",
        name="",
        source="em_kline",
        provider="em",
        adjust="bfq",
        mode="full",
        status="ok",
        requested_start=date(2024, 1, 1),
        requested_end=date(2024, 1, 2),
    )
    res_none = InstrumentResult(**{**base, "should_write": False})
    assert write_instrument(object(), res_none) == (0, 0, 0)
    res_bad = InstrumentResult(**{**base, "should_write": True})
    with pytest.raises(ArchiveError):
        write_instrument(object(), res_bad)


def test_verify_overlap_and_issue_collector_limits():
    base = Candle(
        date(2024, 1, 2),
        Decimal("10"),
        Decimal("10.8"),
        Decimal("9.9"),
        Decimal("10.5"),
        1000,
        Decimal("1000"),
        Decimal("1"),
    )
    old = [base.to_dict()]
    collector = IssueCollector()
    assert verify_overlap(old, [base], collector) is True
    assert not collector.counts

    collector = IssueCollector()
    assert verify_overlap(old, [], collector) is False
    assert "stale_alignment" in collector.counts

    changed = Candle(
        date(2024, 1, 2),
        Decimal("10"),
        Decimal("10.8"),
        Decimal("9.9"),
        Decimal("10.6"),
        1000,
        Decimal("1000"),
        Decimal("1"),
    )
    collector = IssueCollector()
    assert verify_overlap(old, [changed], collector) is False
    assert "stale_alignment" in collector.counts

    capped = IssueCollector(max_examples=2)
    for index in range(3):
        capped.add("x", f"bad{index}")
    assert capped.counts["x"] == 3 and len(capped.examples) == 2 and capped.total() == 3
