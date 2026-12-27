"""Isolated BTCUSDT/ETHUSDT USD-M perpetual daily history and incremental sync.

Only public HTTPS Binance endpoints are used. No dotenv/config/global DB imports.
Missing observations stay NULL; no estimates or zero-filling.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import random
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import urlencode, urlsplit

SYMBOLS: tuple[str, ...] = ("BTCUSDT", "ETHUSDT")
SYMBOL_BASE = {"BTCUSDT": "BTC", "ETHUSDT": "ETH"}
SYMBOL_LISTED_ON = {"BTCUSDT": date(2019, 9, 8), "ETHUSDT": date(2019, 11, 27)}
METRICS_ARCHIVE_START = date(2021, 12, 1)
REST_LOOKBACK_DAYS = 30
HOST_ARCHIVE = "data.binance.vision"
HOST_FAPI = "fapi.binance.com"
ALLOWED_HOSTS = frozenset({HOST_ARCHIVE, HOST_FAPI})
PUBLIC_HTTPS_BASE = f"https://{HOST_ARCHIVE}"
FAPI_BASE = f"https://{HOST_FAPI}"
MIN_REQUEST_INTERVAL = 1.0
DEFAULT_CONNECT_TIMEOUT = 5.0
DEFAULT_READ_TIMEOUT = 20.0
MAX_HTTP_RETRIES = 3
MAX_RETRY_AFTER_SECONDS = 120.0
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_ZIP_BYTES = 20 * 1024 * 1024
MAX_UNZIPPED_BYTES = 64 * 1024 * 1024
EXPECTED_5M_SAMPLES = 288
STALE_INTRADAY_MINUTES = 20
MAX_REPORT_FAILURES = 200
SKIP_CODES = frozenset({"prelaunch", "unsupported_date"})
METRICS_HEADER = (
    "create_time",
    "symbol",
    "sum_open_interest",
    "sum_open_interest_value",
    "count_toptrader_long_short_ratio",
    "sum_toptrader_long_short_ratio",
    "count_long_short_ratio",
    "sum_taker_long_short_vol_ratio",
)


class DuoError(Exception):
    pass


class NotFoundError(DuoError):
    pass


class UpstreamBlocked(DuoError):
    pass


class UpstreamError(DuoError):
    pass


class AnomalyError(DuoError):
    pass


class CacheMissError(DuoError):
    pass


class StaleIntradayError(DuoError):
    pass


class RestUnavailableError(DuoError):
    pass


class UnsupportedDateError(DuoError):
    pass


class ConfigurationError(DuoError):
    pass


class WritePermissionError(DuoError):
    pass


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return start, start + timedelta(days=1)


def _ms(dt: datetime) -> int:
    dt = _as_utc(dt)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    delta = dt - epoch
    return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000


def _ms_to_utc(value: int) -> datetime:
    seconds, millis = divmod(int(value), 1000)
    return datetime.fromtimestamp(seconds, tz=timezone.utc) + timedelta(milliseconds=millis)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return _as_utc(dt).isoformat() if dt is not None else None


class HostRateLimiter:
    """Shared per-host limiter; minimum spacing is 1.0 second by default."""

    def __init__(
        self,
        min_interval: float = MIN_REQUEST_INTERVAL,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.min_interval = float(min_interval)
        self._clock = clock
        self._sleeper = sleeper
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def wait(self, host: str) -> None:
        with self._lock:
            now = self._clock()
            scheduled = max(now, self._next_allowed)
            delay = max(0.0, scheduled - now)
            self._next_allowed = scheduled + self.min_interval
        if delay > 0:
            self._sleeper(delay)


_HOST_LIMITERS: dict[str, HostRateLimiter] = {}
_HOST_LIMITERS_LOCK = threading.Lock()


def get_host_limiter(host: str) -> HostRateLimiter:
    key = host.strip().lower()
    with _HOST_LIMITERS_LOCK:
        limiter = _HOST_LIMITERS.get(key)
        if limiter is None:
            limiter = HostRateLimiter(MIN_REQUEST_INTERVAL)
            _HOST_LIMITERS[key] = limiter
        return limiter


def validate_public_https_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise AnomalyError("only public HTTPS URLs are allowed")
    if parts.username is not None or parts.password is not None:
        raise AnomalyError("URL credentials are not allowed")
    if parts.port not in (None, 443):
        raise AnomalyError("only standard HTTPS port is allowed")
    host = (parts.hostname or "").lower()
    if host not in ALLOWED_HOSTS:
        raise AnomalyError(f"host not allowed: {host!r}")
    return host


def _parse_retry_after(value: Any) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        return max(0.0, (_as_utc(dt) - _utc_now()).total_seconds())
    except Exception:
        return None


def _default_http_get(
    url: str, timeout: tuple[float, float]
) -> tuple[int, Mapping[str, str], bytes, str]:
    import requests  # lazy import so offline tests do not need it

    session = requests.Session()
    try:
        session.trust_env = False
        session.proxies = {}
        response = session.get(
            url,
            timeout=timeout,
            allow_redirects=False,
            headers={"User-Agent": "bp-binance-duo/1.0", "Accept": "*/*"},
        )
        return (
            int(response.status_code),
            dict(response.headers),
            response.content,
            str(response.headers.get("Content-Type", "")),
        )
    finally:
        session.close()


def _sleep_backoff(
    attempt: int, sleep_fn: Callable[[float], None], rand_fn: Callable[[float, float], float]
) -> None:
    delay = min(30.0, float(2 ** attempt)) + float(rand_fn(0.0, 0.3))
    if delay > 0:
        sleep_fn(delay)


def _http_get(
    url: str,
    *,
    limiter: Optional[HostRateLimiter] = None,
    http_get: Optional[Callable[[str, tuple[float, float]], tuple[int, Mapping[str, str], bytes, str]]] = None,
    timeout: tuple[float, float] = (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT),
    max_retries: int = MAX_HTTP_RETRIES,
    sleep_fn: Callable[[float], None] = time.sleep,
    rand_fn: Callable[[float, float], float] = random.uniform,
) -> tuple[bytes, str, int]:
    host = validate_public_https_url(url)
    limiter = limiter or get_host_limiter(host)
    getter = http_get or _default_http_get
    attempts = max(1, int(max_retries))
    last_error: Optional[Exception] = None

    for attempt in range(attempts):
        limiter.wait(host)
        try:
            status, headers, body, content_type = getter(url, timeout)
        except DuoError:
            raise
        except Exception as exc:  # bounded retry for transport failures
            last_error = exc
            if attempt + 1 >= attempts:
                raise UpstreamError(f"GET {host} failed: {type(exc).__name__}") from exc
            _sleep_backoff(attempt, sleep_fn, rand_fn)
            continue

        headers = headers or {}
        if status == 404:
            raise NotFoundError(url)
        if status == 403:
            raise UpstreamBlocked(f"HTTP 403 from {host}")
        if status == 429:
            if attempt + 1 >= attempts:
                raise UpstreamBlocked(f"persistent HTTP 429 from {host}")
            retry_after = _parse_retry_after(
                headers.get("Retry-After") or headers.get("retry-after")
            )
            if retry_after is None:
                retry_after = min(
                    60.0, float(2 ** attempt) + float(rand_fn(0.0, 0.5))
                )
            if retry_after > MAX_RETRY_AFTER_SECONDS:
                raise UpstreamBlocked(
                    f"Retry-After too long ({retry_after:.1f}s) from {host}"
                )
            if retry_after > 0:
                sleep_fn(retry_after)
            continue
        if status in (408, 425) or 500 <= status < 600:
            last_error = UpstreamError(f"HTTP {status} from {host}")
            if attempt + 1 >= attempts:
                raise last_error
            _sleep_backoff(attempt, sleep_fn, rand_fn)
            continue
        if status != 200:
            raise AnomalyError(f"unexpected HTTP status {status} from {host}")
        if len(body) > MAX_RESPONSE_BYTES:
            raise AnomalyError(f"response too large: {len(body)} bytes")
        if not body:
            raise AnomalyError(f"empty HTTP 200 response from {host}")
        return body, content_type, status

    assert last_error is not None
    raise last_error


@dataclass(frozen=True)
class FetchedResponse:
    url: str
    body: bytes
    captured_at: datetime
    body_sha256: str
    content_type: str = ""
    from_cache: bool = False


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass


class ResponseCache:
    """Atomic local cache: raw body + meta with captured_at and SHA-256."""

    def __init__(self, cache_dir: str | os.PathLike[str]) -> None:
        self.root = Path(cache_dir)
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _key(url: str) -> str:
        return hashlib.sha256(url.encode("utf-8")).hexdigest()

    def body_path(self, url: str) -> Path:
        return self.root / f"{self._key(url)}.body"

    def meta_path(self, url: str) -> Path:
        return self.root / f"{self._key(url)}.meta.json"

    def get(self, url: str) -> Optional[FetchedResponse]:
        body_path = self.body_path(url)
        meta_path = self.meta_path(url)
        if not body_path.is_file() or not meta_path.is_file():
            return None
        try:
            meta = json.loads(meta_path.read_text("utf-8"))
            body = body_path.read_bytes()
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return None
        if not isinstance(meta, dict) or meta.get("url") != url:
            return None
        digest = hashlib.sha256(body).hexdigest()
        if meta.get("body_sha256") != digest or meta.get("size") != len(body):
            return None
        try:
            captured_raw = str(meta.get("captured_at"))
            captured = datetime.fromisoformat(captured_raw.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        return FetchedResponse(
            url=url,
            body=body,
            captured_at=_as_utc(captured),
            body_sha256=digest,
            content_type=str(meta.get("content_type") or ""),
            from_cache=True,
        )

    def put(
        self,
        url: str,
        body: bytes,
        *,
        captured_at: datetime,
        content_type: str = "",
        status: int = 200,
    ) -> FetchedResponse:
        digest = hashlib.sha256(body).hexdigest()
        captured = _as_utc(captured_at)
        meta = {
            "url": url,
            "captured_at": captured.isoformat(),
            "body_sha256": digest,
            "size": len(body),
            "content_type": content_type,
            "status": int(status),
        }
        _atomic_write(self.body_path(url), body)
        _atomic_write(
            self.meta_path(url),
            json.dumps(meta, ensure_ascii=False, sort_keys=True).encode("utf-8"),
        )
        return FetchedResponse(
            url=url,
            body=body,
            captured_at=captured,
            body_sha256=digest,
            content_type=content_type,
            from_cache=False,
        )


def fetch_validated(
    url: str,
    validator: Callable[[bytes], Any],
    cache: Optional[ResponseCache],
    *,
    offline: bool = False,
    refresh: bool = False,
    limiter: Optional[HostRateLimiter] = None,
    http_get: Optional[Callable[..., Any]] = None,
    now: Optional[datetime] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    rand_fn: Callable[[float, float], float] = random.uniform,
) -> tuple[FetchedResponse, Any]:
    validate_public_https_url(url)
    cached = cache.get(url) if cache is not None else None
    if cached is not None and (not refresh or offline):
        try:
            parsed = validator(cached.body)
        except (AnomalyError, NotFoundError) as exc:
            if offline:
                if isinstance(exc, NotFoundError):
                    raise
                raise AnomalyError(f"invalid cached response for {url}: {exc}") from exc
        else:
            return cached, parsed
    if offline:
        raise CacheMissError(f"cache miss offline: {url}")
    body, content_type, status = _http_get(
        url,
        limiter=limiter,
        http_get=http_get,
        sleep_fn=sleep_fn,
        rand_fn=rand_fn,
    )
    parsed = validator(body)
    captured = _as_utc(now or _utc_now())
    if cache is not None:
        fetched = cache.put(
            url, body, captured_at=captured, content_type=content_type, status=status
        )
    else:
        fetched = FetchedResponse(
            url=url,
            body=body,
            captured_at=captured,
            body_sha256=hashlib.sha256(body).hexdigest(),
            content_type=content_type,
            from_cache=False,
        )
    return fetched, parsed


@dataclass
class ParsedMetrics:
    oi_units: Optional[float]
    oi_usdt: Optional[float]
    global_accounts: Optional[float]
    top_accounts: Optional[float]
    top_positions: Optional[float]
    metrics_taker_vol_ratio: Optional[float]
    metrics_at: Optional[datetime]
    metrics_first_at: Optional[datetime]
    metrics_last_at: Optional[datetime]
    samples: int
    expected_samples: int
    gap_count: int
    complete: bool
    source: str = ""
    source_hash: str = ""
    captured_at: Optional[datetime] = None


@dataclass
class KlineDay:
    trade_date: date
    open_price: float
    high_price: float
    low_price: float
    close: float
    volume_base: float
    quote_volume_usdt: float
    taker_buy_base: float
    taker_sell_base: float
    taker_buy_quote_usdt: float
    taker_ratio: Optional[float]


@dataclass
class ParsedKline:
    day: KlineDay
    source: str
    source_hash: str
    captured_at: datetime


@dataclass
class FundingData:
    rate: Optional[float]
    source: str
    captured_at: datetime


@dataclass
class KlineBundle:
    days: dict[date, KlineDay]
    source: str
    source_hash: str
    captured_at: datetime


@dataclass(frozen=True)
class RestEndpoint:
    name: str
    path: str
    value_fields: tuple[str, ...]


REST_METRIC_ENDPOINTS: tuple[RestEndpoint, ...] = (
    RestEndpoint(
        "oi",
        "/futures/data/openInterestHist",
        ("sumOpenInterest", "sumOpenInterestValue"),
    ),
    RestEndpoint(
        "global_account",
        "/futures/data/globalLongShortAccountRatio",
        ("longShortRatio",),
    ),
    RestEndpoint(
        "top_account",
        "/futures/data/topLongShortAccountRatio",
        ("longShortRatio",),
    ),
    RestEndpoint(
        "top_position",
        "/futures/data/topLongShortPositionRatio",
        ("longShortRatio",),
    ),
    RestEndpoint(
        "taker_volume",
        "/futures/data/takerlongshortRatio",
        ("buySellRatio",),
    ),
)


def _parse_float_value(
    raw: Any, *, field_name: str, nonnegative: bool = True
) -> Optional[float]:
    if raw is None:
        return None
    text = str(raw).strip()
    if text == "":
        return None
    try:
        value = float(text)
    except (TypeError, ValueError) as exc:
        raise AnomalyError(f"invalid {field_name}: {raw!r}") from exc
    if not math.isfinite(value):
        raise AnomalyError(f"non-finite {field_name}: {raw!r}")
    if nonnegative and value < 0:
        raise AnomalyError(f"negative {field_name}: {raw!r}")
    return value


def _require_float(raw: Any, *, field_name: str, nonnegative: bool = True) -> float:
    value = _parse_float_value(raw, field_name=field_name, nonnegative=nonnegative)
    if value is None:
        raise AnomalyError(f"missing {field_name}")
    return value


def _require_positive_float(raw: Any, *, field_name: str) -> float:
    value = _require_float(raw, field_name=field_name, nonnegative=True)
    if value <= 0:
        raise AnomalyError(f"non-positive {field_name}: {raw!r}")
    return value


def _parse_exchange_ms(raw: Any) -> datetime:
    if raw is None:
        raise AnomalyError("missing timestamp")
    text = str(raw).strip()
    if not text:
        raise AnomalyError("empty timestamp")
    try:
        value = int(text)
    except ValueError:
        try:
            as_float = float(text)
            if not math.isfinite(as_float) or as_float != int(as_float):
                raise ValueError("not integral")
            value = int(as_float)
        except Exception as exc:
            raise AnomalyError(f"invalid timestamp: {raw!r}") from exc
    if value <= 0:
        raise AnomalyError(f"non-positive timestamp: {raw!r}")
    if value >= 10**17:
        value //= 1_000_000
    elif value >= 10**14:
        value //= 1000
    elif value >= 10**11:
        pass
    elif value >= 10**8:
        value *= 1000
    else:
        raise AnomalyError(f"timestamp out of range: {raw!r}")
    return _ms_to_utc(value)


def _parse_archive_timestamp(raw: Any) -> datetime:
    text = str(raw).strip()
    if not text:
        raise AnomalyError("empty archive timestamp")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise AnomalyError(f"invalid archive timestamp: {raw!r}") from exc
    return _as_utc(dt)


def _read_single_zip_member(body: bytes, expected_filename: str) -> bytes:
    if len(body) > MAX_ZIP_BYTES:
        raise AnomalyError(f"zip too large: {len(body)} bytes")
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            infos = archive.infolist()
            if len(infos) != 1:
                raise AnomalyError(f"zip must contain exactly one member, got {len(infos)}")
            info = infos[0]
            if info.is_dir():
                raise AnomalyError("zip member must be a file")
            name = info.filename
            if name != expected_filename or "/" in name or "\\" in name:
                raise AnomalyError(f"unexpected zip member: {name!r}")
            if info.file_size < 0 or info.file_size > MAX_UNZIPPED_BYTES:
                raise AnomalyError(f"zip member too large: {info.file_size}")
            if info.compress_size < 0 or info.compress_size > MAX_ZIP_BYTES:
                raise AnomalyError(f"zip compressed member too large: {info.compress_size}")
            data = archive.read(info)
            if len(data) > MAX_UNZIPPED_BYTES:
                raise AnomalyError(f"unzipped member too large: {len(data)}")
            return data
    except zipfile.BadZipFile as exc:
        raise AnomalyError("invalid zip archive") from exc
    except RuntimeError as exc:
        raise AnomalyError("unsupported or encrypted zip archive") from exc


def metrics_archive_url(symbol: str, day: date) -> str:
    return (
        f"{PUBLIC_HTTPS_BASE}/data/futures/um/daily/metrics/"
        f"{symbol}/{symbol}-metrics-{day.isoformat()}.zip"
    )


def monthly_klines_url(symbol: str, month: str) -> str:
    return (
        f"{PUBLIC_HTTPS_BASE}/data/futures/um/monthly/klines/{symbol}/1d/"
        f"{symbol}-1d-{month}.zip"
    )


def daily_klines_url(symbol: str, day: date) -> str:
    return (
        f"{PUBLIC_HTTPS_BASE}/data/futures/um/daily/klines/{symbol}/1d/"
        f"{symbol}-1d-{day.isoformat()}.zip"
    )


def fapi_klines_url(symbol: str, day: date) -> str:
    _start, day_end = _day_bounds(day)
    start_ms = _ms(datetime(day.year, day.month, day.day, tzinfo=timezone.utc))
    end_ms = _ms(day_end - timedelta(milliseconds=1))
    params = [
        ("symbol", symbol),
        ("interval", "1d"),
        ("startTime", str(start_ms)),
        ("endTime", str(end_ms)),
        ("limit", "1"),
    ]
    return f"{FAPI_BASE}/fapi/v1/klines?{urlencode(params)}"


def _empty_parsed_metrics(
    samples: int = 0,
    first: Optional[datetime] = None,
    last: Optional[datetime] = None,
) -> ParsedMetrics:
    return ParsedMetrics(
        oi_units=None,
        oi_usdt=None,
        global_accounts=None,
        top_accounts=None,
        top_positions=None,
        metrics_taker_vol_ratio=None,
        metrics_at=None,
        metrics_first_at=first,
        metrics_last_at=last,
        samples=samples,
        expected_samples=EXPECTED_5M_SAMPLES,
        gap_count=max(0, EXPECTED_5M_SAMPLES - samples),
        complete=False,
    )


def parse_metrics_archive(body: bytes, symbol: str, trade_date: date) -> ParsedMetrics:
    expected_name = f"{symbol}-metrics-{trade_date.isoformat()}.csv"
    csv_bytes = _read_single_zip_member(body, expected_name)
    try:
        text = csv_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AnomalyError("metrics CSV is not UTF-8") from exc
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if header is None:
        return _empty_parsed_metrics()
    if [cell.strip() for cell in header] != list(METRICS_HEADER):
        raise AnomalyError("metrics CSV header mismatch")
    day_start, day_end = _day_bounds(trade_date)
    rows: list[tuple[datetime, tuple[Optional[float], ...]]] = []
    seen: set[datetime] = set()
    for raw in reader:
        if not raw or all(cell.strip() == "" for cell in raw):
            continue
        if len(raw) != len(METRICS_HEADER):
            raise AnomalyError("metrics CSV row width mismatch")
        ts = _parse_archive_timestamp(raw[0])
        if ts.date() != trade_date or ts < day_start or ts >= day_end:
            raise AnomalyError("metrics CSV row date mismatch")
        if ts.second != 0 or ts.microsecond != 0 or ts.minute % 5 != 0:
            raise AnomalyError("metrics CSV timestamp is not 5-minute aligned")
        if ts in seen:
            raise AnomalyError("duplicate metrics CSV timestamp")
        if raw[1].strip() != symbol:
            raise AnomalyError("metrics CSV symbol mismatch")
        values = (
            _parse_float_value(raw[2], field_name="sum_open_interest"),
            _parse_float_value(raw[3], field_name="sum_open_interest_value"),
            _parse_float_value(raw[4], field_name="count_toptrader_long_short_ratio"),
            _parse_float_value(raw[5], field_name="sum_toptrader_long_short_ratio"),
            _parse_float_value(raw[6], field_name="count_long_short_ratio"),
            _parse_float_value(raw[7], field_name="sum_taker_long_short_vol_ratio"),
        )
        rows.append((ts, values))
        seen.add(ts)
    rows.sort(key=lambda item: item[0])
    if not rows:
        return _empty_parsed_metrics()
    first_ts = rows[0][0]
    last_ts = rows[-1][0]
    samples = len(rows)
    gap_count = max(0, EXPECTED_5M_SAMPLES - samples)

    # 逐字段组取「最后一个非空观测」：历史归档中 top-trader 列在部分时段整体缺失
    # （如 2022-03 前后），但 OI / global 账户比仍有值。complete 仍严格要求 288 样本、
    # 末条 23:55 且五字段齐全；不 complete 时也保留真实观测值（缺失字段保持 NULL，
    # 不估算、不补零），供研究/聚合使用，DuoBoard 仍只看 complete=true。
    def _last_with(pred: Any) -> Optional[tuple[datetime, tuple[Optional[float], ...]]]:
        for ts, vals in reversed(rows):
            if pred(vals):
                return ts, vals
        return None

    oi_row = _last_with(lambda v: v[0] is not None and v[1] is not None)
    if oi_row is None:
        return _empty_parsed_metrics(samples, first_ts, last_ts)
    oi_ts, oi_vals = oi_row
    top_row = _last_with(lambda v: v[2] is not None and v[3] is not None)
    global_row = _last_with(lambda v: v[4] is not None)
    taker_row = _last_with(lambda v: v[5] is not None)
    expected_last = day_start + timedelta(
        minutes=5 * (EXPECTED_5M_SAMPLES - 1)
    )
    last_vals = rows[-1][1]
    complete = bool(
        samples == EXPECTED_5M_SAMPLES
        and gap_count == 0
        and oi_ts == expected_last
        and last_ts == expected_last
        and all(value is not None for value in last_vals[:5])
    )
    return ParsedMetrics(
        oi_units=oi_vals[0],
        oi_usdt=oi_vals[1],
        top_accounts=top_row[1][2] if top_row else None,
        top_positions=top_row[1][3] if top_row else None,
        global_accounts=global_row[1][4] if global_row else None,
        metrics_taker_vol_ratio=taker_row[1][5] if taker_row else None,
        metrics_at=oi_ts,
        metrics_first_at=first_ts,
        metrics_last_at=last_ts,
        samples=samples,
        expected_samples=EXPECTED_5M_SAMPLES,
        gap_count=gap_count,
        complete=complete,
    )


def _parse_kline_row(row: Sequence[Any]) -> KlineDay:
    if len(row) != 12:
        raise AnomalyError(f"kline row must have 12 columns, got {len(row)}")
    open_ts = _parse_exchange_ms(row[0])
    day_start = datetime(open_ts.year, open_ts.month, open_ts.day, tzinfo=timezone.utc)
    if open_ts != day_start:
        raise AnomalyError("kline open_time is not UTC midnight")
    day_end = day_start + timedelta(days=1)
    close_ts = _parse_exchange_ms(row[6])
    if close_ts < day_start + timedelta(hours=23, minutes=59) or close_ts >= day_end:
        raise AnomalyError("daily kline close_time is not end-of-day")
    open_price = _require_positive_float(row[1], field_name="open")
    high_price = _require_positive_float(row[2], field_name="high")
    low_price = _require_positive_float(row[3], field_name="low")
    close_price = _require_positive_float(row[4], field_name="close")
    volume_base = _require_float(row[5], field_name="volume")
    quote_volume = _require_float(row[7], field_name="quote_volume")
    taker_buy_base = _require_float(row[9], field_name="taker_buy_base")
    taker_buy_quote = _require_float(row[10], field_name="taker_buy_quote")
    price_tol = max(1e-9, abs(high_price) * 1e-9)
    if high_price < low_price - price_tol:
        raise AnomalyError("kline high < low")
    if high_price < max(open_price, close_price) - price_tol:
        raise AnomalyError("kline high inconsistent with open/close")
    if low_price > min(open_price, close_price) + price_tol:
        raise AnomalyError("kline low inconsistent with open/close")
    volume_tol = max(1e-9, abs(volume_base) * 1e-9)
    if taker_buy_base - volume_base > volume_tol:
        raise AnomalyError("taker_buy_base exceeds total volume")
    sell_base = volume_base - taker_buy_base
    if sell_base < 0:
        sell_base = 0.0
    taker_ratio = (
        taker_buy_base / sell_base if sell_base > 0 and volume_base > 0 else None
    )
    return KlineDay(
        trade_date=day_start.date(),
        open_price=open_price,
        high_price=high_price,
        low_price=low_price,
        close=close_price,
        volume_base=volume_base,
        quote_volume_usdt=quote_volume,
        taker_buy_base=taker_buy_base,
        taker_sell_base=sell_base,
        taker_buy_quote_usdt=taker_buy_quote,
        taker_ratio=taker_ratio,
    )


def parse_klines_archive(
    body: bytes,
    symbol: str,
    *,
    expect_month: Optional[str] = None,
    expect_day: Optional[date] = None,
) -> dict[date, KlineDay]:
    if (expect_month is None) == (expect_day is None):
        raise ValueError("exactly one of expect_month/expect_day is required")
    if expect_month is not None:
        expected_name = f"{symbol}-1d-{expect_month}.csv"
    else:
        assert expect_day is not None
        expected_name = f"{symbol}-1d-{expect_day.isoformat()}.csv"
    csv_bytes = _read_single_zip_member(body, expected_name)
    try:
        text = csv_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AnomalyError("klines CSV is not UTF-8") from exc
    reader = csv.reader(io.StringIO(text))
    first = next(reader, None)
    if first is None:
        raise NotFoundError("empty klines CSV")
    first_cell = first[0].strip().lower().replace(" ", "_") if first else ""
    header_like = first_cell in ("open_time", "opentime", "open_timestamp")
    pending = None if header_like else first

    def iter_rows():
        if pending is not None:
            yield pending
        for item in reader:
            yield item

    days: dict[date, KlineDay] = {}
    for raw in iter_rows():
        if not raw or all(cell.strip() == "" for cell in raw):
            continue
        kline = _parse_kline_row(raw)
        if expect_month is not None:
            if kline.trade_date.strftime("%Y-%m") != expect_month:
                raise AnomalyError("kline row outside expected month")
        if expect_day is not None and kline.trade_date != expect_day:
            raise AnomalyError("kline row outside expected day")
        if kline.trade_date in days:
            raise AnomalyError("duplicate kline trade_date")
        days[kline.trade_date] = kline
    if not days:
        raise NotFoundError("klines CSV has no data rows")
    if expect_day is not None and expect_day not in days:
        raise NotFoundError(f"kline day missing: {expect_day.isoformat()}")
    return days


def parse_fapi_klines(body: bytes, symbol: str, trade_date: date) -> KlineDay:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AnomalyError("invalid fapi klines JSON") from exc
    if not isinstance(payload, list):
        raise AnomalyError("fapi klines response is not a list")
    if not payload:
        raise NotFoundError(f"fapi klines empty for {symbol} {trade_date.isoformat()}")
    if len(payload) != 1:
        raise AnomalyError("fapi klines returned multiple rows for limit=1")
    row = payload[0]
    if not isinstance(row, list):
        raise AnomalyError("fapi kline row is not a list")
    kline = _parse_kline_row(row)
    if kline.trade_date != trade_date:
        raise AnomalyError("fapi kline date mismatch")
    return kline


def parse_funding_body(body: bytes, symbol: str, day: date) -> list[float]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AnomalyError("invalid funding JSON") from exc
    if not isinstance(payload, list):
        raise AnomalyError("funding response is not a list")
    day_start, day_end = _day_bounds(day)
    rates: list[float] = []
    for item in payload:
        if not isinstance(item, dict):
            raise AnomalyError("funding row is not an object")
        if item.get("symbol") != symbol:
            raise AnomalyError("funding symbol mismatch")
        ts = _parse_exchange_ms(item.get("fundingTime"))
        if ts < day_start or ts >= day_end:
            raise AnomalyError("funding timestamp outside requested day")
        rate = _parse_float_value(
            item.get("fundingRate"), field_name="fundingRate", nonnegative=False
        )
        if rate is not None:
            rates.append(rate)
    if not rates:
        raise NotFoundError("no funding rows for day")
    return rates


def _validate_rest_metric_body(
    body: bytes,
    *,
    symbol: str,
    endpoint: RestEndpoint,
    start_ms: int,
    end_ms: int,
) -> dict[int, tuple[float, ...]]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AnomalyError("invalid REST metrics JSON") from exc
    if not isinstance(payload, list):
        raise AnomalyError("REST metrics response is not a list")
    out: dict[int, tuple[float, ...]] = {}
    seen: set[int] = set()
    for item in payload:
        if not isinstance(item, dict):
            raise AnomalyError("REST metric row is not an object")
        if item.get("symbol") != symbol:
            raise AnomalyError("REST metric symbol mismatch")
        ts = _parse_exchange_ms(item.get("timestamp"))
        ts_ms = _ms(ts)
        if ts_ms % 300000 != 0:
            raise AnomalyError("REST metric timestamp not 5-minute aligned")
        if ts_ms < start_ms or ts_ms > end_ms:
            raise AnomalyError("REST metric timestamp outside requested window")
        if ts_ms in seen:
            raise AnomalyError("duplicate REST metric timestamp")
        seen.add(ts_ms)
        values: list[Optional[float]] = []
        for field_name in endpoint.value_fields:
            values.append(
                _parse_float_value(
                    item.get(field_name), field_name=field_name, nonnegative=True
                )
            )
        if all(value is not None for value in values):
            out[ts_ms] = tuple(float(value) for value in values if value is not None)
    return out


def combine_rest_metrics(
    endpoint_maps: Mapping[str, Mapping[int, tuple[float, ...]]],
    symbol: str,
    day: date,
    *,
    now: datetime,
) -> ParsedMetrics:
    now = _as_utc(now)
    if day > now.date():
        raise UnsupportedDateError(f"future date: {day.isoformat()}")
    required = [ep.name for ep in REST_METRIC_ENDPOINTS]
    for name in required:
        if name not in endpoint_maps or not isinstance(endpoint_maps[name], Mapping):
            raise RestUnavailableError(f"missing REST metric endpoint: {name}")
    sets: list[set[int]] = []
    for name in required:
        sets.append(set(endpoint_maps[name].keys()))
    common = sorted(set.intersection(*sets)) if sets else []
    if not common:
        raise RestUnavailableError("no common REST metric timestamps")
    day_start, day_end = _day_bounds(day)
    for ts_ms in common:
        dt = _ms_to_utc(ts_ms)
        if dt < day_start or dt >= day_end:
            raise AnomalyError("REST metric timestamp outside trade_date")
        if dt.second != 0 or dt.microsecond != 0 or dt.minute % 5 != 0:
            raise AnomalyError("REST metric timestamp not 5-minute aligned")
    first_dt = _ms_to_utc(common[0])
    latest_dt = _ms_to_utc(common[-1])
    expected_last = day_start + timedelta(minutes=5 * (EXPECTED_5M_SAMPLES - 1))
    if day < now.date():
        if latest_dt != expected_last or len(common) != EXPECTED_5M_SAMPLES:
            raise StaleIntradayError(
                "REST metrics are incomplete/stale for a completed UTC day"
            )
        complete = True
    else:
        if latest_dt > now + timedelta(minutes=1):
            raise AnomalyError("REST metric timestamp is in the future")
        if now - latest_dt > timedelta(minutes=STALE_INTRADAY_MINUTES):
            raise StaleIntradayError("REST latest metrics are stale intraday")
        complete = False
    selected_ts = common[-1]
    oi = endpoint_maps["oi"][selected_ts]
    if len(oi) < 2:
        raise AnomalyError("OI tuple missing value")
    global_accounts = float(endpoint_maps["global_account"][selected_ts][0])
    top_accounts = float(endpoint_maps["top_account"][selected_ts][0])
    top_positions = float(endpoint_maps["top_position"][selected_ts][0])
    taker_vol = float(endpoint_maps["taker_volume"][selected_ts][0])
    samples = len(common)
    return ParsedMetrics(
        oi_units=float(oi[0]),
        oi_usdt=float(oi[1]),
        global_accounts=global_accounts,
        top_accounts=top_accounts,
        top_positions=top_positions,
        metrics_taker_vol_ratio=taker_vol,
        metrics_at=latest_dt,
        metrics_first_at=first_dt,
        metrics_last_at=latest_dt,
        samples=samples,
        expected_samples=EXPECTED_5M_SAMPLES,
        gap_count=max(0, EXPECTED_5M_SAMPLES - samples),
        complete=complete,
        source="rest",
    )


def fetch_rest_metrics(
    symbol: str,
    day: date,
    cache: Optional[ResponseCache],
    *,
    offline: bool = False,
    refresh: bool = False,
    limiter: Optional[HostRateLimiter] = None,
    http_get: Optional[Callable[..., Any]] = None,
    now: Optional[datetime] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    rand_fn: Callable[[float, float], float] = random.uniform,
) -> ParsedMetrics:
    now_dt = _as_utc(now or _utc_now())
    if day > now_dt.date():
        raise UnsupportedDateError(f"future date: {day.isoformat()}")
    day_start, day_end = _day_bounds(day)
    start_ms = _ms(day_start)
    if day == now_dt.date():
        end_dt = min(now_dt, day_end - timedelta(milliseconds=1))
    else:
        end_dt = day_end - timedelta(milliseconds=1)
    end_ms = _ms(end_dt)
    endpoint_maps: dict[str, dict[int, tuple[float, ...]]] = {}
    hashes: list[str] = []
    captured_values: list[datetime] = []
    used_cache = False
    for endpoint in REST_METRIC_ENDPOINTS:
        params = [
            ("symbol", symbol),
            ("period", "5m"),
            ("limit", "500"),
            ("startTime", str(start_ms)),
            ("endTime", str(end_ms)),
        ]
        url = f"{FAPI_BASE}{endpoint.path}?{urlencode(params)}"

        def _validator(
            body: bytes,
            ep: RestEndpoint = endpoint,
            s: int = start_ms,
            e: int = end_ms,
        ) -> dict[int, tuple[float, ...]]:
            return _validate_rest_metric_body(
                body, symbol=symbol, endpoint=ep, start_ms=s, end_ms=e
            )

        fetched, parsed_map = fetch_validated(
            url,
            _validator,
            cache,
            offline=offline,
            refresh=refresh,
            limiter=limiter,
            http_get=http_get,
            now=now_dt,
            sleep_fn=sleep_fn,
            rand_fn=rand_fn,
        )
        endpoint_maps[endpoint.name] = parsed_map
        hashes.append(f"{endpoint.name}:{fetched.body_sha256}")
        captured_values.append(fetched.captured_at)
        used_cache = used_cache or fetched.from_cache
    try:
        parsed = combine_rest_metrics(endpoint_maps, symbol, day, now=now_dt)
    except (StaleIntradayError, RestUnavailableError):
        if offline or refresh or not used_cache:
            raise
        return fetch_rest_metrics(
            symbol,
            day,
            cache,
            offline=offline,
            refresh=True,
            limiter=limiter,
            http_get=http_get,
            now=now_dt,
            sleep_fn=sleep_fn,
            rand_fn=rand_fn,
        )
    parsed.source = "rest"
    parsed.source_hash = hashlib.sha256("\n".join(hashes).encode("utf-8")).hexdigest()
    parsed.captured_at = max(captured_values)
    return parsed


class SyncFetcher:
    def __init__(
        self,
        cache: ResponseCache,
        *,
        offline: bool = False,
        limiter: Optional[HostRateLimiter] = None,
        http_get: Optional[Callable[..., Any]] = None,
        now: Optional[datetime] = None,
        funding_enabled: bool = False,
        sleep_fn: Callable[[float], None] = time.sleep,
        rand_fn: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self.cache = cache
        self.offline = offline
        self.limiter = limiter
        self.http_get = http_get
        self.now = _as_utc(now or _utc_now())
        self.today = self.now.date()
        self.funding_enabled = funding_enabled
        self.sleep_fn = sleep_fn
        self.rand_fn = rand_fn
        self._monthly: dict[tuple[str, str], Any] = {}

    def _fetch_monthly(self, symbol: str, month: str) -> KlineBundle:
        key = (symbol, month)
        if key in self._monthly:
            cached = self._monthly[key]
            if isinstance(cached, Exception):
                raise cached
            return cached
        url = monthly_klines_url(symbol, month)

        def _validator(body: bytes) -> dict[date, KlineDay]:
            return parse_klines_archive(body, symbol, expect_month=month)

        try:
            fetched, days = fetch_validated(
                url,
                _validator,
                self.cache,
                offline=self.offline,
                refresh=False,
                limiter=self.limiter,
                http_get=self.http_get,
                now=self.now,
                sleep_fn=self.sleep_fn,
                rand_fn=self.rand_fn,
            )
        except (NotFoundError, CacheMissError, UpstreamError) as exc:
            self._monthly[key] = exc
            raise
        bundle = KlineBundle(
            days=days,
            source="monthly_archive",
            source_hash=fetched.body_sha256,
            captured_at=fetched.captured_at,
        )
        self._monthly[key] = bundle
        return bundle

    def _fetch_daily(self, symbol: str, day: date) -> ParsedKline:
        url = daily_klines_url(symbol, day)

        def _validator(body: bytes) -> dict[date, KlineDay]:
            return parse_klines_archive(body, symbol, expect_day=day)

        fetched, days = fetch_validated(
            url,
            _validator,
            self.cache,
            offline=self.offline,
            refresh=False,
            limiter=self.limiter,
            http_get=self.http_get,
            now=self.now,
            sleep_fn=self.sleep_fn,
            rand_fn=self.rand_fn,
        )
        kline = days.get(day)
        if kline is None:
            raise NotFoundError(f"daily kline missing {day.isoformat()}")
        return ParsedKline(
            day=kline,
            source="daily_archive",
            source_hash=fetched.body_sha256,
            captured_at=fetched.captured_at,
        )

    def _fetch_fapi_kline(self, symbol: str, day: date) -> ParsedKline:
        url = fapi_klines_url(symbol, day)

        def _validator(body: bytes) -> KlineDay:
            return parse_fapi_klines(body, symbol, day)

        fetched, kline = fetch_validated(
            url,
            _validator,
            self.cache,
            offline=self.offline,
            refresh=False,
            limiter=self.limiter,
            http_get=self.http_get,
            now=self.now,
            sleep_fn=self.sleep_fn,
            rand_fn=self.rand_fn,
        )
        return ParsedKline(
            day=kline,
            source="fapi_klines",
            source_hash=fetched.body_sha256,
            captured_at=fetched.captured_at,
        )

    def klines_for_day(self, symbol: str, day: date) -> Optional[ParsedKline]:
        if day >= self.today:
            return None  # never treat an unfinished UTC candle as a full-day close
        month = day.strftime("%Y-%m")
        current_month = self.today.strftime("%Y-%m")
        errors: list[DuoError] = []
        if month < current_month:
            try:
                bundle = self._fetch_monthly(symbol, month)
            except (NotFoundError, CacheMissError, UpstreamError) as exc:
                errors.append(exc)
            else:
                kline = bundle.days.get(day)
                if kline is not None:
                    return ParsedKline(
                        day=kline,
                        source=bundle.source,
                        source_hash=bundle.source_hash,
                        captured_at=bundle.captured_at,
                    )
                errors.append(
                    NotFoundError(f"monthly archive missing date {day.isoformat()}")
                )
        try:
            return self._fetch_daily(symbol, day)
        except (NotFoundError, CacheMissError, UpstreamError) as exc:
            errors.append(exc)
        if day >= self.today - timedelta(days=REST_LOOKBACK_DAYS):
            try:
                return self._fetch_fapi_kline(symbol, day)
            except (NotFoundError, CacheMissError, UpstreamError) as exc:
                errors.append(exc)
        if self.offline and any(
            isinstance(err, CacheMissError) for err in errors
        ) and all(
            isinstance(err, (CacheMissError, NotFoundError)) for err in errors
        ):
            raise CacheMissError(f"klines cache miss for {symbol} {day.isoformat()}")
        non_not_found = [err for err in errors if not isinstance(err, NotFoundError)]
        if non_not_found:
            raise non_not_found[-1]
        raise NotFoundError(f"klines not found for {symbol} {day.isoformat()}")

    def metrics_archive(self, symbol: str, day: date) -> ParsedMetrics:
        url = metrics_archive_url(symbol, day)

        def _validator(body: bytes) -> ParsedMetrics:
            return parse_metrics_archive(body, symbol, day)

        fetched, parsed = fetch_validated(
            url,
            _validator,
            self.cache,
            offline=self.offline,
            refresh=False,
            limiter=self.limiter,
            http_get=self.http_get,
            now=self.now,
            sleep_fn=self.sleep_fn,
            rand_fn=self.rand_fn,
        )
        parsed.source = "archive"
        parsed.source_hash = fetched.body_sha256
        parsed.captured_at = fetched.captured_at
        return parsed

    def metrics_rest(
        self, symbol: str, day: date, *, refresh: bool = False
    ) -> ParsedMetrics:
        return fetch_rest_metrics(
            symbol,
            day,
            self.cache,
            offline=self.offline,
            refresh=refresh,
            limiter=self.limiter,
            http_get=self.http_get,
            now=self.now,
            sleep_fn=self.sleep_fn,
            rand_fn=self.rand_fn,
        )

    def funding_for_day(self, symbol: str, day: date) -> Optional[FundingData]:
        if not self.funding_enabled or day >= self.today:
            return None
        day_start, day_end = _day_bounds(day)
        params = [
            ("symbol", symbol),
            ("startTime", str(_ms(day_start))),
            ("endTime", str(_ms(day_end - timedelta(milliseconds=1)))),
            ("limit", "1000"),
        ]
        url = f"{FAPI_BASE}/fapi/v1/fundingRate?{urlencode(params)}"

        def _validator(body: bytes) -> list[float]:
            return parse_funding_body(body, symbol, day)

        try:
            fetched, rates = fetch_validated(
                url,
                _validator,
                self.cache,
                offline=self.offline,
                refresh=False,
                limiter=self.limiter,
                http_get=self.http_get,
                now=self.now,
                sleep_fn=self.sleep_fn,
                rand_fn=self.rand_fn,
            )
        except (NotFoundError, CacheMissError, UpstreamError):
            return None
        return FundingData(
            rate=sum(rates) / len(rates),
            source="fapi_funding",
            captured_at=fetched.captured_at,
        )


def _build_day_row(
    symbol: str,
    day: date,
    metrics: Optional[ParsedMetrics],
    kline: Optional[ParsedKline],
    funding: Optional[FundingData],
    *,
    now: datetime,
    today: date,
) -> Optional[dict[str, Any]]:
    if metrics is None and kline is None:
        return None
    captured = [
        item.captured_at
        for item in (metrics, kline, funding)
        if item is not None and item.captured_at is not None
    ]
    observed_at = max(captured) if captured else now
    row: dict[str, Any] = {
        "symbol": symbol,
        "trade_date": day,
        "open_price": None,
        "high_price": None,
        "low_price": None,
        "close": None,
        "volume_base": None,
        "quote_volume_usdt": None,
        "taker_buy_base": None,
        "taker_sell_base": None,
        "taker_buy_quote_usdt": None,
        "taker_ratio": None,
        "oi_units": None,
        "oi_usdt": None,
        "global_accounts": None,
        "top_accounts": None,
        "top_positions": None,
        "funding_rate": None,
        "metrics_at": None,
        "metrics_first_at": None,
        "metrics_last_at": None,
        "samples": None,
        "expected_samples": None,
        "gap_count": None,
        "metrics_taker_vol_ratio": None,
        "complete": False,
        "source": "",
        "metrics_source": None,
        "klines_source": None,
        "funding_source": None,
        "metrics_sha256": None,
        "klines_sha256": None,
        "record_revision": 1,
        "observed_at": observed_at,
    }
    source_parts: list[str] = []
    if metrics is not None:
        row.update(
            {
                "oi_units": metrics.oi_units,
                "oi_usdt": metrics.oi_usdt,
                "global_accounts": metrics.global_accounts,
                "top_accounts": metrics.top_accounts,
                "top_positions": metrics.top_positions,
                "metrics_taker_vol_ratio": metrics.metrics_taker_vol_ratio,
                "metrics_at": metrics.metrics_at,
                "metrics_first_at": metrics.metrics_first_at,
                "metrics_last_at": metrics.metrics_last_at,
                "samples": metrics.samples,
                "expected_samples": metrics.expected_samples,
                "gap_count": metrics.gap_count,
                "metrics_source": metrics.source,
                "metrics_sha256": metrics.source_hash or None,
            }
        )
        source_parts.append(f"metrics_{metrics.source}")
    if kline is not None:
        kd = kline.day
        row.update(
            {
                "open_price": kd.open_price,
                "high_price": kd.high_price,
                "low_price": kd.low_price,
                "close": kd.close,
                "volume_base": kd.volume_base,
                "quote_volume_usdt": kd.quote_volume_usdt,
                "taker_buy_base": kd.taker_buy_base,
                "taker_sell_base": kd.taker_sell_base,
                "taker_buy_quote_usdt": kd.taker_buy_quote_usdt,
                "taker_ratio": kd.taker_ratio,
                "klines_source": kline.source,
                "klines_sha256": kline.source_hash,
            }
        )
        source_parts.append(f"klines_{kline.source}")
    if funding is not None and funding.rate is not None:
        row["funding_rate"] = funding.rate
        row["funding_source"] = funding.source
        source_parts.append(f"funding_{funding.source}")
    if not source_parts:
        return None
    row["source"] = "+".join(source_parts)
    row["complete"] = bool(
        day < today
        and metrics is not None
        and metrics.complete
        and kline is not None
    )
    return row


def _resolve_metrics(
    fetcher: SyncFetcher,
    symbol: str,
    day: date,
    *,
    prefer_rest: bool,
    today: date,
) -> ParsedMetrics:
    attempts: list[tuple[str, DuoError]] = []
    order = ("rest", "archive") if prefer_rest else ("archive", "rest")
    for kind in order:
        if kind == "rest" and day < today - timedelta(days=REST_LOOKBACK_DAYS):
            continue
        try:
            if kind == "rest":
                refresh = (not fetcher.offline) and day >= today - timedelta(days=2)
                return fetcher.metrics_rest(symbol, day, refresh=refresh)
            return fetcher.metrics_archive(symbol, day)
        except (UpstreamBlocked, AnomalyError):
            raise
        except DuoError as exc:
            attempts.append((kind, exc))
    if not attempts:
        raise NotFoundError(f"metrics unavailable for {symbol} {day.isoformat()}")
    if fetcher.offline and any(isinstance(exc, CacheMissError) for _, exc in attempts):
        raise CacheMissError(
            "; ".join(f"{kind}:{exc}" for kind, exc in attempts)
        )
    stale = [exc for _, exc in attempts if isinstance(exc, StaleIntradayError)]
    if stale:
        raise StaleIntradayError(
            "; ".join(f"{kind}:{exc}" for kind, exc in attempts)
        )
    non_not_found = [
        exc for _, exc in attempts if not isinstance(exc, NotFoundError)
    ]
    if non_not_found:
        raise non_not_found[-1]
    raise NotFoundError("; ".join(f"{kind}:{exc}" for kind, exc in attempts))


def _classify_error(exc: DuoError, kind: str) -> tuple[str, str]:
    if isinstance(exc, CacheMissError):
        return f"{kind}_cache_miss", str(exc)
    if isinstance(exc, NotFoundError):
        code = "metrics_not_found" if kind == "metrics" else "klines_not_found"
        return code, str(exc)
    if isinstance(exc, StaleIntradayError):
        return "stale_intraday", str(exc)
    if isinstance(exc, RestUnavailableError):
        return "rest_unavailable", str(exc)
    if isinstance(exc, UpstreamError):
        return f"{kind}_upstream_error", str(exc)
    if isinstance(exc, UnsupportedDateError):
        return "unsupported_date", str(exc)
    return f"{kind}_error", str(exc)


def parse_symbols(raw: Optional[str | Sequence[str]]) -> tuple[str, ...]:
    if raw is None:
        return SYMBOLS
    if isinstance(raw, str):
        items = [item.strip() for item in raw.split(",") if item.strip()]
    else:
        items = [str(item).strip() for item in raw if str(item).strip()]
    if not items:
        raise ConfigurationError("at least one symbol is required")
    result: list[str] = []
    for item in items:
        if item not in SYMBOLS:
            raise ConfigurationError(f"unsupported symbol: {item}")
        if item not in result:
            result.append(item)
    return tuple(result)


def database_write_allowed(dbname: Optional[str]) -> bool:
    if not dbname:
        return False
    return dbname == "bp_next" or dbname.startswith("bp_next_")


def open_verified_connection(
    env: Optional[Mapping[str, str]] = None,
) -> Any:
    source = os.environ if env is None else env
    dbname = (source.get("PGDATABASE") or "").strip()
    host = (source.get("PGHOST") or "").strip()
    user = (source.get("PGUSER") or "").strip()
    if not dbname or not host or not user:
        raise ConfigurationError("explicit PGHOST/PGUSER/PGDATABASE env required")
    port_raw = (source.get("PGPORT") or "5432").strip() or "5432"
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise ConfigurationError("PGPORT must be an integer") from exc
    kwargs: dict[str, Any] = {
        "host": host,
        "port": port,
        "user": user,
        "dbname": dbname,
        "connect_timeout": 10,
        "autocommit": True,
    }
    password = source.get("PGPASSWORD")
    if password is not None:
        kwargs["password"] = password
    sslmode = (source.get("PGSSLMODE") or "").strip()
    if sslmode:
        kwargs["sslmode"] = sslmode
    try:
        import psycopg  # lazy explicit-env DB import
    except ImportError as exc:
        raise ConfigurationError("psycopg is required for --apply") from exc
    conn = psycopg.connect(**kwargs)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            row = cur.fetchone()
        actual = row[0] if row else None
        if not database_write_allowed(actual):
            raise WritePermissionError(
                f"writes allowed only on bp_next or bp_next_*; "
                f"current_database()={actual!r}"
            )
        return conn
    except Exception:
        conn.close()
        raise


_UPSERT_INSTRUMENT_SQL = """
INSERT INTO public.bp_binance_instrument
    (symbol, base_asset, quote_asset, market_type, status, listed_on,
     first_seen_at, last_seen_at)
