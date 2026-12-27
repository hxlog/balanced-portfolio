from __future__ import annotations

import importlib.util
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "copy_market_database.py"

_module_spec = importlib.util.spec_from_file_location(
    "copy_market_database_ts_epoch",
    SCRIPT,
)
assert _module_spec is not None and _module_spec.loader is not None
copy_db = importlib.util.module_from_spec(_module_spec)
sys.modules[_module_spec.name] = copy_db
_module_spec.loader.exec_module(copy_db)

UTC = timezone.utc


class TimescaleEpochTests(unittest.TestCase):
    def test_observed_trade_date_in_365_day_window(self):
        trade_date = date(2017, 1, 3)
        start, end = copy_db.align_time(trade_date, 365)
        self.assertEqual(start, date(2016, 12, 20))
        self.assertEqual(end, date(2017, 12, 20))
        self.assertLessEqual(start, trade_date)
        self.assertLess(trade_date, end)

    def test_timezone_aware_365_day_window(self):
        value = datetime(
            2017,
            1,
            3,
            12,
            0,
            tzinfo=timezone(timedelta(hours=8)),
        )
        start, end = copy_db.align_time(value, 365)
        self.assertEqual(start, datetime(2016, 12, 20, tzinfo=UTC))
        self.assertEqual(end, datetime(2017, 12, 20, tzinfo=UTC))

    def test_180_day_window_across_leap_day(self):
        trade_date = date(2024, 2, 29)
        start, end = copy_db.align_time(trade_date, 180)
        self.assertEqual(start, date(2023, 9, 20))
        self.assertEqual(end, date(2024, 3, 18))
        self.assertLessEqual(start, trade_date)
        self.assertLess(trade_date, end)


if __name__ == "__main__":
    unittest.main()
