"""Baostock 0.9.4 raw archive provider (fetch-only, optional SDK).

The provider lazily imports `baostock`; install it separately when live fetching:

    pip install baostock==0.9.4

Each logical API response is archived as one gzip-compressed JSON document with
the SDK's original `fields` and `rows`, plus a UTC ISO observation timestamp.
"""

from __future__ import annotations

import gzip
import hashlib
import importlib
import json
import os
import re
import tempfile
import time
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

__all__ = [
    "ArchiveItem",
    "ArchiveStore",
    "ArchiveValidationError",
    "BAOSTOCK_VERSION",
    "BaostockArchive",
    "BaostockSession",
    "BaoArchiveError",
    "CircuitBreaker",
    "CircuitOpenError",
    "DEFAULT_MAX_REQUESTS",
    "DEFAULT_MIN_INTERVAL",
    "FetchPayload",
    "HISTORY_FIELDS",
    "ManifestError",
    "PayloadValidationError",
    "ProviderUnavailableError",
    "RateLimiter",
    "RemoteError",
    "RunReport",
    "collect_result",
    "load_baostock",
    "make_daily_item",
    "make_factor_item",
    "make_history_item",
    "run_archive",
]

BAOSTOCK_VERSION = "0.9.4"
HISTORY_FIELDS = (
    "date,code,open,high,low,close,preclose,volume,amount,adjustflag,tradestatus"
)
DEFAULT_MIN_INTERVAL = 1.0
DEFAULT_MAX_REQUESTS = 1000
MAX_ROWS_PER_QUERY = 2_000_000
MAX_CONSECUTIVE_FAILURES = 5
MAX_CONSECUTIVE_NO_DATA = 10
MAX_CONSECUTIVE_BAD = 12
MANIFEST_SCHEMA = 1

DAILY_API_METHODS: dict[str, str] = {
    "stock-daily": "query_daily_history_k_AStock",
    "etf-daily": "query_daily_history_k_ETF",
    "factors-daily": "query_daily_adjust_factor",
}

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_BAOSTOCK_CODE_RE = re.compile(r"^(sh|sz|bj)\.\d{6}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DENIAL_RE = re.compile(
    r"(denied|forbidden|unauthorized|permission|not\s+log(?:ged)?\s*in|"
    r"login\s+required|too\s+many|rate[\s_-]*limit|quota|blacklist|blocked|"
    r"access\s+restrict|forbid|拒绝|无权限|权限|未登录|未授权|禁止|受限|限制|"
    r"频繁|黑名单|封禁|登录失效|会话失效)",
    re.IGNORECASE,
)
_DENIAL_CODES = {"10001004"}  # user not logged in / session invalid


class BaoArchiveError(RuntimeError):
    """Base archive provider error."""


class ProviderUnavailableError(BaoArchiveError):
    """Baostock SDK or a required SDK method is unavailable."""


class ArchiveValidationError(BaoArchiveError):
    """Protocol, payload, manifest, or checksum validation failure."""


class PayloadValidationError(ArchiveValidationError):
    """Payload cannot be represented as the required raw JSON document."""


class ManifestError(ArchiveValidationError):
    """Archive manifest is missing required structure or is corrupt."""


