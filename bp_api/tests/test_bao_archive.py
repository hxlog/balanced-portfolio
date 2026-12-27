from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bp_ingest import bao_archive as core  # noqa: E402

_SCRIPT_PATH = REPO_ROOT / "scripts" / "sync_bao_archive.py"
_spec = importlib.util.spec_from_file_location("sync_bao_archive_test", _SCRIPT_PATH)
assert _spec is not None and _spec.loader is not None
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)


@pytest.fixture(autouse=True)
def _fast_rate_limit(monkeypatch):
    # Keep production default 1.0s in code, but make test stubs instantaneous.
    monkeypatch.setattr(core, "_sleep", lambda seconds: None)


class StubResult:
    def __init__(
        self,
        rows=(),
        *,
        fields=None,
        error_code="0",
        error_msg="",
        end_error_code=None,
        end_error_msg=None,
    ):
        self.fields = fields if fields is not None else ["date", "code", "close"]
        self.error_code = str(error_code)
        self.error_msg = error_msg
        self._rows = [list(row) for row in rows]
        self._index = 0
        self._ended = False
        self._end_error_code = (
            str(error_code) if end_error_code is None else str(end_error_code)
        )
        self._end_error_msg = (
            error_msg if end_error_msg is None else end_error_msg
        )

    def next(self):
        if self._index < len(self._rows):
            self._index += 1
            return True
        if not self._ended:
            self._ended = True
            self.error_code = self._end_error_code
            self.error_msg = self._end_error_msg
        return False

    def get_row_data(self):
        return self._rows[self._index - 1]


class StubSDK:
    def __init__(
        self,
        handler=None,
        *,
        login_code="0",
        login_msg="",
        logout_exc=None,
    ):
        self.handler = handler
        self.login_code = str(login_code)
        self.login_msg = login_msg
        self.logout_exc = logout_exc
        self.login_calls = []
        self.logout_calls = 0
        self.calls = []

    def login(self):
        self.login_calls.append(())
        return StubResult(
            [],
            fields=[],
            error_code=self.login_code,
            error_msg=self.login_msg,
        )

    def logout(self):
        self.logout_calls += 1
        if self.logout_exc is not None:
            raise self.logout_exc
        return StubResult([], fields=[])

    def __getattr__(self, name):
        if not name.startswith("query_"):
            raise AttributeError(name)

        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            if self.handler is None:
                return StubResult([], fields=["date", "code"])
            return self.handler(name, args, kwargs)

        return call


def _manifest(cache_dir):
    return json.loads((Path(cache_dir) / "manifest.json").read_text(encoding="utf-8"))


def _read_payload(cache_dir, entry):
    path = Path(cache_dir) / entry["file"]
    gz = path.read_bytes()
    payload = json.loads(gzip.decompress(gz).decode("utf-8"))
    return path, gz, payload


