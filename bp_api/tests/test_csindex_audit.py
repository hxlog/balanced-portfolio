from datetime import date, datetime, timezone
from decimal import Decimal
import json

import pytest

from bp_ingest import issuer_indices as issuer
from bp_ingest.issuer_indices import (
    Checkpoint,
    effective_start,
    parse_perf_payload,
    record_master_audit,
)


def _perf_row(day, close, change_pct):
    return {
        "tradeDate": day,
        "indexCode": "000985",
        "indexNameCnAll": "中证全指",
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "changePct": change_pct,
        "tradingVol": 100,
        "tradingValue": 1,
        "peg": 10,
    }


def test_record_master_audit_json_safe_and_deterministic(monkeypatch):
    captured = []

    def fake_insert(conn, dataset, symbol, source, effective_date, payload):
        captured.append(payload)
        json.dumps(payload, ensure_ascii=False, allow_nan=False)

    monkeypatch.setattr(issuer, "_insert_observation", fake_insert)
    basic = {
        "base_date": date(2024, 1, 2),
        "base_point": Decimal("1000.50"),
        "anomalies": ["kept"],
        "raw": {
            "basicDate": "2024-01-02",
            "nested": [
                {
                    "seen_at": datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
                    "value": Decimal("12.3400"),
                }
            ],
        },
    }
    methodology = {
        "checked_at": datetime(2024, 1, 3),
        "ratio": Decimal("0.10"),
        "valid": True,
    }

    record_master_audit(
        object(), "000985", basic, methodology, date(2024, 1, 4)
    )
    record_master_audit(
        object(),
        "000985",
        {key: basic[key] for key in reversed(list(basic))},
        {"ratio": Decimal("0.10"), "valid": True, "checked_at": datetime(2024, 1, 3)},
        date(2024, 1, 4),
    )

    assert len(captured) == 2
    first, second = captured
    assert first["basic"]["base_date"] == "2024-01-02"
    assert first["basic"]["base_point"] == "1000.50"
    nested = first["basic"]["raw"]["nested"][0]
    assert nested["seen_at"] == "2024-01-02T03:04:05+00:00"
    assert nested["value"] == "12.3400"
    assert first["methodology"]["checked_at"] == "2024-01-03T00:00:00"
    assert first["methodology"]["ratio"] == "0.10"
    assert json.dumps(first, ensure_ascii=False) == json.dumps(second, ensure_ascii=False)


def test_parse_perf_change_pct_mismatch_keeps_rows_and_does_not_contaminate_next_day():
    payload = {
        "data": [
            _perf_row("20240102", 110.0, 10.0),
            _perf_row("20240103", 121.0, 5.0),
            _perf_row("20240104", 133.1, 3.0),
            _perf_row("20240105", 146.41, 10.0),
        ]
    }
    rows, errors, name = parse_perf_payload(
        payload,
        "000985",
        date(2024, 1, 2),
        date(2024, 1, 5),
        today=date(2024, 1, 10),
        previous_close=100.0,
    )
    assert name == "中证全指"
    assert [row["trade_date"] for row in rows] == [
        date(2024, 1, 2),
        date(2024, 1, 3),
        date(2024, 1, 4),
        date(2024, 1, 5),
    ]
    assert [row["pct_change"] for row in rows] == pytest.approx(
        [10.0, 10.0, 10.0, 10.0]
    )
    assert errors == [
        "row[1]:change_pct_mismatch",
        "row[2]:change_pct_mismatch",
    ]


def test_parse_perf_still_flags_bad_dates_pct_units_and_ohlc():
    payload = {
        "data": [
            _perf_row("20990101", 100.0, 1.0),
            _perf_row("20240102", 104.49, 0.0449),
            {
                **_perf_row("20240103", 105.0, 1.0),
                "open": 101.0,
                "high": 104.0,
                "low": 100.0,
            },
        ]
    }
    rows, errors, _ = parse_perf_payload(
        payload,
        "000985",
        date(2024, 1, 2),
        date(2024, 1, 3),
        today=date(2024, 1, 10),
        previous_close=100.0,
    )
    assert rows == []
    assert len(errors) == 3
    assert "future" in errors[0]
    assert "change_pct_unit_ratio" in errors[1]
    assert "ohlc_high" in errors[2]


def test_checkpoint_partial_keeps_prior_complete_end_and_retries(tmp_path):
    cp_path = tmp_path / "checkpoint.json"
    cp = Checkpoint(cp_path)
    cp.update_success("000985", date(2024, 1, 2), "ok")
    cp.save()

    loaded = Checkpoint(cp_path).load()
    assert loaded.get_last_end("000985") == date(2024, 1, 2)

    loaded.update_success("000985", date(2024, 1, 5), "partial")
    loaded.save()

    retried = Checkpoint(cp_path).load()
    assert retried.get_last_end("000985") == date(2024, 1, 2)
    assert (
        effective_start(retried.get_last_end("000985"), None, date(2024, 1, 5))
        == date(2024, 1, 2)
    )


def test_checkpoint_legacy_partial_is_not_used_as_complete(tmp_path):
    path = tmp_path / "legacy-checkpoint.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "codes": {
                    "000985": {
                        "status": "partial",
                        "last_end": "2024-01-05",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    loaded = Checkpoint(path).load()
    assert loaded.get_last_end("000985") is None
