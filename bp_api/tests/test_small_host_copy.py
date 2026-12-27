from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "copy_market_database.py"

_spec = importlib.util.spec_from_file_location(
    "copy_market_database_small_host",
    SCRIPT,
)
assert _spec is not None and _spec.loader is not None
copy_db = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = copy_db
_spec.loader.exec_module(copy_db)


class FakeCursor:
    def __init__(self, conn):
        self._conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, statement, params=None):
        self._conn.executed.append(statement)


class FakeConn:
    def __init__(self):
        self.executed = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


class LowRamSessionTests(unittest.TestCase):
    def test_source_and_target_session_budget(self):
        for configure in (copy_db.configure_source, copy_db.configure_target):
            with self.subTest(configure=configure.__name__):
                conn = FakeConn()
                configure(conn)
                statements = conn.executed
                self.assertIn("SET work_mem = '8MB'", statements)
                self.assertIn("SET maintenance_work_mem = '64MB'", statements)
                self.assertIn("SET temp_file_limit = '1024MB'", statements)
                self.assertNotIn("SET work_mem = '64MB'", statements)
                self.assertNotIn("SET maintenance_work_mem = '512MB'", statements)
                for setting in (
                    "max_parallel_workers",
                    "max_parallel_workers_per_gather",
                    "max_parallel_maintenance_workers",
                ):
                    self.assertIn(f"SET {setting} = 0", statements)
                self.assertFalse(
                    any("idle_in_transaction_session_timeout" in s for s in statements)
                )
                self.assertEqual((conn.commits, conn.rollbacks), (1, 0))

        source = FakeConn()
        copy_db.configure_source(source)
        self.assertIn("SET default_transaction_read_only = on", source.executed)

    def test_target_and_guard_refuse_same_or_unmarked_data(self):
        with self.assertRaises(copy_db.MigrationError):
            copy_db.validate_endpoints("postgres", "postgres")
        with self.assertRaises(copy_db.MigrationError):
            copy_db.validate_endpoints("bp_regular_rehearsal", "bp_regular_rehearsal")
        with self.assertRaises(copy_db.MigrationError):
            copy_db.validate_target_name("bp_regular_rehearsal")
        with self.assertRaises(copy_db.UnsafeTargetError):
            copy_db.evaluate_target_guard(
                nonempty_tables=("bp_a",),
                receipt=None,
                expected_manifest_sha="sha",
                expected_manifest_json="{}",
                source_database="postgres",
                target_database="bp_next",
                source_system_identifier="sys",
                target_system_identifier="sys",
                expected_tables=("bp_a",),
                progress={},
            )

    def test_target_read_only_is_set_for_dry_run(self):
        conn = FakeConn()
        copy_db.set_target_read_only(conn)
        self.assertIn("SET default_transaction_read_only = on", conn.executed)

    def test_dry_run_stops_before_copy_without_source_writes(self):
        source_conn = FakeConn()
        target_conn = FakeConn()
        column = copy_db.ColumnInfo(
            name="id",
            type_schema="pg_catalog",
            type_name="int8",
            type_mod=-1,
            generated=False,
            identity="a",
            nullable=False,
            has_default=False,
        )
        args = SimpleNamespace(
            source="postgres",
            target="bp_next",
            apply=False,
            verify=False,
            verify_only=False,
            min_free_gib=5.0,
            data_dir=None,
            tables=None,
            exclude=None,
        )
        with mock.patch.multiple(
            copy_db,
            connect_database=mock.Mock(side_effect=(source_conn, target_conn)),
            read_server_identity=mock.Mock(
                side_effect=(
                    copy_db.ServerIdentity("sys", "postgres"),
                    copy_db.ServerIdentity("sys", "bp_next"),
                )
            ),
            list_public_tables=mock.Mock(side_effect=(("bp_a",), ("bp_a",))),
            introspect_columns=mock.Mock(return_value=(column,)),
            table_sequences=mock.Mock(return_value={}),
            find_fk_edges=mock.Mock(return_value=()),
            list_nonempty_public_tables=mock.Mock(return_value=()),
            read_receipt=mock.Mock(return_value=None),
            read_all_progress=mock.Mock(return_value={}),
            copy_small_table=mock.Mock(
                side_effect=AssertionError("copy in dry-run")
            ),
            copy_large_windowed=mock.Mock(
                side_effect=AssertionError("copy in dry-run")
            ),
            copy_large_streamed=mock.Mock(
                side_effect=AssertionError("copy in dry-run")
            ),
            create_metadata=mock.Mock(
                side_effect=AssertionError("write in dry-run")
            ),
            mark_receipt_complete=mock.Mock(
                side_effect=AssertionError("write in dry-run")
            ),
        ):
            self.assertEqual(copy_db.run(args), 0)

        self.assertTrue(source_conn.executed)
        self.assertTrue(all(s.startswith("SET ") for s in source_conn.executed))
        self.assertTrue(all(s.startswith("SET ") for s in target_conn.executed))
        self.assertIn("SET default_transaction_read_only = on", source_conn.executed)
        self.assertIn("SET default_transaction_read_only = on", target_conn.executed)
        self.assertTrue(source_conn.closed and target_conn.closed)


if __name__ == "__main__":
    unittest.main()