def test_stock_daily_skips_weekend_archives_no_data_and_resumes(tmp_path, capsys):
    def handler(name, args, kwargs):
        assert name == "query_daily_history_k_AStock"
        assert args == ()
        day = kwargs["date"]
        if day == "2026-12-25":
            return StubResult(
                [["2026-12-25", "sh.600000", "10.50"]],
                fields=["date", "code", "close"],
            )
        if day == "2026-12-28":
            return StubResult([], fields=["date", "code", "close"])
        raise AssertionError(f"unexpected date {day}")

    sdk = StubSDK(handler)
    args = [
        "--mode",
        "stock-daily",
        "--start",
        "2026-12-25",
        "--end",
        "2026-12-28",
        "--cache-dir",
        str(tmp_path),
        "--max-requests",
        "10",
    ]
    assert cli.main(args, sdk=sdk) == 0

    assert sdk.login_calls == [()]
    assert sdk.logout_calls == 1
    assert [call[2]["date"] for call in sdk.calls] == [
        "2026-12-25",
        "2026-12-28",
    ]

    document = _manifest(tmp_path)
    assert document["schema"] == 1
    entries = document["entries"]
    key_ok = "stock-daily:2026-12-25"
    key_empty = "stock-daily:2026-12-28"
    assert entries[key_ok]["status"] == "ok"
    assert entries[key_empty]["status"] == "no_data"

    _, gz, payload = _read_payload(tmp_path, entries[key_ok])
    assert payload["fields"] == ["date", "code", "close"]
    assert payload["rows"] == [["2026-12-25", "sh.600000", "10.50"]]
    assert payload["observed_at"].endswith("Z")
    observed = datetime.fromisoformat(
        payload["observed_at"].replace("Z", "+00:00")
    )
    assert observed.utcoffset().total_seconds() == 0
    assert entries[key_ok]["sha256"] == hashlib.sha256(gz).hexdigest()
    assert entries[key_ok]["bytes"] == len(gz)

    _, _, empty_payload = _read_payload(tmp_path, entries[key_empty])
    assert empty_payload["rows"] == []
    assert empty_payload["fields"] == ["date", "code", "close"]

    report = json.loads(capsys.readouterr().out)
    assert report["selected"] == 2
    assert report["succeeded"] == 1
    assert report["no_data"] == 1
    assert report["remaining"] == 0
    assert report["outstanding"] == 0

    # Resume: valid ok/no_data entries are skipped without login or API calls.
    sdk_resume = StubSDK(handler)
    assert cli.main(args, sdk=sdk_resume) == 0
    assert sdk_resume.calls == []
    assert sdk_resume.login_calls == []
    assert sdk_resume.logout_calls == 0
    resume_report = json.loads(capsys.readouterr().out)
    assert resume_report["skipped_cached"] == 2
    assert resume_report["attempted"] == 0


