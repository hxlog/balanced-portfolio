from datetime import date

import pytest

from bp_ingest.issuer_indices import (
    ValidationError,
    parse_perf_payload,
    parse_products_payload,
    sync_code,
    write_tracker_funds,
)


class _Client:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def get_json(self, url, params=None):
        self.calls.append((url, dict(params or {})))
        return self.payload


def _perf_row(day, close, pct=0.0, **overrides):
    row = {
        "tradeDate": day,
        "indexCode": "000985",
        "indexNameCnAll": "中证全指",
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "changePct": pct,
        "tradingVol": 100,
        "tradingValue": 1,
        "peg": 10,
    }
    row.update(overrides)
    return row


def _synthetic(code):
    return {
        "tradeDate": "19900101",
        "indexCode": code,
        "close": 1000,
        "changePct": 0,
        "tradingVol": 0,
        "open": None,
        "high": None,
        "low": None,
    }


def test_artificial_19900101_row_is_excluded_before_confirmed_base_date():
    payload = {
        "data": [
            _synthetic("931743"),
            {
                "tradeDate": "20181228",
                "indexCode": "931743",
                "indexNameCnAll": "中证半导体材料设备主题指数",
                "open": 1000,
                "high": 1000,
                "low": 1000,
                "close": 1000,
                "changePct": 0,
                "tradingVol": 0,
                "tradingValue": 0,
                "peg": None,
            },
            {
                "tradeDate": "20181231",
                "indexCode": "931743",
                "indexNameCnAll": "中证半导体材料设备主题指数",
                "open": 1000,
                "high": 1006,
                "low": 999,
                "close": 1005,
                "changePct": 0.5,
                "tradingVol": 100,
                "tradingValue": 1,
                "peg": 10,
            },
        ]
    }
    rows, errors, _ = parse_perf_payload(
        payload,
        "931743",
        date(1990, 1, 1),
        date(2018, 12, 31),
        today=date(2026, 11, 3),
        base_date=date(2018, 12, 28),
    )
    assert not errors
    assert [row["trade_date"] for row in rows] == [
        date(2018, 12, 28),
        date(2018, 12, 31),
    ]
    assert rows[0]["close"] == 1000.0


def test_000985_base_date_filters_same_synthetic_placeholder():
    payload = {
        "data": [
            _synthetic("000985"),
            {
                "tradeDate": "20041231",
                "indexCode": "000985",
                "indexNameCnAll": "中证全指",
                "open": 1000,
                "high": 1000,
                "low": 1000,
                "close": 1000,
                "changePct": 0,
                "tradingVol": 0,
                "tradingValue": 0,
                "peg": None,
            },
        ]
    }
    rows, errors, _ = parse_perf_payload(
        payload,
        "000985",
        date(1990, 1, 1),
        date(2004, 12, 31),
        today=date(2026, 11, 3),
        base_date=date(2004, 12, 31),
    )
    assert not errors
    assert [row["trade_date"] for row in rows] == [date(2004, 12, 31)]


def test_sync_clamps_perf_request_start_to_confirmed_base_date():
    client = _Client(
        {
            "data": [
                {
                    "tradeDate": "20181228",
                    "indexCode": "931743",
                    "indexNameCnAll": "中证半导体材料设备主题指数",
                    "open": 1000,
                    "high": 1000,
                    "low": 1000,
                    "close": 1000,
                    "changePct": 0,
                    "tradingVol": 0,
                    "tradingValue": 0,
                    "peg": None,
                }
            ]
        }
    )
    result = sync_code(
        None,
        "931743",
        "CSI",
        date(1990, 1, 1),
        date(2018, 12, 31),
        apply=False,
        history_only=True,
        client=client,
        today=date(2026, 11, 3),
    )
    assert client.calls[0][1]["startDate"] == "20181228"
    assert result["status"] == "ok"
    assert result["fetched"]["quotes"] == 1


def test_000985_20110802_repairs_pct_with_warning_not_skip():
    payload = {
        "data": [
            _perf_row("20110801", 3481.10, 0.0),
            _perf_row(
                "20110802",
                3457.89,
                0.00,
                open=3463.56,
                high=3463.56,
                low=3409.94,
            ),
        ]
    }
    result = sync_code(
        None,
        "000985",
        "CSI",
        date(2011, 8, 1),
        date(2011, 8, 2),
        apply=False,
        history_only=True,
        client=_Client(payload),
        today=date(2026, 11, 3),
    )
    assert result["status"] == "ok"
    assert "ROW_VALIDATION_SKIPPED" not in result["failure_codes"]
    assert result["row_error_count"] == 0
    assert result["row_warning_count"] == 1
    warning = result["row_warnings"][0]
    assert "20110802" in warning
    assert "before=0" in warning
    assert "after=" in warning
    assert "previous=3481.1" in warning

    rows, errors, _ = parse_perf_payload(
        {"data": [payload["data"][1]]},
        "000985",
        date(2011, 8, 2),
        date(2011, 8, 2),
        today=date(2026, 11, 3),
        previous_close=3481.10,
    )
    assert errors == ["row[0]:change_pct_mismatch"]
    assert rows[0]["pct_change"] == pytest.approx((3457.89 / 3481.10 - 1.0) * 100.0)


def test_write_tracker_funds_converts_csi_aum_to_yuan_and_guards_source():
    log = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            log.append((sql, params))

    class Conn:
        def cursor(self):
            return Cursor()

    count = write_tracker_funds(
        Conn(),
        "931743",
        [
            {"product_code": "560780", "aum": 109.08},
            {"product_code": "159327", "aum": 0},
        ],
        date(2026, 11, 2),
    )
    assert count == 5
    by_code = {
        params[1]: params[3]
        for _sql, params in log
        if params and params[0] == "931743"
    }
    assert by_code["560780"] == pytest.approx(10908000000.0)
    assert by_code["159327"] is None
    assert by_code["159558"] is None
    assert all(
        "bp_index_tracker_fund.source = EXCLUDED.source" in sql
        for sql, _params in log
    )


def test_products_ignore_placeholder_and_keep_verified_560780_exchange():
    products = parse_products_payload(
        {
            "data": [
                {
                    "productCode": "#productCode",
                    "fundName": "#fundName",
                    "exchange": "#exchange",
                    "aum": 0,
                },
                {
                    "productCode": "560780",
                    "fundName": "半导体设备ETF",
                    "exchange": "SH",
                    "aum": 109.08,
                    "indexCode": "931743",
                },
            ]
        },
        "931743",
    )
    assert [(item["product_code"], item["exchange"]) for item in products] == [
        ("560780", "SH")
    ]


def test_perf_response_code_and_identity_are_validated():
    row = _perf_row(
        "20261102",
        100.0,
        1.0,
        indexCode="931743",
        indexNameCnAll="中证半导体材料设备主题指数",
    )
    with pytest.raises(ValidationError):
        parse_perf_payload(
            {"code": 500, "data": [row]},
            "931743",
            date(2026, 11, 2),
            date(2026, 11, 2),
            today=date(2026, 11, 3),
        )
    with pytest.raises(ValidationError):
        parse_perf_payload(
            {"indexCode": "000985", "data": [row]},
            "931743",
            date(2026, 11, 2),
            date(2026, 11, 2),
            today=date(2026, 11, 3),
        )
    rows, errors, _ = parse_perf_payload(
        {"code": 200, "data": [row]},
        "931743",
        date(2026, 11, 2),
        date(2026, 11, 2),
        today=date(2026, 11, 3),
    )
    assert not errors
    assert len(rows) == 1
