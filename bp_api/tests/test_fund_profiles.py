import hashlib
import json
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import sync_fund_profiles as m  # noqa: E402


def make_html(
    code: str = "560780",
    short: str = "半导体设备ETF",
    scale: str = "119.04亿元（截止至：2026年09月30日）",
    include_benchmark: bool = True,
    tracking: str = "中证半导体材料设备主题指数",
    management_fee: str = "0.50%",
    custody_fee: str = "0.10%",
) -> str:
    rows = [
        "<tr><th>基金全称</th><td>广发中证半导体材料设备主题交易型开放式指数证券投资基金</td></tr>",
        f"<tr><th>基金简称</th><td>{short}</td></tr>",
        f"<tr><th>基金代码</th><td>{code}（主代码）</td></tr>",
        "<tr><th>基金类型</th><td>指数型-股票</td></tr>",
        "<tr><th>成立日期/规模</th><td>2023年12月01日 / 2.665亿份</td></tr>",
        f"<tr><th>净资产规模</th><td>{scale}</td></tr>",
        "<tr><th>基金管理人</th><td>广发基金管理有限公司</td></tr>",
        "<tr><th>基金经理人</th><td>张三</td></tr>",
    ]
    if include_benchmark:
        rows.append("<tr><th>业绩比较基准</th><td>中证半导体材料设备主题指数收益率</td></tr>")
    rows.extend(
        [
            f"<tr><th>跟踪标的</th><td>{tracking}</td></tr>",
            f"<tr><th>管理费率</th><td>{management_fee}</td></tr>",
            f"<tr><th>托管费率</th><td>{custody_fee}</td></tr>",
        ]
    )
    return (
        "<html><body><table><tr><th>基金代码</th><td>999999</td></tr></table>"
        "<table>"
        + "".join(rows)
        + "</table><table><tr><th>基金代码</th><td>999999</td></tr></table></body></html>"
    )


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, params))
        if "current_database" in sql:
            self.row = (self.conn.db_name,)
        if self.conn.fail_on and self.conn.fail_on in sql:
            raise RuntimeError("boom")

    def fetchone(self):
        return getattr(self, "row", None)

    def fetchall(self):
        return []


class FakeConn:
    def __init__(self, db_name="bp_next_test", fail_on=None):
        self.db_name = db_name
        self.fail_on = fail_on
        self.executed = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


class FakeClient:
    def __init__(self, fail=None):
        self.urls = []
        self.closed = False
        self.fail = fail

    def get_bytes(self, url, max_bytes=None):
        self.urls.append(url)
        if self.fail is not None:
            raise self.fail
        return make_html().encode("utf-8")

    def close(self):
        self.closed = True


def _summary(output: str) -> dict:
    return json.loads(output[output.index("{") :])


def test_parse_profile_html_extracts_canonical_and_keeps_benchmark_separate():
    profile = m.parse_profile_html(make_html().encode("utf-8"), "560780")
    assert profile.name == "半导体设备ETF"
    assert profile.short_name == "半导体设备ETF"
    assert profile.full_name.startswith("广发")
    assert profile.fund_type == "指数型-股票"
    assert profile.established_date == date(2023, 12, 1)
    assert profile.fund_scale == Decimal("11904000000")
    assert profile.scale_as_of == date(2026, 9, 30)
    assert profile.company_name == "广发基金管理有限公司"
    assert profile.manager == "张三"
    assert profile.benchmark == "中证半导体材料设备主题指数收益率"
    assert profile.benchmark != profile.raw["跟踪标的"]
    assert profile.management_fee == "0.50%"
    assert profile.custody_fee == "0.10%"
    assert profile.is_etf is True
    assert profile.is_feeder is False
    assert profile.errors == ()


def test_parse_profile_html_rejects_code_mismatch():
    with pytest.raises(m.ProfileValidationError):
        m.parse_profile_html(make_html(code="159516").encode("utf-8"), "560780")


def test_parse_profile_html_feeder_and_partial_metadata_no_date_invention():
    html = make_html(
        short="半导体设备ETF联接A",
        scale="119.04亿元",
        include_benchmark=False,
    )
    profile = m.parse_profile_html(html.encode("utf-8"), "560780")
    assert profile.is_etf is False
    assert profile.is_feeder is True
    assert profile.benchmark is None
    assert profile.fund_scale == Decimal("11904000000")
    assert profile.scale_as_of is None
    assert any("业绩比较基准" in item for item in profile.errors)
    assert any("截止日期" in item for item in profile.errors)


