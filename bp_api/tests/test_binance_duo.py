from __future__ import annotations

import io
import json
import sys
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bp_ingest import binance_duo as duo
from scripts import sync_binance_duo as cli

DAY = date(2026, 12, 23)
SYMBOL = "BTCUSDT"


def _zip_bytes(name: str, text: str, extra: tuple[str, str] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, text)
        if extra is not None:
            archive.writestr(extra[0], extra[1])
    return buf.getvalue()


def _metrics_zip(day: date = DAY, rows: list[str] | None = None) -> bytes:
    if rows is None:
        start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        rows = []
        for i in range(288):
            ts = start + timedelta(minutes=5 * i)
            if i == 287:
                values = (
                    "115685.672",
                    "5554393032.60",
                    "2.14874828",
                    "2.34279500",
                    "1.93735158",
                    "1.26550600",
                )
            else:
                values = ("1", "2", "1.1", "1.2", "1.3", "1.4")
            rows.append(
                f"{ts.strftime('%Y-%m-%d %H:%M:%S')},{SYMBOL}," + ",".join(values)
            )
    header = ",".join(duo.METRICS_HEADER)
    name = f"{SYMBOL}-metrics-{day.isoformat()}.csv"
    return _zip_bytes(name, header + "\n" + "\n".join(rows) + "\n")


def _kline_row(
    day: date,
    *,
    open_p: float = 100.0,
    high_p: float = 110.0,
    low_p: float = 90.0,
    close_p: float = 105.0,
    volume: float = 100.0,
    quote: float = 10000.0,
    taker_buy: float = 60.0,
    taker_buy_quote: float = 6000.0,
) -> str:
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    open_ms = duo._ms(start)
    close_ms = duo._ms(start + timedelta(days=1) - timedelta(milliseconds=1))
    return ",".join(
        str(v)
        for v in (
            open_ms,
            open_p,
            high_p,
            low_p,
            close_p,
            volume,
            close_ms,
            quote,
            100,
            taker_buy,
            taker_buy_quote,
            0,
        )
    )


def _monthly_klines_zip(day: date = DAY, *, taker_buy: float = 60.0) -> bytes:
    month = day.strftime("%Y-%m")
    text = _kline_row(day, taker_buy=taker_buy)
    return _zip_bytes(f"{SYMBOL}-1d-{month}.csv", text + "\n")


def test_metrics_archive_mapping_and_end_of_day_selection():
    parsed = duo.parse_metrics_archive(_metrics_zip(), SYMBOL, DAY)
    assert parsed.samples == 288
    assert parsed.gap_count == 0
    assert parsed.complete is True
    assert parsed.metrics_at == datetime(2026, 12, 23, 23, 55, tzinfo=timezone.utc)
    assert parsed.metrics_first_at == datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc)
    assert parsed.metrics_last_at == parsed.metrics_at
    assert parsed.oi_units == pytest.approx(115685.672)
    assert parsed.oi_usdt == pytest.approx(5554393032.60)
    assert parsed.top_accounts == pytest.approx(2.14874828)
    assert parsed.top_positions == pytest.approx(2.34279500)
    assert parsed.global_accounts == pytest.approx(1.93735158)
    assert parsed.metrics_taker_vol_ratio == pytest.approx(1.26550600)


def test_metrics_archive_gap_and_last_complete_timestamp():
    start = datetime(DAY.year, DAY.month, DAY.day, tzinfo=timezone.utc)
    rows = []
    for i in range(288):
        if i == 10:
            continue
        ts = start + timedelta(minutes=5 * i)
        values = ("10", "20", "1.1", "1.2", "1.3", "1.4")
        if i == 287:
            values = ("", "5554393032.60", "2.14874828", "2.34279500", "1.93735158", "1.26550600")
        rows.append(f"{ts.strftime('%Y-%m-%d %H:%M:%S')},{SYMBOL}," + ",".join(values))
    parsed = duo.parse_metrics_archive(_metrics_zip(rows=rows), SYMBOL, DAY)
    assert parsed.samples == 287
    assert parsed.gap_count == 1
    assert parsed.metrics_at == datetime(2026, 12, 23, 23, 50, tzinfo=timezone.utc)
    assert parsed.complete is False
    # 非完整日仍保留逐字段组最后一条真实观测（不估算/不补零）；缺失字段为 NULL
    assert parsed.oi_units == pytest.approx(10.0)
    assert parsed.oi_usdt == pytest.approx(20.0)
    assert parsed.top_accounts == pytest.approx(2.14874828)
    assert parsed.top_positions == pytest.approx(2.34279500)
    assert parsed.global_accounts == pytest.approx(1.93735158)
    assert parsed.metrics_taker_vol_ratio == pytest.approx(1.26550600)


