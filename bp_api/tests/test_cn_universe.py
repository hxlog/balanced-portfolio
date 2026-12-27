from __future__ import annotations

import gzip
import hashlib
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bp_ingest import cn_security_master as cn
import scripts.sync_cn_universe as cli


@pytest.fixture(autouse=True)
def fast_sleep(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(cn, "_sleep", lambda seconds: sleeps.append(float(seconds)))
    cn._HOST_NEXT.clear()
    yield sleeps
    cn._HOST_NEXT.clear()


class Resp:
    def __init__(self, data=None, status=200, headers=None):
        self.data = data
        self.status_code = status
        self.headers = headers or {}

    def json(self):
        return self.data


class FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, dict(params or {}), headers, timeout))
        return self.handler(url, dict(params or {}))


def srow(sym, name="N"):
    return {"symbol": sym, "code": sym[2:], "name": name}


def frow(sym, name="F"):
    return {"symbol": sym, "name": name}


def valid_raw():
    return {
        "stocks": [[
            srow("sh600000", "浦发银行"),
            srow("sz000001", "平安银行"),
            srow("bj920000", "安徽凤凰"),
        ]],
        "etf": [[frow("sh510300", "沪深300ETF"), frow("sz159998", "计算机ETF天弘")]],
        "lof": [[frow("sh501018", "南方原油LOF"), frow("sz160105", "南方积配")]],
    }


def test_paginates_bj_over_100_and_parses_funds():
    bj_codes = [f"bj{920000 + i:06d}" for i in range(104)]
    page1 = [srow("sh600000"), srow("sz000001")] + [srow(c) for c in bj_codes[:98]]
    page2 = [srow(c) for c in bj_codes[98:]]
    assert len(page1) == 100 and len(page2) == 6

    def handler(url, params):
        if params.get("node") == "hs_a":
            return Resp({1: page1, 2: page2}.get(int(params["page"]), []))
        if params.get("node") == "etf_hq_fund":
            return Resp([frow("sh510300", "沪深300ETF")])
        return Resp([frow("sh501018", "南方原油LOF")])

    session = FakeSession(handler)
    raw = cn.fetch_raw(session)
    uni = cn.parse_universe(raw)
    assert uni.ok, uni.failures
    counts = uni.counts()
    assert counts["stocks"]["BJ"] == 104
    assert counts["stocks"]["SH"] == 1
    assert counts["funds"]["etf"]["total"] == 1
    assert counts["funds"]["lof"]["total"] == 1
    stock_calls = [p for _, p, _, _ in session.calls if p.get("node") == "hs_a"]
    assert len(stock_calls) == 2
    assert stock_calls[0]["num"] == "100" and stock_calls[0]["_s_r_a"] == "init"
    fund_calls = [p for _, p, _, _ in session.calls if p.get("node") != "hs_a"]
    assert len(fund_calls) == 2 and all(p["num"] == "5000" for p in fund_calls)
    etf = next(f for f in uni.funds if f.category == "etf")
    assert (etf.code, etf.market, etf.source) == ("510300", "SH", "sina_fund_list")


def test_stock_normalization_rejects_b_hk_cdr_and_mismatch():
    assert cn.normalize_stock_row(srow("sh688001"))[0].board == "star"
    assert cn.normalize_stock_row(srow("sz300001"))[0].board == "chinext"
    sz302, issue = cn.normalize_stock_row(srow("sz302132", "中航成飞"))
    assert issue is None and sz302.code == "302132" and sz302.market == "SZ"
    assert sz302.board == "chinext"
    old, old_issue = cn.normalize_stock_row(srow("sz300114"))
    assert old_issue is None and old.code == "300114"
    not_share, not_share_issue = cn.normalize_stock_row(srow("sz399001"))
    assert not_share is None and not_share_issue == "invalid:sz_code"
    for sym in ("hk00700", "sh900901", "sz200001", "sh689009"):
        stock, issue = cn.normalize_stock_row(srow(sym))
        assert stock is None and issue and issue.startswith("excluded")
    stock, issue = cn.normalize_stock_row({"symbol": "sh600000", "code": "600001", "name": "x"})
    assert stock is None and issue == "invalid:code_symbol_mismatch"


def test_parse_guards_duplicates_and_invalid_rows():
    raw = valid_raw()
    raw["stocks"][0].append({"symbol": "sh600000", "code": "600000", "name": "重复"})
    raw["stocks"][0].append({"symbol": "sh600000", "code": "600001", "name": "冲突"})
    uni = cn.parse_universe(raw)
    assert not uni.ok
    assert any("duplicate_stock:600000" in f for f in uni.failures)
    assert any("code_symbol_mismatch" in f for f in uni.failures)


def test_http_honors_retry_after_and_stops_on_persistent_limits(fast_sleep):
    calls = []

    def handler(url, params):
        calls.append(1)
        if len(calls) < 3:
            return Resp([], status=429, headers={"Retry-After": "2"})
        return Resp([{"ok": 1}])

    out = cn._http_json(cn.STOCK_URL, {"page": "1"}, session=FakeSession(handler))
    assert out == [{"ok": 1}] and len(calls) == 3
    assert any(abs(s - 2.0) < 1e-6 for s in fast_sleep)

    cn._HOST_NEXT.clear()
    calls2 = []
    sess2 = FakeSession(
        lambda url, params: (
            calls2.append(1) or Resp([], status=429, headers={"Retry-After": "1"})
        )
    )
    with pytest.raises(cn.HTTPPolicyError):
        cn._http_json(cn.STOCK_URL, {"page": "1"}, session=sess2)
    assert len(calls2) == cn.MAX_ATTEMPTS

    cn._HOST_NEXT.clear()
    calls3 = []
    sess3 = FakeSession(lambda url, params: (calls3.append(1) or Resp([], status=403)))
    with pytest.raises(cn.HTTPPolicyError):
        cn._http_json(cn.STOCK_URL, {"page": "1"}, session=sess3)
    assert len(calls3) == 1