class RemoteError(BaoArchiveError):
    """Remote Baostock error or SDK call failure."""

    def __init__(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        api: Optional[str] = None,
        denial: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = None if code is None else str(code)
        self.api = api
        self.denial = bool(denial)


class CircuitOpenError(BaoArchiveError):
    """Circuit breaker stopped the bounded session."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _monotonic() -> float:
    return time.monotonic()


def now_utc_iso() -> str:
    """Current UTC timestamp as an ISO-8601 string ending in Z."""

    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def validate_observed_at(value: Any) -> str:
    """Validate a UTC ISO timestamp and return it unchanged."""

    if not isinstance(value, str) or not value or value != value.strip():
        raise ArchiveValidationError("observed_at must be a UTC ISO string")
    if not (value.endswith("Z") or value.endswith("+00:00")):
        raise ArchiveValidationError("observed_at must be UTC (Z or +00:00)")
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ArchiveValidationError(f"observed_at is not valid ISO time: {value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ArchiveValidationError("observed_at must carry UTC offset")
    return value


def _coerce_date_str(value: Any, label: str) -> str:
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str):
        raise ArchiveValidationError(f"{label}: expected YYYY-MM-DD date")
    text = value.strip()
    if not _ISO_DATE_RE.fullmatch(text):
        raise ArchiveValidationError(f"{label}: expected YYYY-MM-DD, got {value!r}")
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ArchiveValidationError(f"{label}: invalid date {value!r}") from exc
    return parsed.isoformat()


def looks_like_denial(value: Any) -> bool:
    """Best-effort detection of provider denials or rate-limit refusals."""

    return bool(_DENIAL_RE.search(str(value or "")))


def _is_denial_error(code: Any, message: Any) -> bool:
    return str(code or "").strip() in _DENIAL_CODES or looks_like_denial(message)


def _get_value(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write bytes atomically using a file fsync and atomic rename."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=str(path.parent))
    tmp_path = Path(tmp)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(path))
        _fsync_dir(path.parent)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


class RateLimiter:
    """Enforces a minimum interval between logical API calls."""

    def __init__(
        self,
        min_interval: float = DEFAULT_MIN_INTERVAL,
        *,
        sleep: Optional[Callable[[float], None]] = None,
        monotonic: Optional[Callable[[], float]] = None,
    ) -> None:
        if min_interval < 0:
            raise ValueError("min_interval must be non-negative")
        self.min_interval = float(min_interval)
        self._sleep = sleep
        self._monotonic = monotonic
        self._next_allowed = 0.0

    def wait(self) -> None:
        monotonic = self._monotonic or _monotonic
        sleeper = self._sleep or _sleep
        now = monotonic()
        wait_for = self._next_allowed - now
        if wait_for > 0:
            sleeper(wait_for)
        called_at = monotonic()
        self._next_allowed = called_at + self.min_interval


class CircuitBreaker:
    """Stops a session after repeated bad responses or an explicit denial."""

    def __init__(
        self,
        *,
        max_consecutive_failures: int = MAX_CONSECUTIVE_FAILURES,
        max_consecutive_no_data: int = MAX_CONSECUTIVE_NO_DATA,
        max_consecutive_bad: int = MAX_CONSECUTIVE_BAD,
    ) -> None:
        if min(max_consecutive_failures, max_consecutive_no_data, max_consecutive_bad) <= 0:
            raise ValueError("circuit breaker thresholds must be positive")
        self.max_consecutive_failures = int(max_consecutive_failures)
        self.max_consecutive_no_data = int(max_consecutive_no_data)
        self.max_consecutive_bad = int(max_consecutive_bad)
        self.open = False
        self.reason: Optional[str] = None
        self._failures = 0
        self._no_data = 0
        self._bad = 0

    def _trip(self, reason: str) -> None:
        if not self.open:
            self.open = True
            self.reason = reason

    def record_success(self) -> None:
        self._failures = 0
        self._no_data = 0
        self._bad = 0

    def record_no_data(self) -> None:
        self._failures = 0
        self._no_data += 1
        self._bad += 1
        if self._no_data >= self.max_consecutive_no_data:
            self._trip(f"no_data_streak:{self._no_data}")
        elif self._bad >= self.max_consecutive_bad:
            self._trip(f"bad_response_streak:{self._bad}")

    def record_failure(self, *, denial: bool = False) -> None:
        self._failures += 1
        self._no_data = 0
        self._bad += 1
        if denial:
            self._trip("provider_denial")
        elif self._failures >= self.max_consecutive_failures:
            self._trip(f"failure_streak:{self._failures}")
        elif self._bad >= self.max_consecutive_bad:
            self._trip(f"bad_response_streak:{self._bad}")


@dataclass
class FetchPayload:
    fields: list[str]
    rows: list[list[Any]]
    observed_at: str

    @property
    def status(self) -> str:
        return "ok" if self.rows else "no_data"


@dataclass(frozen=True)
class ArchiveItem:
    key: str
    mode: str
    target: dict[str, str]
    filename: str

    @property
    def api_name(self) -> str:
        if self.mode in DAILY_API_METHODS:
            return DAILY_API_METHODS[self.mode]
        if self.mode == "history":
            return "query_history_k_data_plus"
        if self.mode == "factors":
            return "query_adjust_factor"
        raise ArchiveValidationError(f"unsupported archive mode: {self.mode!r}")


def make_daily_item(mode: str, day: str | date) -> ArchiveItem:
    if mode not in DAILY_API_METHODS:
        raise ArchiveValidationError(f"unsupported daily mode: {mode!r}")
    iso = _coerce_date_str(day, "date")
    folder = mode.replace("-", "_")
    return ArchiveItem(
        key=f"{mode}:{iso}",
        mode=mode,
        target={"date": iso},
        filename=f"data/{folder}/{iso}.json.gz",
    )


def _make_instrument_item(
    mode: str, code: str, start: str | date, end: str | date
) -> ArchiveItem:
    if mode not in ("history", "factors"):
        raise ArchiveValidationError(f"unsupported instrument mode: {mode!r}")
    normalized = str(code).strip().lower()
    if not _BAOSTOCK_CODE_RE.fullmatch(normalized):
        raise ArchiveValidationError(f"invalid Baostock code: {code!r}")
    start_iso = _coerce_date_str(start, "start")
    end_iso = _coerce_date_str(end, "end")
    if start_iso > end_iso:
        raise ArchiveValidationError("start date must not be after end date")
    return ArchiveItem(
        key=f"{mode}:{normalized}:{start_iso}:{end_iso}",
        mode=mode,
        target={"code": normalized, "start": start_iso, "end": end_iso},
        filename=f"data/{mode}/{normalized}_{start_iso}_{end_iso}.json.gz",
    )


def make_history_item(code: str, start: str | date, end: str | date) -> ArchiveItem:
    return _make_instrument_item("history", code, start, end)


def make_factor_item(code: str, start: str | date, end: str | date) -> ArchiveItem:
    return _make_instrument_item("factors", code, start, end)


def _read_result_error(rs: Any, api: str, *, phase: str) -> tuple[str, str]:
    raw_code = _get_value(rs, "error_code", None)
    raw_msg = _get_value(rs, "error_msg", "")
    message = "" if raw_msg is None else str(raw_msg)
    if raw_code is None:
        raise ArchiveValidationError(f"{api}: missing error_code ({phase})")
    code = str(raw_code).strip()
    if not code:
        raise ArchiveValidationError(f"{api}: empty error_code ({phase})")
    return code, message


def _check_result_ok(rs: Any, api: str, *, phase: str) -> None:
    code, message = _read_result_error(rs, api, phase=phase)
    if code != "0":
        raise RemoteError(
            f"{api}: SDK error_code={code}: {message or 'unknown error'} ({phase})",
            code=code,
            api=api,
            denial=_is_denial_error(code, message),
        )


def collect_result(
    rs: Any,
    *,
    api: str,
    max_rows: int = MAX_ROWS_PER_QUERY,
) -> FetchPayload:
    """Collect one SDK result without transforming field or row values."""

    if rs is None:
        raise RemoteError(f"{api}: SDK returned no result object", api=api)
    _check_result_ok(rs, api, phase="before iteration")

    raw_fields = _get_value(rs, "fields", None)
    if not isinstance(raw_fields, (list, tuple)):
        raise ArchiveValidationError(f"{api}: fields is missing or not a list")
    fields: list[str] = []
    for field_name in raw_fields:
        if not isinstance(field_name, str):
            raise ArchiveValidationError(f"{api}: fields contains a non-string value")
        fields.append(field_name)

    next_method = getattr(rs, "next", None)
    row_method = getattr(rs, "get_row_data", None)
    if not callable(next_method) or not callable(row_method):
        raise ArchiveValidationError(f"{api}: result lacks next()/get_row_data()")

    rows: list[list[Any]] = []
    while True:
        try:
            has_next = next_method()
        except Exception as exc:  # noqa: BLE001 - SDK/network boundary
            raise RemoteError(
                f"{api}: next() failed: {type(exc).__name__}: {exc}",
                api=api,
                denial=looks_like_denial(exc),
            ) from exc
        if not has_next:
            break
        if max_rows is not None and len(rows) >= max_rows:
            raise ArchiveValidationError(
                f"{api}: response exceeded {max_rows} rows"
            )
        try:
            raw_row = row_method()
        except Exception as exc:  # noqa: BLE001 - SDK/network boundary
            raise RemoteError(
                f"{api}: get_row_data() failed: {type(exc).__name__}: {exc}",
                api=api,
                denial=looks_like_denial(exc),
            ) from exc
        if not isinstance(raw_row, (list, tuple)):
            raise ArchiveValidationError(
                f"{api}: row {len(rows)} is not a list/tuple"
            )
        if len(raw_row) != len(fields):
            raise ArchiveValidationError(
                f"{api}: row {len(rows)} has {len(raw_row)} values, "
                f"expected {len(fields)}"
            )
        rows.append(list(raw_row))

    # Baostock may report a remote error only after iteration is exhausted.
    _check_result_ok(rs, api, phase="after iteration")
    return FetchPayload(fields=fields, rows=rows, observed_at=now_utc_iso())


def load_baostock() -> Any:
    """Import the optional baostock SDK lazily."""

    try:
        return importlib.import_module("baostock")
    except ImportError as exc:
        raise ProviderUnavailableError(
            "baostock SDK is not installed; install optional dependency "
            f"baostock=={BAOSTOCK_VERSION}"
        ) from exc


class BaostockSession:
    """One bounded Baostock login session with throttled logical API calls."""

    def __init__(
        self,
        sdk: Any = None,
        *,
        min_interval: float = DEFAULT_MIN_INTERVAL,
        limiter: Optional[RateLimiter] = None,
        max_rows: int = MAX_ROWS_PER_QUERY,
        sleep: Optional[Callable[[float], None]] = None,
        monotonic: Optional[Callable[[], float]] = None,
    ) -> None:
        self._sdk = sdk
        self._limiter = limiter or RateLimiter(
            min_interval, sleep=sleep, monotonic=monotonic
        )
        self._max_rows = int(max_rows)
        self._login_attempted = False
        self._logged_in = False
        self._closed = False

    @property
    def sdk(self) -> Any:
        return self._sdk

    def open(self) -> None:
        if self._logged_in:
            return
        if self._closed:
            raise BaoArchiveError("session is already closed")
        if self._sdk is None:
            self._sdk = load_baostock()
        login = getattr(self._sdk, "login", None)
        if not callable(login):
            raise ProviderUnavailableError("baostock SDK lacks login()")
        self._login_attempted = True
        try:
            rs = login()
        except Exception as exc:  # noqa: BLE001 - SDK/network boundary
            raise RemoteError(
                f"baostock login failed: {type(exc).__name__}: {exc}",
                api="login",
                denial=looks_like_denial(exc),
            ) from exc
        if rs is None:
            raise RemoteError("baostock login returned no result", api="login")
        raw_code = _get_value(rs, "error_code", None)
        message = str(_get_value(rs, "error_msg", "") or "")
        if raw_code is None:
            raise ArchiveValidationError("baostock login: missing error_code")
        code = str(raw_code).strip()
        if not code:
            raise ArchiveValidationError("baostock login: empty error_code")
        if code != "0":
            raise RemoteError(
                f"baostock login error_code={code}: {message or 'unknown error'}",
                code=code,
                api="login",
                denial=_is_denial_error(code, message),
            )
        self._logged_in = True

    def fetch(self, item: ArchiveItem) -> FetchPayload:
        if not self._logged_in:
            self.open()
        if self._closed:
            raise BaoArchiveError("session is already closed")
        api = item.api_name
        method = getattr(self._sdk, api, None)
        if not callable(method):
            raise ProviderUnavailableError(f"baostock SDK lacks {api}()")

        self._limiter.wait()
        try:
            if item.mode in DAILY_API_METHODS:
                rs = method(date=item.target["date"])
            elif item.mode == "history":
                rs = method(
                    item.target["code"],
                    HISTORY_FIELDS,
                    start_date=item.target["start"],
                    end_date=item.target["end"],
                    frequency="d",
                    adjustflag="3",
                )
            elif item.mode == "factors":
                rs = method(
                    code=item.target["code"],
                    start_date=item.target["start"],
                    end_date=item.target["end"],
                )
            else:
                raise ArchiveValidationError(f"unsupported mode: {item.mode!r}")
        except BaoArchiveError:
            raise
        except Exception as exc:  # noqa: BLE001 - SDK/network boundary
            raise RemoteError(
                f"{api}: SDK call failed: {type(exc).__name__}: {exc}",
                api=api,
                denial=looks_like_denial(exc),
            ) from exc
        return collect_result(rs, api=api, max_rows=self._max_rows)

    def close(self) -> Optional[str]:
        """Always attempt logout after login was attempted; return warning text."""

        if self._closed:
            return None
        self._closed = True
        self._logged_in = False
        warning: Optional[str] = None
        if self._login_attempted and self._sdk is not None:
            logout = getattr(self._sdk, "logout", None)
            if not callable(logout):
                warning = "baostock SDK lacks logout()"
            else:
                try:
                    logout()
                except Exception as exc:  # noqa: BLE001 - logout must not mask run
                    warning = (
                        f"baostock logout failed: {type(exc).__name__}: {exc}"
                    )
        return warning


def _normalize_payload(
    payload: FetchPayload,
) -> tuple[list[str], list[list[Any]], str]:
    if not isinstance(payload, FetchPayload):
        raise PayloadValidationError("payload must be FetchPayload")
    raw_fields = payload.fields
    if not isinstance(raw_fields, (list, tuple)):
        raise PayloadValidationError("payload fields must be a list")
    fields: list[str] = []
    for value in raw_fields:
        if not isinstance(value, str):
            raise PayloadValidationError("payload fields contains non-string value")
        fields.append(value)

    raw_rows = payload.rows
    if not isinstance(raw_rows, (list, tuple)):
        raise PayloadValidationError("payload rows must be a list")
    rows: list[list[Any]] = []
    for index, raw_row in enumerate(raw_rows):
        if not isinstance(raw_row, (list, tuple)):
            raise PayloadValidationError(f"payload row {index} is not a list")
        if len(raw_row) != len(fields):
            raise PayloadValidationError(
                f"payload row {index} has {len(raw_row)} values, expected {len(fields)}"
            )
        rows.append(list(raw_row))

    try:
        observed_at = validate_observed_at(payload.observed_at)
    except ArchiveValidationError as exc:
        raise PayloadValidationError(str(exc)) from exc
    return fields, rows, observed_at


def _encode_payload(
    fields: list[str], rows: list[list[Any]], observed_at: str
) -> bytes:
    document = {"fields": fields, "rows": rows, "observed_at": observed_at}
    try:
        blob = json.dumps(
            document,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise PayloadValidationError(f"payload is not JSON serializable: {exc}") from exc
    return gzip.compress(blob, compresslevel=6, mtime=0)


class ArchiveStore:
    """Resumable local gzip archive with an atomic checksummed manifest."""

    def __init__(self, cache_dir: str | Path) -> None:
        self.root = Path(cache_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.root / "manifest.json"
        self.entries: dict[str, dict[str, Any]] = self._load_manifest()

    def _load_manifest(self) -> dict[str, dict[str, Any]]:
        if not self.manifest_path.is_file():
            return {}
        try:
            raw = self.manifest_path.read_text(encoding="utf-8")
            document = json.loads(raw)
        except (OSError, ValueError) as exc:
            raise ManifestError(f"invalid archive manifest: {exc}") from exc
        if not isinstance(document, Mapping):
            raise ManifestError("archive manifest is not a JSON object")
        if document.get("schema") != MANIFEST_SCHEMA:
            raise ManifestError(
                f"unsupported archive manifest schema: {document.get('schema')!r}"
            )
        raw_entries = document.get("entries")
        if not isinstance(raw_entries, Mapping):
            raise ManifestError("archive manifest entries is not an object")
        entries: dict[str, dict[str, Any]] = {}
        for key, value in raw_entries.items():
            if not isinstance(key, str) or not isinstance(value, Mapping):
                raise ManifestError("archive manifest entry is malformed")
            entries[key] = dict(value)
        return entries

    def _write_manifest(self) -> None:
        document = {
            "schema": MANIFEST_SCHEMA,
            "provider": "baostock",
            "sdk_version": BAOSTOCK_VERSION,
            "updated_at": now_utc_iso(),
            "entries": self.entries,
        }
        try:
            blob = json.dumps(
                document,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        except (TypeError, ValueError, UnicodeError) as exc:
            raise ManifestError(f"manifest is not JSON serializable: {exc}") from exc
        atomic_write_bytes(self.manifest_path, blob)

    def _resolve_path(self, rel: Any) -> Path:
        if not isinstance(rel, str) or not rel:
            raise ArchiveValidationError("manifest file path is missing")
        path = Path(rel)
        if path.is_absolute() or ".." in path.parts:
            raise ArchiveValidationError("manifest file path is unsafe")
        root = self.root.resolve()
        full = (self.root / path).resolve()
        if full == root or root not in full.parents:
            raise ArchiveValidationError("manifest file path escapes cache directory")
        return full

    def _validate_entry_file(self, item: ArchiveItem, entry: Mapping[str, Any]) -> None:
        if entry.get("key") != item.key:
            raise ArchiveValidationError("manifest entry key mismatch")
        if entry.get("mode") != item.mode:
            raise ArchiveValidationError("manifest entry mode mismatch")
        if entry.get("target") != dict(item.target):
            raise ArchiveValidationError("manifest entry target mismatch")

        status = entry.get("status")
        if status not in ("ok", "no_data"):
            raise ArchiveValidationError(f"manifest entry status is {status!r}")

        rel = entry.get("file")
        if rel != item.filename:
            raise ArchiveValidationError("manifest entry file does not match item")
        path = self._resolve_path(rel)
        if not path.is_file():
            raise ArchiveValidationError(f"archive file is missing: {rel}")

        try:
            gz_bytes = path.read_bytes()
        except OSError as exc:
            raise ArchiveValidationError(f"archive file is unreadable: {exc}") from exc

        expected_bytes = entry.get("bytes")
        if type(expected_bytes) is not int or expected_bytes != len(gz_bytes):
            raise ArchiveValidationError("archive file byte size mismatch")

        expected_sha = entry.get("sha256")
        if not isinstance(expected_sha, str) or not _SHA256_RE.fullmatch(expected_sha):
            raise ArchiveValidationError("manifest checksum is invalid")
        if hashlib.sha256(gz_bytes).hexdigest() != expected_sha:
            raise ArchiveValidationError("archive file sha256 mismatch")

        try:
            decoded = gzip.decompress(gz_bytes).decode("utf-8")
            document = json.loads(decoded)
        except (OSError, EOFError, ValueError, UnicodeError, zlib.error) as exc:
            raise ArchiveValidationError(
                f"archive gzip/json is invalid: {exc}"
            ) from exc
        if not isinstance(document, Mapping):
            raise ArchiveValidationError("archive payload is not an object")
        if set(document.keys()) != {"fields", "rows", "observed_at"}:
            raise ArchiveValidationError("archive payload has unexpected fields")

        fields = document.get("fields")
        rows = document.get("rows")
        observed_at = document.get("observed_at")
        if not isinstance(fields, list) or any(
            not isinstance(value, str) for value in fields
        ):
            raise ArchiveValidationError("archive payload fields is invalid")
        if not isinstance(rows, list):
            raise ArchiveValidationError("archive payload rows is invalid")
        try:
            observed_at = validate_observed_at(observed_at)
        except ArchiveValidationError as exc:
            raise ArchiveValidationError(
                f"archive payload observed_at is invalid: {exc}"
            ) from exc

        if fields != entry.get("fields"):
            raise ArchiveValidationError("archive payload fields mismatch manifest")
        if observed_at != entry.get("observed_at"):
            raise ArchiveValidationError("archive payload observed_at mismatch manifest")

        expected_rows = entry.get("row_count")
        if type(expected_rows) is not int or expected_rows < 0:
            raise ArchiveValidationError("manifest row_count is invalid")
        if len(rows) != expected_rows:
            raise ArchiveValidationError("archive payload row count mismatch")
        if status == "ok" and expected_rows == 0:
            raise ArchiveValidationError("ok archive entry has no rows")
        if status == "no_data" and expected_rows != 0:
            raise ArchiveValidationError("no_data archive entry has rows")

        for index, row in enumerate(rows):
            if not isinstance(row, list) or len(row) != len(fields):
                raise ArchiveValidationError(
                    f"archive payload row {index} has invalid shape"
                )

    def get_valid_cached(
        self, item: ArchiveItem
    ) -> tuple[Optional[dict[str, Any]], Optional[str]]:
        entry = self.entries.get(item.key)
        if entry is None:
            return None, "missing"
        if entry.get("mode") != item.mode or entry.get("target") != dict(item.target):
            return None, "target_mismatch"
        status = entry.get("status")
        if status not in ("ok", "no_data"):
            return None, f"status:{status}"
        try:
            self._validate_entry_file(item, entry)
        except ArchiveValidationError as exc:
            return None, f"invalid:{exc}"
        return entry, None

    def put_success(self, item: ArchiveItem, payload: FetchPayload) -> dict[str, Any]:
        fields, rows, observed_at = _normalize_payload(payload)
        status = "ok" if rows else "no_data"
        gz_bytes = _encode_payload(fields, rows, observed_at)
        target_path = self._resolve_path(item.filename)
        atomic_write_bytes(target_path, gz_bytes)
        digest = hashlib.sha256(gz_bytes).hexdigest()
        entry: dict[str, Any] = {
            "key": item.key,
            "mode": item.mode,
            "target": dict(item.target),
            "status": status,
            "file": item.filename,
            "sha256": digest,
            "bytes": len(gz_bytes),
            "observed_at": observed_at,
            "fields": fields,
            "row_count": len(rows),
            "error": None,
            "updated_at": now_utc_iso(),
        }
        self.entries[item.key] = entry
        self._write_manifest()
        return entry

    def put_failure(
        self, item: ArchiveItem, error: Mapping[str, Any]
    ) -> dict[str, Any]:
        raw_code = error.get("code")
        error_record = {
            "type": str(error.get("type") or "Error"),
            "code": None if raw_code is None else str(raw_code),
            "message": str(error.get("message") or ""),
            "denial": bool(error.get("denial", False)),
        }
        entry: dict[str, Any] = {
            "key": item.key,
            "mode": item.mode,
            "target": dict(item.target),
            "status": "failure",
            "file": None,
            "sha256": None,
            "bytes": 0,
            "observed_at": None,
            "fields": None,
            "row_count": 0,
            "error": error_record,
            "updated_at": now_utc_iso(),
        }
        self.entries[item.key] = entry
        self._write_manifest()
        return entry


@dataclass
class RunReport:
    mode: str
    cache_dir: str
    started_at: str
    finished_at: str = ""
    selected: int = 0
    skipped_cached: int = 0
    attempted: int = 0
    succeeded: int = 0
    no_data: int = 0
    failed: int = 0
    remaining: int = 0
    outstanding: int = 0
    limit_reached: bool = False
    circuit_open: bool = False
    circuit_reason: Optional[str] = None
    session_error: Optional[dict[str, Any]] = None
    logout_error: Optional[str] = None
    stop_reason: str = "completed"
    invalid_cached: list[dict[str, str]] = field(default_factory=list)
    failures: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _exception_to_dict(exc: BaseException) -> dict[str, Any]:
    raw_code = getattr(exc, "code", None)
    message = str(exc) or type(exc).__name__
    denial = bool(getattr(exc, "denial", False)) or looks_like_denial(message)
    return {
        "type": type(exc).__name__,
        "code": None if raw_code is None else str(raw_code),
        "message": message,
        "denial": denial,
    }


def _failure_report(item: ArchiveItem, error: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "key": item.key,
        "mode": item.mode,
        "target": dict(item.target),
        "error": str(error.get("message") or ""),
        "error_code": error.get("code"),
        "error_type": error.get("type"),
        "denial": bool(error.get("denial", False)),
    }


def _emit_progress(
    callback: Optional[Callable[[dict[str, Any]], None]],
    event: dict[str, Any],
) -> None:
    if callback is not None:
        callback(event)


class BaostockArchive:
    """Fetch-only archive runner with resume, batching, and circuit breaking."""

    def __init__(
        self,
        cache_dir: str | Path,
        *,
        sdk: Any = None,
        store: Optional[ArchiveStore] = None,
        min_interval: float = DEFAULT_MIN_INTERVAL,
        max_rows: int = MAX_ROWS_PER_QUERY,
        breaker: Optional[CircuitBreaker] = None,
        sleep: Optional[Callable[[float], None]] = None,
        monotonic: Optional[Callable[[], float]] = None,
    ) -> None:
        self.store = store or ArchiveStore(cache_dir)
        self._sdk = sdk
        self._min_interval = min_interval
        self._max_rows = max_rows
        self._breaker = breaker
        self._sleep = sleep
        self._monotonic = monotonic

    def run(
        self,
        items: Sequence[ArchiveItem],
        *,
        mode: str = "",
        refresh: bool = False,
        max_requests: Optional[int] = DEFAULT_MAX_REQUESTS,
        progress: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> RunReport:
        item_list = list(items)
        if not mode and item_list:
            mode = item_list[0].mode
        if max_requests is not None and max_requests < 0:
            raise ValueError("max_requests must be non-negative or None")

        report = RunReport(
            mode=mode,
            cache_dir=str(self.store.root),
            started_at=now_utc_iso(),
            selected=len(item_list),
        )

        pending: list[ArchiveItem] = []
        for item in item_list:
            if refresh:
                pending.append(item)
                continue
            entry, reason = self.store.get_valid_cached(item)
            if entry is not None:
                report.skipped_cached += 1
                continue
            if reason and (
                reason.startswith("invalid:") or reason == "target_mismatch"
            ):
                report.invalid_cached.append({"key": item.key, "reason": reason})
            pending.append(item)

        limit = None if max_requests is None else int(max_requests)
        to_fetch = pending if limit is None else pending[:limit]
        report.limit_reached = len(to_fetch) < len(pending)

        if not to_fetch:
            report.attempted = 0
            report.remaining = len(item_list) - report.skipped_cached
            report.outstanding = (
                len(item_list)
                - report.skipped_cached
                - report.succeeded
                - report.no_data
            )
            report.stop_reason = "max_requests" if report.limit_reached else "completed"
            report.finished_at = now_utc_iso()
            return report

        breaker = self._breaker or CircuitBreaker()
        session = BaostockSession(
            self._sdk,
            min_interval=self._min_interval,
            max_rows=self._max_rows,
            sleep=self._sleep,
            monotonic=self._monotonic,
        )

        try:
            try:
                session.open()
            except Exception as exc:  # noqa: BLE001 - session boundary
                error = _exception_to_dict(exc)
                report.session_error = error
                _emit_progress(
                    progress,
                    {
                        "event": "session_error",
                        "error": error["message"],
                        "error_code": error["code"],
                        "error_type": error["type"],
                        "denial": error["denial"],
                    },
                )
            else:
                total = len(to_fetch)
                for index, item in enumerate(to_fetch, 1):
                    if breaker.open:
                        break
                    try:
                        payload = session.fetch(item)
                    except Exception as exc:  # noqa: BLE001 - SDK/protocol boundary
                        error = _exception_to_dict(exc)
                        self.store.put_failure(item, error)
                        report.attempted += 1
                        report.failed += 1
                        report.failures.append(_failure_report(item, error))
                        breaker.record_failure(denial=error["denial"])
                        _emit_progress(
                            progress,
                            {
                                "event": "item",
                                "index": index,
                                "total": total,
                                "key": item.key,
                                "mode": item.mode,
                                "status": "failure",
                                "row_count": 0,
                                "error": error["message"],
                                "error_code": error["code"],
                                "error_type": error["type"],
                                "denial": error["denial"],
                            },
                        )
                        continue

                    try:
                        entry = self.store.put_success(item, payload)
                    except PayloadValidationError as exc:
                        error = _exception_to_dict(exc)
                        self.store.put_failure(item, error)
                        report.attempted += 1
                        report.failed += 1
                        report.failures.append(_failure_report(item, error))
                        breaker.record_failure(denial=False)
                        _emit_progress(
                            progress,
                            {
                                "event": "item",
                                "index": index,
                                "total": total,
                                "key": item.key,
                                "mode": item.mode,
                                "status": "failure",
                                "row_count": 0,
                                "error": error["message"],
                                "error_code": error["code"],
                                "error_type": error["type"],
                                "denial": False,
                            },
                        )
                        continue

                    report.attempted += 1
                    if entry["status"] == "ok":
                        report.succeeded += 1
                        breaker.record_success()
                    else:
                        report.no_data += 1
                        breaker.record_no_data()
                    _emit_progress(
                        progress,
                        {
                            "event": "item",
                            "index": index,
                            "total": total,
                            "key": item.key,
                            "mode": item.mode,
                            "status": entry["status"],
                            "row_count": entry["row_count"],
                            "file": entry["file"],
                            "sha256": entry["sha256"],
                            "observed_at": entry["observed_at"],
                        },
                    )
        finally:
            report.logout_error = session.close()

        report.remaining = len(item_list) - report.skipped_cached - report.attempted
        report.outstanding = (
            len(item_list)
            - report.skipped_cached
            - report.succeeded
            - report.no_data
        )
        if report.session_error is not None:
            report.stop_reason = "session_error"
        elif breaker.open:
            report.circuit_open = True
            report.circuit_reason = breaker.reason
            report.stop_reason = "circuit_open"
        elif report.limit_reached:
            report.stop_reason = "max_requests"
        elif report.failed:
            report.stop_reason = "completed_with_failures"
        else:
            report.stop_reason = "completed"
        report.finished_at = now_utc_iso()
        return report


def run_archive(
    items: Sequence[ArchiveItem],
    cache_dir: str | Path,
    *,
    mode: str = "",
    refresh: bool = False,
    max_requests: Optional[int] = DEFAULT_MAX_REQUESTS,
    sdk: Any = None,
    min_interval: float = DEFAULT_MIN_INTERVAL,
    progress: Optional[Callable[[dict[str, Any]], None]] = None,
    breaker: Optional[CircuitBreaker] = None,
    sleep: Optional[Callable[[float], None]] = None,
    monotonic: Optional[Callable[[], float]] = None,
    store: Optional[ArchiveStore] = None,
) -> RunReport:
    archive = BaostockArchive(
        cache_dir,
        sdk=sdk,
        store=store,
        min_interval=min_interval,
        breaker=breaker,
        sleep=sleep,
        monotonic=monotonic,
    )
    return archive.run(
        items,
        mode=mode,
        refresh=refresh,
        max_requests=max_requests,
        progress=progress,
    )