def test_metrics_archive_safeguards():
    with pytest.raises(duo.AnomalyError):
        duo.parse_metrics_archive(_metrics_zip(rows=["bad,row"]), SYMBOL, DAY)
    wrong_name = _zip_bytes(
        f"{SYMBOL}-metrics-2026-12-22.csv",
        ",".join(duo.METRICS_HEADER) + "\n",
    )
    with pytest.raises(duo.AnomalyError):
        duo.parse_metrics_archive(wrong_name, SYMBOL, DAY)
    two_members = _zip_bytes(
        f"{SYMBOL}-metrics-{DAY.isoformat()}.csv",
        ",".join(duo.METRICS_HEADER) + "\n",
        extra=("other.csv", "x"),
    )
    with pytest.raises(duo.AnomalyError):
        duo.parse_metrics_archive(two_members, SYMBOL, DAY)
    start = datetime(DAY.year, DAY.month, DAY.day, tzinfo=timezone.utc)
    ts = start.strftime("%Y-%m-%d %H:%M:%S")
    row = f"{ts},{SYMBOL},1,2,1.1,1.2,1.3,1.4"
    dup = _zip_bytes(
        f"{SYMBOL}-metrics-{DAY.isoformat()}.csv",
        ",".join(duo.METRICS_HEADER) + "\n" + row + "\n" + row + "\n",
    )
    with pytest.raises(duo.AnomalyError):
        duo.parse_metrics_archive(dup, SYMBOL, DAY)
    wrong_date = _zip_bytes(
        f"{SYMBOL}-metrics-{DAY.isoformat()}.csv",
        ",".join(duo.METRICS_HEADER)
        + f"\n2026-12-22 00:00:00,{SYMBOL},1,2,1.1,1.2,1.3,1.4\n",
    )
    with pytest.raises(duo.AnomalyError):
        duo.parse_metrics_archive(wrong_date, SYMBOL, DAY)
    wrong_header = _zip_bytes(
        f"{SYMBOL}-metrics-{DAY.isoformat()}.csv",
        "create_time,symbol\n",
    )
    with pytest.raises(duo.AnomalyError):
        duo.parse_metrics_archive(wrong_header, SYMBOL, DAY)


def test_monthly_klines_parse_and_true_taker_ratio():
    day2 = date(2026, 12, 24)
    month = DAY.strftime("%Y-%m")
    text = "\n".join(
        [
            _kline_row(DAY, taker_buy=60.0),
            _kline_row(day2, taker_buy=100.0),
        ]
    ) + "\n"
    body = _zip_bytes(f"{SYMBOL}-1d-{month}.csv", text)
    days = duo.parse_klines_archive(body, SYMBOL, expect_month=month)
    assert days[DAY].close == pytest.approx(105.0)
    assert days[DAY].taker_sell_base == pytest.approx(40.0)
    assert days[DAY].taker_ratio == pytest.approx(1.5)
    assert days[DAY].quote_volume_usdt == pytest.approx(10000.0)
    assert days[DAY].taker_buy_quote_usdt == pytest.approx(6000.0)
    assert days[day2].taker_ratio is None
    with pytest.raises(duo.AnomalyError):
        duo.parse_klines_archive(
            _zip_bytes(f"{SYMBOL}-1d-{month}.csv", _kline_row(DAY, taker_buy=1000.0)),
            SYMBOL,
            expect_month=month,
        )


