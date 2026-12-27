from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "copy_market_database.py"

_module_spec = importlib.util.spec_from_file_location(
    "copy_market_database_window_test",
    SCRIPT,
)
assert _module_spec is not None and _module_spec.loader is not None
copy_db = importlib.util.module_from_spec(_module_spec)
sys.modules[_module_spec.name] = copy_db
_module_spec.loader.exec_module(copy_db)


class WindowDispatchTests(unittest.TestCase):
    def test_all_large_table_specs_use_windowed_copy(self):
        tables = tuple(copy_db.LARGE_TABLE_SPECS)
        self.assertEqual(len(tables), 7)

        for table in tables:
            with self.subTest(table=table):
                source_conn = mock.Mock()
                target_conn = mock.Mock()
                calls = {"windowed": [], "streamed": []}

                def connect_database(name):
                    if name == "postgres":
                        return source_conn
                    return target_conn

                def read_server_identity(conn, expected_database):
                    return copy_db.ServerIdentity("sys", expected_database)

                def list_public_tables(conn, *, bp_only):
                    return (table,)

                def introspect_columns(conn, table_name):
                    spec = copy_db.LARGE_TABLE_SPECS[table_name]
                    time_type = (
                        "date"
                        if spec.time_column == "trade_date"
                        else "timestamptz"
                    )
                    return (
                        copy_db.ColumnInfo(
                            spec.time_column,
                            "pg_catalog",
                            time_type,
                            -1,
                            False,
                            "",
                            False,
                            False,
                        ),
                        copy_db.ColumnInfo(
                            "volume",
                            "pg_catalog",
                            "numeric",
                            -1,
                            False,
                            "",
                            True,
                            False,
                        ),
                    )

                def table_is_hypertable(conn, table_name):
                    return conn is target_conn

                def read_all_progress(conn):
                    return {
                        table: copy_db.ProgressRow(
                            table_name=table,
                            status="pending",
                            copied_rows=0,
                        )
                    }

                def copy_large_windowed(*args, **kwargs):
                    calls["windowed"].append(args[2])

                def copy_large_streamed(*args, **kwargs):
                    calls["streamed"].append(args[2])

                args = copy_db.build_parser().parse_args(
                    [
                        "--source",
                        "postgres",
                        "--target",
                        "bp_next",
                        "--apply",
                        "--tables",
                        table,
                        "--data-dir",
                        "/tmp",
                    ]
                )

                with (
                    mock.patch.object(
                        copy_db,
                        "connect_database",
                        side_effect=connect_database,
                    ),
                    mock.patch.object(copy_db, "configure_source"),
                    mock.patch.object(copy_db, "configure_target"),
                    mock.patch.object(
                        copy_db,
                        "read_server_identity",
                        side_effect=read_server_identity,
                    ),
                    mock.patch.object(
                        copy_db,
                        "list_public_tables",
                        side_effect=list_public_tables,
                    ),
                    mock.patch.object(
                        copy_db,
                        "introspect_columns",
                        side_effect=introspect_columns,
                    ),
                    mock.patch.object(
                        copy_db,
                        "table_sequences",
                        return_value={},
                    ),
                    mock.patch.object(
                        copy_db,
                        "find_fk_edges",
                        return_value=(),
                    ),
                    mock.patch.object(
                        copy_db,
                        "list_nonempty_public_tables",
                        return_value=(),
                    ),
                    mock.patch.object(
                        copy_db,
                        "read_receipt",
                        return_value=None,
                    ),
                    mock.patch.object(
                        copy_db,
                        "table_is_hypertable",
                        side_effect=table_is_hypertable,
                    ),
                    mock.patch.object(copy_db, "check_free_space"),
                    mock.patch.object(copy_db, "create_metadata"),
                    mock.patch.object(
                        copy_db,
                        "read_all_progress",
                        side_effect=read_all_progress,
                    ),
                    mock.patch.object(copy_db, "retry_pending_compression"),
                    mock.patch.object(
                        copy_db,
                        "copy_large_windowed",
                        side_effect=copy_large_windowed,
                    ),
                    mock.patch.object(
                        copy_db,
                        "copy_large_streamed",
                        side_effect=copy_large_streamed,
                    ),
                    mock.patch.object(copy_db, "mark_receipt_complete"),
                ):
                    result = copy_db.run(args)

                self.assertEqual(result, 0)
                self.assertEqual(calls["windowed"], [table])
                self.assertEqual(calls["streamed"], [])


if __name__ == "__main__":
    unittest.main()
