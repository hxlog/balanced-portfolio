from __future__ import annotations

import hashlib
import json
import sys
from datetime import date
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bp_ingest import cni_public as cni  # noqa: E402


MASTER_SAMPLE = {
    "code": 200,
    "data": {
        "total": 2,
        "rows": [
            {
                "indexcode": "399001",
                "indextype": "100",
                "showcnindex": "1",
                "indexsource": "1",
                "realtimemarket": "1",
                "indexname": "深证成指",
                "indexfullcname": "深证成份指数",
                "samplesize": 500,
                "closeingPoint": 10310.0532,
                "percent": -0.016,
                "peStatic": 21.9173,
                "peDynamic": 17.9403,
                "pb": 2.1,
                "volume": 14491109714,
                "amount": 307339065896.0,
            },
            {
                "indexcode": "CNI001",
                "indexname": "国证测试",
                "indexfullcname": "国证测试全称",
                "closeingPoint": 100.0,
                "percent": "-0.50%",
                "peDynamic": 10.0,
                "pb": 1.0,
            },
        ],
    },
}


def test_master_market_observed_and_not_dated_valuation():
    rows, errors, meta = cni.parse_master_payload(MASTER_SAMPLE)
    assert errors == []
    assert meta["total"] == 2
    first, second = rows
    assert first["index_code"] == "399001"
    assert first["market"] == "SZ"
    assert second["index_code"] == "CNI001"
    assert second["market"] == "CNI"
    assert first["master_close"] == pytest.approx(10310.0532)
    assert first["percent_points_observed"] == pytest.approx(-1.6)
    assert second["percent_points_observed"] == pytest.approx(-0.5)
    # 主档只记录观测值；不生成带日期估值/TTM 字段
    assert first["pe_dynamic_observed"] == pytest.approx(17.9403)
    assert "pe_ttm" not in first
    assert "valuation_date" not in first


def test_history_align_units_percent_missing_not_zero_and_chinese_timezone():
    payload = {
        "code": 200,
        "data": {
            "indexCode": "399001",
            "item": ["close", "timestamp", "amount", "volume", "percent", "chg", "high", "open", "low", "avg"],
            "data": [
                # 输入倒序；UTC 时间跨中国时区到 2026-12-25
                ["10310.0532", "2026-12-24T16:30:00Z", "3073.39", "14491.11", "-1.60%", -168.0037, "10519.8906", "10447.4054", "10310.0532", None],
                ["10000.0", "2026-12-23", None, None, None, None, "10001.0", None, "9999.0", None],
            ],
        },
    }
    rows, errors, meta = cni.parse_history_payload(payload, "399001", date(2026, 12, 1), date(2026, 12, 31))
    assert errors == []
    assert [r["trade_date"] for r in rows] == [date(2026, 12, 23), date(2026, 12, 25)]
    day2 = rows[1]
    assert day2["source"] == "cni_index"
    assert day2["adjust"] == "bfq"
    assert day2["close"] == pytest.approx(10310.0532)
    assert day2["amount"] == pytest.approx(3073.39 * 1e8)
    assert day2["volume"] == 14491110000
    assert day2["pct_change"] == pytest.approx(-1.6)
    # 缺失不是 0
    day1 = rows[0]
    assert day1["amount"] is None
    assert day1["volume"] is None
    assert day1["open"] is None
    assert day1["pct_change"] is None
    assert meta["descending_input"] is True


def test_history_numeric_percent_inference_and_duplicate_anomaly():
    payload = {
        "code": 200,
        "data": {
            "indexCode": "399001",
            "item": ["timestamp", "open", "high", "low", "close", "chg", "percent", "amount", "volume"],
            "data": [
                # close=101, chg=-1 => prev=102；percent=-0.00990099 作为比例换算约 -0.99 百分点
                ["2024-01-02", 100, 102, 99, 101, -1, -0.00990099, 1, 1],
            ],
        },
    }
    rows, errors, _ = cni.parse_history_payload(payload, "399001")
    assert errors == []
    assert rows[0]["pct_change"] == pytest.approx(-1.0, abs=0.05)

    dup = {
        "code": 200,
        "data": {
            "indexCode": "399001",
            "item": ["timestamp", "close"],
            "data": [["2024-01-02", 100], ["2024-01-02", 101]],
        },
    }
    with pytest.raises(cni.ValidationError, match="duplicate_trade_date"):
        cni.parse_history_payload(dup, "399001")


def test_master_close_verification_only_evidence():
    rows, _, _ = cni.parse_master_payload(MASTER_SAMPLE)
    history = [{"trade_date": date(2026, 12, 25), "close": 10310.0532}]
    check = cni.verify_master_close(rows[0], history)
    assert check["close_verified"] is True
    assert check["verified"] is True
    assert "不写入" in check["note"]


def test_cache_atomic_hash_offline_replay(tmp_path):
    cache = cni.ResponseCache(tmp_path)
    url = cni.MASTER_URL
    params = {"channelCode": "-1", "rows": 2000, "pageNum": 1}
    body = json.dumps(MASTER_SAMPLE, ensure_ascii=False)
    saved = cache.save(url, params, "2026-12-25T00:00:00+00:00", body, "application/json")
    path = cache.path_for(saved["cache_key"])
    entry = json.loads(path.read_text("utf-8"))
    assert entry["captured_at"] == "2026-12-25T00:00:00+00:00"
    assert entry["body_sha256"] == hashlib.sha256(body.encode("utf-8")).hexdigest()
    assert "Authorization" not in json.dumps(entry, ensure_ascii=False)

    class NoNetwork:
        def get(self, *args, **kwargs):
            raise AssertionError("offline replay must not hit network")

    fetcher = cni.CniFetcher(cache, NoNetwork(), offline=True)
    _, parsed, meta = fetcher.fetch_validated(url, params, cni.parse_master_payload)
    assert len(parsed[0]) == 2
    assert meta["from_cache"] is True
    assert fetcher.stats["replays"] == 1

    # 哈希损坏时离线必须失败
    entry["body_sha256"] = "0" * 64
    path.write_text(json.dumps(entry, ensure_ascii=False), "utf-8")
    with pytest.raises(cni.CacheError):
        cni.CniFetcher(cache, NoNetwork(), offline=True).fetch_validated(url, params, cni.parse_master_payload)


