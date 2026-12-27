from datetime import date, datetime, timezone

import pytest

from bp_ingest.issuer_indices import (
    Checkpoint,
    ValidationError,
    effective_start,
    is_safe_database_name,
    parse_basic_info,
    parse_methodology_payload,
    parse_perf_payload,
    parse_products_payload,
    summarize_alignment,
    validate_code,
    validate_methodology_url,
    verified_etf_codes,
)


PERF_931743 = {
    "data": [
        {
            "tradeDate": "20261102",
            "indexCode": "931743",
            "indexNameCnAll": "中证半导体材料设备主题指数",
            "open": 6086.27,
            "high": 6333.04,
            "low": 5938.82,
            "close": 6224.41,
            "changePct": 4.49,
            "tradingVol": 662692482.0,
            "tradingValue": 519.95,
            "peg": 59.37,
        }
    ]
}


def test_parse_verified_931743_units_and_peg():
    rows, errors, name = parse_perf_payload(
        PERF_931743,
        "931743",
        date(2026, 11, 2),
        date(2026, 11, 3),
        today=date(2026, 11, 3),
    )
    assert not errors
    assert name == "中证半导体材料设备主题指数"
    assert len(rows) == 1
    row = rows[0]
    assert row["trade_date"] == date(2026, 11, 2)
    assert row["symbol"] == "931743"
    assert row["close"] == 6224.41
    assert row["volume"] == 662692482
    assert row["amount"] == 519.95  # 上游 tradingValue 单位：亿元
    assert row["pct_change"] == 4.49
    assert row["pe_ttm"] == 59.37  # 官方 peg 即 PE-TTM
    assert row["adjust"] == "bfq"
    assert row["source"] == "csindex_perf"


def test_parse_rejects_cross_source_code_mismatch():
    payload = {
        "data": [
            {
                "tradeDate": "20261102",
                "indexCode": "000985",
                "close": 1,
                "peg": 1,
            }
        ]
    }
    with pytest.raises(ValidationError):
        parse_perf_payload(
            payload,
            "931743",
            date(2026, 11, 2),
            date(2026, 11, 3),
            today=date(2026, 11, 3),
        )


def test_parse_rejects_future_and_wrong_day_rows():
    payload = {
        "data": [
            {
                "tradeDate": "20990101",
                "indexCode": "931743",
                "close": 1,
                "high": 1,
                "low": 1,
                "open": 1,
                "peg": 1,
            },
            {
                "tradeDate": "20261101",
                "indexCode": "931743",
                "close": 1,
                "high": 1,
                "low": 1,
                "open": 1,
                "peg": 1,
            },
        ]
    }
    rows, errors, _ = parse_perf_payload(
        payload,
        "931743",
        date(2026, 11, 2),
        date(2026, 11, 3),
        today=date(2026, 11, 3),
    )
    assert rows == []
    assert len(errors) == 2
    assert any("future" in item for item in errors)
    assert any("out_of_range" in item for item in errors)


def test_parse_rejects_change_pct_ratio_unit():
    payload = {
        "data": [
            {
                "tradeDate": "20261102",
                "indexCode": "931743",
                "open": 104.49,
                "high": 104.49,
                "low": 104.49,
                "close": 104.49,
                "changePct": 0.0449,  # 应为 4.49，检测百分比/小数单位混用
                "peg": 10.0,
            }
        ]
    }
    rows, errors, _ = parse_perf_payload(
        payload,
        "931743",
        date(2026, 11, 2),
        date(2026, 11, 2),
        today=date(2026, 11, 3),
        previous_close=100.0,
    )
    assert rows == []
    assert len(errors) == 1
    assert "change_pct_unit_ratio" in errors[0]


def test_000985_gaps_do_not_fabricate_pe():
    data = []
    for index, peg in enumerate((None, 0, -1, 5.5)):
        day = f"2024010{index + 2}"
        data.append(
            {
                "tradeDate": day,
                "indexCode": "000985",
                "indexNameCnAll": "中证全指",
                "open": 100 + index,
                "high": 100 + index,
                "low": 100 + index,
                "close": 100 + index,
                "tradingVol": 100,
                "tradingValue": 1,
                "peg": peg,
            }
        )
    rows, errors, name = parse_perf_payload(
        {"data": data},
        "000985",
        date(2024, 1, 2),
        date(2024, 1, 5),
        today=date(2026, 11, 3),
    )
    assert not errors
    assert name == "中证全指"
    assert len(rows) == 4
    assert sum(1 for row in rows if row["pe_ttm"] is not None) == 1
    assert rows[-1]["pe_ttm"] == 5.5


def test_basic_info_preserves_anomalous_publish_date():
    info = parse_basic_info(
        {
            "data": {
                "indexFullNameCn": "中证半导体材料设备主题指数",
                "indexShortNameCn": "半导体材料设备",
                "basicDate": "2099-01-01",
                "basicIndex": 1000,
                "indexCnDesc": "说明",
                "currencyEn": "CNY",
            }
        },
        "931743",
        today=date(2026, 11, 3),
    )
    assert info["name"] == "中证半导体材料设备主题指数"
    assert info["base_date"] is None
    assert info["raw"]["basicDate"] == "2099-01-01"
    assert info["anomalies"]