def test_daily_kline_header_and_date_safeguard():
    text = "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_base,taker_buy_quote,ignore\n"
    text += _kline_row(DAY) + "\n"
    body = _zip_bytes(f"{SYMBOL}-1d-{DAY.isoformat()}.csv", text)
    days = duo.parse_klines_archive(body, SYMBOL, expect_day=DAY)
    assert DAY in days
    wrong = _zip_bytes(
        f"{SYMBOL}-1d-{DAY.isoformat()}.csv",
        _kline_row(date(2026, 12, 22)) + "\n",
    )
    with pytest.raises(duo.AnomalyError):
        duo.parse_klines_archive(wrong, SYMBOL, expect_day=DAY)


def test_cache_atomic_roundtrip_and_tamper(tmp_path):
    cache = duo.ResponseCache(tmp_path / "cache")
    url = duo.metrics_archive_url(SYMBOL, DAY)
    body = _metrics_zip()
    captured = datetime(2027, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    cache.put(url, body, captured_at=captured, content_type="application/zip")
    got = cache.get(url)
    assert got is not None
    assert got.body == body
    assert got.captured_at == captured
    assert got.body_sha256 == duo.hashlib.sha256(body).hexdigest()
    meta_text = cache.meta_path(url).read_text("utf-8")
    meta = json.loads(meta_text)
    assert meta["captured_at"] == captured.isoformat()
    assert meta["body_sha256"] == got.body_sha256
    assert "password" not in meta_text.lower()
    cache.body_path(url).write_bytes(body + b"tamper")
    assert cache.get(url) is None


def test_rate_limiter_shared_host_and_one_per_second():
    clock = [0.0]
    sleeps = []

    def sleeper(delay: float) -> None:
        sleeps.append(delay)
        clock[0] += delay

    limiter = duo.HostRateLimiter(
        1.0, clock=lambda: clock[0], sleeper=sleeper
    )
    limiter.wait("data.binance.vision")
    limiter.wait("data.binance.vision")
    limiter.wait("data.binance.vision")
    assert sleeps == pytest.approx([1.0, 1.0])
    assert duo.get_host_limiter("Data.Binance.Vision") is duo.get_host_limiter(
        "data.binance.vision"
    )


def test_public_https_only():
    good = duo.metrics_archive_url(SYMBOL, DAY)
    assert good.startswith("https://data.binance.vision/")
    assert duo.validate_public_https_url(good) == "data.binance.vision"
    for bad in (
        "http://data.binance.vision/x",
        "https://example.com/x",
        "https://data.binance.vision:8443/x",
        "https://user:pw@data.binance.vision/x",
    ):
        with pytest.raises(duo.AnomalyError):
            duo.validate_public_https_url(bad)


def test_http_retry_after_and_persistent_block():
    url = "https://data.binance.vision/test.zip"
    calls = []

    def retry_getter(request_url, timeout):
        calls.append(request_url)
        if len(calls) == 1:
            return 429, {"Retry-After": "2.5"}, b"", ""
        return 200, {}, b"ok", "application/zip"

    sleeps = []
    body, _content_type, status = duo._http_get(
        url,
        limiter=duo.HostRateLimiter(0.0),
        http_get=retry_getter,
        sleep_fn=sleeps.append,
        rand_fn=lambda a, b: 0.0,
    )
    assert (body, status) == (b"ok", 200)
    assert sleeps == pytest.approx([2.5])
    assert len(calls) == 2

    def forbidden(request_url, timeout):
        calls.append(request_url)
        return 403, {}, b"", ""

    calls.clear()
    with pytest.raises(duo.UpstreamBlocked):
        duo._http_get(
            url,
            limiter=duo.HostRateLimiter(0.0),
            http_get=forbidden,
            sleep_fn=sleeps.append,
            rand_fn=lambda a, b: 0.0,
        )
    assert len(calls) == 1

    def throttled(request_url, timeout):
        calls.append(request_url)
        return 429, {"Retry-After": "1"}, b"", ""

    calls.clear()
    sleeps.clear()
    with pytest.raises(duo.UpstreamBlocked):
        duo._http_get(
            url,
            limiter=duo.HostRateLimiter(0.0),
            http_get=throttled,
            max_retries=3,
            sleep_fn=sleeps.append,
            rand_fn=lambda a, b: 0.0,
        )
    assert len(calls) == 3
    assert sleeps == pytest.approx([1.0, 1.0])


def _rest_maps(day: date, *, full: bool = True, only_dt: datetime | None = None):
    names = [ep.name for ep in duo.REST_METRIC_ENDPOINTS]
    maps = {name: {} for name in names}
    if every := (full or only_dt is not None):
        if only_dt is not None:
            stamps = [only_dt]
        else:
            start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
            stamps = [start + timedelta(minutes=5 * i) for i in range(288)]
        for dt in stamps:
            ts = duo._ms(dt)
            maps["oi"][ts] = (10.0, 100.0)
            maps["global_account"][ts] = (1.0,)
            maps["top_account"][ts] = (1.1,)
            maps["top_position"][ts] = (1.2,)
            maps["taker_volume"][ts] = (1.3,)
    return maps


def test_rest_latest_metrics_reject_stale_completed_and_accept_fresh_intraday():
    now = datetime(2026, 12, 25, 0, 5, tzinfo=timezone.utc)
    maps = _rest_maps(DAY, only_dt=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc))
    with pytest.raises(duo.StaleIntradayError):
        duo.combine_rest_metrics(maps, SYMBOL, DAY, now=now)

    today = date(2026, 12, 24)
    fresh_latest = datetime(2026, 12, 24, 0, 10, tzinfo=timezone.utc)
    now_today = datetime(2026, 12, 24, 0, 15, tzinfo=timezone.utc)
    maps_today = _rest_maps(today, only_dt=fresh_latest)
    parsed = duo.combine_rest_metrics(maps_today, SYMBOL, today, now=now_today)
    assert parsed.complete is False
    assert parsed.metrics_at == fresh_latest
    assert parsed.samples == 1
    assert parsed.gap_count == 287
    assert parsed.metrics_taker_vol_ratio == pytest.approx(1.3)

    stale_now = datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc)
    with pytest.raises(duo.StaleIntradayError):
        duo.combine_rest_metrics(maps_today, SYMBOL, today, now=stale_now)


