# -*- coding: utf-8 -*-
"""离线测试：基金目录 CLI、缓存恢复、429 停止、校验失败、写库安全与 DDL 字段。"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bp_ingest import fund_catalog as fc  # noqa: E402
from scripts import sync_fund_catalog as cli  # noqa: E402


def _ms(day: date) -> int:
    return int(
        datetime(day.year, day.month, day.day, tzinfo=fc.SH_TZ).timestamp() * 1000
    )


def _catalog_js(entries: list[tuple[str, str, str]]) -> bytes:
    rows = [[code, "PY", name, ftype, "PINYIN"] for code, name, ftype in entries]
    return ("var r = " + json.dumps(rows, ensure_ascii=False) + ";").encode("utf-8")


def _fund_js(
    code: str,
    *,
    name: str = "测试基金",
    is_money: bool = False,
    nav_dates: tuple[tuple[date, float, float], ...] = (
        (date(2024, 6, 28), 1.0, 2.0),
        (date(2024, 6, 30), 1.1, 2.1),
    ),
) -> bytes:
    parts = [
        f'var fS_code = "{code}";',
        f"var fS_name = {json.dumps(name, ensure_ascii=False)};",
        f"var ishb = {'true' if is_money else 'false'};",
        'var Data_currentFundManager = [{"name": "张三"}];',
        'var Data_fluctuationScale = {"categories": ["2024-06-30"], "series": [{"y": 1.5}]};',
    ]
    if not is_money:
        trend = [
            {"x": _ms(day), "y": nav, "equityReturn": 0.5, "unitMoney": ""}
            for day, nav, _ in nav_dates
        ]
        acc = [[_ms(day), acc_nav] for day, _, acc_nav in nav_dates]
        parts.append(
            "var Data_netWorthTrend = "
            + json.dumps(trend, ensure_ascii=False)
            + ";"
        )
        parts.append("var Data_ACWorthTrend = " + json.dumps(acc) + ";")
    return "\n".join(parts).encode("utf-8")


def _seed_cache(
    root: Path,
    *,
    catalog_entries: list[tuple[str, str, str]] | None = None,
    funds: dict[str, bytes] | None = None,
    captured_at: datetime | None = None,
) -> fc.CacheStore:
    store = fc.CacheStore(root)
    captured = captured_at or datetime.now(timezone.utc)
    entries = catalog_entries or [("000001", "测试基金", "混合型")]
    store.save_response(
        fc.SOURCE_CATALOG,
        None,
        fc.CATALOG_URL,
        _catalog_js(entries),
        captured_at=captured,
    )
    for code, raw in (funds or {}).items():
        store.save_response(
            fc.SOURCE_PINGZHONG,
            code,
            fc.PINGZHONG_URL_TEMPLATE.format(fund_code=code),
            raw,
            captured_at=captured,
            is_money_market=False,
        )
    return store


class FakeClient:
    def __init__(self, responses: dict[str, bytes | BaseException]) -> None:
        self.responses = responses
        self.urls: list[str] = []
        self.closed = False

    def get_bytes(self, url: str, *, max_bytes: int | None = None) -> bytes:
        self.urls.append(url)
        value = self.responses[url]
        if isinstance(value, BaseException):
            raise value
        return value

    def close(self) -> None:
        self.closed = True


class FakeConn:
    def __init__(self) -> None:
        self.commits = 0
        self.closed = False

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def _summary(capsys: pytest.CaptureFixture[str]) -> tuple[list[str], dict]:
    lines = capsys.readouterr().out.strip().splitlines()
    return lines, json.loads(lines[-1])


def test_offline_reports_dated_observations_without_db(tmp_path, monkeypatch, capsys):
    code = "000001"
    _seed_cache(
        tmp_path,
        catalog_entries=[(code, "测试基金", "混合型")],
        funds={code: _fund_js(code)},
    )

    def boom(*args, **kwargs):
        raise AssertionError("offline/no-apply must not touch DB or HTTP")

    monkeypatch.setattr(cli, "connect_db", boom)
    monkeypatch.setattr(cli, "make_http_client", boom)

    rc = cli.main(
        [
            "--codes", code,
            "--cache-dir", str(tmp_path),
            "--offline",
            "--start", "2024-06-01",
            "--end", "2024-06-30",
        ]
    )
    lines, summary = _summary(capsys)

    assert rc == 0
    assert summary["complete"] is True
    assert summary["skipped_cache"] == 1
    assert summary["observation_min_date"] == "2024-06-28"
    assert summary["observation_max_date"] == "2024-06-30"
    assert summary["selected_rows"] == 2
    assert summary["db"] is None
    assert any(f"{code} status=ok" in line for line in lines[:-1])


def test_fetch_only_prioritizes_etf_and_marks_limited_incomplete(
    tmp_path, monkeypatch, capsys
):
    code_plain, code_etf = "000001", "510300"
    catalog = _catalog_js(
        [
            (code_plain, "测试基金", "混合型"),
            (code_etf, "沪深300 ETF", "指数型-股票"),
        ]
    )
    responses = {
        fc.CATALOG_URL: catalog,
        fc.PINGZHONG_URL_TEMPLATE.format(fund_code=code_etf): _fund_js(
            code_etf, name="沪深300 ETF"
        ),
    }
    client = FakeClient(responses)
    monkeypatch.setattr(cli, "make_http_client", lambda: client)
    monkeypatch.setattr(
        cli,
        "connect_db",
        lambda: (_ for _ in ()).throw(AssertionError("fetch-only must not touch DB")),
    )

    rc = cli.main(
        [
            "--all",
            "--fetch-only",
            "--cache-dir", str(tmp_path),
            "--max-codes", "1",
        ]
    )
    _, summary = _summary(capsys)

    assert rc == 0
    assert client.urls[0] == fc.CATALOG_URL
    assert client.urls[1] == fc.PINGZHONG_URL_TEMPLATE.format(fund_code=code_etf)
    assert summary["planned"] == 1
    assert summary["pending"] == 1
    assert summary["remaining_due_to_max_codes"] == 1
    assert summary["fetched"] == 1
    assert summary["complete"] is False

    class NoNet:
        def __init__(self) -> None:
            self.closed = False

        def get_bytes(self, *args, **kwargs):
            raise AssertionError("fresh validated cache must be skipped")

        def close(self) -> None:
            self.closed = True

    no_net = NoNet()
    monkeypatch.setattr(cli, "make_http_client", lambda: no_net)
    rc2 = cli.main(
        [
            "--codes", code_etf,
            "--fetch-only",
            "--cache-dir", str(tmp_path),
        ]
    )
    _, summary2 = _summary(capsys)

    assert rc2 == 0
    assert summary2["skipped_cache"] == 1
    assert summary2["fetched"] == 0
    assert summary2["complete"] is True


def test_persistent_429_stops_and_reports_incomplete(
    tmp_path, monkeypatch, capsys
):
    code = "000001"
    _seed_cache(tmp_path, catalog_entries=[(code, "测试基金", "混合型")])
    client = FakeClient(
        {
            fc.PINGZHONG_URL_TEMPLATE.format(fund_code=code): fc.UpstreamStop(
                "http_429", "持久 HTTP 429", retry_after=30.0, status=429
            )
        }
    )
    monkeypatch.setattr(cli, "make_http_client", lambda: client)
    monkeypatch.setattr(
        cli,
        "connect_db",
        lambda: (_ for _ in ()).throw(AssertionError("no DB")),
    )

    rc = cli.main(
        ["--codes", code, "--fetch-only", "--cache-dir", str(tmp_path)]
    )
    _, summary = _summary(capsys)

    assert rc == 1
    assert summary["stopped"] is True
    assert summary["complete"] is False
    assert summary["failed"] == 1
    assert summary["stop_retry_after"] == 30.0
    assert "429" in summary["stop_reason"]
    assert client.closed is True


def test_validation_failure_is_reported_and_not_cached(
    tmp_path, monkeypatch, capsys
):
    code = "000001"
    _seed_cache(tmp_path, catalog_entries=[(code, "测试基金", "混合型")])
    bad = b'var fS_code = "999999"; var ishb = false;'
    client = FakeClient(
        {fc.PINGZHONG_URL_TEMPLATE.format(fund_code=code): bad}
    )
    monkeypatch.setattr(cli, "make_http_client", lambda: client)
    monkeypatch.setattr(
        cli,
        "connect_db",
        lambda: (_ for _ in ()).throw(AssertionError("no DB")),
    )

    rc = cli.main(
        ["--codes", code, "--fetch-only", "--cache-dir", str(tmp_path)]
    )
    _, summary = _summary(capsys)

    assert rc == 1
    assert summary["complete"] is False
    assert summary["failed"] == 1
    assert any(
        item["code"] == code and "FundPayloadError" in item["error"]
        for item in summary["validation_failures"]
    )
    assert fc.CacheStore(tmp_path).list_revisions(fc.SOURCE_PINGZHONG, code) == []


def test_apply_rejects_non_bp_next(tmp_path, monkeypatch, capsys):
    conn = FakeConn()
    monkeypatch.setattr(cli, "connect_db", lambda: conn)

    def reject(_conn):
        raise fc.UnsafeDatabaseError("拒绝写库：目标库不在白名单")

    monkeypatch.setattr(cli, "ensure_writable_database", reject)
    monkeypatch.setattr(
        cli,
        "make_http_client",
        lambda: (_ for _ in ()).throw(AssertionError("no network before DB check")),
    )

    rc = cli.main(
        ["--codes", "000001", "--cache-dir", str(tmp_path), "--offline", "--apply"]
    )
    err = capsys.readouterr().err

    assert rc == 2
    assert "拒绝写库" in err
    assert conn.closed is True


def test_apply_uses_atomic_import_and_actual_rows(tmp_path, monkeypatch, capsys):
    code = "000001"
    _seed_cache(
        tmp_path,
        catalog_entries=[(code, "测试基金", "混合型")],
        funds={code: _fund_js(code)},
    )
    conn = FakeConn()
    import_calls = []

    monkeypatch.setattr(cli, "connect_db", lambda: conn)
    monkeypatch.setattr(cli, "ensure_writable_database", lambda _conn: "bp_next_test")
    monkeypatch.setattr(cli, "load_last_nav_dates", lambda _conn, _codes: {})

    def fake_import(_conn, items, catalog_meta):
        import_calls.append((list(items), catalog_meta))
        return fc.BatchImportResult(
            stats=fc.ImportStats(
                masters_inserted=1,
                snapshots=1,
                nav_inserted=len(items[0].nav_rows),
            ),
            failures={},
        )

    monkeypatch.setattr(cli, "import_batch_atomic", fake_import)

    rc = cli.main(
        ["--codes", code, "--cache-dir", str(tmp_path), "--offline", "--apply"]
    )
    _, summary = _summary(capsys)

    assert rc == 0
    assert summary["db"] == "bp_next_test"
    assert summary["apply"] is True
    assert summary["apply_stats"]["nav_inserted"] == 2
    assert summary["complete"] is True
    assert len(import_calls) == 1
    items, catalog_meta = import_calls[0]
    assert len(items) == 1
    assert items[0].entry.fund_code == code
    assert len(items[0].nav_rows) == 2
    assert catalog_meta is not None
    assert conn.commits >= 2
    assert conn.closed is True


def test_ddl_columns_units_keys_and_chinese_comments():
    sql = (ROOT / "ddl" / "97_fund_catalog.sql").read_text(encoding="utf-8")

    for col in (
        "fund_code", "name", "company_name", "risk_grade", "is_etf",
        "updated_at", "manager", "fund_type", "management_fee", "custody_fee",
        "established_date", "fund_scale", "benchmark", "is_lof", "is_feeder",
        "fund_scale_as_of", "catalog_captured_at", "profile_captured_at",
    ):
        assert f"public.bp_fund_master.{col} IS" in sql
    for col in (
        "fund_code", "trade_date", "nav", "acc_nav", "source", "captured_at",
    ):
        assert f"public.bp_fund_nav_daily.{col} IS" in sql
    for col in (
        "snapshot_id", "source", "fund_code", "captured_at", "body_sha256",
        "body_size", "cache_relpath", "url", "is_money_market",
    ):
        assert f"public.bp_fund_source_snapshot.{col} IS" in sql
    for col in (
        "fund_code", "trade_date", "existing_source", "incoming_source",
        "existing_nav", "existing_acc_nav", "incoming_nav", "incoming_acc_nav",
        "incoming_captured_at", "detected_at",
    ):
        assert f"public.bp_fund_nav_conflict.{col} IS" in sql

    assert "单位：元" in sql
    assert "PRIMARY KEY (fund_code, trade_date)" in sql
    assert "PRIMARY KEY (fund_code, trade_date, existing_source, incoming_source)" in sql
    assert "NULLS NOT DISTINCT" in sql
    assert "FOREIGN KEY (fund_code) REFERENCES public.bp_fund_master(fund_code)" in sql
    assert "bp_fund_source_snapshot_natural_uq" in sql
    assert "bp_fund_nav_conflict_nav_fkey" in sql
