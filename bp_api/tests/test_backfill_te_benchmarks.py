# -*- coding: utf-8 -*-
"""scripts/backfill_te_benchmarks.py：纯函数单测（不触网不连库）。"""
from __future__ import annotations

import importlib.util
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, mod)
    spec.loader.exec_module(mod)
    return mod


iqf = _load("index_quotes_free_te_backfill_test", "scripts/index_quotes_free.py")
btb = _load("backfill_te_benchmarks", "scripts/backfill_te_benchmarks.py")


START = date(2024, 12, 1)
END = date(2026, 12, 25)


def _bar(day: str, close: float, name: str | None = None) -> dict:
    bar = {"trade_date": date.fromisoformat(day), "close": close, "open": close, "high": close, "low": close, "volume": 100}
    if name is not None:
        bar["index_name"] = name
    return bar


def test_read_codes_dedupes_and_skips_comments(tmp_path):
    path = tmp_path / "codes.txt"
    path.write_text("# c\n000693\n\n 000698 \n000693\n#x\n", encoding="utf-8")
    assert btb.read_codes(str(path)) == ["000693", "000698"]


def test_is_block_error_classifies_waf_and_transport():
    assert btb.is_block_error(RuntimeError("SourceError: HTTPError: 403 Client Error: Forbidden"))
    assert btb.is_block_error(RuntimeError("427 Too Many Requests"))
    assert btb.is_block_error(RuntimeError("HTTP Error 502"))
    assert btb.is_block_error(TimeoutError("timed out"))
    assert not btb.is_block_error(RuntimeError("JSONDecodeError: unexpected char"))


def test_prepare_rows_filters_dedupes_sorts_and_computes_pct():
    bars = [
        _bar("2024-12-02", 100.0, "科创机械"),  # Mon
        _bar("2024-12-03", 110.0),               # Tue +10%
        _bar("2024-12-03", 121.0),               # duplicate date -> later wins
        _bar("2024-12-07", 130.0),               # Saturday -> dropped
        _bar("2024-11-29", 90.0),                # before start -> dropped
        _bar("2026-12-28", 140.0),               # after end -> dropped
        _bar("2024-12-04", 0.0),                 # non-positive -> dropped
        {"trade_date": "2024-12-05", "close": None},  # missing close -> dropped
    ]
    status, rows = btb.prepare_rows(
        "000693", bars, "科创机械", start=START, end=END, name_compatible=iqf.name_compatible
    )
    assert status == "ok"
    assert [r["trade_date"] for r in rows] == [date(2024, 12, 2), date(2024, 12, 3)]
    assert rows[0]["pct_change"] is None
    assert rows[0]["close"] == 100.0
    assert rows[1]["close"] == 121.0
    assert rows[1]["pct_change"] == pytest.approx(21.0)
    for row in rows:
        assert row["symbol"] == "000693"
        assert row["source"] == "csindex_perf"
        assert row["adjust"] == "bfq"
        assert row["category"] == "index"
        assert row["name"] == "科创机械"


def test_prepare_rows_rejects_name_collision():
    bars = [_bar("2024-12-02", 100.0, "中华半导体芯片全收益指数")]
    status, rows = btb.prepare_rows(
        "980001", bars, "湾创100指数(CNI)", start=START, end=END, name_compatible=iqf.name_compatible
    )
    assert status == "name_mismatch"
    assert rows == []


def test_prepare_rows_accepts_short_name_and_empty_bars():
    status, rows = btb.prepare_rows(
        "000688", [_bar("2024-12-02", 100.0, "上证科创板50成份指数")], "科创50",
        start=START, end=END, name_compatible=iqf.name_compatible,
    )
    assert status == "ok" and len(rows) == 1
    assert btb.prepare_rows("HSI", [], "恒生指数", start=START, end=END, name_compatible=iqf.name_compatible) == ("empty", [])


def test_parse_args_requires_a_source():
    with pytest.raises(SystemExit):
        btb.parse_args([])
    args = btb.parse_args(["--all-missing", "--apply"])
    assert args.all_missing and args.apply and args.start == date(2024, 12, 1) and args.end == date(2026, 12, 25)
    with pytest.raises(SystemExit):
        btb.parse_args(["--codes-file", "x", "--start", "2026-01-02", "--end", "2026-01-01"])