def test_rest_latest_metrics_complete_day():
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    parsed = duo.combine_rest_metrics(
        _rest_maps(DAY, full=True), SYMBOL, DAY, now=now
    )
    assert parsed.complete is True
    assert parsed.samples == 288
    assert parsed.gap_count == 0
    assert parsed.metrics_at == datetime(2026, 12, 23, 23, 55, tzinfo=timezone.utc)


def test_offline_sync_replays_cache_without_network(tmp_path):
    now = datetime(2027, 1, 5, 12, 0, tzinfo=timezone.utc)
    cache = duo.ResponseCache(tmp_path / "cache")
    captured = datetime(2027, 1, 5, 11, 0, tzinfo=timezone.utc)
    cache.put(
        duo.metrics_archive_url(SYMBOL, DAY),
        _metrics_zip(),
        captured_at=captured,
    )
    cache.put(
        duo.monthly_klines_url(SYMBOL, "2026-12"),
        _monthly_klines_zip(DAY),
        captured_at=captured,
    )
    events = []

    def no_network(*args, **kwargs):
        raise AssertionError("network must not be used in offline mode")

    options = duo.SyncOptions(
        start=DAY,
        end=DAY,
        cache_dir=tmp_path / "cache",
        symbols=(SYMBOL,),
        offline=True,
        fetch_only=True,
        now=now,
        http_get=no_network,
        progress=events.append,
    )
    report = duo.run_sync(options)
    assert report["ok"] is True
    assert report["fatal"] is None
    assert report["summary"]["rows_prepared"] == 1
    day_events = [e for e in events if e.get("phase") == "day"]
    assert day_events and day_events[0]["status"] == "ok"
    assert day_events[0]["complete"] is True
    assert day_events[0]["source"] == "metrics_archive+klines_monthly_archive"
    assert day_events[0]["samples"] == 288
    assert day_events[0]["gap_count"] == 0


