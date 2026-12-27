# -*- coding: utf-8 -*-
"""宏观曲线采集与版本化接口的离线单元测试。"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import bp_ingest.macro_curves as mc


# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------
class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None, url="https://example.invalid/"):
        self.status_code = status
        self._body = body if isinstance(body, bytes) else str(body).encode("utf-8")
        self.headers = headers or {}
        self.url = url
        self.encoding = None
        self.closed = False

    def iter_content(self, chunk_size=65536):
        for index in range(0, len(self._body), chunk_size):
            yield self._body[index:index + chunk_size]

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.headers = {}
        self.trust_env = True

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError("unexpected HTTP call")
        response = self.responses.pop(0)
        if callable(response):
            response = response(url, kwargs)
        return response


class ScriptedClient:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def get_text(self, url, *, params=None, allowed_hosts=None):
        call = {"url": url, "params": dict(params or {}), "allowed_hosts": allowed_hosts}
        self.calls.append(call)
        return self.handler(call)


def _treasury_xml(rows):
    entries = []
    for row in rows:
        fields = "".join(
            f"<d:{key}>{value}</d:{key}>" for key, value in row.items() if key != "NEW_DATE"
        )
        entries.append(
            "<entry><content type=\"application/xml\"><m:properties "
            "xmlns:m=\"http://schemas.microsoft.com/ado/2007/08/dataservices/metadata\" "
            "xmlns:d=\"http://schemas.microsoft.com/ado/2007/08/dataservices\">"
            f"<d:NEW_DATE>{row['NEW_DATE']}</d:NEW_DATE>{fields}"
            "</m:properties></content></entry>"
        )
    return (
        "<?xml version=\"1.0\" encoding=\"utf-8\"?>"
        "<feed xmlns=\"http://www.w3.org/2005/Atom\">"
        + "".join(entries)
        + "</feed>"
    )


# ---------------------------------------------------------------------------
# 解析：Treasury / 实利率
# ---------------------------------------------------------------------------
def test_treasury_xml_parses_missing_negative_and_unknown_published_at():
    xml = _treasury_xml(
        [
            {
                "NEW_DATE": "2025-01-02T00:00:00",
                "BC_1MONTH": "4.20",
                "BC_3MONTH": "4.25",
                "BC_2YEAR": "4.10",
                "BC_5YEAR": "",
                "BC_10YEAR": "4.50",
                "BC_30YEAR": "4.70",
            },
            {
                "NEW_DATE": "2025-01-03T00:00:00",
                "BC_10YEAR": "-0.25",
                "BC_2YEAR": "4",
            },
        ]
    )
    rows = mc.parse_treasury_xml(
        xml, start=date(2025, 1, 1), end=date(2025, 1, 3), kind="nominal"
    )
    keyed = {(row["series_code"], row["trade_date"]): row for row in rows}
    assert keyed[("us_10y_yield", date(2025, 1, 2))]["value"] == pytest.approx(4.5)
    assert keyed[("us_2y_yield", date(2025, 1, 3))]["value"] == pytest.approx(4.0)
    assert keyed[("us_10y_yield", date(2025, 1, 3))]["value"] == pytest.approx(-0.25)
    assert ("us_5y_yield", date(2025, 1, 2)) not in keyed
    assert all(row["unit"] == "%" for row in rows)
    assert all(row["source"] == "treasury" for row in rows)
    assert all(row["published_at"] is None for row in rows)


def test_treasury_real_xml_auto_detects_tc_fields_and_negative_rates():
    xml = _treasury_xml(
        [
            {
                "NEW_DATE": "2025-01-02T00:00:00",
                "TC_5YEAR": "-0.80",
                "TC_10YEAR": "0.25",
                "TC_20YEAR": "",
            }
        ]
    )
    rows = mc.parse_treasury_xml(xml)
    keyed = {row["series_code"]: row for row in rows}
    assert keyed["us_5y_real_yield"]["value"] == pytest.approx(-0.8)
    assert keyed["us_10y_real_yield"]["value"] == pytest.approx(0.25)
    assert keyed["us_5y_real_yield"]["source"] == "real"
    assert keyed["us_5y_real_yield"]["unit"] == "%"
    assert "us_20y_real_yield" not in keyed


def test_treasury_fetch_chunks_by_year_and_resets_annual_endpoint():
    def handler(call):
        year = call["params"]["field_tdr_date_value"]
        if year == "2024":
            return _treasury_xml(
                [{"NEW_DATE": "2024-12-31", "BC_10YEAR": "4.50"}]
            )
        return _treasury_xml(
            [{"NEW_DATE": "2025-01-02", "BC_10YEAR": "4.60"}]
        )

    client = ScriptedClient(handler)
    rows = mc.fetch_treasury(date(2024, 12, 31), date(2025, 1, 2), client=client)
    assert [call["params"]["field_tdr_date_value"] for call in client.calls] == ["2024", "2025"]
    assert [row["trade_date"] for row in rows] == [date(2024, 12, 31), date(2025, 1, 2)]
    assert client.calls[0]["params"]["data"] == mc.TREASURY_DATA_NOMINAL


# ---------------------------------------------------------------------------
# 解析：中债 HTML / 财政部 CN2 JSON
# ---------------------------------------------------------------------------
def test_chinabond_html_parses_curves_tenors_four_decimals_and_missing():
    html = """
    <html><body><table>
      <tr><th>日期</th><th>曲线名称</th><th>3月</th><th>6月</th><th>1年</th>
          <th>3年</th><th>5年</th><th>7年</th><th>10年</th><th>30年</th></tr>
      <tr><td>2025-06-03&nbsp;</td><td>中债国债收益率曲线</td>
          <td>1.5000</td><td>1.23456</td><td>1.6000</td><td>1.7000</td>
          <td>1.5</td><td>1.9000</td><td>2.0000</td><td>--</td></tr>
      <tr><td>2025-06-03</td><td>中债商业银行普通债收益率曲线(AAA)</td>
          <td>1.7000</td><td>1.7500</td><td>1.8000</td><td>1.9000</td>
          <td>2.0000</td><td>2.1000</td><td>2.2000</td><td>2.5000</td></tr>
      <tr><td>2025-06-03</td><td>中债中短期票据收益率曲线(AAA)</td>
          <td>1.6500</td><td>1.7000</td><td>1.7500</td><td>1.8500</td>
          <td>1.9500</td><td>2.0500</td><td>2.1500</td><td>2.4500</td></tr>
      <tr><td>2025-06-03</td><td>中债商业银行普通债收益率曲线(AAA+)</td>
          <td>9.9000</td><td>9.9000</td><td>9.9000</td><td>9.9000</td>
          <td>9.9000</td><td>9.9000</td><td>9.9000</td><td>9.9000</td></tr>
    </table></body></html>
    """
    rows = mc.parse_chinabond_html(html, start=date(2025, 6, 3), end=date(2025, 6, 3))
    keyed = {(row["series_code"], row["trade_date"]): row for row in rows}
    assert keyed[("cn_3m_yield", date(2025, 6, 3))]["value"] == pytest.approx(1.5)
    assert keyed[("cn_6m_yield", date(2025, 6, 3))]["value"] == pytest.approx(1.2346)
    assert keyed[("cn_10y_yield", date(2025, 6, 3))]["value"] == pytest.approx(2.0)
    assert keyed[("cn_5y_yield", date(2025, 6, 3))]["value"] == pytest.approx(1.5)
    assert ("cn_30y_yield", date(2025, 6, 3)) not in keyed
    assert keyed[("cn_aaa_3y_yield", date(2025, 6, 3))]["value"] == pytest.approx(1.9)
    assert keyed[("cn_aaa_mtn_3y_yield", date(2025, 6, 3))]["value"] == pytest.approx(1.85)
    assert all(row["unit"] == "%" and row["source"] == "cn" for row in rows)
    assert all("AAA+" not in row["series_code"] for row in rows)


def test_cn_chunks_reset_query_window_each_request():
    def handler(call):
        day = call["params"]["startDate"]
        return (
            "<table><tr><th>日期</th><th>曲线名称</th><th>10年</th></tr>"
            f"<tr><td>{day}</td><td>中债国债收益率曲线</td><td>2.0000</td></tr></table>"
        )

    client = ScriptedClient(handler)
    rows = mc.fetch_cn(date(2024, 1, 1), date(2025, 12, 31), client=client)
    assert len(client.calls) == 3
    assert len(rows) == 3
    starts = [call["params"]["startDate"] for call in client.calls]
    ends = [call["params"]["endDate"] for call in client.calls]
    assert starts == ["2024-01-01", "2024-12-31", "2025-12-31"]
    assert ends == ["2024-12-30", "2025-12-30", "2025-12-31"]
    assert all(
        (date.fromisoformat(end) - date.fromisoformat(start)).days <= 365
        for start, end in zip(starts, ends)
    )
    assert all(call["params"]["qxId"] == "ycqx" for call in client.calls)


def test_cn2_json_parses_worktime_twoyear_percent_and_missing_decimals():
    payload = {
        "workTime": ["2025-06-03", "2025-06-04", "2025-06-05"],
        "twoYear": ["1.4364%", 1.5, ""],
    }
    rows = mc.parse_cn2_json(json.dumps(payload, ensure_ascii=False))
    assert [(row["trade_date"], row["value"]) for row in rows] == [
        (date(2025, 6, 3), pytest.approx(1.4364)),
        (date(2025, 6, 4), pytest.approx(1.5)),
    ]
    assert all(row["series_code"] == "cn_2y_yield" for row in rows)
    assert all(row["source"] == "cn2" and row["unit"] == "%" for row in rows)
    assert all(row["published_at"] is None for row in rows)


def test_cn2_fetch_uses_at_most_one_year_windows():
    def handler(call):
        day = call["params"]["startDate"]
        return json.dumps({"workTime": [day], "twoYear": ["1.2345"]})

    client = ScriptedClient(handler)
    rows = mc.fetch_cn2(date(2024, 1, 1), date(2025, 12, 31), client=client)
    assert len(rows) == 3
    for call in client.calls:
        start = date.fromisoformat(call["params"]["startDate"])
        end = date.fromisoformat(call["params"]["endDate"])
        assert (end - start).days <= 365
        assert call["params"]["gjqx"] == "0"
        assert call["params"]["locale"] == "cn_ZH"


def test_cn2_rejects_misaligned_arrays():
    with pytest.raises(mc.ParseError):
        mc.parse_cn2_json(json.dumps({"workTime": ["2025-06-03"], "twoYear": ["1.2", "1.3"]}))


def test_cn2_json_accepts_direct_row_array_and_skips_missing_or_non_date_rows():
    payload = [
        {
            "workTime": "2026-12-25",
            "twoYear": "1.12",
            "fifteenYear": None,
            "twentyYear": None,
            "qxmc": "中债国债收益率曲线",
        },
        {"workTime": "not-a-date", "twoYear": "9.99"},
        {"workTime": "2026-12-24", "twoYear": None},
        {"workTime": "2026-12-23"},
        {"workTime": "2026-12-26", "twoYear": "1.13"},
    ]
    rows = mc.parse_cn2_json(
        json.dumps(payload, ensure_ascii=False),
        start=date(2026, 12, 16),
        end=date(2026, 12, 25),
    )
    assert len(rows) == 1
    assert rows[0]["trade_date"] == date(2026, 12, 25)
    assert rows[0]["value"] == pytest.approx(1.12)
    assert rows[0]["series_code"] == "cn_2y_yield"
    assert rows[0]["unit"] == "%" and rows[0]["source"] == "cn2"


# ---------------------------------------------------------------------------
# 解析：GZ / SOFR / 流动性
# ---------------------------------------------------------------------------
def test_gz_csv_uses_gz_spread_percent_not_oas_and_handles_negative_ebp():
    csv_text = (
        "date,gz_spread,ebp,est_prob,oas\n"
        "2025-01-01,1.25,-0.10,0.20,99.9\n"
        "2025-02-01,,0.30,,\n"
    )
    rows = mc.parse_gz_csv(csv_text)
    keyed = {(row["series_code"], row["trade_date"]): row for row in rows}
    assert keyed[("gz_spread", date(2025, 1, 1))]["value"] == pytest.approx(1.25)
    assert keyed[("gz_spread", date(2025, 1, 1))]["unit"] == "%"
    assert keyed[("ebp", date(2025, 1, 1))]["value"] == pytest.approx(-0.1)
    assert keyed[("est_prob", date(2025, 1, 1))]["unit"] == "ratio"
    assert all(row["series_code"] != "oas" for row in rows)
    assert ("gz_spread", date(2025, 2, 1)) not in keyed
    assert keyed[("ebp", date(2025, 2, 1))]["value"] == pytest.approx(0.3)


def test_gz_fetch_allows_empty_partial_month_range_only_after_full_parse_validation():
    csv_text = (
        "date,gz_spread,ebp,est_prob\n"
        "2025-01-01,1.25,-0.10,0.20\n"
    )
    client = ScriptedClient(lambda call: csv_text)
    assert mc.fetch_gz(date(2026, 12, 16), date(2026, 12, 25), client=client) == []
    summary = mc.run_sync(
        ["gz"],
        date(2026, 12, 16),
        date(2026, 12, 25),
        client=client,
        today=date(2026, 12, 25),
    )
    assert summary["ok"] is True
    assert summary["sources"]["gz"]["status"] == "ok"
    assert summary["sources"]["gz"]["rows_fetched"] == 0

    bad_client = ScriptedClient(lambda call: "date,other\n2025-01-01,1.0\n")
    with pytest.raises(mc.ParseError):
        mc.fetch_gz(date(2026, 12, 16), date(2026, 12, 25), client=bad_client)


def test_sofr_json_parses_rate_volume_and_revision_indicator_rows():
    payload = {
        "refRates": [
            {
                "effectiveDate": "2025-06-03",
                "percentRate": 4.30,
                "volumeInBillions": 2100.5,
                "revisionIndicator": "",
            },
            {
                "effectiveDate": "2025-06-04",
                "percentRate": "4.31%",
                "volumeInBillions": None,
                "revisionIndicator": "*",
            },
        ]
    }
    rows = mc.parse_sofr_json(json.dumps(payload))
    keyed = {(row["series_code"], row["trade_date"]): row for row in rows}
    assert keyed[("sofr", date(2025, 6, 3))]["value"] == pytest.approx(4.30)
    assert keyed[("sofr", date(2025, 6, 4))]["value"] == pytest.approx(4.31)
    assert keyed[("sofr_volume", date(2025, 6, 3))]["value"] == pytest.approx(2100.5)
    assert keyed[("sofr_volume", date(2025, 6, 3))]["unit"] == "USD billions"
    assert ("sofr_volume", date(2025, 6, 4)) not in keyed
    assert all(row["source"] == "sofr" and row["published_at"] is None for row in rows)


def test_liquidity_csv_keeps_only_wednesdays_and_millions_usd():
    csv_text = (
        "observation_date,WALCL,WDTGAL,WRBWFRBL\n"
        "2025-06-04,7000000,500000,100000\n"
        "2025-06-05,1,2,3\n"
        "2025-06-11,7000100,500100,100100\n"
    )
    rows = mc.parse_liquidity_csv(csv_text)
    assert {row["trade_date"] for row in rows} == {date(2025, 6, 4), date(2025, 6, 11)}
    assert {row["series_code"] for row in rows} == {"walcl", "wdtgal", "wrbwfrbl"}
    assert all(row["unit"] == "USD millions" for row in rows)
    walcl = [row for row in rows if row["series_code"] == "walcl"]
    assert [row["value"] for row in walcl] == [pytest.approx(7000000), pytest.approx(7000100)]


def test_liquidity_fetch_uses_exact_allowed_fred_url_only():
    csv_text = (
        "observation_date,WALCL,WDTGAL,WRBWFRBL\n"
        "2025-06-04,7000000,500000,100000\n"
    )
    client = ScriptedClient(lambda call: csv_text)
    rows = mc.fetch_liquidity(date(2025, 6, 1), date(2025, 6, 30), client=client)
    assert len(rows) == 3
    assert client.calls[0]["url"] == mc.FRED_LIQUIDITY_URL
    assert "id=WALCL,WDTGAL,WRBWFRBL" in client.calls[0]["url"]
    assert "ICE" not in client.calls[0]["url"].upper()


# ---------------------------------------------------------------------------
# HTTP 行为：限速、Retry-After、封禁、白名单重定向、响应大小
# ---------------------------------------------------------------------------
def test_http_rate_limit_retry_after_jitter_and_transparent_ua():
    clock = [0.0]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    session = FakeSession(
        [
            FakeResponse(429, body=b"secret response body", headers={"Retry-After": "2"}),
            FakeResponse(200, body=b"ok"),
        ]
    )
    client = mc.HttpClient(
        session,
        min_interval=1.0,
        sleep=sleep,
        monotonic=lambda: clock[0],
        wall_time=lambda: 0.0,
        random_fn=lambda: 0.5,
    )
    assert client.session.trust_env is True
    assert "Mozilla" not in client.session.headers["User-Agent"]
    assert client.session.headers["User-Agent"] == mc.USER_AGENT

    text = client.get_text("https://home.treasury.gov/x", allowed_hosts={"home.treasury.gov"})
    assert text == "ok"
    assert sleeps == [pytest.approx(2.25)]
    assert len(session.calls) == 2
    assert session.calls[0][1]["allow_redirects"] is False


def test_http_stops_on_ban_without_retry_or_body_leak():
    session = FakeSession([FakeResponse(403, body=b"do not print this body")])
    client = mc.HttpClient(
        session,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
        wall_time=lambda: 0.0,
        random_fn=lambda: 0.0,
    )
    with pytest.raises(mc.BannedError) as info:
        client.get_text("https://home.treasury.gov/x", allowed_hosts={"home.treasury.gov"})
    assert len(session.calls) == 1
    assert "do not print" not in str(info.value)
    assert info.value.code == "banned"


def test_http_redirect_outside_allowlist_is_rejected():
    session = FakeSession(
        [FakeResponse(302, headers={"Location": "https://evil.example/steal"})]
    )
    client = mc.HttpClient(
        session,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
        wall_time=lambda: 0.0,
        random_fn=lambda: 0.0,
    )
    with pytest.raises(mc.RedirectNotAllowed):
        client.get_text("https://home.treasury.gov/x", allowed_hosts={"home.treasury.gov"})
    assert len(session.calls) == 1


def test_http_response_size_is_bounded():
    session = FakeSession([FakeResponse(200, body=b"12345")])
    client = mc.HttpClient(
        session,
        max_bytes=4,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
        wall_time=lambda: 0.0,
        random_fn=lambda: 0.0,
    )
    with pytest.raises(mc.ResponseTooLargeError):
        client.get_text("https://home.treasury.gov/x", allowed_hosts={"home.treasury.gov"})


# ---------------------------------------------------------------------------
# 派生利差、as_of 与同交易日校验
# ---------------------------------------------------------------------------
def _obs(code, day, value, observed_at, source="raw"):
    return {
        "series_code": code,
        "trade_date": day,
        "value": value,
        "unit": "%",
        "source": source,
        "observed_at": observed_at,
        "published_at": None,
    }


def test_derived_spreads_same_day_only_and_later_known_time_no_backfill():
    t1 = datetime(2025, 6, 4, 1, tzinfo=timezone.utc)
    t2 = datetime(2025, 6, 4, 2, tzinfo=timezone.utc)
    t3 = datetime(2025, 6, 4, 3, tzinfo=timezone.utc)
    day1 = date(2025, 6, 3)
    day2 = date(2025, 6, 4)
    day3 = date(2025, 6, 5)
    rows = [
        _obs("us_10y_yield", day1, 4.5, t1),
        _obs("us_2y_yield", day1, 4.0, t2),
        _obs("us_10y_yield", day2, 4.6, t1),
        _obs("us_2y_yield", day3, 4.1, t1),
        _obs("cn_10y_yield", day1, 2.0, t1),
        _obs("cn_2y_yield", day1, 1.5, t1),
        _obs("cn_3y_yield", day1, 1.7, t1),
        _obs("cn_aaa_3y_yield", day1, 1.9, t1),
        _obs("us_10y_real_yield", day1, 2.0, t1),
        _obs("us_10y_yield", day1, 4.8, t3),
    ]

    before_revision = mc.derive_spreads(mc.as_of_observations(rows, t2))
    by_code = {row["series_code"]: row for row in before_revision}
    assert set(by_code) == {
        "us_10y_2y_spread",
        "cn_10y_2y_spread",
        "cn_us_10y_spread",
        "cn_aaa_3y_spread_bp",
        "us_10y_breakeven",
    }
    assert by_code["us_10y_2y_spread"]["value"] == pytest.approx(0.5)
    assert by_code["us_10y_2y_spread"]["observed_at"] == t2
    assert by_code["cn_10y_2y_spread"]["value"] == pytest.approx(0.5)
    assert by_code["cn_us_10y_spread"]["value"] == pytest.approx(-2.5)
    assert by_code["cn_aaa_3y_spread_bp"]["value"] == pytest.approx(20.0)
    assert by_code["cn_aaa_3y_spread_bp"]["unit"] == "bp"
    assert by_code["us_10y_breakeven"]["value"] == pytest.approx(2.5)
    assert all(row["trade_date"] == day1 for row in before_revision)

    after_revision = mc.derive_spreads(mc.as_of_observations(rows, t3))
    by_code_after = {row["series_code"]: row for row in after_revision}
    assert by_code_after["us_10y_2y_spread"]["value"] == pytest.approx(0.8)
    assert by_code_after["us_10y_2y_spread"]["observed_at"] == t3
    # 6/4 缺少同日 us_2y_yield，不能拿 6/3 或 6/5 的数据填充。
    assert all(row["trade_date"] != day2 for row in after_revision)


# ---------------------------------------------------------------------------
# 分块、数据库目标、错误截断与目录
# ---------------------------------------------------------------------------
def test_plan_chunks_treasury_years_and_cn2_bounded_windows():
    treasury_chunks = mc.plan_chunks(
        "treasury", date(2024, 12, 30), date(2025, 1, 2)
    )
    assert treasury_chunks == [
        (date(2024, 12, 30), date(2024, 12, 31)),
        (date(2025, 1, 1), date(2025, 1, 2)),
    ]
    cn2_chunks = mc.plan_chunks("cn2", date(2024, 1, 1), date(2025, 12, 31))
    assert cn2_chunks == [
        (date(2024, 1, 1), date(2024, 12, 30)),
        (date(2024, 12, 31), date(2025, 12, 30)),
        (date(2025, 12, 31), date(2025, 12, 31)),
    ]
    for start, end in cn2_chunks:
        assert (end - start).days <= 365
    # 精确检查无缝隙：下一块起始日等于上一块结束日 + 1 天
    for previous, current in zip(cn2_chunks, cn2_chunks[1:]):
        assert current[0] == previous[1] + mc.timedelta(days=1)


def test_default_ranges_short_tail_except_gz_full_history():
    today = date(2025, 6, 30)
    assert mc.resolve_source_range("treasury", None, None, today=today) == (
        date(2025, 5, 31),
        today,
    )
    assert mc.resolve_source_range("gz", None, None, today=today) == (None, today)
    assert mc.resolve_source_range(
        "gz", date(2025, 1, 1), None, today=today
    ) == (date(2025, 1, 1), today)
    assert mc.resolve_source_range(
        "gz", None, date(2025, 6, 15), today=today
    ) == (None, date(2025, 6, 15))


def test_apply_database_guard_accepts_only_allowed_targets():
    for allowed in ("bp_next", "bp_next_shadow", "bp_next_2025", "bp_test"):
        assert mc.is_allowed_database(allowed) is True
    for denied in ("bp_prod", "bp_next2", "bp_test_dev", "postgres", ""):
        assert mc.is_allowed_database(denied) is False


def test_error_messages_are_finite_and_catalog_has_versioned_derived_series():
    error = mc.ParseError("x" * 1000, source="cn")
    payload = error.as_dict()
    assert payload["code"] == "parse_error"
    assert len(payload["message"]) <= 240

    catalog = mc.catalog_entries()
    for code in (
        "cn_10y_yield",
        "cn_2y_yield",
        "cn_aaa_3y_yield",
        "us_10y_real_yield",
        "gz_spread",
        "sofr",
        "walcl",
        "us_10y_2y_spread",
        "cn_aaa_3y_spread_bp",
    ):
        assert code in catalog
    assert catalog["cn_10y_yield"]["source"] == "cn"
    assert catalog["cn_10y_yield"]["unit"] == "%"
    assert catalog["us_10y_2y_spread"]["is_derived"] is True
    assert catalog["us_10y_2y_spread"]["source_url"] is None
    assert "NULL" in catalog["cn_10y_yield"]["conventions"]


def test_ddl_declares_versioned_interface_and_as_of_cutoff():
    ddl_path = Path(__file__).resolve().parents[2] / "ddl" / "94_macro_curves.sql"
    ddl = ddl_path.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS public.bp_macro_observation" in ddl
    assert "PRIMARY KEY (series_code, trade_date, source, observed_at)" in ddl
    assert "CREATE TABLE IF NOT EXISTS public.bp_macro_catalog" in ddl
    assert "CREATE OR REPLACE VIEW ads.macro_history" in ddl
    assert "CREATE OR REPLACE VIEW ads.macro_latest" in ddl
    assert "CREATE OR REPLACE FUNCTION ads.macro_as_of" in ddl
    assert "o.observed_at <= c.ts" in ddl
    assert "cn_aaa_3y_spread_bp" in ddl
    assert "bp_macro_series" in ddl  # 仅注释中说明不修改旧表
    assert "DELETE FROM public.bp_macro_series" not in ddl
    assert "UPDATE public.bp_macro_series" not in ddl