def test_profile_cache_roundtrip_atomic_append_only(tmp_path):
    cache = m.ProfileCache(tmp_path / "cache")
    observed = datetime(2026, 10, 15, 1, 2, 3, tzinfo=timezone.utc)
    raw = make_html().encode("utf-8")
    entry = cache.save("560780", raw, observed)
    assert entry.observed_at == observed
    assert entry.body_sha256 == hashlib.sha256(raw).hexdigest()
    assert entry.relpath.startswith("ods/fund_profiles/560780/")
    assert entry.relpath.endswith(".html.gz")
    assert cache.read(entry) == raw
    meta_path = Path(str(cache.root / entry.relpath) + ".meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["observed_at"] == observed.isoformat()
    assert meta["body_sha256"] == entry.body_sha256
    assert cache.latest("560780").relpath == entry.relpath

    second = cache.save("560780", raw, observed + timedelta(seconds=1))
    assert second.relpath != entry.relpath
    assert (cache.root / entry.relpath).is_file()
    assert cache.latest("560780").relpath == second.relpath


def test_offline_cli_uses_cache_without_http(tmp_path, monkeypatch, capsys):
    cache_dir = tmp_path / "cache"
    cache = m.ProfileCache(cache_dir)
    observed = datetime(2026, 10, 15, 1, 2, 3, tzinfo=timezone.utc)
    cache.save("560780", make_html().encode("utf-8"), observed)

    def no_http():
        raise AssertionError("HTTP not allowed")

    monkeypatch.setattr(m, "make_http_client", no_http)
    rc = m.main(["--cache-dir", str(cache_dir), "--codes", "560780", "--offline"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "observed_at=2026-10-15T01:02:03+00:00" in out
    assert "scale_as_of=2026-09-30" in out
    summary = _summary(out)
    assert summary["cache_hits"] == 1
    assert summary["fetched"] == 0
    assert summary["database_applied"] is False
    observation = summary["observations"][0]
    assert observation["observed_at"] == observed.isoformat()
    assert observation["scale_as_of"] == "2026-09-30"
    assert observation["errors"] == []


def test_fetch_only_refresh_caches_without_db(tmp_path, monkeypatch, capsys):
    fake = FakeClient()
    monkeypatch.setattr(m, "make_http_client", lambda: fake)
    cache_dir = tmp_path / "cache"
    rc = m.main(
        [
            "--cache-dir",
            str(cache_dir),
            "--codes",
            "560780",
            "--refresh",
            "--fetch-only",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert fake.urls == ["https://fundf10.eastmoney.com/jbgk_560780.html"]
    assert fake.closed is True
    summary = _summary(out)
    assert summary["fetched"] == 1
    assert summary["applied"] == 0
    assert summary["database_applied"] is False
    assert m.ProfileCache(cache_dir).latest("560780") is not None


def test_persistent_403_stops_run(tmp_path, monkeypatch, capsys):
    fake = FakeClient(fail=m.UpstreamStop("http_403", "HTTP 403", status=403))
    monkeypatch.setattr(m, "make_http_client", lambda: fake)
    rc = m.main(
        [
            "--cache-dir",
            str(tmp_path / "cache"),
            "--codes",
            "560780",
            "--refresh",
            "--fetch-only",
        ]
    )
    err = capsys.readouterr().err
    assert rc == 2
    assert "STOP http_403" in err
    assert fake.closed is True


def test_cli_sorts_and_limits_codes(tmp_path, capsys):
    cache = m.ProfileCache(tmp_path / "cache")
    observed = datetime(2026, 10, 15, 1, 2, 3, tzinfo=timezone.utc)
    cache.save("159516", make_html(code="159516").encode("utf-8"), observed)
    cache.save("560780", make_html().encode("utf-8"), observed)
    rc = m.main(
        [
            "--cache-dir",
            str(tmp_path / "cache"),
            "--codes",
            "159516,560780",
            "--max-codes",
            "1",
            "--offline",
        ]
    )
    summary = _summary(capsys.readouterr().out)
    assert rc == 0
    assert summary["requested"] == 2
    assert summary["selected"] == 1
    assert summary["observations"][0]["code"] == "159516"


def test_apply_is_per_instrument_atomic_and_records_evidence(tmp_path, monkeypatch, capsys):
    cache_dir = tmp_path / "cache"
    cache = m.ProfileCache(cache_dir)
    observed = datetime(2026, 10, 15, 1, 2, 3, tzinfo=timezone.utc)
    entry = cache.save("560780", make_html().encode("utf-8"), observed)
    fake = FakeConn("bp_next_test")
    monkeypatch.setattr(m, "connect_db", lambda: fake)
    rc = m.main(["--cache-dir", str(cache_dir), "--codes", "560780", "--offline", "--apply"])
    summary = _summary(capsys.readouterr().out)
    assert rc == 0
    assert summary["database_applied"] is True
    assert summary["applied"] == 1
    assert fake.commits >= 2
    assert fake.closed is True

    upserts = [(sql, params) for sql, params in fake.executed if "INSERT INTO public.bp_fund_master" in sql]
    assert len(upserts) == 1
    params = upserts[0][1]
    assert params["fund_code"] == "560780"
    assert params["fund_scale"] == Decimal("11904000000")
    assert str(params["fund_scale"]) == "11904000000.00"
    assert params["fund_scale_as_of"] == date(2026, 9, 30)
    assert params["benchmark"] == "中证半导体材料设备主题指数收益率"
    assert params["management_fee"] == Decimal("0.50")
    assert params["custody_fee"] == Decimal("0.10")
    assert isinstance(params["management_fee"], Decimal)
    assert isinstance(params["custody_fee"], Decimal)
    assert params["management_fee"] != Decimal("0.005")
    assert "%(management_fee)s::numeric(6,3)" in upserts[0][0]
    assert "%(custody_fee)s::numeric(6,3)" in upserts[0][0]

    observations = [
        (sql, params) for sql, params in fake.executed if "INSERT INTO public.bp_etl_observation" in sql
    ]
    assert len(observations) == 1
    obs_params = observations[0][1]
    payload = json.loads(obs_params[-1])
    assert payload["body_sha256"] == entry.body_sha256
    assert payload["scale_as_of"] == "2026-09-30"
    assert payload["observed_at"] == observed.isoformat()
    assert obs_params[4] == observed


def test_fee_sql_binding_uses_percentage_points_and_distinguishes_missing_from_zero(tmp_path):
    cache = m.ProfileCache(tmp_path / "cache")
    observed = datetime(2026, 10, 15, 1, 2, 3, tzinfo=timezone.utc)
    raw = make_html(management_fee="0.00%", custody_fee="--").encode("utf-8")
    entry = cache.save("560780", raw, observed)
    profile = m.parse_profile_html(raw, "560780")
    assert profile.management_fee == "0.00%"
    assert profile.custody_fee is None
    assert any("托管费率缺失" in item for item in profile.errors)
    params = m._profile_params(profile, entry)
    assert params["management_fee"] == Decimal("0.00")
    assert params["management_fee"] is not None
    assert params["custody_fee"] is None
    assert "%(management_fee)s::numeric(6,3)" in m._UPSERT_SQL
    assert "%(custody_fee)s::numeric(6,3)" in m._UPSERT_SQL
    assert "WHEN %(management_fee)s::numeric(6,3) IS NOT NULL" in m._UPSERT_SQL
    assert "WHEN %(custody_fee)s::numeric(6,3) IS NOT NULL" in m._UPSERT_SQL
    ddl = "\n".join(m._DDL_STATEMENTS)
    assert "management_fee numeric(6,3)" in ddl
    assert "custody_fee numeric(6,3)" in ddl
    assert "fund_scale numeric(20,2)" in ddl
    assert "management_fee text" not in ddl
    assert "custody_fee text" not in ddl


def test_apply_refuses_non_bp_next_database(tmp_path, monkeypatch, capsys):
    cache_dir = tmp_path / "cache"
    m.ProfileCache(cache_dir).save(
        "560780",
        make_html().encode("utf-8"),
        datetime(2026, 10, 15, 1, 2, 3, tzinfo=timezone.utc),
    )
    fake = FakeConn("production")
    monkeypatch.setattr(m, "connect_db", lambda: fake)
    rc = m.main(["--cache-dir", str(cache_dir), "--codes", "560780", "--offline", "--apply"])
    err = capsys.readouterr().err
    assert rc == 2
    assert "ERROR database" in err
    assert fake.closed is True
    assert not any("INSERT INTO public.bp_fund_master" in sql for sql, _ in fake.executed)


def test_apply_profile_rolls_back_on_observation_failure(tmp_path):
    cache = m.ProfileCache(tmp_path / "cache")
    entry = cache.save(
        "560780",
        make_html().encode("utf-8"),
        datetime(2026, 10, 15, 1, 2, 3, tzinfo=timezone.utc),
    )
    profile = m.parse_profile_html(make_html().encode("utf-8"), "560780")
    fake = FakeConn("bp_next_test", fail_on="bp_etl_observation")
    with pytest.raises(RuntimeError):
        m.apply_profile(fake, profile, entry)
    assert fake.rollbacks == 1
    assert fake.commits == 0