def test_host_rate_limiter_shared_cap_and_http_retry_after():
    now = [100.0]
    sleeps: list[float] = []

    def clock():
        return now[0]

    def sleep(delay: float):
        sleeps.append(delay)
        now[0] += delay

    limiter = cni.HostRateLimiter(min_interval=1.0, clock=clock, sleep=sleep)
    limiter.wait()
    limiter.wait()
    assert sleeps and sleeps[-1] == pytest.approx(1.0, abs=1e-6)

    cni.reset_shared_limiters()
    assert cni.get_shared_host_limiter("www.cnindex.com.cn") is cni.get_shared_host_limiter("www.cnindex.com.cn")
    assert cni.get_shared_host_limiter("www.cnindex.com.cn") is not cni.get_shared_host_limiter("hq.cnindex.com.cn")

    class Resp:
        def __init__(self, status, body=b'{"code":200,"data":{"total":0,"rows":[]}}', headers=None):
            self.status_code = status
            self.content = body
            self.headers = headers or {}

    class Session:
        def __init__(self):
            self.calls = 0

        def get(self, *args, **kwargs):
            self.calls += 1
            assert kwargs["allow_redirects"] is False
            if self.calls == 1:
                return Resp(429, headers={"Retry-After": "0.5"})
            return Resp(200)

    sleeps2: list[float] = []
    client = cni.HttpClient(
        session=Session(),
        limiters={"www.cnindex.com.cn": cni.HostRateLimiter(0.0, clock=lambda: 0.0, sleep=lambda _: None)},
        max_retries=2,
        sleep=sleeps2.append,
        jitter=lambda: 0.0,
    )
    text, meta = client.get_text(cni.MASTER_URL, {"channelCode": "-1", "rows": 2000, "pageNum": 1})
    assert json.loads(text)["code"] == 200
    assert sleeps2 == [0.5]
    assert meta["captured_at"]


def test_http_403_and_persistent_429_stop():
    class Resp:
        def __init__(self, status):
            self.status_code = status
            self.content = b""
            self.headers = {}

    class Session403:
        def get(self, *args, **kwargs):
            return Resp(403)

    client = cni.HttpClient(
        session=Session403(),
        limiters={"www.cnindex.com.cn": cni.HostRateLimiter(0.0, clock=lambda: 0.0, sleep=lambda _: None)},
        max_retries=3,
        sleep=lambda _: None,
        jitter=lambda: 0.0,
    )
    with pytest.raises(cni.UpstreamStop, match="forbidden_403"):
        client.get_text(cni.MASTER_URL)

    class Session429:
        def __init__(self):
            self.calls = 0

        def get(self, *args, **kwargs):
            self.calls += 1
            return Resp(429)

    s429 = Session429()
    client429 = cni.HttpClient(
        session=s429,
        limiters={"www.cnindex.com.cn": cni.HostRateLimiter(0.0, clock=lambda: 0.0, sleep=lambda _: None)},
        max_retries=1,
        sleep=lambda _: None,
        jitter=lambda: 0.0,
    )
    with pytest.raises(cni.UpstreamStop, match="persistent_429"):
        client429.get_text(cni.MASTER_URL)
    assert s429.calls == 2


def test_public_url_and_safe_database_names():
    assert cni.validate_public_url(cni.MASTER_URL) == cni.MASTER_URL
    assert cni.validate_public_url(cni.HISTORY_URL) == cni.HISTORY_URL
    for bad in (
        "http://www.cnindex.com.cn/index/indexList",
        "https://evil.example/index/indexList",
        "https://user:pass@www.cnindex.com.cn/index/indexList",
        "https://www.cnindex.com.cn/other",
    ):
        with pytest.raises(cni.ValidationError):
            cni.validate_public_url(bad)
    assert cni.is_safe_database_name("bp_next")
    assert cni.is_safe_database_name("bp_next_test")
    assert not cni.is_safe_database_name("bp_nextx")
    assert not cni.is_safe_database_name("postgres")


def test_cli_parser_and_offline_fetch_only_no_db(tmp_path, capsys):
    from scripts import sync_cnindex as cli

    parsed = cli.build_parser().parse_args(["--codes", "399001,399006", "--cache-dir", str(tmp_path)])
    assert parsed.codes == "399001,399006"
    assert parsed.cache_dir == str(tmp_path)

    # 无缓存、离线、fetch-only：不得连库/联网，返回结构化失败报告
    code = cli.main(["--codes", "399001", "--cache-dir", str(tmp_path / "empty"), "--offline", "--fetch-only"])
    captured = capsys.readouterr()
    assert code != 0
    payload = json.loads(captured.out)
    # run_sync 的结构化状态枚举为 ok/empty/partial/failed；error 仅用于 CLI 未捕获异常
    assert payload["status"] == "failed"
    assert payload["failures"]
    # stderr 有 flush 的结构化进度
    assert "master_fetch_start" in captured.err