VALUES (%s, %s, 'USDT', 'USD_M_PERPETUAL', 'TRADING', %s, %s, %s)
ON CONFLICT (symbol) DO UPDATE SET
    base_asset = EXCLUDED.base_asset,
    quote_asset = EXCLUDED.quote_asset,
    market_type = EXCLUDED.market_type,
    status = EXCLUDED.status,
    listed_on = EXCLUDED.listed_on,
    last_seen_at = GREATEST(
        public.bp_binance_instrument.last_seen_at, EXCLUDED.last_seen_at
    )
"""

_UPSERT_DAY_SQL = """
INSERT INTO public.bp_binance_day (
    symbol, trade_date, open_price, high_price, low_price, close,
    volume_base, quote_volume_usdt, taker_buy_base, taker_sell_base,
    taker_buy_quote_usdt, taker_ratio, oi_units, oi_usdt, global_accounts,
    top_accounts, top_positions, funding_rate, metrics_at, metrics_first_at,
    metrics_last_at, samples, expected_samples, gap_count,
    metrics_taker_vol_ratio, complete, source, metrics_source, klines_source,
    funding_source, metrics_sha256, klines_sha256, record_revision, observed_at
) VALUES (
    %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s
)
ON CONFLICT (symbol, trade_date) DO UPDATE SET
    open_price = EXCLUDED.open_price,
    high_price = EXCLUDED.high_price,
    low_price = EXCLUDED.low_price,
    close = EXCLUDED.close,
    volume_base = EXCLUDED.volume_base,
    quote_volume_usdt = EXCLUDED.quote_volume_usdt,
    taker_buy_base = EXCLUDED.taker_buy_base,
    taker_sell_base = EXCLUDED.taker_sell_base,
    taker_buy_quote_usdt = EXCLUDED.taker_buy_quote_usdt,
    taker_ratio = EXCLUDED.taker_ratio,
    oi_units = EXCLUDED.oi_units,
    oi_usdt = EXCLUDED.oi_usdt,
    global_accounts = EXCLUDED.global_accounts,
    top_accounts = EXCLUDED.top_accounts,
    top_positions = EXCLUDED.top_positions,
    funding_rate = EXCLUDED.funding_rate,
    metrics_at = EXCLUDED.metrics_at,
    metrics_first_at = EXCLUDED.metrics_first_at,
    metrics_last_at = EXCLUDED.metrics_last_at,
    samples = EXCLUDED.samples,
    expected_samples = EXCLUDED.expected_samples,
    gap_count = EXCLUDED.gap_count,
    metrics_taker_vol_ratio = EXCLUDED.metrics_taker_vol_ratio,
    complete = EXCLUDED.complete,
    source = EXCLUDED.source,
    metrics_source = EXCLUDED.metrics_source,
    klines_source = EXCLUDED.klines_source,
    funding_source = EXCLUDED.funding_source,
    metrics_sha256 = EXCLUDED.metrics_sha256,
    klines_sha256 = EXCLUDED.klines_sha256,
    observed_at = GREATEST(
        public.bp_binance_day.observed_at, EXCLUDED.observed_at
    ),
    record_revision = public.bp_binance_day.record_revision + 1
