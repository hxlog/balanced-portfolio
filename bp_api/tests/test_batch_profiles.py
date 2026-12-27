# -*- coding: utf-8 -*-
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from bp_ingest.fund_catalog import (
    CATALOG_URL,
    SOURCE_CATALOG,
    CacheStore,
    UnsafeDatabaseError,
    UpstreamProtocolError,
    UpstreamStop,
)

try:
    from scripts import batch_fund_profiles as batch
    from scripts import sync_fund_profiles as profiles
except ImportError:  # pragma: no cover
    import batch_fund_profiles as batch  # type: ignore
    import sync_fund_profiles as profiles  # type: ignore


def _catalog_js(codes: list[str]) -> bytes:
    rows = ",".join(
        json.dumps([code, "TEST", f"测试基金{code}", "混合型", ""], ensure_ascii=False)
        for code in codes
    )
    return f"var r = [{rows}];".encode("utf-8")


def _save_catalog(root: Path, codes: list[str]) -> None:
    store = CacheStore(root)
    store.save_response(
        SOURCE_CATALOG,
        None,
        CATALOG_URL,
        _catalog_js(codes),
        captured_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
    )


def _profile_html(code: str, *, include_manager: bool = True) -> bytes:
    manager = "张三" if include_manager else "--"
    rows = [
        ("基金全称", f"测试基金{code}有限公司", "基金简称", f"测试基金{code}"),
        ("基金代码", code, "基金类型", "混合型"),
        (
            "成立日期/规模",
            "2020年01月02日",
            "净资产规模",
            "1.5亿元（2024-03-31）",
        ),
        ("基金管理人", "测试基金管理有限公司", "基金经理人", manager),
        ("业绩比较基准", "沪深300指数收益率", "管理费率", "1.20%"),
        ("托管费率", "0.20%"),
    ]
    parts = ["<html><body><table>"]
    for row in rows:
        cells: list[str] = []
        for key, value in zip(row[0::2], row[1::2]):
            if not key:
                continue
            cells.append(f"<th>{key}</th><td>{value}</td>")
        parts.append("<tr>" + "".join(cells) + "</tr>")
    parts.append("</table></body></html>")
    return "".join(parts).encode("utf-8")


def _save_profile(
    root: Path, code: str, *, include_manager: bool = True, body: bytes | None = None
) -> None:
    cache = profiles.ProfileCache(root)
    raw = _profile_html(code, include_manager=include_manager) if body is None else body
    cache.save(code, raw, datetime(2024, 1, 2, tzinfo=timezone.utc))


def _run(argv: list[str]) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        code = batch.main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