def test_cache_gzip_observation_sha256_and_corruption(tmp_path):
    obs = "2026-11-27T01:02:03Z"
    raw = valid_raw()
    snap = cn.save_snapshot(tmp_path, raw, obs)
    path = Path(snap.cache_file)
    manifest = json.loads((tmp_path / "latest.json").read_text(encoding="utf-8"))
    assert manifest["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest() == snap.sha256
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        doc = json.load(fh)
    assert doc["observed_at"] == obs and doc["stocks"] == raw["stocks"]
    loaded = cn.load_snapshot(tmp_path)
    assert loaded.from_cache and loaded.observed_at == obs and loaded.raw == raw
    data = bytearray(path.read_bytes())
    data[0] ^= 1
    path.write_bytes(bytes(data))
    with pytest.raises(cn.CacheError):
        cn.load_snapshot(tmp_path)
    with pytest.raises(cn.CacheError):
        cn.load_snapshot(tmp_path / "missing")


def test_export_csv_utf8_header_and_lof_as_etf(tmp_path):
    uni = cn.parse_universe(valid_raw())
    assert uni.ok
    out = tmp_path / "universe.csv"
    cn.write_csv(uni, out)
    lines = out.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "kind,code,market,name"
    assert "stock,600000,SH,浦发银行" in lines
    assert "etf,160105,SZ,南方积配" in lines
    assert "etf,510300,SH,沪深300ETF" in lines
    bad = cn.Universe([], [], ["boom"], [])
    with pytest.raises(cn.ValidationError):
        cn.write_csv(bad, tmp_path / "bad.csv")


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.row = None

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, params))
        if "current_database()" in sql:
            self.row = (self.conn.db,)
        elif "RETURNING" in sql:
            self.row = (params[0],)
        else:
            self.row = None

    def fetchone(self):
        return self.row

    def close(self):
        pass


class FakeConn:
    def __init__(self, db):
        self.db = db
        self.executed = []
        self.committed = False

    def cursor(self):
        return FakeCursor(self)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.committed = True
        return False


def test_database_guard_and_preserving_upserts():
    raw = valid_raw()
    uni = cn.parse_universe(raw)
    snap = cn.Snapshot("2026-11-27T01:02:03Z", "abc", raw)
    bad = FakeConn("bp_prod")
    with pytest.raises(cn.DatabaseGuardError):
        cn.apply_universe(bad, uni, snap)
    assert len(bad.executed) == 1 and "current_database()" in bad.executed[0][0]

    good = FakeConn("bp_next_x")
    res = cn.apply_universe(good, uni, snap)
    assert res["database"] == "bp_next_x"
    assert res["stocks_upserted"] == 3 and res["funds_upserted"] == 4
    assert res["evidence_date"] == "2026-11-27"
    update = cn.STOCK_UPSERT.split("DO UPDATE", 1)[1]
    for col in ("industry_l1", "industry_l2", "listed_at", "delisted_at", "adjust_modes", "is_delisted"):
        assert col not in update
    update_f = cn.ETF_UPSERT.split("DO UPDATE", 1)[1]
    assert "listed_at" not in update_f and "delisted_at" not in update_f
    assert "WHERE public.bp_stock_master.market = EXCLUDED.market" in update
    obs_sql = [sql for sql, _ in good.executed if "bp_etl_observation" in sql]
    assert len(obs_sql) == 2


def test_apply_to_database_uses_connect_and_commits(monkeypatch):
    raw = valid_raw()
    uni = cn.parse_universe(raw)
    snap = cn.Snapshot("2026-11-27T01:02:03Z", "abc", raw)
    holder = {}

    def connect():
        conn = FakeConn("bp_next")
        holder["conn"] = conn
        return conn

    monkeypatch.setattr(cn.psycopg, "connect", connect)
    res = cn.apply_to_database(uni, snap)
    assert res["database"] == "bp_next" and holder["conn"].committed


def test_cli_offline_export_apply_guard_and_validation_report(tmp_path, monkeypatch, capsys):
    obs = "2026-11-27T01:02:03Z"
    cn.save_snapshot(tmp_path, valid_raw(), obs)
    out = tmp_path / "out.csv"
    rc = cli.main(["--cache-dir", str(tmp_path), "--offline", "--export", str(out)])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0 and payload["observed_at"] == obs and payload["cache_hit"] is True
    assert payload["counts"]["stocks"]["BJ"] == 1
    assert out.read_text(encoding="utf-8").splitlines()[0] == "kind,code,market,name"

    holder = {}

    def connect():
        conn = FakeConn("bp_prod")
        holder["conn"] = conn
        return conn

    monkeypatch.setattr(cn.psycopg, "connect", connect)
    rc2 = cli.main(["--cache-dir", str(tmp_path), "--offline", "--apply"])
    payload2 = json.loads(capsys.readouterr().out)
    assert rc2 == 1 and payload2["status"] == "apply_failed"
    assert len(holder["conn"].executed) == 1

    baddir = tmp_path / "bad"
    bad_raw = valid_raw()
    bad_raw["stocks"][0].append({"symbol": "sh600000", "code": "600000", "name": "dup"})
    cn.save_snapshot(baddir, bad_raw, obs)
    rc3 = cli.main(["--cache-dir", str(baddir), "--offline"])
    payload3 = json.loads(capsys.readouterr().out)
    assert rc3 == 1 and payload3["status"] == "validation_failed"
    assert payload3["validation_failure_count"] >= 1 and payload3["validation_failures"]
