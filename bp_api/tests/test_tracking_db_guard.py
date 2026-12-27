# -*- coding: utf-8 -*-
"""Safety tests for strict tracking DB target guards."""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "sync_tracking_error.py"
DDL = ROOT / "ddl" / "95_tracking_evidence.sql"


def _load_sync_module():
    if "pandas" not in sys.modules:
        try:
            import pandas  # noqa: F401
        except ModuleNotFoundError:
            sys.modules["pandas"] = types.ModuleType("pandas")
    spec = importlib.util.spec_from_file_location(
        "sync_tracking_error_under_test", SCRIPT
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def sync_module():
    return _load_sync_module()


class _FakeCursor:
    def __init__(self, db: str):
        self.db = db
        self.row = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        assert "current_database()" in sql
        self.row = (self.db,)

    def fetchone(self):
        return self.row


class _FakeConnection:
    def __init__(self, db: str):
        self.db = db
        self.closed = False

    def cursor(self):
        return _FakeCursor(self.db)

    def close(self):
        self.closed = True


@pytest.mark.parametrize("db", ["bp_next", "bp_next_x"])
def test_ensure_target_accepts_only_exact_allowed_databases(sync_module, db):
    assert sync_module.ensure_target(_FakeConnection(db)) == db


@pytest.mark.parametrize(
    "db",
    [
        "postgres",
        "template0",
        "template1",
        "bp_test",
        "bp_next ",
        "BP_NEXT",
        "bp_next_x2",
        "",
    ],
)
def test_ensure_target_rejects_everything_else(sync_module, db):
    with pytest.raises(RuntimeError) as exc_info:
        sync_module.ensure_target(_FakeConnection(db))
    assert str(exc_info.value) == (
        f"refusing to run on database={db}, target=bp_next/bp_next_x"
    )


@pytest.mark.parametrize("db", ["bp_next", "bp_next_x"])
def test_cli_reports_actual_target(monkeypatch, capsys, sync_module, db):
    conn = _FakeConnection(db)
    monkeypatch.setattr(sync_module, "connect_pg", lambda: conn)
    monkeypatch.setattr(sync_module, "run_sync", lambda *args, **kwargs: [])

    assert sync_module.main(["--as-of", "2024-01-02"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["target"] == db
    assert conn.closed is True


def test_cli_rejects_non_target_before_sync(monkeypatch, sync_module):
    conn = _FakeConnection("postgres")
    called = False

    def fail_run_sync(*args, **kwargs):
        nonlocal called
        called = True
        return []

    monkeypatch.setattr(sync_module, "connect_pg", lambda: conn)
    monkeypatch.setattr(sync_module, "run_sync", fail_run_sync)

    with pytest.raises(RuntimeError) as exc_info:
        sync_module.main([])

    assert str(exc_info.value) == (
        "refusing to run on database=postgres, target=bp_next/bp_next_x"
    )
    assert called is False
    assert conn.closed is True


def test_ddl_guard_allows_only_bp_next_and_bp_next_x():
    sql = DDL.read_text(encoding="utf-8")
    assert "current_database() NOT IN ('bp_next', 'bp_next_x')" in sql
    assert "current_database() NOT IN ('bp_next_x')" not in sql