def test_methodology_only_accepts_trusted_oss_https_pdf():
    good = "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/index/931743.pdf"
    assert validate_methodology_url(good) == good
    assert validate_methodology_url("http://oss-ch.csindex.com.cn/a.pdf") is None
    assert validate_methodology_url("https://evil.example.com/a.pdf") is None
    assert validate_methodology_url("https://oss-ch.csindex.com.cn/a.txt") is None
    parsed = parse_methodology_payload({"data": {"编制方案": [{"filePath": good}]}})
    assert parsed["url"] == good


def test_products_evidence_does_not_promote_otc_feeder_to_etf():
    payload = {
        "data": [
            {
                "productCode": "159327",
                "fundName": "半导体设备ETF",
                "fundManager": "某基金",
                "indexCode": "931743",
                "inceptionDate": "2024-01-01",
                "exchange": "SZ",
                "aum": 1.2,
            },
            {
                "productCode": "012345",
                "fundName": "半导体设备ETF联接",
                "fundManager": "某基金",
                "indexCode": "931743",
                "inceptionDate": "2024-02-01",
                "exchange": "OTC",
                "aum": 0.5,
            },
        ]
    }
    products = parse_products_payload(payload, "931743")
    assert {item["product_code"] for item in products} == {"159327", "012345"}
    assert any(item["is_otc_linked"] for item in products)
    assert verified_etf_codes("931743") == (
        "159327",
        "159558",
        "159516",
        "560780",
        "562590",
    )
    assert "012345" not in verified_etf_codes("931743")


def test_alignment_detects_next_day_shift_and_threshold():
    xq = [{"trade_date": date(2026, 11, 1), "close": 100.0}]
    next_day_other = [{"source": "csindex_perf", "trade_date": date(2026, 11, 2), "close": 100.0}]
    summary = summarize_alignment(xq, next_day_other, threshold=1e-4)
    assert summary["checked"] == 1
    assert summary["same_day_matches"] == 0
    assert summary["next_day_matches"] == 1
    assert summary["mismatches"] == 0
    assert summary["samples"][0]["kind"] == "next_day_shift"

    same_day_ok = [{"source": "csindex_perf", "trade_date": date(2026, 11, 1), "close": 100.009}]
    summary_ok = summarize_alignment(xq, same_day_ok, threshold=1e-4)
    assert summary_ok["same_day_matches"] == 1

    same_day_bad = [{"source": "csindex_perf", "trade_date": date(2026, 11, 1), "close": 100.011}]
    summary_bad = summarize_alignment(xq, same_day_bad, threshold=1e-4)
    assert summary_bad["mismatches"] == 1


def test_checkpoint_and_effective_start_resume():
    path = pytest.importorskip("pathlib").Path
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        cp_path = path(tmp) / "checkpoint.json"
        cp = Checkpoint(cp_path)
        cp.update_success("931743", date(2026, 11, 2), "ok")
        cp.save()
        loaded = Checkpoint(cp_path).load()
        assert loaded.get_last_end("931743") == date(2026, 11, 2)

    assert effective_start(None, date(2026, 11, 2), date(2026, 11, 3)) == date(2026, 11, 2)
    assert effective_start(date(2026, 11, 2), None, date(2026, 11, 5)) == date(2026, 11, 2)
    assert effective_start(date(2026, 11, 10), None, date(2026, 11, 5)) == date(2026, 11, 5)
    assert effective_start(date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 5)) == date(2026, 11, 3)


def test_code_and_safe_database_validation():
    assert validate_code(" 000985 ") == "000985"
    with pytest.raises(ValidationError):
        validate_code("000985.SH")
    assert is_safe_database_name("bp_next") is True
    assert is_safe_database_name("bp_next_x") is True
    assert is_safe_database_name("bp_nextx") is False
    assert is_safe_database_name("bp_prod") is False


def test_xueqiu_backfill_uses_shanghai_date():
    from scripts.xueqiu_quote_backfill import to_rows as xq_to_rows

    # 2026-11-02 00:30 Asia/Shanghai == 2026-11-01 16:30 UTC
    ts_ms = int(datetime(2026, 11, 1, 16, 30, tzinfo=timezone.utc).timestamp() * 1000)
    rows = xq_to_rows(
        "931743",
        [
            {
                "timestamp": ts_ms,
                "open": 1,
                "high": 1,
                "low": 1,
                "close": 1,
                "volume": 1,
                "amount": 1,
                "percent": 0,
            }
        ],
    )
    assert len(rows) == 1
    assert rows[0].trade_date == date(2026, 11, 2)


def test_run_sync_dry_run_history_only(tmp_path):
    from bp_ingest.issuer_indices import run_sync

    class FakeClient:
        def __init__(self):
            self.calls = []

        def get_json(self, url, params=None):
            self.calls.append(url)
            if url.endswith("/perf/index-perf"):
                return PERF_931743
            raise AssertionError(url)

    result = run_sync(
        None,
        ["931743"],
        all_codes=False,
        start=date(2026, 11, 2),
        end=date(2026, 11, 3),
        apply=False,
        history_only=True,
        checkpoint_path=tmp_path / "cp.json",
        today=date(2026, 11, 3),
        client=FakeClient(),
    )
    assert result["status"] == "ok"
    assert result["counts"]["quotes_fetched"] == 1
    assert result["counts"]["quotes_written"] == 0
    assert result["source_timestamps"]["931743"]["perf"]["ok"] is True
