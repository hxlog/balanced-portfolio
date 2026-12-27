from __future__ import annotations

import importlib.util
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "copy_market_database.py"

_module_spec = importlib.util.spec_from_file_location(
    "copy_market_database",
    SCRIPT,
)
assert _module_spec is not None and _module_spec.loader is not None
copy_db = importlib.util.module_from_spec(_module_spec)
sys.modules[_module_spec.name] = copy_db
_module_spec.loader.exec_module(copy_db)


def make_column(
    name: str,
    type_name: str = "int8",
    *,
    generated: bool = False,
    identity: str = "",
    nullable: bool = False,
    has_default: bool = False,
):
    return copy_db.ColumnInfo(
        name=name,
        type_schema="pg_catalog",
        type_name=type_name,
        type_mod=-1,
        generated=generated,
        identity=identity,
        nullable=nullable,
        has_default=has_default,
    )


class GuardTests(unittest.TestCase):
    def test_target_name_guard(self):
        self.assertEqual(copy_db.validate_target_name("bp_next"), "bp_next")
        self.assertEqual(
            copy_db.validate_target_name("bp_next_reh1"),
            "bp_next_reh1",
        )
        for bad in (
            "postgres",
            "bp_next_bad-name",
            "bp_next_",
            "bp_next_a_b",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(copy_db.MigrationError):
                    copy_db.validate_target_name(bad)

    def test_source_and_endpoint_guard(self):
        self.assertEqual(
            copy_db.validate_endpoints("postgres", "bp_next"),
            ("postgres", "bp_next"),
        )
        with self.assertRaises(copy_db.MigrationError):
            copy_db.validate_source_name("bp_next")
        with self.assertRaises(copy_db.MigrationError):
            copy_db.validate_endpoints("postgres", "postgres")

    def test_server_identity_guard(self):
        left = copy_db.ServerIdentity("abc", "postgres")
        right = copy_db.ServerIdentity("abc", "bp_next")
        copy_db.ensure_same_cluster(left, right)
        with self.assertRaises(copy_db.MigrationError):
            copy_db.ensure_same_cluster(
                left,
                copy_db.ServerIdentity("different", "bp_next"),
            )

    def test_nonempty_target_without_receipt_is_refused(self):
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
        action = copy_db.evaluate_target_guard(
            nonempty_tables=(),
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
        self.assertEqual(action, "initialize")

    def test_matching_receipt_allows_resume_only_with_data(self):
        receipt = copy_db.Receipt(
            schema_version=copy_db.METADATA_SCHEMA_VERSION,
            manifest_version=copy_db.MANIFEST_VERSION,
            manifest_sha256="sha",
            manifest_json="{}",
            source_database="postgres",
            target_database="bp_next",
            source_system_identifier="sys",
            target_system_identifier="sys",
            tool_version="1",
            completed_at=None,
        )
        progress = {
            "bp_a": copy_db.ProgressRow(
                table_name="bp_a",
                status="copying",
                copied_rows=10,
                resume_at="2000-01-03",
            )
        }
        action = copy_db.evaluate_target_guard(
            nonempty_tables=("bp_a",),
            receipt=receipt,
            expected_manifest_sha="sha",
            expected_manifest_json="{}",
            source_database="postgres",
            target_database="bp_next",
            source_system_identifier="sys",
            target_system_identifier="sys",
            expected_tables=("bp_a",),
            progress=progress,
        )
        self.assertEqual(action, "resume")

        with self.assertRaises(copy_db.UnsafeTargetError):
            copy_db.evaluate_target_guard(
                nonempty_tables=(),
                receipt=receipt,
                expected_manifest_sha="sha",
                expected_manifest_json="{}",
                source_database="postgres",
                target_database="bp_next",
                source_system_identifier="sys",
                target_system_identifier="sys",
                expected_tables=("bp_a",),
                progress=progress,
            )

        with self.assertRaises(copy_db.UnsafeTargetError):
            copy_db.evaluate_target_guard(
                nonempty_tables=("bp_other",),
                receipt=receipt,
                expected_manifest_sha="sha",
                expected_manifest_json="{}",
                source_database="postgres",
                target_database="bp_next",
                source_system_identifier="sys",
                target_system_identifier="sys",
                expected_tables=("bp_a",),
                progress=progress,
            )

    def test_csv_names_are_checked(self):
        self.assertEqual(
            copy_db.parse_csv_names("bp_a, bp_b,bp_a", "--tables"),
            ("bp_a", "bp_b"),
        )
        for bad in ("public.bp_a", "bp_a,", "other"):
            with self.subTest(bad=bad):
                with self.assertRaises(copy_db.MigrationError):
                    copy_db.parse_csv_names(bad, "--tables")

        with self.assertRaises(copy_db.MigrationError):
            copy_db.select_tables(
                ("bp_a", "bp_b"),
                ("bp_missing",),
                (),
            )
        with self.assertRaises(copy_db.MigrationError):
            copy_db.select_tables(
                ("bp_a",),
                (),
                ("bp_a",),
            )

    def test_free_space_guard(self):
        copy_db.check_free_space(
            "/data",
            5,
            system_name="Linux",
            usage_fn=lambda _: SimpleNamespace(free=6 * 1024**3),
        )
        with self.assertRaises(copy_db.MigrationError):
            copy_db.check_free_space(
                "/data",
                5,
                system_name="Linux",
                usage_fn=lambda _: SimpleNamespace(free=4 * 1024**3),
            )
        copy_db.check_free_space(
            None,
            5,
            system_name="Darwin",
            usage_fn=lambda _: SimpleNamespace(free=0),
        )
        with self.assertRaises(copy_db.MigrationError):
            copy_db.validate_min_free_gib(4.9)


class OrderingAndSchemaTests(unittest.TestCase):
    def test_epoch_alignment_date_and_timestamp(self):
        base_date = copy_db.TIMESCALE_EPOCH_DATE
        start, end = copy_db.align_time(
            base_date + timedelta(days=180),
            180,
        )
        self.assertEqual(start, base_date + timedelta(days=180))
        self.assertEqual(end, base_date + timedelta(days=360))

        before = copy_db.align_time(base_date - timedelta(days=1), 30)
        self.assertEqual(before[0], base_date - timedelta(days=30))
        self.assertEqual(before[1], base_date)

        base_dt = copy_db.TIMESCALE_EPOCH_DT
        start_dt, end_dt = copy_db.align_time(
            base_dt + timedelta(days=31, seconds=12),
            30,
        )
        self.assertEqual(start_dt, base_dt + timedelta(days=30))
        self.assertEqual(end_dt, base_dt + timedelta(days=60))

        naive_start, _ = copy_db.align_time(
            copy_db.TIMESCALE_EPOCH_NAIVE + timedelta(seconds=1),
            30,
        )
        self.assertEqual(naive_start, copy_db.TIMESCALE_EPOCH_NAIVE)

    def test_resume_boundary_roundtrip(self):
        value = copy_db.TIMESCALE_EPOCH_DT + timedelta(days=365)
        text = copy_db.format_time_value(value, "timestamptz")
        parsed = copy_db.parse_time_value(text, "timestamptz")
        self.assertEqual(parsed, value)

        day = date(2024, 1, 1)
        self.assertEqual(
            copy_db.parse_time_value(
                copy_db.format_time_value(day, "date"),
                "date",
            ),
            day,
        )

        naive = datetime(2024, 1, 1, 0, 0, 0)
        self.assertEqual(
            copy_db.parse_time_value(
                copy_db.format_time_value(naive, "timestamp"),
                "timestamp",
            ),
            naive,
        )

    def test_topological_order_and_cycles(self):
        order = copy_db.topological_order(
            ("bp_large", "bp_child", "bp_parent"),
            (("bp_parent", "bp_child"),),
            ("bp_large",),
        )
        self.assertLess(order.index("bp_parent"), order.index("bp_child"))
        self.assertLess(order.index("bp_child"), order.index("bp_large"))

        with self.assertRaises(copy_db.MigrationError):
            copy_db.topological_order(
                ("bp_a", "bp_b"),
                (("bp_a", "bp_b"), ("bp_b", "bp_a")),
                (),
            )
        with self.assertRaises(copy_db.MigrationError):
            copy_db.topological_order(
                ("bp_a",),
                (("bp_a", "bp_a"),),
                (),
            )

    def test_generated_columns_and_type_checks(self):
        source = (
            make_column("id", identity="a"),
            make_column("value", "text", nullable=True),
            make_column("calc", "numeric", generated=True),
        )
        target = (
            make_column("id", identity="a"),
            make_column("value", "text", nullable=True),
            make_column("calc", "numeric", generated=True),
            make_column("new_col", "text", has_default=True),
        )
        info = copy_db.build_table_info("bp_sample", source, target)
        self.assertEqual(info.column_names, ("id", "value"))

        bad_type = (
            make_column("id", identity="a"),
            make_column("value", "varchar", nullable=True),
            make_column("calc", "numeric", generated=True),
            make_column("new_col", "text", has_default=True),
        )
        with self.assertRaises(copy_db.MigrationError):
            copy_db.build_table_info("bp_sample", source, bad_type)

        bad_default = (
            make_column("id", identity="a"),
            make_column("value", "text", nullable=True),
            make_column("calc", "numeric", generated=True),
            make_column("new_col", "text"),
        )
        with self.assertRaises(copy_db.MigrationError):
            copy_db.build_table_info("bp_sample", source, bad_default)

        bad_generated = (
            make_column("id", identity="a"),
            make_column("value", "text", nullable=True),
            make_column("calc", "numeric"),
            make_column("new_col", "text", has_default=True),
        )
        with self.assertRaises(copy_db.MigrationError):
            copy_db.build_table_info("bp_sample", source, bad_generated)


class CopyIntegrityTests(unittest.TestCase):
    def test_binary_pump_is_exact_and_bounded(self):
        class Source:
            def __iter__(self):
                return iter((b"abc", b"def", b"123456789"))

        class Target:
            def __init__(self):
                self.writes = []

            def write(self, block):
                self.writes.append(bytes(block))

        target = Target()
        total = copy_db.pump_binary_copy(
            Source(),
            target,
            coalesce_bytes=8,
        )
        self.assertEqual(total, 15)
        self.assertEqual(b"".join(target.writes), b"abcdef123456789")
        self.assertEqual(len(target.writes), 2)
        self.assertLessEqual(len(target.writes[0]), 8)
        self.assertEqual(len(target.writes[1]), 9)


if __name__ == "__main__":
    unittest.main()
