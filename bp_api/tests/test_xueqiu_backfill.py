"""scripts/xueqiu_quote_backfill.py：按日期补缺模式（纯 mock，不触网）。"""
from __future__ import annotations

import importlib.util
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "xueqiu_quote_backfill", ROOT / "scripts" / "xueqiu_quote_backfill.py"
)
xq = importlib.util.module_from_spec(_SPEC)
sys.modules["xueqiu_quote_backfill"] = xq
_SPEC.loader.exec_module(xq)  # type: ignore[union-attr]


def test_parse_args_date_mode() -> None:
    args = xq.parse_args(["--date", "2026-12-25"])
    assert args.date == "2026-12-25"
    assert xq.parse_args([]).date is None
    assert xq.parse_args(["--symbols-file", "/tmp/x.txt"]).symbols_file == "/tmp/x.txt"


def test_load_symbols_file_dedupes_and_strips(tmp_path: Path) -> None:
    path = tmp_path / "syms.txt"
    path.write_text("000300\n 930604 \n000300\n\n", encoding="utf-8")
    assert xq.load_symbols_file(str(path)) == ["000300", "930604"]


def test_filter_target_keeps_only_requested_date() -> None:
    rows = [
        xq.QuoteRow(trade_date=date(2026, 12, 24), symbol="930641", source="cn_index_xueqiu",
                    category="index", name="930641", open=1, high=2, low=0.5, close=1.5,
                    volume=10, amount=None, turnover_rate=None, pct_change=None, adjust="bfq"),
        xq.QuoteRow(trade_date=date(2026, 12, 25), symbol="930641", source="cn_index_xueqiu",
                    category="index", name="930641", open=1, high=2, low=0.5, close=1.6,
                    volume=10, amount=None, turnover_rate=None, pct_change=None, adjust="bfq"),
    ]
    kept = xq.filter_target(rows, date(2026, 12, 25))
    assert [r.trade_date for r in kept] == [date(2026, 12, 25)]
    assert xq.filter_target(rows, None) == rows


def test_missing_on_date_sql_targets_tracked_without_quote() -> None:
    class _Cur:
        def __init__(self):
            self.sql = ""
            self.params = None

        def execute(self, sql, params=None):
            self.sql, self.params = sql, params

        def fetchall(self):
            return [("930641", "中证中药"), ("H30533", "")]

    cur = _Cur()
    pairs = xq.missing_on_date(cur, date(2026, 12, 25))
    assert pairs == [("930641", "中证中药"), ("H30533", "")]
    assert "bp_index_master" in cur.sql and "NOT EXISTS" in cur.sql
    assert "is_tracked = TRUE" in cur.sql and cur.params == (date(2026, 12, 25),)


def test_to_rows_drops_weekend_rows() -> None:
    from datetime import datetime, timezone

    # 2026-12-20 是周日（CN tz）：即便时间戳落在周日也丢弃
    ts_sun = int(datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc).timestamp() * 1000)
    ts_mon = int(datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc).timestamp() * 1000)
    rows = xq.to_rows("930641", [
        {"timestamp": ts_sun, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1, "percent": 0},
        {"timestamp": ts_mon, "open": 1, "high": 1, "low": 1, "close": 2, "volume": 1, "percent": 0},
    ])
    assert [r.trade_date for r in rows] == [date(2026, 12, 21)]


def test_date_is_confirmed_rejects_future_and_before_close() -> None:
    from datetime import datetime, timedelta, timezone

    cn = timezone(timedelta(hours=8))
    day = date(2026, 12, 25)
    assert xq.date_is_confirmed(day, datetime(2026, 12, 25, 15, 0, tzinfo=cn)) is False
    assert xq.date_is_confirmed(day, datetime(2026, 12, 25, 15, 10, tzinfo=cn)) is True
    assert xq.date_is_confirmed(date(2026, 12, 26), datetime(2026, 12, 25, 16, 0, tzinfo=cn)) is False
    assert xq.date_is_confirmed(date(2026, 12, 24), datetime(2026, 12, 25, 9, 0, tzinfo=cn)) is True
