"""收盘后 watchdog：覆盖率不足必须判 breach（2026-12-08 港股 66% 事故回归）。"""
from __future__ import annotations

import datetime as dt
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "post_close_watchdog", ROOT / "scripts" / "post_close_watchdog.py"
)
wd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wd)


def _payload(ratio: float) -> dict:
    return {
        "data": [
            {
                "dataset": "hk_stock",
                "as_of": "2026-12-08",
                "status": "lagging" if ratio < 0.96 else "ok",
                "note": None,
                "coverage": {"ratio": ratio},
                "meta": {"coverage": ratio},
            }
        ],
        "meta": {"expected_date": "2026-12-08"},
    }


def test_hk_coverage_shortfall_is_breach(monkeypatch) -> None:
    import bp_api.freshness as freshness

    monkeypatch.setattr(freshness, "build_payload", lambda conn, now: _payload(0.6557))
    items, breaches = wd.collect(None, dt.datetime(2026, 12, 8, 20, 0, tzinfo=wd.CN))
    assert "hk_stock" in breaches
    assert items[0]["ok"] is False
    assert "覆盖率" in (items[0]["note"] or "")


def test_hk_full_coverage_no_breach(monkeypatch) -> None:
    import bp_api.freshness as freshness

    monkeypatch.setattr(freshness, "build_payload", lambda conn, now: _payload(1.0))
    _, breaches = wd.collect(None, dt.datetime(2026, 12, 8, 20, 0, tzinfo=wd.CN))
    assert "hk_stock" not in breaches