def test_offline_cache_miss_reports_failure_without_network(tmp_path):
    now = datetime(2027, 1, 5, 12, 0, tzinfo=timezone.utc)
    events = []

    def no_network(*args, **kwargs):
        raise AssertionError("network must not be used in offline mode")

    options = duo.SyncOptions(
        start=DAY,
        end=DAY,
        cache_dir=tmp_path / "empty",
        symbols=(SYMBOL,),
        offline=True,
        fetch_only=True,
        now=now,
        http_get=no_network,
        progress=events.append,
    )
    report = duo.run_sync(options)
    assert report["ok"] is False
    assert report["fatal"] is None
    assert report["summary"]["rows_prepared"] == 0
    assert "metrics_cache_miss" in report["failure_counts"]


def test_date_guards_and_apply_guard(tmp_path, monkeypatch):
    now = datetime(2027, 1, 5, tzinfo=timezone.utc)
    future = date(2030, 1, 1)
    events = []
    report = duo.run_sync(
        duo.SyncOptions(
            start=future,
            end=future,
            cache_dir=tmp_path / "c1",
            symbols=(SYMBOL,),
            offline=True,
            fetch_only=True,
            now=now,
            progress=events.append,
        )
    )
    assert report["ok"] is True
    assert report["failure_counts"].get("unsupported_date") == 1
    assert events[0]["status"] == "unsupported_date"

    prelaunch = date(2019, 1, 1)
    report2 = duo.run_sync(
        duo.SyncOptions(
            start=prelaunch,
            end=prelaunch,
            cache_dir=tmp_path / "c2",
            symbols=(SYMBOL,),
            offline=True,
            fetch_only=True,
            now=now,
        )
    )
    assert report2["failure_counts"].get("prelaunch") == 1
    assert duo.database_write_allowed("bp_next")
    assert duo.database_write_allowed("bp_next_test")
    assert not duo.database_write_allowed("bp_nextx")
    assert not duo.database_write_allowed("postgres")

    for key in ("PGHOST", "PGUSER", "PGDATABASE"):
        monkeypatch.delenv(key, raising=False)
    report3 = duo.run_sync(
        duo.SyncOptions(
            start=DAY,
            end=DAY,
            cache_dir=tmp_path / "c3",
            symbols=(SYMBOL,),
            apply=True,
            offline=True,
            now=now,
        )
    )
    assert report3["ok"] is False
    assert report3["fatal"]["code"] == "ConfigurationError"
    assert report3["summary"]["rows_prepared"] == 0


def test_ddl_separate_and_constraints_comments():
    ddl = (ROOT / "ddl/98_binance_duo.sql").read_text("utf-8")
    assert "CREATE TABLE IF NOT EXISTS public.bp_binance_day" in ddl
    assert "PRIMARY KEY (symbol, trade_date)" in ddl
    assert "FOREIGN KEY (symbol) REFERENCES public.bp_binance_instrument(symbol)" in ddl
    assert "UNIQUE (base_asset, quote_asset, market_type)" in ddl
    assert "CONSTRAINT ck_bp_binance_day_complete CHECK" in ddl
    assert "COMMENT ON TABLE public.bp_binance_day" in ddl
    assert "COMMENT ON COLUMN public.bp_binance_day.metrics_at" in ddl
    assert "CREATE OR REPLACE VIEW ads.binance_duo_daily" in ddl
    assert "SUM(oi_usdt)" in ddl
    assert "SUM(oi_units)" not in ddl


def test_cli_help_and_symbol_parse(capsys, tmp_path):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    assert duo.parse_symbols("BTCUSDT,ETHUSDT") == ("BTCUSDT", "ETHUSDT")
    with pytest.raises(duo.ConfigurationError):
        duo.parse_symbols("BTCUSDT,BNBUSDT")
    rc = cli.main(
        [
            "--start",
            "2030-01-01",
            "--end",
            "2030-01-01",
            "--cache-dir",
            str(tmp_path / "bp_binance_duo_cli_test_cache"),
            "--offline",
            "--fetch-only",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert any('"event": "progress"' in line for line in out)
    assert '"event": "final"' in out[-1]