WHERE (
    (public.bp_binance_day.complete IS NOT TRUE AND EXCLUDED.complete IS TRUE)
    OR (
        public.bp_binance_day.complete = EXCLUDED.complete
        AND (
            COALESCE(EXCLUDED.metrics_sha256, '')
                <> COALESCE(public.bp_binance_day.metrics_sha256, '')
            OR COALESCE(EXCLUDED.klines_sha256, '')
                <> COALESCE(public.bp_binance_day.klines_sha256, '')
            OR COALESCE(
                    EXCLUDED.metrics_at, TIMESTAMPTZ '1970-01-01 00:00:00+00'
                ) > COALESCE(
                    public.bp_binance_day.metrics_at,
                    TIMESTAMPTZ '1970-01-01 00:00:00+00'
                )
            OR (
                public.bp_binance_day.close IS NULL
                AND EXCLUDED.close IS NOT NULL
            )
        )
    )
)
"""


def _day_payload(row: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        row["symbol"],
        row["trade_date"],
        row["open_price"],
        row["high_price"],
        row["low_price"],
        row["close"],
        row["volume_base"],
        row["quote_volume_usdt"],
        row["taker_buy_base"],
        row["taker_sell_base"],
        row["taker_buy_quote_usdt"],
        row["taker_ratio"],
        row["oi_units"],
        row["oi_usdt"],
        row["global_accounts"],
        row["top_accounts"],
        row["top_positions"],
        row["funding_rate"],
        row["metrics_at"],
        row["metrics_first_at"],
        row["metrics_last_at"],
        row["samples"],
        row["expected_samples"],
        row["gap_count"],
        row["metrics_taker_vol_ratio"],
        row["complete"],
        row["source"],
        row["metrics_source"],
        row["klines_source"],
        row["funding_source"],
        row["metrics_sha256"],
        row["klines_sha256"],
        row["record_revision"],
        row["observed_at"],
    )


def write_symbol_rows(
    conn: Any, symbol: str, rows: Sequence[Mapping[str, Any]]
) -> int:
    if not rows:
        return 0
    observed_at = max(row["observed_at"] for row in rows)
    instrument_payload = (
        symbol,
        SYMBOL_BASE[symbol],
        SYMBOL_LISTED_ON[symbol],
        observed_at,
        observed_at,
    )
    payload = [_day_payload(row) for row in rows]
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(_UPSERT_INSTRUMENT_SQL, instrument_payload)
            cur.executemany(_UPSERT_DAY_SQL, payload)
    return len(payload)


@dataclass
class SyncOptions:
    start: Optional[date]
    end: Optional[date]
    cache_dir: str | os.PathLike[str]
    symbols: tuple[str, ...] = SYMBOLS
    apply: bool = False
    offline: bool = False
    fetch_only: bool = False
    recent: bool = False
    funding: bool = False
    now: Optional[datetime] = None
    limiter: Optional[HostRateLimiter] = None
    http_get: Optional[Callable[..., Any]] = None
    sleep_fn: Callable[[float], None] = time.sleep
    rand_fn: Callable[[float, float], float] = random.uniform
    progress: Optional[Callable[[dict[str, Any]], None]] = None


def _emit(options: SyncOptions, event: dict[str, Any]) -> None:
    if options.progress is not None:
        options.progress(event)


def _iter_dates(start: date, end: date):
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def _resolve_window(options: SyncOptions, today: date) -> tuple[date, date]:
    if options.recent:
        end = options.end or today
        start = options.start or (end - timedelta(days=6))
    else:
        if options.start is None or options.end is None:
            raise ConfigurationError(
                "--start and --end are required unless --recent is used"
            )
        start, end = options.start, options.end
    if start > end:
        raise ConfigurationError("--start must be <= --end")
    return start, end


def _final_report(
    *,
    ok: bool,
    fatal: Optional[dict[str, Any]],
    summary: dict[str, Any],
    failures: list[dict[str, Any]],
    failure_counts: dict[str, int],
) -> dict[str, Any]:
    total_failures = sum(failure_counts.values())
    return {
        "event": "final",
        "ok": bool(ok),
        "fatal": fatal,
        "summary": summary,
        "failure_counts": dict(sorted(failure_counts.items())),
        "failures": failures,
        "failures_truncated": total_failures > len(failures),
    }


def run_sync(options: SyncOptions) -> dict[str, Any]:
    now = _as_utc(options.now or _utc_now())
    today = now.date()
    summary: dict[str, Any] = {
        "symbols": [],
        "start": None,
        "end": None,
        "days_per_symbol": 0,
        "rows_prepared": 0,
        "complete_rows_prepared": 0,
        "partial_rows_prepared": 0,
        "rows_written": 0,
        "apply": bool(options.apply and not options.fetch_only),
        "fetch_only": bool(options.fetch_only),
        "offline": bool(options.offline),
    }
    failures: list[dict[str, Any]] = []
    failure_counts: dict[str, int] = {}
    fatal: Optional[dict[str, Any]] = None
    conn: Any = None

    def record_failure(
        *,
        symbol: str,
        trade_date: Optional[str],
        code: str,
        message: str = "",
        stage: str = "day",
    ) -> None:
        failure_counts[code] = failure_counts.get(code, 0) + 1
        if len(failures) < MAX_REPORT_FAILURES:
            failures.append(
                {
                    "symbol": symbol,
                    "trade_date": trade_date,
                    "stage": stage,
                    "code": code,
                    "message": str(message)[:300],
                }
            )

    def day_progress(
        *,
        symbol: str,
        day: date,
        status: str,
        row: Optional[Mapping[str, Any]] = None,
        failure: Optional[str] = None,
        message: Optional[str] = None,
    ) -> None:
        _emit(
            options,
            {
                "event": "progress",
                "phase": "day",
                "symbol": symbol,
                "trade_date": day.isoformat(),
                "status": status,
                "complete": row.get("complete") if row is not None else None,
                "source": row.get("source") if row is not None else None,
                "metrics_at": _iso(row.get("metrics_at")) if row is not None else None,
                "samples": row.get("samples") if row is not None else None,
                "gap_count": row.get("gap_count") if row is not None else None,
                "failure": failure,
                "message": message[:300] if message else None,
            },
        )

    try:
        symbols = parse_symbols(options.symbols)
        summary["symbols"] = list(symbols)
        start, end = _resolve_window(options, today)
        summary["start"] = start.isoformat()
        summary["end"] = end.isoformat()
        summary["days_per_symbol"] = (end - start).days + 1
        write_requested = bool(options.apply and not options.fetch_only)
        if write_requested:
            # 启动时校验数据库配置与写库权限（失败快速退出），随后立即关闭；
            # 全量回补抓取可持续数十分钟，长连接会被服务端 idle_session_timeout 断开，
            # 因此真正写入时按标的重新打开连接并写完即关（见下方 write 阶段）。
            probe = open_verified_connection()
            probe.close()
        cache = ResponseCache(options.cache_dir)
        fetcher = SyncFetcher(
            cache,
            offline=options.offline,
            limiter=options.limiter,
            http_get=options.http_get,
            now=now,
            funding_enabled=options.funding,
            sleep_fn=options.sleep_fn,
            rand_fn=options.rand_fn,
        )

        for symbol in symbols:
            symbol_rows: list[dict[str, Any]] = []
            for day in _iter_dates(start, end):
                day_iso = day.isoformat()
                if day > today:
                    record_failure(
                        symbol=symbol,
                        trade_date=day_iso,
                        code="unsupported_date",
                        message="future UTC date",
                    )
                    day_progress(
                        symbol=symbol,
                        day=day,
                        status="unsupported_date",
                        failure="unsupported_date",
                        message="future UTC date",
                    )
                    continue
                if day < SYMBOL_LISTED_ON[symbol]:
                    record_failure(
                        symbol=symbol,
                        trade_date=day_iso,
                        code="prelaunch",
                        message="before instrument listing",
                    )
                    day_progress(
                        symbol=symbol,
                        day=day,
                        status="prelaunch",
                        failure="prelaunch",
                        message="before instrument listing",
                    )
                    continue
                if day < METRICS_ARCHIVE_START:
                    record_failure(
                        symbol=symbol,
                        trade_date=day_iso,
                        code="unsupported_date",
                        message="metrics archive starts 2021-12-01",
                    )
                    day_progress(
                        symbol=symbol,
                        day=day,
                        status="unsupported_date",
                        failure="unsupported_date",
                        message="metrics archive starts 2021-12-01",
                    )
                    continue

                metrics: Optional[ParsedMetrics] = None
                metrics_err: Optional[tuple[str, str]] = None
                kline: Optional[ParsedKline] = None
                kline_err: Optional[tuple[str, str]] = None
                try:
                    age_days = (today - day).days
                    prefer_rest = bool(
                        (options.recent and 0 <= age_days <= REST_LOOKBACK_DAYS)
                        or (0 <= age_days <= 2)
                    )
                    try:
                        metrics = _resolve_metrics(
                            fetcher,
                            symbol,
                            day,
                            prefer_rest=prefer_rest,
                            today=today,
                        )
                    except (UpstreamBlocked, AnomalyError):
                        raise
                    except DuoError as exc:
                        metrics_err = _classify_error(exc, "metrics")

                    if day < today:
                        try:
                            kline = fetcher.klines_for_day(symbol, day)
                        except (UpstreamBlocked, AnomalyError):
                            raise
                        except DuoError as exc:
                            kline_err = _classify_error(exc, "klines")

                    funding = None
                    if options.funding and day < today:
                        funding = fetcher.funding_for_day(symbol, day)
                except (UpstreamBlocked, AnomalyError) as exc:
                    fatal = {
                        "code": type(exc).__name__,
                        "message": str(exc)[:500],
                        "symbol": symbol,
                        "trade_date": day_iso,
                    }
                    break
                except DuoError as exc:
                    fatal = {
                        "code": type(exc).__name__,
                        "message": str(exc)[:500],
                        "symbol": symbol,
                        "trade_date": day_iso,
                    }
                    break

                if metrics is None and kline is None:
                    code = (
                        metrics_err[0]
                        if metrics_err
                        else (kline_err[0] if kline_err else "unavailable")
                    )
                    message_parts = []
                    if metrics_err:
                        message_parts.append(f"metrics:{metrics_err[1]}")
                    else:
                        message_parts.append("metrics:missing")
                    if kline_err:
                        message_parts.append(f"klines:{kline_err[1]}")
                    elif day >= today:
                        message_parts.append("klines:skipped_partial_day")
                    else:
                        message_parts.append("klines:missing")
                    message = "; ".join(message_parts)
                    record_failure(
                        symbol=symbol,
                        trade_date=day_iso,
                        code=code,
                        message=message,
                    )
                    day_progress(
                        symbol=symbol,
                        day=day,
                        status="failed",
                        failure=code,
                        message=message,
                    )
                    continue

                row = _build_day_row(
                    symbol,
                    day,
                    metrics,
                    kline,
                    funding,
                    now=now,
                    today=today,
                )
                if row is None:
                    record_failure(
                        symbol=symbol,
                        trade_date=day_iso,
                        code="unavailable",
                        message="no observations",
                    )
                    day_progress(
                        symbol=symbol,
                        day=day,
                        status="failed",
                        failure="unavailable",
                        message="no observations",
                    )
                    continue
                symbol_rows.append(row)
                if row["complete"]:
                    summary["complete_rows_prepared"] += 1
                else:
                    summary["partial_rows_prepared"] += 1

                if day == today:
                    day_progress(
                        symbol=symbol,
                        day=day,
                        status="partial_intraday",
                        row=row,
                    )
                elif row["complete"]:
                    day_progress(
                        symbol=symbol,
                        day=day,
                        status="ok",
                        row=row,
                    )
                else:
                    code_parts: list[str] = []
                    msg_parts: list[str] = []
                    if metrics_err:
                        code_parts.append(metrics_err[0])
                        msg_parts.append(f"metrics:{metrics_err[1]}")
                    if kline_err:
                        code_parts.append(kline_err[0])
                        msg_parts.append(f"klines:{kline_err[1]}")
                    if metrics is not None and not metrics.complete:
                        code_parts.append("metrics_incomplete")
                        msg_parts.append("metrics incomplete")
                    if kline is None and not kline_err:
                        code_parts.append("klines_missing")
                        msg_parts.append("klines missing")
                    code = code_parts[0] if code_parts else "incomplete"
                    message = "; ".join(msg_parts) or "incomplete completed day"
                    record_failure(
                        symbol=symbol,
                        trade_date=day_iso,
                        code=code,
                        message=message,
                    )
                    day_progress(
                        symbol=symbol,
                        day=day,
                        status="partial",
                        row=row,
                        failure=code,
                        message=message,
                    )

            if fatal is not None:
                break
            summary["rows_prepared"] += len(symbol_rows)
            if write_requested and symbol_rows:
                try:
                    conn = open_verified_connection()
                    written = write_symbol_rows(conn, symbol, symbol_rows)
                except WritePermissionError as exc:
                    fatal = {
                        "code": "WritePermissionError",
                        "message": str(exc)[:500],
                        "symbol": symbol,
                    }
                    break
                except Exception as exc:
                    record_failure(
                        symbol=symbol,
                        trade_date=None,
                        code="db_write_error",
                        message=f"{type(exc).__name__}: {exc}",
                        stage="write",
                    )
                    _emit(
                        options,
                        {
                            "event": "progress",
                            "phase": "write",
                            "symbol": symbol,
                            "status": "error",
                            "rows": len(symbol_rows),
                            "message": str(exc)[:300],
                        },
                    )
                    continue
                else:
                    summary["rows_written"] += written
                    _emit(
                        options,
                        {
                            "event": "progress",
                            "phase": "write",
                            "symbol": symbol,
                            "status": "written",
                            "rows": written,
                        },
                    )
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
            elif write_requested:
                _emit(
                    options,
                    {
                        "event": "progress",
                        "phase": "write",
                        "symbol": symbol,
                        "status": "skipped",
                        "rows": 0,
                    },
                )
    except (UpstreamBlocked, AnomalyError, WritePermissionError, ConfigurationError) as exc:
        fatal = {"code": type(exc).__name__, "message": str(exc)[:500]}
    except Exception as exc:
        fatal = {"code": type(exc).__name__, "message": str(exc)[:500]}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    hard_failures = sum(
        count
        for code, count in failure_counts.items()
        if code not in SKIP_CODES
    )
    ok = fatal is None and hard_failures == 0
    return _final_report(
        ok=ok,
        fatal=fatal,
        summary=summary,
        failures=failures,
        failure_counts=failure_counts,
    )
