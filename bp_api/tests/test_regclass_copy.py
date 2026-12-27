from __future__ import annotations

import importlib.util
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

MODULE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "copy_market_database.py"
_SPEC = importlib.util.spec_from_file_location("copy_market_database", MODULE_PATH)
assert _SPEC is not None and _SPEC.loader is not None
copy_market_database = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = copy_market_database
_SPEC.loader.exec_module(copy_market_database)


class _Cursor:
    def __init__(self, fetched=None):
        self.calls = []
        self.rowcount = 1
        self._fetched = list(fetched or [])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=None):
        self.calls.append((query, params))

    def fetchall(self):
        return self._fetched.pop(0) if self._fetched else []


class _Conn:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def commit(self):
        pass

    def rollback(self):
        pass


class _Identifier:
    contexts = []

    def __init__(self, *parts):
        self.parts = parts

    def as_string(self, conn):
        _Identifier.contexts.append(conn)
        return ".".join(f'"{part}"' for part in self.parts)


class TestRegclassCopy(unittest.TestCase):
    def setUp(self):
        _Identifier.contexts = []

    def test_setval_binds_regclass_identifier(self):
        cursor = _Cursor()
        conn = _Conn(cursor)
        binding = copy_market_database.SequenceBinding(
            "id", "public", "src_seq", "public", "dst_seq"
        )
        with patch.object(copy_market_database.sql, "Identifier", _Identifier):
            copy_market_database.apply_target_sequence_states(
                conn, ((binding, 42, True),)
            )
        query, params = cursor.calls[-1]
        self.assertEqual(query, "SELECT setval(%s::regclass, %s::bigint, %s)")
        self.assertEqual(params, ('"public"."dst_seq"', 42, True))
        self.assertIs(_Identifier.contexts[-1], conn)

    def test_compress_chunk_binds_regclass_identifier(self):
        cursor = _Cursor(
            fetched=[
                [
                    (
                        "_timescaledb_internal",
                        "_hyper_1_1_chunk",
                        False,
                        True,
                    )
                ]
            ]
        )
        conn = _Conn(cursor)
        spec = copy_market_database.LargeTableSpec("bp_t", "trade_date", 180)
        with patch.object(copy_market_database.sql, "Identifier", _Identifier):
            copy_market_database.compress_ready_for_range(
                conn,
                "bp_t",
                spec,
                "date",
                date(2024, 1, 1),
                date(2024, 7, 1),
                1,
                lambda: None,
            )
        query, params = cursor.calls[1]
        self.assertEqual(query, "SELECT compress_chunk(%s::regclass)")
        self.assertEqual(params, ('"_timescaledb_internal"."_hyper_1_1_chunk"',))
        self.assertIs(_Identifier.contexts[-1], conn)
