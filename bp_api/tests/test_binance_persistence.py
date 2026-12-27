from __future__ import annotations

import io
import json
import sys
import types
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bp_ingest import binance_duo as duo

SYMBOL = "BTCUSDT"


def _zip_bytes(name: str, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, text)
    return buf.getvalue()


def _metrics_zip(day: date, *, mode: str = "complete") -> bytes:
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    count = 2 if mode == "no_core" else 288
    rows = []
    for i in range(count):
        ts = start + timedelta(minutes=5 * i)
        if mode == "complete":
            values = ("1", "2", "1.1", "1.2", "1.3", "1.4")
        elif mode == "no_core":
            values = ("", "", "", "", "", "1.0")
        elif mode == "last_missing":
            if i == 287:
                values = ("", "2", "1.1", "1.2", "1.3", "1.4")
            else:
                values = ("1", "2", "1.1", "1.2", "1.3", "1.4")
        else:
            raise AssertionError(mode)
        rows.append(
            f"{ts.strftime('%Y-%m-%d %H:%M:%S')},{SYMBOL}," + ",".join(values)
        )
    header = ",".join(duo.METRICS_HEADER)
    name = f"{SYMBOL}-metrics-{day.isoformat()}.csv"
    return _zip_bytes(name, header + "\n" + "\n".join(rows) + "\n")


def _kline_row(day: date, *, close_p: float = 105.0) -> str:
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    open_ms = duo._ms(start)
    close_ms = duo._ms(start + timedelta(days=1) - timedelta(milliseconds=1))
    return ",".join(
        str(value)
        for value in (
            open_ms,
            100.0,
            110.0,
            90.0,
            close_p,
            100.0,
            close_ms,
            10000.0,
            100,
            60.0,
            6000.0,
            0,
        )
    )


def _monthly_klines_zip(days: list[date]) -> bytes:
    month = days[0].strftime("%Y-%m")
    text = "\n".join(_kline_row(day) for day in days) + "\n"
    return _zip_bytes(f"{SYMBOL}-1d-{month}.csv", text)


class _FakeStore:
    def __init__(self) -> None:
        self.instruments: dict[str, tuple[object, ...]] = {}
        self.days: dict[tuple[str, date], tuple[object, ...]] = {}


class _FakeTransaction:
    def __init__(self, conn: "_FakeConnection") -> None:
        self.conn = conn
        self._snapshot = None

    def __enter__(self) -> "_FakeConnection":
        self.conn._in_explicit_tx = True
        if not self.conn.autocommit:
            self.conn._outer_active = True
            self._snapshot = (
                dict(self.conn._pending_days),
                dict(self.conn._pending_instruments),
            )
        return self.conn

    def __exit__(self, exc_type, exc, tb) -> bool:
        conn = self.conn
        if conn.autocommit:
            if exc_type is None:
                conn._flush()
            else:
                conn._discard_pending()
        elif exc_type is not None and self._snapshot is not None:
            conn._pending_days, conn._pending_instruments = self._snapshot
        conn._in_explicit_tx = False
        return False


class _FakeCursor:
    def __init__(self, conn: "_FakeConnection") -> None:
        self.conn = conn
        self._row = None

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def execute(self, sql: str, params=None) -> None:
        text = " ".join(sql.split())
        self.conn._note_statement()
        if text == "SELECT current_database()":
            self._row = (self.conn.dbname,)
            return
        if text.startswith("INSERT INTO public.bp_binance_instrument"):
            self.conn._record_instrument(params)
            return
        if text.startswith("SELECT COUNT(*) FROM public.bp_binance_day"):
            self._row = (len(self.conn.store.days),)
            return
        raise AssertionError(text)

    def executemany(self, sql: str, seq) -> None:
        text = " ".join(sql.split())
        if not text.startswith("INSERT INTO public.bp_binance_day"):
            raise AssertionError(text)
        self.conn._note_statement()
        for params in seq:
            self.conn._record_day(params)

    def fetchone(self):
        return self._row