def test_corrupt_archive_checksum_and_payload_validation_refetch(tmp_path, capsys):
    def make_sdk():
        return StubSDK(
            lambda name, args, kwargs: StubResult(
                [["2026-12-25", "sh.600000", "9.90"]],
                fields=["date", "code", "close"],
            )
        )

    args = [
        "--mode",
        "stock-daily",
        "--start",
        "2026-12-25",
        "--end",
        "2026-12-25",
        "--cache-dir",
        str(tmp_path),
        "--max-requests",
        "5",
    ]
    assert cli.main(args, sdk=make_sdk()) == 0
    capsys.readouterr()

    key = "stock-daily:2026-12-25"
    manifest_path = tmp_path / "manifest.json"
    entry = _manifest(tmp_path)["entries"][key]
    target = tmp_path / entry["file"]

    # Checksum mismatch triggers refetch.
    target.write_bytes(b"corrupted")
    sdk2 = make_sdk()
    assert cli.main(args, sdk=sdk2) == 0
    assert len(sdk2.calls) == 1
    report2 = json.loads(capsys.readouterr().out)
    assert report2["skipped_cached"] == 0
    assert report2["succeeded"] == 1

    # Matching checksum is not enough: row_count/payload validation must match.
    document = _manifest(tmp_path)
    entry = document["entries"][key]
    bad_payload = {
        "observed_at": entry["observed_at"],
        "fields": entry["fields"],
        "rows": [],  # manifest expects one row
    }
    blob = json.dumps(
        bad_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    bad_gz = gzip.compress(blob, compresslevel=6, mtime=0)
    target = tmp_path / entry["file"]
    target.write_bytes(bad_gz)
    entry["bytes"] = len(bad_gz)
    entry["sha256"] = hashlib.sha256(bad_gz).hexdigest()
    manifest_path.write_text(
        json.dumps(document, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    sdk3 = make_sdk()
    assert cli.main(args, sdk=sdk3) == 0
    assert len(sdk3.calls) == 1
    report3 = json.loads(capsys.readouterr().out)
    assert report3["skipped_cached"] == 0
    assert report3["succeeded"] == 1


def test_history_universe_kind_and_factors_codes(tmp_path, capsys):
    universe = tmp_path / "universe.csv"
    universe.write_text(
        "kind,code,market,name\n"
        "stock,600000,SH,Pudong\n"
        "etf,510300,SH,300ETF\n"
        "stock,000001,SZ,PingAn\n"
        "etf,159915,SZ,ChiNextETF\n",
        encoding="utf-8",
    )

    def history_handler(name, args, kwargs):
        assert name == "query_history_k_data_plus"
        code = args[0]
        return StubResult(
            [["2026-12-25", code, "3.14"]],
            fields=["date", "code", "close"],
        )

    sdk = StubSDK(history_handler)
    rc = cli.main(
        [
            "--mode",
            "history",
            "--universe",
            str(universe),
            "--kind",
            "etf",
            "--start",
            "1990-01-01",
            "--end",
            "2026-12-25",
            "--cache-dir",
            str(tmp_path / "history_cache"),
            "--max-requests",
            "10",
        ],
        sdk=sdk,
    )
    assert rc == 0
    capsys.readouterr()

    assert [call[0] for call in sdk.calls] == [
        "query_history_k_data_plus",
        "query_history_k_data_plus",
    ]
    expected_codes = ["sh.510300", "sz.159915"]
    for call, expected_code in zip(sdk.calls, expected_codes):
        _, args, kwargs = call
        assert args == (expected_code, core.HISTORY_FIELDS)
        assert kwargs == {
            "start_date": "1990-01-01",
            "end_date": "2026-12-25",
            "frequency": "d",
            "adjustflag": "3",
        }

    history_doc = _manifest(tmp_path / "history_cache")
    assert (
        history_doc["entries"][
            "history:sh.510300:1990-01-01:2026-12-25"
        ]["status"]
        == "ok"
    )
    assert (
        history_doc["entries"][
            "history:sz.159915:1990-01-01:2026-12-25"
        ]["status"]
        == "ok"
    )

    def factor_handler(name, args, kwargs):
        assert name == "query_adjust_factor"
        return StubResult(
            [["2026-12-02", kwargs["code"], "1.0000"]],
            fields=["date", "code", "factor"],
        )

    sdk_factors = StubSDK(factor_handler)
    rc2 = cli.main(
        [
            "--mode",
            "factors",
            "--codes",
            "sh.510300,159915",
            "--start",
            "1990-01-01",
            "--end",
            "2026-12-25",
            "--cache-dir",
            str(tmp_path / "factors_cache"),
            "--max-requests",
            "10",
        ],
        sdk=sdk_factors,
    )
    assert rc2 == 0
    capsys.readouterr()

    assert [
        (call[0], call[1], call[2]) for call in sdk_factors.calls
    ] == [
        (
            "query_adjust_factor",
            (),
            {
                "code": "sh.510300",
                "start_date": "1990-01-01",
                "end_date": "2026-12-25",
            },
        ),
        (
            "query_adjust_factor",
            (),
            {
                "code": "sz.159915",
                "start_date": "1990-01-01",
                "end_date": "2026-12-25",
            },
        ),
    ]


@pytest.mark.parametrize(
    ("mode", "method"),
    [
        ("stock-daily", "query_daily_history_k_AStock"),
        ("etf-daily", "query_daily_history_k_ETF"),
        ("factors-daily", "query_daily_adjust_factor"),
    ],
)
def test_daily_modes_call_exact_sdk_method(tmp_path, mode, method):
    sdk = StubSDK(
        lambda name, args, kwargs: StubResult(
            [["2026-12-02", "ok"]], fields=["date", "value"]
        )
    )
    rc = cli.main(
        [
            "--mode",
            mode,
            "--start",
            "2026-12-02",
            "--end",
            "2026-12-02",
            "--cache-dir",
            str(tmp_path),
            "--max-requests",
            "5",
        ],
        sdk=sdk,
    )
    assert rc == 0
    assert len(sdk.calls) == 1
    assert sdk.calls[0][0] == method
    assert sdk.calls[0][1] == ()
    assert sdk.calls[0][2] == {"date": "2026-12-02"}


def test_trading_days_file_and_inline_text_filter_weekends(tmp_path):
    days_file = tmp_path / "days.txt"
    days_file.write_text(
        "# comment\n"
        "2026-12-03\n"
        "2026-12-02\n"
        "2026-12-02\n"
        "2026-12-05  # Saturday\n"
        "2026-12-01\n"
        "2026-12-08\n",
        encoding="utf-8",
    )
    sdk = StubSDK(
        lambda name, args, kwargs: StubResult(
            [["2026-12-02", "ok"]], fields=["date", "value"]
        )
    )
    rc = cli.main(
        [
            "--mode",
            "factors-daily",
            "--trading-days",
            str(days_file),
            "--start",
            "2026-12-02",
            "--end",
            "2026-12-08",
            "--cache-dir",
            str(tmp_path / "from_file"),
            "--max-requests",
            "10",
        ],
        sdk=sdk,
    )
    assert rc == 0
    assert [call[2]["date"] for call in sdk.calls] == [
        "2026-12-02",
        "2026-12-03",
        "2026-12-08",
    ]

    sdk_inline = StubSDK(
        lambda name, args, kwargs: StubResult(
            [["2026-12-02", "ok"]], fields=["date", "value"]
        )
    )
    rc2 = cli.main(
        [
            "--mode",
            "etf-daily",
            "--trading-days",
            "2026-12-02, 2026-12-03",
            "--cache-dir",
            str(tmp_path / "inline"),
            "--max-requests",
            "10",
        ],
        sdk=sdk_inline,
    )
    assert rc2 == 0
    assert [call[2]["date"] for call in sdk_inline.calls] == [
        "2026-12-02",
        "2026-12-03",
    ]


def test_max_requests_limits_session_and_resume_continues(tmp_path, capsys):
    def handler(name, args, kwargs):
        return StubResult(
            [[kwargs["date"], "sh.600000", "1.0"]],
            fields=["date", "code", "close"],
        )

    args = [
        "--mode",
        "stock-daily",
        "--start",
        "2026-12-21",
        "--end",
        "2026-12-24",
        "--cache-dir",
        str(tmp_path),
        "--max-requests",
        "2",
    ]
    sdk = StubSDK(handler)
    assert cli.main(args, sdk=sdk) == 0
    assert [call[2]["date"] for call in sdk.calls] == [
        "2026-12-21",
        "2026-12-22",
    ]
    assert sdk.login_calls == [()]
    assert sdk.logout_calls == 1
    report = json.loads(capsys.readouterr().out)
    assert report["attempted"] == 2
    assert report["succeeded"] == 2
    assert report["remaining"] == 2
    assert report["limit_reached"] is True
    assert report["stop_reason"] == "max_requests"

    sdk2 = StubSDK(handler)
    assert cli.main(args, sdk=sdk2) == 0
    assert [call[2]["date"] for call in sdk2.calls] == [
        "2026-12-23",
        "2026-12-24",
    ]
    report2 = json.loads(capsys.readouterr().out)
    assert report2["skipped_cached"] == 2
    assert report2["attempted"] == 2
    assert report2["succeeded"] == 2
    assert report2["remaining"] == 0
    assert report2["outstanding"] == 0
    assert len(_manifest(tmp_path)["entries"]) == 4


def test_end_remote_error_failures_circuit_and_logout_always(tmp_path, capsys):
    days = cli.list_weekdays(date(2026, 12, 21), date(2026, 12, 29))
    assert len(days) == 7
    sdk = StubSDK(
        lambda name, args, kwargs: StubResult(
            [["partial"]],
            fields=["x"],
            end_error_code="10002003",
            end_error_msg="upstream server error",
        )
    )
    rc = cli.main(
        [
            "--mode",
            "stock-daily",
            "--trading-days",
            " ".join(day.isoformat() for day in days),
            "--cache-dir",
            str(tmp_path),
            "--max-requests",
            "20",
        ],
        sdk=sdk,
    )
    # Partial rows are discarded when a remote error is reported after iteration.
    assert rc == 1
    assert len(sdk.calls) == 5
    assert sdk.login_calls == [()]
    assert sdk.logout_calls == 1
    report = json.loads(capsys.readouterr().out)
    assert report["failed"] == 5
    assert report["circuit_open"] is True
    assert report["circuit_reason"]
    assert report["remaining"] == 2
    assert report["outstanding"] == 7
    assert len(report["failures"]) == 5
    assert all(
        failure["error_code"] == "10002003" for failure in report["failures"]
    )
    entries = _manifest(tmp_path)["entries"]
    assert len(entries) == 5
    assert all(entry["status"] == "failure" for entry in entries.values())
    assert all(
        entry["error"]["code"] == "10002003" for entry in entries.values()
    )
    assert list(tmp_path.rglob("*.json.gz")) == []


def test_provider_denial_opens_circuit_immediately(tmp_path, capsys):
    days = cli.list_weekdays(date(2026, 12, 21), date(2026, 12, 23))
    sdk = StubSDK(
        lambda name, args, kwargs: StubResult(
            [],
            fields=["date"],
            error_code="10001004",
            error_msg="用户未登录",
        )
    )
    rc = cli.main(
        [
            "--mode",
            "etf-daily",
            "--trading-days",
            " ".join(day.isoformat() for day in days),
            "--cache-dir",
            str(tmp_path),
            "--max-requests",
            "10",
        ],
        sdk=sdk,
    )
    assert rc == 1
    assert len(sdk.calls) == 1
    assert sdk.logout_calls == 1
    report = json.loads(capsys.readouterr().out)
    assert report["failed"] == 1
    assert report["circuit_open"] is True
    assert report["circuit_reason"] == "provider_denial"
    assert report["remaining"] == 2
    assert report["failures"][0]["denial"] is True


def test_login_failure_reports_and_logs_out_when_attempted(tmp_path, capsys):
    sdk = StubSDK(
        lambda name, args, kwargs: StubResult([], fields=["date"]),
        login_code="10001002",
        login_msg="bad login",
    )
    rc = cli.main(
        [
            "--mode",
            "stock-daily",
            "--start",
            "2026-12-25",
            "--end",
            "2026-12-25",
            "--cache-dir",
            str(tmp_path),
            "--max-requests",
            "5",
        ],
        sdk=sdk,
    )
    assert rc == 1
    assert sdk.login_calls == [()]
    assert sdk.calls == []
    assert sdk.logout_calls == 1
    report = json.loads(capsys.readouterr().out)
    assert report["session_error"]["code"] == "10001002"
    assert report["attempted"] == 0
    assert report["remaining"] == 1
    assert report["outstanding"] == 1
    assert not (tmp_path / "manifest.json").exists()


def test_no_data_streak_opens_circuit_without_faking_rows(tmp_path, capsys):
    days = cli.list_weekdays(date(2026, 12, 1), date(2026, 12, 16))
    assert len(days) == 12
    sdk = StubSDK(
        lambda name, args, kwargs: StubResult([], fields=["date", "code"])
    )
    rc = cli.main(
        [
            "--mode",
            "stock-daily",
            "--trading-days",
            " ".join(day.isoformat() for day in days),
            "--cache-dir",
            str(tmp_path),
            "--max-requests",
            "20",
        ],
        sdk=sdk,
    )
    assert rc == 1
    assert len(sdk.calls) == core.MAX_CONSECUTIVE_NO_DATA == 10
    report = json.loads(capsys.readouterr().out)
    assert report["no_data"] == 10
    assert report["succeeded"] == 0
    assert report["circuit_open"] is True
    assert report["circuit_reason"] == "no_data_streak:10"
    assert report["remaining"] == 2
    assert report["outstanding"] == 2
    assert sdk.logout_calls == 1
    entries = _manifest(tmp_path)["entries"]
    assert len(entries) == 10
    assert all(entry["status"] == "no_data" for entry in entries.values())
    for entry in entries.values():
        _, _, payload = _read_payload(tmp_path, entry)
        assert payload["rows"] == []


def test_rate_limiter_enforces_one_second_minimum():
    clock = [0.0]
    sleeps = []

    def monotonic():
        return clock[0]

    def sleeper(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    limiter = core.RateLimiter(
        1.0, sleep=sleeper, monotonic=monotonic
    )
    limiter.wait()
    limiter.wait()
    limiter.wait()
    assert sleeps == [1.0, 1.0]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("sh.510300", "sh.510300"),
        ("SZ159915", "sz.159915"),
        ("600000.SH", "sh.600000"),
        ("000001", "sz.000001"),
        ("920001", "bj.920001"),
        ("430047", "bj.430047"),
    ],
)
def test_code_normalization(raw, expected):
    assert cli.normalize_code(raw) == expected