class BatchFundProfilesTests(unittest.TestCase):
    def test_offline_fetch_only_uses_local_catalog_and_profile_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_root = root / "catalog-cache"
            profile_root = root / "profile-cache"
            _save_catalog(catalog_root, ["000001"])
            _save_profile(profile_root, "000001")

            with mock.patch.object(
                profiles, "make_http_client", side_effect=AssertionError("network forbidden")
            ):
                code, stdout, stderr = _run(
                    [
                        "--cache-dir",
                        str(profile_root),
                        "--catalog-cache-dir",
                        str(catalog_root),
                        "--offline",
                    ]
                )

            self.assertEqual(code, 0, stderr)
            summary = json.loads(stdout)
            self.assertTrue(summary["complete"])
            self.assertEqual(summary["mode"], "fetch-only")
            self.assertFalse(summary["database_applied"])
            self.assertEqual(summary["total"], 1)
            self.assertEqual(summary["processed"], 1)
            self.assertEqual(summary["fetched"], 0)
            self.assertEqual(summary["cache_hits"], 1)
            self.assertEqual(summary["applied"], 0)
            self.assertEqual(summary["failures"], {})
            self.assertEqual(summary["catalog"]["entries"], 1)

            cache = profiles.ProfileCache(profile_root)
            entry = cache.latest("000001")
            self.assertIsNotNone(entry)
            assert entry is not None
            self.assertTrue(entry.relpath.startswith("ods/fund_profiles/000001/"))
            self.assertTrue(entry.relpath.endswith(".html.gz"))

    def test_offline_skip_cached_skips_network_but_validates_cached_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _save_catalog(root, ["000001", "000002"])
            _save_profile(root, "000001")
            _save_profile(root, "000002")

            with mock.patch.object(
                profiles, "make_http_client", side_effect=AssertionError("network forbidden")
            ):
                code, stdout, stderr = _run(
                    [
                        "--cache-dir",
                        str(root),
                        "--catalog-cache-dir",
                        str(root),
                        "--offline",
                        "--skip-cached",
                    ]
                )

            self.assertEqual(code, 0, stderr)
            summary = json.loads(stdout)
            self.assertTrue(summary["complete"])
            self.assertEqual(summary["processed"], 2)
            self.assertEqual(summary["fetched"], 0)
            self.assertEqual(summary["cache_hits"], 2)
            self.assertEqual(summary["skipped_cached"], 2)

    def test_offline_apply_uses_write_functions_and_audit_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _save_catalog(root, ["000001"])
            _save_profile(root, "000001")

            calls: list[str] = []
            applied: list[tuple[object, object]] = []

            class FakeConn:
                def close(self) -> None:
                    calls.append("close")

            conn = FakeConn()

            def fake_connect():
                calls.append("connect")
                return conn

            def fake_ensure_writable(c):
                calls.append("ensure_writable_database")
                return "bp_next_test"

            def fake_ensure_schema(c):
                calls.append("ensure_schema")

            def fake_apply_profile(c, profile, meta):
                calls.append("apply_profile")
                applied.append((profile, meta))

            with (
                mock.patch.object(profiles, "connect_db", fake_connect),
                mock.patch.object(
                    profiles, "ensure_writable_database", fake_ensure_writable
                ),
                mock.patch.object(profiles, "ensure_schema", fake_ensure_schema),
                mock.patch.object(profiles, "apply_profile", fake_apply_profile),
                mock.patch.object(
                    profiles,
                    "make_http_client",
                    side_effect=AssertionError("network forbidden"),
                ),
            ):
                code, stdout, stderr = _run(
                    [
                        "--cache-dir",
                        str(root),
                        "--catalog-cache-dir",
                        str(root),
                        "--offline",
                        "--apply",
                    ]
                )

            self.assertEqual(code, 0, stderr)
            summary = json.loads(stdout)
            self.assertTrue(summary["complete"])
            self.assertEqual(summary["mode"], "apply")
            self.assertTrue(summary["offline"])
            self.assertEqual(summary["database"], "bp_next_test")
            self.assertTrue(summary["database_applied"])
            self.assertEqual(summary["cache_hits"], 1)
            self.assertEqual(summary["applied"], 1)
            self.assertEqual(
                calls[:4],
                [
                    "connect",
                    "ensure_writable_database",
                    "ensure_schema",
                    "apply_profile",
                ],
            )

            self.assertEqual(len(applied), 1)
            profile, meta = applied[0]
            self.assertEqual(profile.fund_code, "000001")
            self.assertEqual(profile.errors, ())
            self.assertEqual(meta.fund_code, "000001")
            self.assertTrue(meta.relpath.startswith("ods/fund_profiles/000001/"))

    def test_offline_missing_cache_fails_truthfully_with_bounded_detail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _save_catalog(root, ["000001"])

            with mock.patch.object(
                profiles, "make_http_client", side_effect=AssertionError("network forbidden")
            ):
                code, stdout, stderr = _run(
                    [
                        "--cache-dir",
                        str(root),
                        "--catalog-cache-dir",
                        str(root),
                        "--offline",
                    ]
                )

            self.assertEqual(code, 1, stderr)
            summary = json.loads(stdout)
            self.assertFalse(summary["complete"])
            self.assertEqual(summary["failed"], 1)
            self.assertEqual(summary["processed"], 1)
            self.assertEqual(summary["pending"], 0)
            self.assertEqual(summary["fetched"], 0)
            self.assertIn("000001", summary["failures"])
            detail = summary["failures"]["000001"]
            self.assertIn("offline", detail)
            self.assertLessEqual(len(detail), batch.MAX_ERROR_CHARS)

    def test_offline_apply_rejects_incomplete_profile_without_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _save_catalog(root, ["000001"])
            _save_profile(root, "000001", include_manager=False)

            apply_calls: list[object] = []
            schema_calls: list[object] = []

            class FakeConn:
                pass

            conn = FakeConn()

            with (
                mock.patch.object(profiles, "connect_db", lambda: conn),
                mock.patch.object(
                    profiles, "ensure_writable_database", lambda c: "bp_next_test"
                ),
                mock.patch.object(
                    profiles, "ensure_schema", lambda c: schema_calls.append(c)
                ),
                mock.patch.object(
                    profiles, "apply_profile", lambda c, p, m: apply_calls.append((p, m))
                ),
                mock.patch.object(
                    profiles,
                    "make_http_client",
                    side_effect=AssertionError("network forbidden"),
                ),
            ):
                code, stdout, stderr = _run(
                    [
                        "--cache-dir",
                        str(root),
                        "--catalog-cache-dir",
                        str(root),
                        "--offline",
                        "--apply",
                    ]
                )

            self.assertEqual(code, 1, stderr)
            summary = json.loads(stdout)
            self.assertFalse(summary["complete"])
            self.assertEqual(summary["applied"], 0)
            self.assertEqual(summary["failed"], 1)
            self.assertEqual(apply_calls, [])
            self.assertEqual(len(schema_calls), 1)
            self.assertGreaterEqual(summary["validation_error_count"], 1)
            self.assertEqual(summary["validation_failure_codes"], 1)
            self.assertIn("不完整", summary["failures"]["000001"])

    def test_unsafe_database_is_rejected_before_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _save_catalog(root, ["000001"])
            _save_profile(root, "000001")

            schema_calls: list[object] = []
            apply_calls: list[object] = []

            class FakeConn:
                pass

            conn = FakeConn()

            with (
                mock.patch.object(profiles, "connect_db", lambda: conn),
                mock.patch.object(
                    profiles,
                    "ensure_writable_database",
                    side_effect=UnsafeDatabaseError("拒绝写库：非 bp_next 库"),
                ),
                mock.patch.object(
                    profiles, "ensure_schema", lambda c: schema_calls.append(c)
                ),
                mock.patch.object(
                    profiles, "apply_profile", lambda c, p, m: apply_calls.append((p, m))
                ),
                mock.patch.object(
                    profiles,
                    "make_http_client",
                    side_effect=AssertionError("network forbidden"),
                ),
            ):
                code, stdout, stderr = _run(
                    [
                        "--cache-dir",
                        str(root),
                        "--catalog-cache-dir",
                        str(root),
                        "--offline",
                        "--apply",
                    ]
                )

            self.assertEqual(code, 2, stderr)
            summary = json.loads(stdout)
            self.assertFalse(summary["complete"])
            self.assertIsNone(summary["database"])
            self.assertFalse(summary["database_applied"])
            self.assertEqual(schema_calls, [])
            self.assertEqual(apply_calls, [])
            self.assertIn("UnsafeDatabaseError", summary["fatal_error"])

    def test_repeated_offline_failures_open_circuit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            threshold = batch.CIRCUIT_FAILURE_THRESHOLD
            codes = [f"{index:06d}" for index in range(1, threshold + 2)]
            _save_catalog(root, codes)

            with mock.patch.object(
                profiles, "make_http_client", side_effect=AssertionError("network forbidden")
            ):
                code, stdout, stderr = _run(
                    [
                        "--cache-dir",
                        str(root),
                        "--catalog-cache-dir",
                        str(root),
                        "--offline",
                    ]
                )

            self.assertEqual(code, 2, stderr)
            summary = json.loads(stdout)
            self.assertTrue(summary["circuit_open"])
            self.assertTrue(summary["stopped"])
            self.assertFalse(summary["complete"])
            self.assertEqual(summary["processed"], threshold)
            self.assertEqual(summary["pending"], 1)
            self.assertEqual(summary["failed"], threshold)
            self.assertEqual(len(summary["failures"]), threshold)
            for detail in summary["failures"].values():
                self.assertLessEqual(len(detail), batch.MAX_ERROR_CHARS)

    def test_progress_message_and_stop_detection(self) -> None:
        message = batch._progress_message(
            50,
            31000,
            fetched=1,
            cache_hits=2,
            skipped_cached=3,
            applied=4,
            failed=5,
            validation_error_count=6,
        )
        self.assertIn("utc=", message)
        self.assertIn("processed=50/31000", message)
        self.assertIn("fetched=1", message)
        self.assertIn("failed=5", message)

        self.assertIsNotNone(
            batch._immediate_stop_reason(
                UpstreamProtocolError("HTTP 401: https://fundf10.eastmoney.com/jbgk_000001.html")
            )
        )
        self.assertIsNotNone(
            batch._immediate_stop_reason(
                UpstreamStop(
                    "http_429",
                    "HTTP 429 Retry-After 过长",
                    retry_after=3600,
                    status=429,
                )
            )
        )
        self.assertIsNone(batch._immediate_stop_reason(ValueError("ordinary failure")))
        self.assertLessEqual(len(batch._error_text("x" * 1000)), batch.MAX_ERROR_CHARS)


if __name__ == "__main__":
    unittest.main()