class _FakeConnection:
    def __init__(self, kwargs: dict[str, object], store: _FakeStore) -> None:
        self.kwargs = dict(kwargs)
        self.autocommit = bool(kwargs.get("autocommit", False))
        self.dbname = kwargs.get("dbname")
        self.store = store
        self._pending_days: dict[tuple[str, date], tuple[object, ...]] = {}
        self._pending_instruments: dict[str, tuple[object, ...]] = {}
        self._outer_active = False
        self._in_explicit_tx = False

    def _note_statement(self) -> None:
        if not self.autocommit and not self._outer_active:
            self._outer_active = True

    def _record_instrument(self, params) -> None:
        self._note_statement()
        if self.autocommit and not self._in_explicit_tx:
            self.store.instruments[params[0]] = params
        else:
            self._pending_instruments[params[0]] = params

    def _record_day(self, params) -> None:
        self._note_statement()
        key = (params[0], params[1])
        if self.autocommit and not self._in_explicit_tx:
            self.store.days[key] = params
        else:
            self._pending_days[key] = params

    def _flush(self) -> None:
        self.store.days.update(self._pending_days)
        self.store.instruments.update(self._pending_instruments)
        self._pending_days.clear()
        self._pending_instruments.clear()

    def _discard_pending(self) -> None:
        self._pending_days.clear()
        self._pending_instruments.clear()

    def transaction(self) -> _FakeTransaction:
        return _FakeTransaction(self)

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self)

    def close(self) -> None:
        if not self.autocommit and self._outer_active:
            self._discard_pending()
            self._outer_active = False


def _install_fake_psycopg(monkeypatch):
    store = _FakeStore()
    calls: list[dict[str, object]] = []
    module = types.ModuleType("psycopg")

    def connect(**kwargs):
        calls.append(dict(kwargs))
        return _FakeConnection(kwargs, store)

    module.connect = connect
    monkeypatch.setitem(sys.modules, "psycopg", module)
    return store, calls


_DAY_KEYS = (
    "symbol",
    "trade_date",
    "open_price",
    "high_price",
    "low_price",
    "close",
    "volume_base",
    "quote_volume_usdt",
    "taker_buy_base",
    "taker_sell_base",
    "taker_buy_quote_usdt",
    "taker_ratio",
    "oi_units",
    "oi_usdt",
    "global_accounts",
    "top_accounts",
    "top_positions",
    "funding_rate",
    "metrics_at",
    "metrics_first_at",
    "metrics_last_at",
    "samples",
    "expected_samples",
    "gap_count",
    "metrics_taker_vol_ratio",
    "complete",
    "source",
    "metrics_source",
    "klines_source",
    "funding_source",
    "metrics_sha256",
    "klines_sha256",
    "record_revision",
    "observed_at",
)


def _day_row(day: date, *, complete: bool = False) -> dict[str, object]:
    row = {key: None for key in _DAY_KEYS}
    row.update(
        {
            "symbol": SYMBOL,
            "trade_date": day,
            "open_price": 100.0,
            "high_price": 110.0,
            "low_price": 90.0,
            "close": 105.0,
            "volume_base": 100.0,
            "quote_volume_usdt": 10000.0,
            "taker_buy_base": 60.0,
            "taker_sell_base": 40.0,
            "taker_buy_quote_usdt": 6000.0,
            "taker_ratio": 1.5,
            "complete": complete,
            "source": "test",
            "record_revision": 1,
            "observed_at": datetime(day.year, day.month, day.day, tzinfo=timezone.utc),
        }
    )
    return row


def test_open_verified_connection_autocommit_commits_on_close(monkeypatch):
    store, calls = _install_fake_psycopg(monkeypatch)
    env = {
        "PGHOST": "localhost",
        "PGUSER": "tester",
        "PGDATABASE": "bp_next_test",
    }
    day = date(2026, 12, 23)
    conn = duo.open_verified_connection(env)
    assert calls[-1]["autocommit"] is True
    assert duo.write_symbol_rows(conn, SYMBOL, [_day_row(day)]) == 1
    conn.close()

    verify = duo.open_verified_connection(env)
    try:
        with verify.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM public.bp_binance_day")
            count = cur.fetchone()[0]
    finally:
        verify.close()
    assert count == 1
    assert (SYMBOL, day) in store.days


