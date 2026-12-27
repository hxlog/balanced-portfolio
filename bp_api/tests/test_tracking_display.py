"""跟踪基金展示与估值详情读路径的仓库层测试（无需真实数据库）。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from bp_api import repositories_valuation as repo


class _FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self._result = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        normalized = " ".join(str(sql).split())
        self.conn.executed.append((normalized, params))
        self._result = self.conn.next_result(normalized)

    @property
    def description(self):
        return [SimpleNamespace(name=name) for name in self._result.get("columns", [])]

    def fetchone(self):
        rows = self._result.get("rows", [])
        return rows[0] if rows else None

    def fetchall(self):
        return list(self._result.get("rows", []))


class _FakeConn:
    def __init__(self, *results):
        self._results = list(results)
        self.executed = []

    def cursor(self, *args, **kwargs):
        return _FakeCursor(self)

    def next_result(self, sql):
        if not self._results:
            raise AssertionError(f"unexpected extra SQL: {sql}")
        return self._results.pop(0)


def _result(columns, rows):
    return {"columns": list(columns), "rows": rows}


def _availability(exists: bool):
    return _result(["to_regclass"], [(exists,)])


TRACKER_COLUMNS = [
    "fund_code", "name", "company_name", "risk_grade", "aum", "trade_date",
    "manager", "fund_type", "management_fee", "custody_fee",
    "established_date", "fund_scale", "fund_scale_as_of", "benchmark",
    "is_etf", "is_lof",
    "ret_1m", "ret_3m", "ret_6m", "ret_12m", "ret_2y", "ret_3y", "ret_5y", "ytd",
    "ann_vol_1y", "max_dd_1y", "tracking_error_1y", "info_ratio_1y",
    "risk_ret_3y_ann", "risk_ret_5y_ann",
    "_tracking_missing_status", "tracking_samples", "_tracking_denominator_sample",
    "tracking_start", "tracking_end", "benchmark_basis",
    "data_as_of", "updated_at", "risk_updated_at",
]


def _tracker_row(**overrides):
    row = {name: None for name in TRACKER_COLUMNS}
    row.update(
        {
            "fund_code": "560780",
            "name": "半导体设备ETF",
            "aum": Decimal("100000000"),
            "trade_date": date(2026, 3, 31),
            "fund_scale": Decimal("120000000"),
            "data_as_of": date(2026, 3, 31),
            "updated_at": datetime(2026, 4, 1, tzinfo=timezone.utc),
        }
    )
    row.update(overrides)
    return tuple(row[name] for name in TRACKER_COLUMNS)


def test_tracker_funds_uses_verified_ads_view_and_does_not_rescale_te():
    conn = _FakeConn(
        _availability(True),
        _result(
            TRACKER_COLUMNS,
            [
                _tracker_row(
                    fund_scale_as_of="2026-03-31",
                    benchmark="中证半导体材料设备主题指数",
                    is_etf="true",
                    is_lof="false",
                    ann_vol_1y=Decimal("24.5"),
                    max_dd_1y=Decimal("-12.3"),
                    tracking_error_1y=Decimal("0.3143"),
                    info_ratio_1y=Decimal("0.25"),
                    risk_ret_3y_ann=Decimal("8.1"),
                    risk_ret_5y_ann=Decimal("10.2"),
                    _tracking_missing_status="ok",
                    tracking_samples=252,
                    _tracking_denominator_sample=252,
                    tracking_start=date(2025, 1, 2),
                    tracking_end=date(2025, 12, 31),
                    benchmark_basis="contract_benchmark",
                    risk_updated_at=datetime(2026, 4, 2, tzinfo=timezone.utc),
                )
            ],
        ),
    )

    rows = repo.get_index_tracker_funds(conn, "931743")

    assert conn.executed[0][0] == "SELECT to_regclass(%s) IS NOT NULL"
    assert conn.executed[0][1] == ("ads.fund_tracking_latest",)
    main_sql, main_params = conn.executed[1]
    assert "ads.fund_tracking_latest" in main_sql
    assert "e.fund_code = t.fund_code" in main_sql
    assert "e.benchmark_code = %(code)s" in main_sql
    assert "e.missing_status = 'ok'" in main_sql
    assert "e.n_obs >= %(min_obs)s" in main_sql
    assert "e.denominator_sample >= %(min_obs)s" in main_sql
    assert "bp_fund_risk" not in main_sql
    assert "to_jsonb(f) ->> 'fund_scale_as_of'" in main_sql
    assert "to_jsonb(f) ->> 'benchmark'" in main_sql
    assert "to_jsonb(f) ->> 'is_etf'" in main_sql
    assert "to_jsonb(f) ->> 'is_lof'" in main_sql
    assert main_params == {"code": "931743", "min_obs": repo.TRACKING_MIN_OBS}

    assert len(rows) == 1
    row = rows[0]
    assert row["tracking_error_1y"] == pytest.approx(0.3143)
    assert row["tracking_error_1y"] != pytest.approx(31.43)
    assert row["info_ratio_1y"] == pytest.approx(0.25)
    assert row["tracking_status"] == "ok"
    assert row["tracking_samples"] == 252
    assert row["tracking_start"] == date(2025, 1, 2)
    assert row["tracking_end"] == date(2025, 12, 31)
    assert row["benchmark_basis"] == "contract_benchmark"
    assert row["fund_scale_as_of"] == date(2026, 3, 31)
    assert row["benchmark"] == "中证半导体材料设备主题指数"
    assert row["is_etf"] is True
    assert row["is_lof"] is False
    assert row["ann_vol_1y"] == pytest.approx(24.5)
    assert row["risk_updated_at"] == datetime(2026, 4, 2, tzinfo=timezone.utc)
    assert "_tracking_missing_status" not in row
    assert "_tracking_denominator_sample" not in row


def test_tracker_funds_nulls_unverified_or_insufficient_evidence():
    conn = _FakeConn(
        _availability(True),
        _result(
            TRACKER_COLUMNS,
            [
                _tracker_row(
                    fund_code="100001",
                    _tracking_missing_status=None,
                    tracking_error_1y=None,
                ),
                _tracker_row(
                    fund_code="100002",
                    _tracking_missing_status="insufficient_aligned_obs",
                    tracking_samples=20,
                    _tracking_denominator_sample=20,
                    tracking_error_1y=Decimal("0.9"),
                    info_ratio_1y=Decimal("0.5"),
                ),
                _tracker_row(
                    fund_code="100003",
                    _tracking_missing_status="ok",
                    tracking_samples=12,
                    _tracking_denominator_sample=12,
                    tracking_error_1y=Decimal("0.9"),
                    info_ratio_1y=Decimal("0.5"),
                ),
                _tracker_row(
                    fund_code="100004",
                    _tracking_missing_status="ok",
                    tracking_samples=252,
                    _tracking_denominator_sample=252,
                    tracking_error_1y=None,
                    info_ratio_1y=Decimal("0.5"),
                ),
                _tracker_row(
                    fund_code="100005",
                    _tracking_missing_status="ok",
                    tracking_samples=252,
                    _tracking_denominator_sample=252,
                    tracking_error_1y=Decimal("0.3143"),
                    info_ratio_1y=None,
                ),
            ],
        ),
    )

    rows = {
        row["fund_code"]: row
        for row in repo.get_index_tracker_funds(conn, "931743")
    }

    assert rows["100001"]["tracking_status"] == "missing_evidence"
    assert rows["100001"]["tracking_error_1y"] is None
    assert rows["100001"]["info_ratio_1y"] is None
    assert rows["100001"]["tracking_samples"] is None

    assert rows["100002"]["tracking_status"] == "insufficient_aligned_obs"
    assert rows["100002"]["tracking_error_1y"] is None
    assert rows["100002"]["info_ratio_1y"] is None
    assert rows["100002"]["tracking_samples"] == 20

    assert rows["100003"]["tracking_status"] == "insufficient_obs"
    assert rows["100003"]["tracking_error_1y"] is None
    assert rows["100003"]["info_ratio_1y"] is None

    assert rows["100004"]["tracking_status"] == "missing_te"
    assert rows["100004"]["tracking_error_1y"] is None
    assert rows["100004"]["info_ratio_1y"] is None

    assert rows["100005"]["tracking_status"] == "ok"
    assert rows["100005"]["tracking_error_1y"] == pytest.approx(0.3143)
    assert rows["100005"]["info_ratio_1y"] is None


def test_tracker_funds_legacy_without_ads_view_returns_explicit_null():
    conn = _FakeConn(
        _availability(False),
        _result(
            TRACKER_COLUMNS,
            [
                _tracker_row(
                    fund_scale_as_of=None,
                    benchmark=None,
                    is_etf=None,
                    is_lof=None,
                )
            ],
        ),
    )

    rows = repo.get_index_tracker_funds(conn, "931743")

    main_sql, main_params = conn.executed[1]
    assert "ads.fund_tracking_latest" not in main_sql
    assert "bp_fund_risk" not in main_sql
    assert "NULL::double precision AS tracking_error_1y" in main_sql
    assert "NULL::text AS _tracking_missing_status" in main_sql
    assert "to_jsonb(f) ->> 'fund_scale_as_of'" in main_sql
    assert main_params == {"code": "931743"}

    row = rows[0]
    assert row["tracking_status"] == "missing_evidence"
    assert row["tracking_error_1y"] is None
    assert row["info_ratio_1y"] is None
    assert row["tracking_samples"] is None
    assert row["tracking_start"] is None
    assert row["tracking_end"] is None
    assert row["benchmark_basis"] is None
    assert row["fund_scale_as_of"] is None
    assert row["benchmark"] is None
    assert row["is_etf"] is None
    assert row["is_lof"] is None


META_COLUMNS = ["data_as_of", "updated_at", "risk_updated_at", "fund_count"]


def test_tracker_funds_meta_single_scan_and_legacy_null():
    conn = _FakeConn(
        _availability(True),
        _result(
            META_COLUMNS,
            [
                (
                    date(2026, 3, 31),
                    datetime(2026, 4, 1, tzinfo=timezone.utc),
                    datetime(2026, 4, 2, tzinfo=timezone.utc),
                    3,
                )
            ],
        ),
    )

    item = repo.get_index_tracker_funds_meta(conn, "931743")

    sql, params = conn.executed[1]
    assert "ads.fund_tracking_latest" in sql
    assert "e.fund_code = t.fund_code" in sql
    assert "e.benchmark_code = %(code)s" in sql
    assert "e.missing_status = 'ok'" in sql
    assert "e.n_obs >= %(min_obs)s" in sql
    assert "count(DISTINCT t.fund_code)" in sql
    assert params == {"code": "931743", "min_obs": repo.TRACKING_MIN_OBS}
    assert item["fund_count"] == 3
    assert item["risk_updated_at"] == datetime(2026, 4, 2, tzinfo=timezone.utc)

    legacy = _FakeConn(
        _availability(False),
        _result(
            META_COLUMNS,
            [
                (
                    date(2026, 3, 31),
                    datetime(2026, 4, 1, tzinfo=timezone.utc),
                    None,
                    2,
                )
            ],
        ),
    )
    item = repo.get_index_tracker_funds_meta(legacy, "931743")

    sql, params = legacy.executed[1]
    assert "ads.fund_tracking_latest" not in sql
    assert "NULL::timestamptz AS risk_updated_at" in sql
    assert params == {"code": "931743"}
    assert item["risk_updated_at"] is None
    assert item["fund_count"] == 2


DETAIL_COLUMNS = [
    "index_code", "market", "wind_code", "name", "short_name",
    "index_type", "publisher", "base_date", "base_point",
    "income_method", "weight_method", "intro", "is_active", "is_tracked", "industry",
    "methodology_url", "methodology_summary", "methodology_checked_at",
    "trade_date", "calc_src", "pe_ttm", "pe_static", "pb",
    "dividend_yield_ttm", "dividend_yield_lyr", "roe_ttm", "roa_ttm",
    "bond10y", "erp", "pe_basis", "pb_basis", "div_basis",
    "level_pe", "level_pb", "level_dividend", "is_primary",
    "captured_at", "raw", "close_price", "price_trade_date", "change_pct",
]

PCT_COLUMNS = [
    "metric", "window_key", "as_of_date", "calc_src",
    "pct", "mean", "sd", "p20", "p50", "p80",
    "min_value", "max_value", "sample_size",
]


def _detail_row(**overrides):
    row = {name: None for name in DETAIL_COLUMNS}
    row.update(
        {
            "index_code": "931743",
            "market": "CSI",
            "wind_code": "931743.CSI",
            "name": "半导体材料设备",
            "index_type": "主题",
            "publisher": "中证指数",
            "base_date": date(2014, 12, 31),
            "base_point": Decimal("1000"),
            "intro": "测试",
            "is_active": True,
            "is_tracked": True,
            "trade_date": date(2026, 3, 31),
            "calc_src": "pingan_index",
            "pe_ttm": Decimal("23.27"),
            "pb": Decimal("2.02"),
            "is_primary": True,
            "raw": {
                "etf_fund": ["SH560780"],
                "stock_list": [{"stock_code": "000538"}],
            },
            "close_price": Decimal("1234.5"),
            "price_trade_date": date(2026, 3, 31),
        }
    )
    row.update(overrides)
    return tuple(row[name] for name in DETAIL_COLUMNS)


def _detail_result(url, summary, checked):
    return _result(
        DETAIL_COLUMNS,
        [
            _detail_row(
                methodology_url=url,
                methodology_summary=summary,
                methodology_checked_at=checked,
            )
        ],
    )


def _pct_result():
    return _result(PCT_COLUMNS, [])


def test_get_index_detail_outputs_safe_methodology_and_filters_quotes():
    conn = _FakeConn(
        _detail_result(
            "https://www.csindex.com.cn/index/methodology/931743.pdf",
            "按自由流通市值加权",
            "2026-01-02T03:04:05+00:00",
        ),
        _pct_result(),
    )

    detail = repo.get_index_detail(conn, "931743")

    sql, params = conn.executed[0]
    assert params == ("931743",)
    assert "to_jsonb(m) ->> 'methodology_url'" in sql
    assert "to_jsonb(m) ->> 'methodology_summary'" in sql
    assert "to_jsonb(m) ->> 'methodology_checked_at'" in sql
    assert "m.methodology_url" not in sql
    assert "q.trade_date <= CURRENT_DATE" in sql
    assert "EXTRACT(ISODOW FROM q.trade_date) <= 5" in sql
    assert "WHEN 'cn_index_xueqiu' THEN 80" in sql
    assert detail["methodology_url"] == "https://www.csindex.com.cn/index/methodology/931743.pdf"
    assert detail["methodology_summary"] == "按自由流通市值加权"
    assert detail["methodology_checked_at"] == "2026-01-02T03:04:05+00:00"
    assert detail["pe_ttm"] == pytest.approx(23.27)


@pytest.mark.parametrize(
    "unsafe_url",
    [
        "http://www.csindex.com.cn/methodology.pdf",
        "https://evil.example.com/methodology.pdf",
        "https://user:pass@www.csindex.com.cn/methodology.pdf",
        "https://www.csindex.com.cn.evil.example/methodology.pdf",
        "javascript:alert(1)",
        "https://www.csindex.com.cn/methodology .pdf",
    ],
)
def test_get_index_detail_rejects_unsafe_methodology_urls(unsafe_url):
    conn = _FakeConn(
        _detail_result(unsafe_url, "摘要", "2026-01-02T03:04:05+00:00"),
        _pct_result(),
    )

    detail = repo.get_index_detail(conn, "931743")

    assert detail["methodology_url"] is None
    assert detail["methodology_summary"] == "摘要"


def test_get_index_detail_legacy_master_without_methodology_columns_is_explicit_null():
    conn = _FakeConn(_detail_result(None, None, None), _pct_result())

    detail = repo.get_index_detail(conn, "931743")

    assert "methodology_url" in detail
    assert detail["methodology_url"] is None
    assert detail["methodology_summary"] is None
    assert detail["methodology_checked_at"] is None


def test_select_canonical_quotes_drops_future_weekend_and_legacy_source_noise():
    today = date(2025, 6, 10)  # Tuesday
    rows = [
        (date(2025, 6, 6), 100.0, "cn_index_sina", None),
        (date(2025, 6, 7), 999.0, "cn_index_xueqiu", None),  # Saturday
        (date(2025, 6, 8), 888.0, "cn_index_xueqiu", None),  # Sunday
        (date(2025, 6, 9), 101.0, "cn_index_em", None),
        (date(2025, 6, 9), 500.0, "cn_index_xueqiu", None),
        (date(2025, 6, 10), 102.0, "cn_index_sina", None),
        (date(2025, 6, 11), 777.0, "cn_index_xueqiu", None),  # future
        (date(2099, 1, 1), 666.0, "cn_index_xueqiu", None),
    ]

    assert repo.select_canonical_quotes(rows, today=today) == [
        (date(2025, 6, 6), 100.0),
        (date(2025, 6, 9), 101.0),
        (date(2025, 6, 10), 102.0),
    ]
    assert repo.select_canonical_quotes(
        [(date(2025, 6, 6), 7.0), (date(2025, 6, 7), 8.0), (date(2025, 6, 11), 9.0)],
        today=today,
    ) == [(date(2025, 6, 6), 7.0)]
    assert repo.select_canonical_quotes(
        [
            (date(2025, 6, 9), 500.0, "cn_index_xueqiu", None),
            (date(2025, 6, 9), 101.0, "new_vendor", None),
        ],
        today=today,
    ) == [(date(2025, 6, 9), 101.0)]


def _weekdays(start: date, count: int) -> list[date]:
    days: list[date] = []
    current = start
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return days


def test_compare_funds_uses_verified_evidence_without_recomputing_te():
    days = _weekdays(date(2025, 4, 1), 30)
    nav_rows = [
        ("560780", day, Decimal(str(1.0 + i * 0.001)))
        for i, day in enumerate(days)
    ]
    bench_rows = [
        ("931743", day, Decimal(str(1000.0 + i)))
        for i, day in enumerate(days)
    ]
    conn = _FakeConn(
        _result(["fund_code", "trade_date", "nav"], nav_rows),
        _result(
            [
                "fund_code", "name", "fund_scale", "fund_scale_as_of",
                "benchmark", "is_etf", "is_lof",
            ],
            [
                (
                    "560780",
                    "半导体设备ETF",
                    Decimal("120000000"),
                    "2026-03-31",
                    "中证半导体材料设备主题指数",
                    "true",
                    "false",
                )
            ],
        ),
        _result(["symbol", "trade_date", "close"], bench_rows),
        _availability(True),
        _result(
            ["fund_code", "tracking_error_1y", "info_ratio_1y"],
            [("560780", Decimal("0.3143"), Decimal("0.25"))],
        ),
    )

    payload = repo.compare_funds(
        conn,
        ["560780"],
        start=days[0],
        end=days[-1],
        benchmark_code="931743",
    )

    assert len(payload["items"]) == 1
    item = payload["items"][0]
    assert item["tracking_error_pct"] == pytest.approx(0.3143)
    assert item["tracking_error_pct"] != pytest.approx(31.43)
    assert item["info_ratio"] == pytest.approx(0.25)
    assert item["excess_return_pct"] is not None
    assert item["fund_scale_as_of"] == date(2026, 3, 31)
    assert item["benchmark"] == "中证半导体材料设备主题指数"
    assert item["is_etf"] is True
    assert item["is_lof"] is False
    evidence_sql, evidence_params = conn.executed[4]
    assert "ads.fund_tracking_latest" in evidence_sql
    assert "e.benchmark_code = %s" in evidence_sql
    assert "e.missing_status = 'ok'" in evidence_sql
    assert "e.n_obs >= %s" in evidence_sql
    assert "e.denominator_sample >= %s" in evidence_sql
    assert evidence_params == (
        ["560780"],
        "931743",
        repo.TRACKING_MIN_OBS,
        repo.TRACKING_MIN_OBS,
    )
    assert all("bp_fund_risk" not in sql for sql, _ in conn.executed)


def test_compare_funds_without_evidence_view_keeps_te_null():
    days = _weekdays(date(2025, 4, 1), 30)
    nav_rows = [
        ("560780", day, Decimal(str(1.0 + i * 0.001)))
        for i, day in enumerate(days)
    ]
    bench_rows = [
        ("931743", day, Decimal(str(1000.0 + i)))
        for i, day in enumerate(days)
    ]
    conn = _FakeConn(
        _result(["fund_code", "trade_date", "nav"], nav_rows),
        _result(
            [
                "fund_code", "name", "fund_scale", "fund_scale_as_of",
                "benchmark", "is_etf", "is_lof",
            ],
            [("560780", "半导体设备ETF", None, None, None, None, None)],
        ),
        _result(["symbol", "trade_date", "close"], bench_rows),
        _availability(False),
    )

    payload = repo.compare_funds(
        conn,
        ["560780"],
        start=days[0],
        end=days[-1],
        benchmark_code="931743",
    )

    item = payload["items"][0]
    assert item["tracking_error_pct"] is None
    assert item["info_ratio"] is None
    assert item["excess_return_pct"] is not None
    assert all("bp_fund_risk" not in sql for sql, _ in conn.executed)
