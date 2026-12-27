"""scripts/sync_yahoo_index_quotes.py：周末伪行过滤与无效 OHLC 归一（纯函数）。"""
from __future__ import annotations

import importlib.util
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "sync_yahoo_index_quotes", ROOT / "scripts" / "sync_yahoo_index_quotes.py"
)
yq = importlib.util.module_from_spec(_SPEC)
sys.modules["sync_yahoo_index_quotes"] = yq
_SPEC.loader.exec_module(yq)  # type: ignore[union-attr]


def test_normalize_drops_weekend_rows() -> None:
    rows = [
        (date(2026, 12, 25), 100.0, 99.0, 101.0, 98.0, None),
        (date(2026, 12, 26), 100.0, 99.0, 101.0, 98.0, None),  # Sat
        (date(2026, 12, 27), 100.0, 99.0, 101.0, 98.0, None),  # Sun
    ]
    out = yq.normalize_rows(rows)
    assert [r[0] for r in out] == [date(2026, 12, 25)]


def test_normalize_fixes_bad_ohlc() -> None:
    rows = [
        (date(2026, 12, 24), 4852.32, 0.0, None, 4800.0, None),   # open=0
        (date(2026, 12, 23), 10.0, 9.0, 8.0, 12.0, 100),         # high<close, low>close
    ]
    out = yq.normalize_rows(rows)
    d, c, o, h, l, _ = out[0]
    assert d == date(2026, 12, 24) and o == c and h >= c and l <= c
    d2, c2, o2, h2, l2, _ = out[1]
    assert h2 >= max(o2, c2) and l2 <= min(o2, c2)
    assert yq.normalize_rows([(date(2026, 12, 24), 0.0, 1, 1, 1, None)]) == []