def test_missing_metrics_day_persists_price_and_continues(tmp_path, monkeypatch):
    store, _calls = _install_fake_psycopg(monkeypatch)
    monkeypatch.setenv("PGHOST", "localhost")
    monkeypatch.setenv("PGUSER", "tester")
    monkeypatch.setenv("PGDATABASE", "bp_next_test")

    day1 = date(2026, 12, 23)
    day2 = date(2026, 12, 24)
    now = datetime(2027, 1, 5, 12, 0, tzinfo=timezone.utc)
    captured = datetime(2027, 1, 5, 11, 0, tzinfo=timezone.utc)
    cache = duo.ResponseCache(tmp_path / "cache")
    cache.put(
        duo.metrics_archive_url(SYMBOL, day1),
        _metrics_zip(day1, mode="no_core"),
        captured_at=captured,
    )
    cache.put(
        duo.metrics_archive_url(SYMBOL, day2),
        _metrics_zip(day2, mode="complete"),
        captured_at=captured,
    )
    cache.put(
        duo.monthly_klines_url(SYMBOL, "2026-12"),
        _monthly_klines_zip([day1, day2]),
        captured_at=captured,
    )
    events = []

    def no_network(*args, **kwargs):
        raise AssertionError("offline run must not use network")

    report = duo.run_sync(
        duo.SyncOptions(
            start=day1,
            end=day2,
            cache_dir=tmp_path / "cache",
            symbols=(SYMBOL,),
            apply=True,
            offline=True,
            now=now,
            http_get=no_network,
            progress=events.append,
        )
    )
    assert report["fatal"] is None
    assert report["summary"]["rows_written"] == 2
    assert report["summary"]["partial_rows_prepared"] == 1
    assert report["summary"]["complete_rows_prepared"] == 1
    assert report["failure_counts"].get("metrics_incomplete") == 1
    assert any(
        failure["trade_date"] == day1.isoformat()
        and failure["code"] == "metrics_incomplete"
        for failure in report["failures"]
    )
    by_date = {
        event["trade_date"]: event
        for event in events
        if event.get("phase") == "day"
    }
    assert by_date[day1.isoformat()]["status"] == "partial"
    assert by_date[day1.isoformat()]["complete"] is False
    assert by_date[day2.isoformat()]["status"] == "ok"
    assert by_date[day2.isoformat()]["complete"] is True

    row1 = store.days[(SYMBOL, day1)]
    assert row1[5] == pytest.approx(105.0)
    assert row1[12] is None
    assert row1[25] is False
    row2 = store.days[(SYMBOL, day2)]
    assert row2[25] is True


def test_last_missing_metrics_not_marked_complete_or_imputed():
    day = date(2026, 12, 23)
    parsed = duo.parse_metrics_archive(
        _metrics_zip(day, mode="last_missing"), SYMBOL, day
    )
    assert parsed.samples == 288
    assert parsed.complete is False
    assert parsed.metrics_at == datetime(2026, 12, 23, 23, 50, tzinfo=timezone.utc)
    # 末条 23:55 缺 OI → 取最后一条 OI 完整的 23:50 观测；complete 仍为 False
    assert parsed.oi_units == pytest.approx(1.0)
    assert parsed.oi_usdt == pytest.approx(2.0)


def test_stale_rest_cache_refetches_online(tmp_path):
    day = date(2026, 12, 23)
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    day_start, day_end = duo._day_bounds(day)
    start_ms = duo._ms(day_start)
    end_ms = duo._ms(day_end - timedelta(milliseconds=1))
    stale_stamps = [duo._ms(datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))]
    full_stamps = [
        duo._ms(day_start + timedelta(minutes=5 * i)) for i in range(288)
    ]

    def payload(endpoint, stamps):
        items = []
        for stamp in stamps:
            item = {"symbol": SYMBOL, "timestamp": stamp}
            if endpoint.name == "oi":
                item["sumOpenInterest"] = "10"
                item["sumOpenInterestValue"] = "100"
            else:
                item[endpoint.value_fields[0]] = "1.0"
            items.append(item)
        return json.dumps(items).encode("utf-8")

    cache = duo.ResponseCache(tmp_path / "cache")
    fresh_by_path = {}
    for endpoint in duo.REST_METRIC_ENDPOINTS:
        params = [
            ("symbol", SYMBOL),
            ("period", "5m"),
            ("limit", "500"),
            ("startTime", str(start_ms)),
            ("endTime", str(end_ms)),
        ]
        url = f"{duo.FAPI_BASE}{endpoint.path}?{urlencode(params)}"
        cache.put(
            url,
            payload(endpoint, stale_stamps),
            captured_at=datetime(2026, 12, 24, tzinfo=timezone.utc),
        )
        fresh_by_path[endpoint.path] = payload(endpoint, full_stamps)

    calls = []

    def fake_get(url, timeout):
        calls.append(url)
        path = urlsplit(url).path
        return 200, {}, fresh_by_path[path], "application/json"

    parsed = duo.fetch_rest_metrics(
        SYMBOL,
        day,
        cache,
        offline=False,
        refresh=False,
        limiter=duo.HostRateLimiter(0.0),
        http_get=fake_get,
        now=now,
    )
    assert parsed.complete is True
    assert parsed.samples == 288
    assert len(calls) == len(duo.REST_METRIC_ENDPOINTS)
