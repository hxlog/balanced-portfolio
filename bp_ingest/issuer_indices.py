"""中证指数官网逐标的行情/估值/主档同步与校准。

只使用公开上游：
- https://www.csindex.com.cn/csindex-home/perf/index-perf
- https://www.csindex.com.cn/csindex-home/indexInfo/index-basic-info/{code}
- https://www.csindex.com.cn/csindex-home/indexInfo/index-details-data
- https://www.csindex.com.cn/csindex-home/index-list/queryByIndexCode/{code}
- 方法说明 PDF 仅接受 https://oss-ch.csindex.com.cn/...pdf

口径：
- 行情 source=csindex_perf, adjust=bfq；tradingValue 单位亿元，tradingVol 单位股；
- 官方 peg 字段即 PE-TTM，只写入真实正值；不生成 PB/股息率；
- 估值写入 calc_src=csindex_perf, is_primary=FALSE，不触碰其他来源与主值唯一约束；
- 雪球错位只做同日/下一日聚合审计，不移动任何行情行。
"""
from __future__ import annotations

import email.utils
import json
import math
import os
import re
import time
import traceback
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import psycopg
import requests
from psycopg.types.json import Jsonb

CN = ZoneInfo("Asia/Shanghai")
SOURCE = "csindex_perf"
ADJUST = "bfq"
CALC_SRC = "csindex_perf"
XQ_SOURCE = "cn_index_xueqiu"
CSINDEX_BASE = "https://www.csindex.com.cn/csindex-home/"
TRUSTED_HOSTS = frozenset({"www.csindex.com.cn", "oss-ch.csindex.com.cn"})
MIN_DATE = date(1990, 1, 1)
RATE_LIMIT_SECONDS = 1.0
HTTP_TIMEOUT = 25.0
MAX_RETRIES = 3
ALIGNMENT_THRESHOLD = 1e-4
REFUSAL_STATUSES = frozenset({401, 403, 429})
RETRYABLE_STATUSES = frozenset({500, 502, 503, 504})
CIRCUIT_DEFAULT_COOLDOWN = 900.0
CIRCUIT_RATE_LIMIT_COOLDOWN = 60.0
CODE_RE = re.compile(r"^[0-9A-Z]{6}$")
VERIFIED_ETF_BY_INDEX = {
    "931743": ("159327", "159558", "159516", "560780", "562590"),
}
KNOWN_MARKETS = {"000985": "CSI", "931743": "CSI"}
WHITELIST_TABLES = (
    "bp_index_whitelist",
    "bp_csindex_whitelist",
    "bp_sse_whitelist",
    "bp_sh_index_whitelist",
)
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


class ValidationError(ValueError):
    """输入/上游结构校验失败。"""


class UpstreamError(RuntimeError):
    """公开上游请求失败。"""


class CircuitOpenError(UpstreamError):
    """熔断暂停期间禁止发起新的上游请求。"""

    def __init__(
        self,
        reason: str,
        remaining_seconds: float = 0.0,
        open_until: Optional[float] = None,
    ) -> None:
        self.reason = str(reason or "upstream_refusal")
        self.remaining_seconds = max(0.0, float(remaining_seconds or 0.0))
        self.open_until = open_until
        suffix = ""
        if open_until:
            try:
                suffix = (
                    f";resume_after="
                    f"{datetime.fromtimestamp(open_until, timezone.utc).isoformat()}"
                )
            except (OverflowError, OSError, ValueError):
                suffix = ""
        super().__init__(f"circuit_open:{self.reason}{suffix}")


class CircuitBreaker:
    """跨代码/端点共享的拒绝态熔断器；状态可序列化到 checkpoint。"""

    def __init__(
        self,
        *,
        clock=time.time,
        default_cooldown: float = CIRCUIT_DEFAULT_COOLDOWN,
        rate_limit_cooldown: float = CIRCUIT_RATE_LIMIT_COOLDOWN,
    ) -> None:
        self.clock = clock
        self.default_cooldown = float(default_cooldown)
        self.rate_limit_cooldown = float(rate_limit_cooldown)
        self.open_until = 0.0
        self.opened_at: Optional[float] = None
        self.reason = ""
        self.last_reason = ""

    def _now(self) -> float:
        try:
            return float(self.clock())
        except Exception:
            return time.time()

    def remaining(self) -> float:
        return max(0.0, self.open_until - self._now())

    def is_open(self) -> bool:
        return self.remaining() > 0.0

    def trip(self, reason: str, cooldown: Optional[float] = None) -> None:
        now = self._now()
        duration = self.default_cooldown if cooldown is None else max(0.0, float(cooldown))
        until = now + duration
        text = str(reason or "upstream_refusal")
        self.reason = text
        self.last_reason = text
        if until >= self.open_until:
            self.open_until = until
            self.opened_at = now
        if self.opened_at is None:
            self.opened_at = now

    def trip_for_status(self, status_code: int, retry_after: Optional[float] = None) -> None:
        status = int(status_code)
        if status == 429:
            cooldown = retry_after if retry_after is not None else self.rate_limit_cooldown
        else:
            cooldown = retry_after if retry_after is not None else self.default_cooldown
        self.trip(f"http_{status}", cooldown)

    def check(self) -> None:
        now = self._now()
        remaining = max(0.0, self.open_until - now)
        if remaining > 0.0:
            raise CircuitOpenError(
                self.reason or self.last_reason or "upstream_refusal",
                remaining,
                self.open_until,
            )
        if self.open_until:
            self.open_until = 0.0
            self.reason = ""
            self.opened_at = None

    def to_state(self) -> dict[str, Any]:
        return {
            "open_until": float(self.open_until),
            "opened_at": self.opened_at,
            "reason": self.reason or self.last_reason,
        }

    @classmethod
    def from_state(
        cls,
        state: Optional[Mapping[str, Any]],
        *,
        clock=time.time,
        default_cooldown: float = CIRCUIT_DEFAULT_COOLDOWN,
        rate_limit_cooldown: float = CIRCUIT_RATE_LIMIT_COOLDOWN,
    ) -> "CircuitBreaker":
        breaker = cls(
            clock=clock,
            default_cooldown=default_cooldown,
            rate_limit_cooldown=rate_limit_cooldown,
        )
        if not isinstance(state, Mapping):
            return breaker
        until = _safe_float(state.get("open_until"))
        if until is None or until <= breaker._now():
            return breaker
        reason = _text(state.get("reason")) or "upstream_refusal"
        breaker.open_until = until
        breaker.reason = reason
        breaker.last_reason = reason
        breaker.opened_at = _safe_float(state.get("opened_at")) or breaker._now()
        return breaker

    def snapshot(self) -> dict[str, Any]:
        now = self._now()
        remaining = max(0.0, self.open_until - now)
        open_ = remaining > 0.0
        until = self.open_until if open_ else None
        until_iso = None
        if until is not None:
            try:
                until_iso = datetime.fromtimestamp(until, timezone.utc).isoformat()
            except (OverflowError, OSError, ValueError):
                until_iso = None
        return {
            "open": open_,
            "reason": self.reason if open_ else None,
            "last_reason": self.last_reason or None,
            "opened_at": self.opened_at if open_ else None,
            "open_until": until,
            "open_until_iso": until_iso,
            "remaining_seconds": round(remaining, 3) if open_ else 0.0,
        }


def today_cn() -> date:
    return datetime.now(CN).date()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def safe_traceback(exc: BaseException) -> str:
    frames = traceback.extract_tb(exc.__traceback__)[-5:]
    joined = "; ".join(
        f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}" for frame in frames
    )
    message = re.sub(r"\s+", " ", str(exc))[:200]
    return f"{type(exc).__name__}: {message} | {joined}"[:1000]


def safe_message(exc: BaseException | None, fallback: str = "") -> str:
    if exc is None:
        return fallback[:300]
    return re.sub(r"\s+", " ", str(exc))[:300] or fallback[:300]


def validate_code(code: Any) -> str:
    text = str(code or "").strip().upper()
    if not CODE_RE.fullmatch(text) or not any(ch.isdigit() for ch in text):
        raise ValidationError("invalid_index_code")
    return text


def parse_yyyymmdd(
    raw: Any,
    *,
    field: str = "date",
    min_date: date = MIN_DATE,
    max_date: Optional[date] = None,
) -> date:
    if isinstance(raw, bool):
        raise ValidationError(f"{field}_invalid")
    if isinstance(raw, int):
        text = str(raw)
    else:
        text = str(raw or "").strip()
    if not re.fullmatch(r"\d{8}", text):
        raise ValidationError(f"{field}_invalid")
    try:
        day = date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    except ValueError as exc:
        raise ValidationError(f"{field}_invalid") from exc
    if day < min_date:
        raise ValidationError(f"{field}_too_old")
    if max_date is not None and day > max_date:
        raise ValidationError(f"{field}_future")
    return day


def parse_loose_date(raw: Any) -> Optional[date]:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text = str(raw or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d{8}", text):
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text[:10]):
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _number(
    value: Any,
    field: str,
    *,
    required: bool = False,
    positive: bool = False,
    nonneg: bool = False,
) -> Optional[float]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ValidationError(f"{field}_missing")
        return None
    if isinstance(value, bool):
        raise ValidationError(f"{field}_invalid")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field}_invalid") from exc
    if not math.isfinite(number):
        raise ValidationError(f"{field}_invalid")
    if positive and number <= 0:
        raise ValidationError(f"{field}_not_positive")
    if nonneg and number < 0:
        raise ValidationError(f"{field}_negative")
    return number


def _safe_float(value: Any) -> Optional[float]:
    try:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _peg_ttm(value: Any) -> Optional[float]:
    number = _safe_float(value)
    return number if number is not None and number > 0 else None


def _rel_diff(a: float, b: float) -> float:
    return abs(a - b) / max(abs(b), 1e-12)


def validate_change_pct(provided: Any, previous_close: Optional[float], close: float) -> Optional[float]:
    if provided is None or (isinstance(provided, str) and not provided.strip()):
        return None
    number = _number(provided, "changePct")
    if abs(number or 0.0) > 100:
        raise ValidationError("change_pct_range")
    if previous_close is None or previous_close <= 0:
        return number
    expected = (close / previous_close - 1.0) * 100.0
    tolerance = max(0.25, abs(expected) * 0.05)
    if abs(expected) > 0.001:
        if abs(number - expected) > tolerance:
            if abs(number * 100.0 - expected) <= tolerance and abs(number) < 2:
                raise ValidationError("change_pct_unit_ratio")
            raise ValidationError("change_pct_mismatch")
    elif abs(number) > max(1.0, tolerance):
        raise ValidationError("change_pct_mismatch")
    return number


KNOWN_BASE_DATES = {"931743": date(2018, 12, 28), "000985": date(2004, 12, 31)}


def _known_base_date(code: str, existing: Optional[Mapping[str, Any]], today: date) -> Optional[date]:
    day = parse_loose_date((existing or {}).get("base_date"))
    if day is None:
        day = KNOWN_BASE_DATES.get(code)
    if day is None or day < MIN_DATE or day > today:
        return None
    return day


def _is_synthetic_base_row(item: Mapping[str, Any]) -> bool:
    def blank(key: str) -> bool:
        value = item.get(key)
        return value is None or (isinstance(value, str) and not value.strip())

    return (
        _safe_float(item.get("close")) == 1000.0
        and _safe_float(item.get("changePct")) == 0.0
        and _safe_float(item.get("tradingVol")) == 0.0
        and blank("open")
        and blank("high")
        and blank("low")
    )


def _validate_perf_response(payload: Mapping[str, Any], code: str) -> None:
    raw_code = payload.get("code")
    if raw_code not in (None, ""):
        text = str(raw_code).strip()
        if text != code and text not in ("0", "200", "200.0"):
            raise ValidationError(f"response_code:{text[:20]}")
    raw_identity = payload.get("indexCode")
    if raw_identity not in (None, "") and _text(raw_identity) != code:
        raise ValidationError(f"code_mismatch:{_text(raw_identity) or 'missing'}")


def parse_perf_payload(
    payload: Mapping[str, Any],
    code: str,
    start: date,
    end: date,
    *,
    today: Optional[date] = None,
    previous_close: Optional[float] = None,
    base_date: Optional[date] = None,
) -> tuple[list[dict[str, Any]], list[str], str]:
    code = validate_code(code)
    if not isinstance(payload, Mapping):
        raise ValidationError("perf_payload_invalid")
    _validate_perf_response(payload, code)
    data = payload.get("data")
    if data is None:
        return [], [], ""
    if not isinstance(data, list):
        raise ValidationError("perf_data_not_list")
    today = today or today_cn()
    base_date = parse_loose_date(base_date) if base_date is not None else None
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    name = ""
    previous = previous_close
    seen_dates: set[date] = set()
    for index, item in enumerate(data):
        if not isinstance(item, Mapping):
            errors.append(f"row[{index}]:not_mapping")
            continue
        item_code = _text(item.get("indexCode"))
        if item_code != code:
            raise ValidationError(f"code_mismatch:{item_code or 'missing'}")
        name = name or _text(item.get("indexNameCnAll")) or _text(item.get("indexNameCn")) or ""
        try:
            raw_date = item.get("tradeDate")
            day = parse_yyyymmdd(raw_date, field="tradeDate", max_date=today)
            if base_date is not None and day < base_date and _is_synthetic_base_row(item):
                continue
            if day < start or day > end:
                raise ValidationError("trade_date_out_of_range")
            if day in seen_dates:
                raise ValidationError("duplicate_trade_date")
            close = _number(item.get("close"), "close", required=True, positive=True)
            open_ = _number(item.get("open"), "open", positive=True)
            high = _number(item.get("high"), "high", positive=True)
            low = _number(item.get("low"), "low", positive=True)
            if high is not None and low is not None and high < low:
                raise ValidationError("ohlc_high_low")
            for value in (open_, close):
                if value is not None and high is not None and value > high:
                    raise ValidationError("ohlc_high")
                if value is not None and low is not None and value < low:
                    raise ValidationError("ohlc_low")
            previous_for_row = previous
            previous = close
            volume_raw = _number(item.get("tradingVol"), "tradingVol", nonneg=True)
            amount = _number(item.get("tradingValue"), "tradingValue", nonneg=True)
            try:
                pct = validate_change_pct(item.get("changePct"), previous_for_row, close)
            except ValidationError as exc:
                if str(exc) != "change_pct_mismatch":
                    raise
                if previous_for_row is None or previous_for_row <= 0:
                    raise
                pct = (close / previous_for_row - 1.0) * 100.0
                errors.append(f"row[{index}]:change_pct_mismatch")
            pe_ttm = _peg_ttm(item.get("peg"))
            rows.append(
                {
                    "trade_date": day,
                    "symbol": code,
                    "source": SOURCE,
                    "adjust": ADJUST,
                    "category": "index",
                    "name": name or None,
                    "open": open_,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": int(round(volume_raw)) if volume_raw is not None else None,
                    "amount": amount,
                    "turnover_rate": None,
                    "pct_change": pct,
                    "pe_ttm": pe_ttm,
                }
            )
            seen_dates.add(day)
            previous = close
        except ValidationError as exc:
            errors.append(f"row[{index}]:{exc}")
    rows.sort(key=lambda row: row["trade_date"])
    return rows, errors, name


def parse_basic_info(
    payload: Mapping[str, Any],
    code: str,
    *,
    today: Optional[date] = None,
) -> dict[str, Any]:
    code = validate_code(code)
    today = today or today_cn()
    data = payload.get("data") if isinstance(payload, Mapping) else None
    if isinstance(data, list):
        data = data[0] if data and isinstance(data[0], Mapping) else {}
    if not isinstance(data, Mapping):
        raise ValidationError("basic_info_data_missing")
    keep = (
        "indexFullNameCn",
        "indexShortNameCn",
        "basicDate",
        "basicIndex",
        "indexCnDesc",
        "currencyEn",
    )
    raw = {key: data.get(key) for key in keep}
    anomalies: list[str] = []
    raw_basic_date = data.get("basicDate")
    base_date = parse_loose_date(raw_basic_date)
    if base_date is None:
        if raw_basic_date not in (None, ""):
            anomalies.append("basicDate_invalid_preserved")
    elif base_date > today or base_date < MIN_DATE:
        anomalies.append("basicDate_anomalous_preserved")
        base_date = None
    base_point = None
    raw_basic_index = data.get("basicIndex")
    if raw_basic_index not in (None, ""):
        try:
            base_point = _number(raw_basic_index, "basicIndex", positive=True)
        except ValidationError:
            anomalies.append("basicIndex_invalid_preserved")
    return {
        "index_code": code,
        "name": _text(data.get("indexFullNameCn")),
        "short_name": _text(data.get("indexShortNameCn")),
        "base_date": base_date,
        "base_point": base_point,
        "intro": _text(data.get("indexCnDesc")),
        "currency": _text(data.get("currencyEn")),
        "raw": raw,
        "basic_date_raw_preserved": raw_basic_date,
        "anomalies": anomalies,
    }


def validate_methodology_url(url: Any) -> Optional[str]:
    if not isinstance(url, str) or not url.strip():
        return None
    url = url.strip()
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.hostname != "oss-ch.csindex.com.cn":
        return None
    if parts.username or parts.password or parts.port not in (None, 443):
        return None
    path = parts.path or ""
    if ".." in path or not path.lower().endswith(".pdf"):
        return None
    return url


def parse_methodology_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    data = payload.get("data") if isinstance(payload, Mapping) else None
    plans = data.get("编制方案") if isinstance(data, Mapping) else None
    if isinstance(plans, Mapping):
        plans = [plans]
    raw_url = None
    if isinstance(plans, list):
        for item in plans:
            if isinstance(item, Mapping) and item.get("filePath"):
                raw_url = _text(item.get("filePath"))
                break
    valid = validate_methodology_url(raw_url)
    return {"raw_url": raw_url, "url": valid, "valid": valid is not None}


def parse_products_payload(payload: Mapping[str, Any], code: str) -> list[dict[str, Any]]:
    code = validate_code(code)
    data = payload.get("data") if isinstance(payload, Mapping) else None
    if not isinstance(data, list):
        return []
    out: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, Mapping):
            continue
        product_code = _text(item.get("productCode"))
        if not product_code or not re.fullmatch(r"\d{6}", product_code):
            continue
        item_index = _text(item.get("indexCode"))
        if item_index and item_index != code:
            continue
        fund_name = _text(item.get("fundName"))
        out.append(
            {
                "product_code": product_code,
                "fund_name": fund_name,
                "fund_manager": _text(item.get("fundManager")),
                "index_code": item_index or code,
                "inception_date_raw": _text(item.get("inceptionDate")),
                "exchange": _text(item.get("exchange")),
                "aum": _safe_float(item.get("aum")),
                "is_otc_linked": bool(fund_name and "联接" in fund_name),
            }
        )
    out.sort(key=lambda item: item["product_code"])
    return out


def verified_etf_codes(code: str) -> tuple[str, ...]:
    return VERIFIED_ETF_BY_INDEX.get(validate_code(code), ())


class RateLimiter:
    def __init__(
        self,
        min_interval: float = RATE_LIMIT_SECONDS,
        clock=time.monotonic,
        sleep=time.sleep,
    ) -> None:
        self.min_interval = float(min_interval)
        self.clock = clock
        self.sleep = sleep
        self.last = 0.0

    def wait(self) -> None:
        now = self.clock()
        delta = self.last + self.min_interval - now
        if delta > 0:
            self.sleep(delta)
        self.last = self.clock()


def validate_trusted_url(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise ValidationError("untrusted_url") from exc
    if parts.scheme != "https" or parts.hostname not in TRUSTED_HOSTS:
        raise ValidationError("untrusted_url")
    if parts.username or parts.password:
        raise ValidationError("untrusted_url")
    return url


class HttpClient:
    def __init__(
        self,
        session: Optional[requests.Session] = None,
        limiter: Optional[RateLimiter] = None,
        timeout: float = HTTP_TIMEOUT,
        max_retries: int = MAX_RETRIES,
        breaker: Optional[CircuitBreaker] = None,
        sleep: Optional[Any] = None,
    ) -> None:
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": UA, "Referer": "https://www.csindex.com.cn/"})
        self.limiter = limiter or RateLimiter()
        self.timeout = timeout
        self.max_retries = max_retries
        self.breaker = breaker or CircuitBreaker()
        self.sleep = sleep or self.limiter.sleep

    def _retry_after(self, value: Optional[str]) -> Optional[float]:
        if not value:
            return None
        try:
            return max(0.0, float(value))
        except ValueError:
            pass
        try:
            target = email.utils.parsedate_to_datetime(value)
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
            return max(0.0, (target - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError):
            return None

    def _response_retry_after(self, response: Any) -> Optional[float]:
        headers = getattr(response, "headers", None) or {}
        value = None
        try:
            value = headers.get("Retry-After")
            if value is None:
                value = headers.get("retry-after")
        except AttributeError:
            value = None
        return self._retry_after(value)

    def get_json(self, url: str, params: Optional[Mapping[str, Any]] = None) -> Any:
        validate_trusted_url(url)
        last_error: Optional[BaseException] = None
        for attempt in range(self.max_retries + 1):
            self.breaker.check()
            self.limiter.wait()
            self.breaker.check()
            try:
                response = self.session.get(
                    url, params=params, timeout=self.timeout, allow_redirects=False
                )
            except requests.RequestException as exc:
                last_error = exc
                if attempt < self.max_retries:
                    self.sleep(min(2.0 ** attempt, 8.0))
                    continue
                raise UpstreamError(f"request_failed:{type(exc).__name__}") from exc
            if response.status_code in (301, 302, 303, 307, 308):
                raise UpstreamError("redirect_not_allowed")
            if response.status_code in REFUSAL_STATUSES:
                retry_after = self._response_retry_after(response)
                self.breaker.trip_for_status(response.status_code, retry_after)
                raise UpstreamError(f"http_{response.status_code}")
            if response.status_code in RETRYABLE_STATUSES and attempt < self.max_retries:
                retry_after = self._response_retry_after(response)
                delay = retry_after if retry_after is not None else 1.0 * (attempt + 1)
                self.sleep(min(delay, 120.0))
                continue
            if response.status_code >= 400:
                raise UpstreamError(f"http_{response.status_code}")
            try:
                return response.json()
            except ValueError as exc:
                raise UpstreamError("invalid_json") from exc
        raise UpstreamError(f"request_failed:{type(last_error).__name__ if last_error else 'unknown'}")


def is_safe_database_name(name: str) -> bool:
    return name == "bp_next" or name.startswith("bp_next_")


def current_database(conn: Any) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
    return str(row[0]) if row else ""


def assert_safe_database(conn: Any) -> str:
    name = current_database(conn)
    if not is_safe_database_name(name):
        raise ValidationError(f"unsafe_database:{name}")
    return name


@contextmanager
def _savepoint(conn: Any, name: str):
    with conn.cursor() as cur:
        cur.execute(f'SAVEPOINT "{name}"')
    try:
        yield
    except Exception:
        with conn.cursor() as cur:
            cur.execute(f'ROLLBACK TO SAVEPOINT "{name}"')
            cur.execute(f'RELEASE SAVEPOINT "{name}"')
        raise
    else:
        with conn.cursor() as cur:
            cur.execute(f'RELEASE SAVEPOINT "{name}"')


def _jsonable_number(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    try:
        number = float(value)
        return int(number) if number.is_integer() and abs(number) < 1e15 else number
    except (TypeError, ValueError):
        return str(value)


def _insert_observation(
    conn: Any,
    dataset: str,
    symbol: str,
    source: str,
    effective_date: date,
    payload: Mapping[str, Any],
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO bp_etl_observation
                (dataset, symbol, source, effective_date, payload)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (dataset, symbol, source, effective_date, Jsonb(dict(payload))),
        )


def ensure_source(conn: Any) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM bp_data_source WHERE code = %s", (SOURCE,))
        if cur.fetchone():
            return
        cur.execute(
            """
            INSERT INTO bp_data_source
                (code, description, akshare_func, asset_class, has_volume,
                 supports_date_range, symbol_hint, is_enabled, vendor,
                 logical_source, is_backup, is_addable)
            VALUES
                (%s, %s, 'none', 'index', TRUE, TRUE, '931743', TRUE,
                 '中证指数', 'index_quote', FALSE, FALSE)
            ON CONFLICT (code) DO NOTHING
            """,
            (SOURCE, "中证指数官网 index-perf（官方日线 + peg=PE-TTM）"),
        )


def get_existing_masters(conn: Any, codes: Sequence[str]) -> dict[str, dict[str, Any]]:
    if not codes:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT index_code, market, name, short_name, base_date, base_point,
                   intro, methodology_url, methodology_summary, methodology_checked_at
            FROM bp_index_master
            WHERE index_code = ANY(%s)
            """,
            (list(codes),),
        )
        rows = cur.fetchall()
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        out[str(row[0])] = {
            "index_code": row[0],
            "market": row[1],
            "name": row[2],
            "short_name": row[3],
            "base_date": row[4],
            "base_point": row[5],
            "intro": row[6],
            "methodology_url": row[7],
            "methodology_summary": row[8],
            "methodology_checked_at": row[9],
        }
    return out


def load_whitelist_map(conn: Any) -> dict[str, str]:
    result: dict[str, str] = {}
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT index_code, market
            FROM bp_index_master
            WHERE market IN ('CSI', 'SH') AND is_tracked = TRUE AND is_active = TRUE
            """
        )
        for code, market in cur.fetchall():
            try:
                code = validate_code(code)
            except ValidationError:
                continue
            if market in ("CSI", "SH"):
                result.setdefault(code, market)
        for table in WHITELIST_TABLES:
            cur.execute("SELECT to_regclass(%s)", (f"public.{table}",))
            if cur.fetchone()[0] is None:
                continue
            cur.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = %s
                """,
                (table,),
            )
            cols = {row[0] for row in cur.fetchall()}
            code_col = next((c for c in ("index_code", "code", "symbol") if c in cols), None)
            if not code_col:
                continue
            market_col = next((c for c in ("market", "index_market") if c in cols), None)
            select_market = market_col if market_col else "'CSI'"
            where: list[str] = []
            if market_col:
                where.append(f"{market_col} IN ('CSI', 'SH')")
            if "is_active" in cols:
                where.append("is_active = TRUE")
            if "is_tracked" in cols:
                where.append("is_tracked = TRUE")
            asset_col = next(
                (c for c in ("asset_class", "asset_type", "category") if c in cols), None
            )
            if asset_col:
                where.append(
                    f"(lower(coalesce({asset_col}, '')) LIKE '%index%' "
                    f"OR coalesce({asset_col}, '') LIKE '%指数%')"
                )
            sql = f"SELECT {code_col}, {select_market} FROM public.{table}"
            if where:
                sql += " WHERE " + " AND ".join(where)
            cur.execute(sql)
            for code, market in cur.fetchall():
                try:
                    code = validate_code(code)
                except ValidationError:
                    continue
                if market in ("CSI", "SH"):
                    result.setdefault(code, market)
    return result


def get_previous_close(conn: Any, symbol: str, source: str, adjust: str, before: date) -> Optional[float]:
    if conn is None:
        return None
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT close FROM bp_index_quote_daily
            WHERE symbol = %s AND source = %s AND adjust = %s AND trade_date < %s
            ORDER BY trade_date DESC LIMIT 1
            """,
            (symbol, source, adjust, before),
        )
        row = cur.fetchone()
    return _safe_float(row[0]) if row else None


def get_existing_quotes(conn: Any, code: str, dates: Sequence[date]) -> dict[date, dict[str, Any]]:
    if not dates:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT trade_date, name, open, high, low, close, volume, amount, pct_change
            FROM bp_index_quote_daily
            WHERE symbol = %s AND source = %s AND adjust = %s
              AND trade_date = ANY(%s)
            """,
            (code, SOURCE, ADJUST, list(dates)),
        )
        rows = cur.fetchall()
    out: dict[date, dict[str, Any]] = {}
    for row in rows:
        out[row[0]] = {
            "name": row[1],
            "open": _safe_float(row[2]),
            "high": _safe_float(row[3]),
            "low": _safe_float(row[4]),
            "close": _safe_float(row[5]),
            "volume": int(row[6]) if row[6] is not None else None,
            "amount": _safe_float(row[7]),
            "pct_change": _safe_float(row[8]),
        }
    return out


def _same_value(a: Any, b: Any) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    if isinstance(a, (int, float)) or isinstance(b, (int, float)):
        try:
            return abs(float(a) - float(b)) <= 1e-9
        except (TypeError, ValueError):
            return str(a) == str(b)
    return str(a) == str(b)


def write_quote_rows(conn: Any, rows: Sequence[dict[str, Any]]) -> tuple[int, int, Optional[str]]:
    if not rows:
        return 0, 0, None
    dates = [row["trade_date"] for row in rows]
    existing = get_existing_quotes(conn, rows[0]["symbol"], dates)
    observations = 0
    obs_error: Optional[str] = None
    changed: list[tuple[date, dict[str, Any], dict[str, Any]]] = []
    keys = ("name", "open", "high", "low", "close", "volume", "amount", "pct_change")
    for row in rows:
        old = existing.get(row["trade_date"])
        if old is None:
            continue
        new = {key: row.get(key) for key in keys}
        if any(not _same_value(old.get(key), new.get(key)) for key in keys):
            changed.append((row["trade_date"], old, new))
    if changed:
        try:
            with _savepoint(conn, "quote_revision"):
                for trade_date, old, new in changed:
                    _insert_observation(
                        conn,
                        "index_quote_revision",
                        rows[0]["symbol"],
                        SOURCE,
                        trade_date,
                        {
                            "symbol": rows[0]["symbol"],
                            "source": SOURCE,
                            "adjust": ADJUST,
                            "trade_date": trade_date.isoformat(),
                            "old": old,
                            "new": new,
                        },
                    )
                    observations += 1
        except Exception as exc:  # 旧值版本是审计增强，不阻断行情主写入
            observations = 0
            obs_error = f"revision_observation_failed:{type(exc).__name__}"
    payload = [
        {
            "trade_date": row["trade_date"],
            "symbol": row["symbol"],
            "source": SOURCE,
            "adjust": ADJUST,
            "category": "index",
            "name": row.get("name"),
            "open": row.get("open"),
            "high": row.get("high"),
            "low": row.get("low"),
            "close": row.get("close"),
            "volume": row.get("volume"),
            "amount": row.get("amount"),
            "turnover_rate": row.get("turnover_rate"),
            "pct_change": row.get("pct_change"),
        }
        for row in rows
    ]
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO bp_index_quote_daily
                (trade_date, symbol, source, adjust, category, name,
                 open, high, low, close, volume, amount, turnover_rate, pct_change)
            VALUES
                (%(trade_date)s, %(symbol)s, %(source)s, %(adjust)s, %(category)s, %(name)s,
                 %(open)s, %(high)s, %(low)s, %(close)s, %(volume)s, %(amount)s,
                 %(turnover_rate)s, %(pct_change)s)
            ON CONFLICT (symbol, source, adjust, trade_date) DO UPDATE SET
                category = EXCLUDED.category,
                name = EXCLUDED.name,
                open = EXCLUDED.open,
                high = EXCLUDED.high,
                low = EXCLUDED.low,
                close = EXCLUDED.close,
                volume = EXCLUDED.volume,
                amount = EXCLUDED.amount,
                turnover_rate = EXCLUDED.turnover_rate,
                pct_change = EXCLUDED.pct_change,
                updated_at = now()
            WHERE (bp_index_quote_daily.category, bp_index_quote_daily.name,
                   bp_index_quote_daily.open, bp_index_quote_daily.high,
                   bp_index_quote_daily.low, bp_index_quote_daily.close,
                   bp_index_quote_daily.volume, bp_index_quote_daily.amount,
                   bp_index_quote_daily.turnover_rate, bp_index_quote_daily.pct_change)
              IS DISTINCT FROM
                  (EXCLUDED.category, EXCLUDED.name, EXCLUDED.open, EXCLUDED.high,
                   EXCLUDED.low, EXCLUDED.close, EXCLUDED.volume, EXCLUDED.amount,
                   EXCLUDED.turnover_rate, EXCLUDED.pct_change)
            """,
            payload,
        )
    return len(payload), observations, obs_error


def upsert_master(conn: Any, row: Mapping[str, Any]) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO bp_index_master
                (index_code, market, name, short_name, base_date, base_point,
                 intro, is_active, is_tracked, methodology_url,
                 methodology_summary, methodology_checked_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE, TRUE, %s, %s, %s)
            ON CONFLICT (index_code) DO UPDATE SET
                name = COALESCE(NULLIF(EXCLUDED.name, ''), bp_index_master.name),
                short_name = COALESCE(EXCLUDED.short_name, bp_index_master.short_name),
                base_date = COALESCE(EXCLUDED.base_date, bp_index_master.base_date),
                base_point = COALESCE(EXCLUDED.base_point, bp_index_master.base_point),
                intro = COALESCE(EXCLUDED.intro, bp_index_master.intro),
                methodology_url = COALESCE(EXCLUDED.methodology_url, bp_index_master.methodology_url),
                methodology_summary = COALESCE(EXCLUDED.methodology_summary, bp_index_master.methodology_summary),
                methodology_checked_at = COALESCE(EXCLUDED.methodology_checked_at,
                                                  bp_index_master.methodology_checked_at),
                updated_at = now()
            """,
            (
                row["index_code"],
                row["market"],
                row["name"],
                row.get("short_name"),
                row.get("base_date"),
                row.get("base_point"),
                row.get("intro"),
                row.get("methodology_url"),
                row.get("methodology_summary"),
                row.get("methodology_checked_at"),
            ),
        )


def write_valuation_rows(conn: Any, code: str, rows: Sequence[dict[str, Any]]) -> tuple[int, int]:
    daily_payloads = []
    series_payloads = []
    for row in rows:
        pe = row.get("pe_ttm")
        if pe is None or pe <= 0:
            continue
        raw = {
            "source": SOURCE,
            "official_field": "peg",
            "official_meaning": "滚动市盈率 PE-TTM",
            "pe_ttm": pe,
            "change_pct_unit": "percent",
            "trading_vol_unit": "股",
            "trading_value_unit": "亿元",
        }
        daily_payloads.append((code, row["trade_date"], CALC_SRC, pe, "csindex_perf_peg_pe_ttm", Jsonb(raw)))
        series_payloads.append((code, row["trade_date"], "pe_ttm", CALC_SRC, pe))
    if daily_payloads:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO bp_index_valuation_daily
                    (index_code, trade_date, calc_src, pe_ttm, pe_static, pb,
                     dividend_yield_ttm, dividend_yield_lyr, roe_ttm, roa_ttm,
                     bond10y, erp, pe_basis, pb_basis, div_basis,
                     level_pe, level_pb, level_dividend, is_primary, raw, captured_at)
                VALUES
                    (%s, %s, %s, %s, NULL, NULL, NULL, NULL, NULL, NULL,
                     NULL, NULL, %s, NULL, NULL, NULL, NULL, NULL, FALSE, %s, now())
                ON CONFLICT (index_code, trade_date, calc_src) DO UPDATE SET
                    pe_ttm = EXCLUDED.pe_ttm,
                    pe_basis = EXCLUDED.pe_basis,
                    raw = EXCLUDED.raw,
                    captured_at = now()
                WHERE bp_index_valuation_daily.pe_ttm IS DISTINCT FROM EXCLUDED.pe_ttm
                   OR bp_index_valuation_daily.raw IS DISTINCT FROM EXCLUDED.raw
                """,
                daily_payloads,
            )
    if series_payloads:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO bp_index_valuation_series
                    (index_code, trade_date, metric, calc_src, value, is_weekly, captured_at)
                VALUES (%s, %s, %s, %s, %s, FALSE, now())
                ON CONFLICT (index_code, trade_date, metric, calc_src) DO UPDATE SET
                    value = EXCLUDED.value,
                    captured_at = now()
                WHERE bp_index_valuation_series.value IS DISTINCT FROM EXCLUDED.value
                """,
                series_payloads,
            )
    return len(daily_payloads), len(series_payloads)


def write_tracker_funds(
    conn: Any, code: str, products: Sequence[Mapping[str, Any]], trade_date: date
) -> int:
    verified = verified_etf_codes(code)
    if not verified:
        return 0
    products_by_code = {str(item.get("product_code")): item for item in products}
    count = 0
    with conn.cursor() as cur:
        for fund_code in verified:
            product = products_by_code.get(fund_code) or {}
            raw_aum = _safe_float(product.get("aum"))
            aum = round(raw_aum * 100000000.0, 2) if raw_aum is not None and raw_aum > 0 else None
            cur.execute(
                """
                INSERT INTO bp_index_tracker_fund
                    (index_code, fund_code, trade_date, aum, source, captured_at)
                VALUES (%s, %s, %s, %s, 'csindex_verified_etf', now())
                ON CONFLICT (index_code, fund_code, trade_date) DO UPDATE SET
                    aum = COALESCE(EXCLUDED.aum, bp_index_tracker_fund.aum),
                    captured_at = now()
                WHERE bp_index_tracker_fund.source = EXCLUDED.source
                  AND bp_index_tracker_fund.aum IS DISTINCT FROM
                          COALESCE(EXCLUDED.aum, bp_index_tracker_fund.aum)
                """,
                (code, fund_code, trade_date, aum),
            )
            fund_name = _text(product.get("fund_name"))
            if fund_name:
                cur.execute(
                    """
                    INSERT INTO bp_fund_master
                        (fund_code, name, company_name, risk_grade, is_etf)
                    VALUES (%s, %s, %s, NULL, TRUE)
                    ON CONFLICT (fund_code) DO UPDATE SET
                        name = COALESCE(NULLIF(EXCLUDED.name, ''), bp_fund_master.name),
                        company_name = COALESCE(EXCLUDED.company_name, bp_fund_master.company_name),
                        is_etf = TRUE,
                        updated_at = now()
                    """,
                    (fund_code, fund_name, _text(product.get("fund_manager"))),
                )
            count += 1
    return count


def record_product_evidence(
    conn: Any, code: str, products: Sequence[Mapping[str, Any]], effective_date: date
) -> None:
    verified = list(verified_etf_codes(code))
    otc_codes = sorted(
        str(item.get("product_code"))
        for item in products
        if item.get("is_otc_linked")
    )
    _insert_observation(
        conn,
        "issuer_index_product_evidence",
        code,
        "csindex_products",
        effective_date,
        {
            "index_code": code,
            "products": list(products),
            "verified_etf_codes": verified,
            "otc_linked_product_codes": otc_codes,
            "note": "queryByIndexCode 代表产品含场外联接，不能自动当 ETF；仅落经核实映射",
        },
    )


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {
            str(key): _json_safe(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (set, frozenset)):
        items = [_json_safe(item) for item in value]
        return sorted(
            items,
            key=lambda item: json.dumps(
                item, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ),
        )
    return str(value)


def record_master_audit(
    conn: Any,
    code: str,
    basic: Optional[Mapping[str, Any]],
    methodology: Optional[Mapping[str, Any]],
    effective_date: date,
) -> None:
    if basic is None and methodology is None:
        return
    payload = {
        "index_code": code,
        "basic": dict(basic) if basic else None,
        "methodology": dict(methodology) if methodology else None,
        "currency_en": (basic or {}).get("currency"),
        "basic_date_raw_preserved": (basic or {}).get("basic_date_raw_preserved"),
        "anomalies": list((basic or {}).get("anomalies") or []),
    }
    _insert_observation(
        conn,
        "issuer_index_master_audit",
        code,
        "csindex_master",
        effective_date,
        _json_safe(payload),
    )


def summarize_alignment(
    xq_rows: Sequence[Mapping[str, Any]],
    other_rows: Sequence[Mapping[str, Any]],
    *,
    threshold: float = ALIGNMENT_THRESHOLD,
) -> dict[str, Any]:
    other_index: dict[tuple[str, date], float] = {}
    sources: set[str] = set()
    for item in other_rows:
        source = str(item.get("source") or "")
        day = item.get("trade_date")
        close = _safe_float(item.get("close"))
        if not source or not isinstance(day, date) or close is None:
            continue
        other_index[(source, day)] = close
        sources.add(source)
    ordered_xq = []
    for item in xq_rows:
        day = item.get("trade_date")
        close = _safe_float(item.get("close"))
        if isinstance(day, date) and close is not None:
            ordered_xq.append({"trade_date": day, "close": close})
    ordered_xq.sort(key=lambda item: item["trade_date"])
    same_day_matches = 0
    next_day_matches = 0
    mismatches = 0
    unmatched = 0
    compared = 0
    max_rel_diff = 0.0
    by_source: dict[str, dict[str, int]] = {}
    samples: list[dict[str, Any]] = []

    def source_bucket(source: str) -> dict[str, int]:
        return by_source.setdefault(source, {"same_day": 0, "next_day": 0, "mismatch": 0})

    for xq in ordered_xq:
        day = xq["trade_date"]
        xq_close = xq["close"]
        same_matches: list[tuple[str, float, float, date]] = []
        next_matches: list[tuple[str, float, float, date]] = []
        candidates: list[tuple[float, str, date, float, int]] = []
        for source in sorted(sources):
            for offset, bucket in ((0, same_matches), (1, next_matches)):
                other_day = day + timedelta(days=offset)
                other_close = other_index.get((source, other_day))
                if other_close is None:
                    continue
                rel = _rel_diff(xq_close, other_close)
                candidates.append((rel, source, other_day, other_close, offset))
                if rel <= threshold:
                    bucket.append((source, other_close, rel, other_day))
        if same_matches:
            same_day_matches += 1
            for source, _close, _rel, _day in sorted(same_matches, key=lambda x: x[0]):
                source_bucket(source)["same_day"] += 1
        elif next_matches:
            next_day_matches += 1
            source, other_close, rel, other_day = min(
                next_matches, key=lambda x: (x[2], x[0], x[3])
            )
            source_bucket(source)["next_day"] += 1
            if len(samples) < 20:
                samples.append(
                    {
                        "kind": "next_day_shift",
                        "xq_date": day.isoformat(),
                        "other_date": other_day.isoformat(),
                        "other_source": source,
                        "xq_close": xq_close,
                        "other_close": other_close,
                        "rel_diff": round(rel, 12),
                    }
                )
        elif candidates:
            mismatches += 1
            rel, source, other_day, other_close, offset = min(
                candidates, key=lambda x: (x[0], x[1], x[2])
            )
            source_bucket(source)["mismatch"] += 1
            if len(samples) < 20:
                samples.append(
                    {
                        "kind": "mismatch",
                        "xq_date": day.isoformat(),
                        "other_date": other_day.isoformat(),
                        "other_source": source,
                        "xq_close": xq_close,
                        "other_close": other_close,
                        "rel_diff": round(rel, 12),
                        "offset_days": offset,
                    }
                )
        else:
            unmatched += 1
        if candidates:
            compared += 1
            max_rel_diff = max(max_rel_diff, max(item[0] for item in candidates))
    return {
        "checked": len(ordered_xq),
        "compared": compared,
        "same_day_matches": same_day_matches,
        "next_day_matches": next_day_matches,
        "mismatches": mismatches,
        "unmatched": unmatched,
        "max_rel_diff": round(max_rel_diff, 12),
        "threshold": threshold,
        "by_source": by_source,
        "samples": samples,
    }


def calibrate_alignment(
    conn: Any,
    code: str,
    start: date,
    end: date,
    *,
    apply: bool,
    threshold: float = ALIGNMENT_THRESHOLD,
) -> dict[str, Any]:
    if conn is None:
        return {"checked": 0, "compared": 0, "threshold": threshold}
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT trade_date, close
            FROM bp_index_quote_daily
            WHERE symbol = %s AND source = %s AND adjust = %s
              AND trade_date BETWEEN %s AND %s AND close IS NOT NULL
            ORDER BY trade_date
            """,
            (code, XQ_SOURCE, ADJUST, start, end),
        )
        xq_rows = [
            {"trade_date": row[0], "close": float(row[1])}
            for row in cur.fetchall()
            if row[1] is not None
        ]
        if not xq_rows:
            return {
                "checked": 0,
                "compared": 0,
                "threshold": threshold,
                "same_day_matches": 0,
                "next_day_matches": 0,
                "mismatches": 0,
                "unmatched": 0,
                "by_source": {},
                "samples": [],
            }
        cur.execute(
            """
            SELECT source, trade_date, close
            FROM bp_index_quote_daily
            WHERE symbol = %s AND adjust = %s AND source <> %s
              AND trade_date BETWEEN %s AND %s AND close IS NOT NULL
            ORDER BY source, trade_date
            """,
            (code, ADJUST, XQ_SOURCE, start, end + timedelta(days=1)),
        )
        other_rows = [
            {"source": row[0], "trade_date": row[1], "close": float(row[2])}
            for row in cur.fetchall()
            if row[2] is not None
        ]
    summary = summarize_alignment(xq_rows, other_rows, threshold=threshold)
    summary["observation_inserted"] = 0
    summary["quality_log_inserted"] = 0
    if not apply:
        return summary
    _insert_observation(
        conn,
        "index_quote_xueqiu_alignment",
        code,
        "xueqiu_alignment",
        end,
        {
            "index_code": code,
            "comparison": "same_day_and_next_day",
            "price_rel_threshold": threshold,
            **summary,
        },
    )
    summary["observation_inserted"] = 1
    if summary.get("next_day_matches", 0) or summary.get("mismatches", 0):
        samples = summary.get("samples") or []
        sample = next(
            (item for item in samples if item.get("kind") == "next_day_shift"),
            samples[0] if samples else None,
        )
        anomaly_date = end
        if sample and sample.get("xq_date"):
            try:
                anomaly_date = date.fromisoformat(str(sample["xq_date"]))
            except ValueError:
                anomaly_date = end
        level = "error" if summary.get("next_day_matches", 0) > 0 else "warn"
        primary_value = _safe_float(sample.get("xq_close")) if sample else None
        check_value = _safe_float(sample.get("other_close")) if sample else None
        rel_diff = _safe_float(sample.get("rel_diff")) if sample else summary.get("max_rel_diff")
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT 1 FROM bp_data_quality_log
                WHERE index_code = %s AND trade_date = %s AND metric = 'close_alignment'
                  AND primary_src = %s AND check_src = 'multi_source'
                LIMIT 1
                """,
                (code, anomaly_date, XQ_SOURCE),
            )
            if not cur.fetchone():
                cur.execute(
                    """
                    INSERT INTO bp_data_quality_log
                        (index_code, trade_date, metric, primary_src, check_src,
                         primary_value, check_value, rel_diff, level)
                    VALUES (%s, %s, 'close_alignment', %s, 'multi_source', %s, %s, %s, %s)
                    """,
                    (
                        code,
                        anomaly_date,
                        XQ_SOURCE,
                        primary_value,
                        check_value,
                        rel_diff,
                        level,
                    ),
                )
                summary["quality_log_inserted"] = 1
    return summary


def _add_error(
    result: dict[str, Any],
    error_code: str,
    stage: str,
    exc: Optional[BaseException] = None,
    *,
    fatal: bool = False,
    message: Optional[str] = None,
) -> None:
    result["failure_codes"].append(error_code)
    if fatal:
        result["fatal"] = True
    entry: dict[str, Any] = {
        "error_code": error_code,
        "stage": stage,
        "message": message or safe_message(exc, error_code),
    }
    if exc is not None:
        entry["traceback"] = safe_traceback(exc)
    result["errors"].append(entry)


def _empty_result(code: str, market: Optional[str]) -> dict[str, Any]:
    return {
        "code": code,
        "market": market,
        "status": "ok",
        "fatal": False,
        "fetched": {"quotes": 0, "valuation": 0, "products": 0},
        "written": {
            "quotes": 0,
            "valuation_daily": 0,
            "valuation_series": 0,
            "tracker_funds": 0,
            "observations": 0,
            "quality_logs": 0,
        },
        "source_timestamps": {},
        "errors": [],
        "failure_codes": [],
        "row_errors": [],
        "row_error_count": 0,
        "alignment": None,
        "checkpoint_last_end": None,
    }


def _mark_source(result: dict[str, Any], key: str, ok: bool) -> None:
    result["source_timestamps"][key] = {"at": now_iso(), "ok": bool(ok)}


def _is_circuit_pause_error(exc: BaseException) -> bool:
    if isinstance(exc, CircuitOpenError):
        return True
    text = str(exc)
    return bool(re.search(r"\bhttp_(401|403|429)\b", text) or "circuit_open:" in text)


def _client_circuit_open(client: Any) -> bool:
    breaker = getattr(client, "breaker", None)
    try:
        return bool(breaker is not None and breaker.is_open())
    except Exception:
        return False


def _should_pause_enrichment(client: Any, exc: BaseException) -> bool:
    return _client_circuit_open(client) or _is_circuit_pause_error(exc)


def _refusal_reason_from_result(result: Mapping[str, Any]) -> Optional[str]:
    for error in result.get("errors") or []:
        if not isinstance(error, Mapping):
            continue
        message = str(error.get("message") or "")
        match = re.search(r"http_(401|403|429)\b", message)
        if match:
            return f"http_{match.group(1)}"
        match = re.search(r"circuit_open:([^;\s]+)", message)
        if match and match.group(1).startswith("http_"):
            return match.group(1)
    return None


def sync_code(
    conn: Any,
    code: str,
    market: Optional[str],
    start: date,
    end: date,
    *,
    apply: bool,
    history_only: bool,
    client: Any,
    today: date,
    existing: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    result = _empty_result(code, market)
    base_date = _known_base_date(code, existing, today)
    request_start = start
    if base_date is not None and base_date <= end:
        request_start = max(request_start, base_date)
    perf_url = CSINDEX_BASE + "perf/index-perf"
    try:
        payload = client.get_json(
            perf_url,
            params={
                "indexCode": code,
                "startDate": request_start.strftime("%Y%m%d"),
                "endDate": end.strftime("%Y%m%d"),
            },
        )
        _mark_source(result, "perf", True)
    except Exception as exc:
        _mark_source(result, "perf", False)
        _add_error(result, "PERF_FETCH_FAILED", "perf", exc, fatal=True)
        result["status"] = "failed"
        return result
    previous_close = get_previous_close(conn, code, SOURCE, ADJUST, request_start) if conn else None
    try:
        rows, row_errors, perf_name = parse_perf_payload(
            payload,
            code,
            request_start,
            end,
            today=today,
            previous_close=previous_close,
            base_date=base_date,
        )
    except ValidationError as exc:
        _add_error(result, "PERF_VALIDATION_FAILED", "perf_parse", exc, fatal=True)
        result["status"] = "failed"
        return result
    raw_data = payload.get("data") if isinstance(payload, Mapping) else None
    if isinstance(raw_data, list) and raw_data and not rows and row_errors:
        _add_error(
            result,
            "NO_VALID_ROWS",
            "perf_parse",
            fatal=True,
            message="upstream returned rows but all failed strict validation",
        )
        result["status"] = "failed"
        return result
    raw_items = raw_data if isinstance(raw_data, list) else []
    rows_by_date = {row["trade_date"]: row for row in rows}
    row_warnings: list[str] = []
    hard_row_errors: list[str] = []
    for item in row_errors:
        text = str(item)
        if ":change_pct_mismatch" not in text:
            hard_row_errors.append(text)
            continue
        detail = text
        match = re.match(r"row\[(\d+)\]", text)
        if match:
            idx = int(match.group(1))
            raw_item = raw_items[idx] if 0 <= idx < len(raw_items) and isinstance(raw_items[idx], Mapping) else {}
            raw_day = raw_item.get("tradeDate")
            day = parse_loose_date(raw_day)
            row = rows_by_date.get(day) if day is not None else None
            prior = [r["close"] for r in rows if day is not None and r["trade_date"] < day]
            prev_close = prior[-1] if prior else previous_close
            day_text = f"{raw_day}:{day.isoformat()}" if day is not None else str(raw_day or "")
            detail = (
                f"{day_text}:change_pct_mismatch"
                f":before={raw_item.get('changePct')}"
                f":after={row.get('pct_change') if row else None}"
                f":previous={prev_close}"
                f":close={raw_item.get('close')}"
            )
        row_warnings.append(detail)
    result["row_warnings"] = row_warnings[:50]
    result["row_warning_count"] = len(row_warnings)
    result["warnings"] = row_warnings[:50]
    if hard_row_errors:
        result["row_errors"] = hard_row_errors[:50]
        result["row_error_count"] = len(hard_row_errors)
        result["failure_codes"].append("ROW_VALIDATION_SKIPPED")
    result["fetched"]["quotes"] = len(rows)
    result["fetched"]["valuation"] = sum(1 for row in rows if row.get("pe_ttm") is not None)
    if rows:
        result["checkpoint_last_end"] = max(row["trade_date"] for row in rows)

    basic: Optional[dict[str, Any]] = None
    methodology: Optional[dict[str, Any]] = None
    products: list[dict[str, Any]] = []
    details_ok = False
    should_enrich = not history_only and (bool(rows) or existing is None)
    if should_enrich:
        enrichment_paused = False
        try:
            basic_payload = client.get_json(f"{CSINDEX_BASE}indexInfo/index-basic-info/{code}")
            _mark_source(result, "basic_info", True)
            basic = parse_basic_info(basic_payload, code, today=today)
            for anomaly in basic.get("anomalies") or []:
                _add_error(result, "BASIC_INFO_ANOMALY", "basic_info", message=anomaly)
        except Exception as exc:
            _mark_source(result, "basic_info", False)
            _add_error(result, "BASIC_INFO_FAILED", "basic_info", exc)
            if _should_pause_enrichment(client, exc):
                enrichment_paused = True
        if not enrichment_paused:
            try:
                details_payload = client.get_json(
                    f"{CSINDEX_BASE}indexInfo/index-details-data",
                    params={"fileLang": "2", "indexCode": code},
                )
                _mark_source(result, "methodology", True)
                details_ok = True
                methodology = parse_methodology_payload(details_payload)
                if methodology.get("raw_url") and not methodology.get("valid"):
                    _add_error(
                        result,
                        "METHODOLOGY_URL_REJECTED",
                        "methodology",
                        message="methodology filePath must be https://oss-ch.csindex.com.cn/*.pdf",
                    )
            except Exception as exc:
                _mark_source(result, "methodology", False)
                _add_error(result, "METHODOLOGY_FETCH_FAILED", "methodology", exc)
                if _should_pause_enrichment(client, exc):
                    enrichment_paused = True
        if not enrichment_paused:
            try:
                products_payload = client.get_json(
                    f"{CSINDEX_BASE}index-list/queryByIndexCode/{code}",
                    params={"indexCode": code},
                )
                _mark_source(result, "products", True)
                products = parse_products_payload(products_payload, code)
                result["fetched"]["products"] = len(products)
            except Exception as exc:
                _mark_source(result, "products", False)
                _add_error(result, "PRODUCTS_FETCH_FAILED", "products", exc)
                if _should_pause_enrichment(client, exc):
                    enrichment_paused = True

    existing_name = existing.get("name") if existing else None
    master_name = (basic or {}).get("name") or existing_name or perf_name
    master_row: Optional[dict[str, Any]] = None
    if market and master_name:
        master_row = {
            "index_code": code,
            "market": market,
            "name": master_name,
            "short_name": (basic or {}).get("short_name"),
            "base_date": (basic or {}).get("base_date"),
            "base_point": (basic or {}).get("base_point"),
            "intro": (basic or {}).get("intro"),
            "methodology_url": (methodology or {}).get("url"),
            "methodology_summary": None,
            "methodology_checked_at": datetime.now(timezone.utc) if details_ok else None,
        }
    elif not market:
        _add_error(
            result,
            "MARKET_UNKNOWN",
            "master",
            message="market unresolved; skip master/valuation to avoid cross-market alias",
        )
    elif not master_name:
        _add_error(result, "MASTER_NAME_MISSING", "master", message="no official name available")

    if not apply or conn is None:
        if conn is not None:
            try:
                result["alignment"] = calibrate_alignment(
                    conn, code, start, end, apply=False
                )
            except Exception as exc:
                _add_error(result, "ALIGNMENT_FAILED", "alignment", exc)
        result["status"] = "failed" if result["fatal"] else ("partial" if result["failure_codes"] else "ok")
        result["failure_codes"] = sorted(set(result["failure_codes"]))
        return result

    written = {
        "quotes": 0,
        "valuation_daily": 0,
        "valuation_series": 0,
        "tracker_funds": 0,
        "observations": 0,
        "quality_logs": 0,
    }
    try:
        try:
            conn.commit()
        except Exception:
            pass
        with conn.transaction():
            with _savepoint(conn, "issuer_quotes"):
                written["quotes"], obs_count, obs_error = write_quote_rows(conn, rows)
                written["observations"] += obs_count
                if obs_error:
                    _add_error(result, "QUOTE_REVISION_OBSERVATION_FAILED", "quotes", message=obs_error)
            master_available = existing is not None
            if master_row is not None:
                try:
                    with _savepoint(conn, "issuer_master"):
                        upsert_master(conn, master_row)
                    master_available = True
                except Exception as exc:
                    _add_error(result, "MASTER_WRITE_FAILED", "master", exc)
            if master_available and result["fetched"]["valuation"] > 0:
                try:
                    with _savepoint(conn, "issuer_valuation"):
                        ensure_source(conn)
                        daily_count, series_count = write_valuation_rows(conn, code, rows)
                        written["valuation_daily"] += daily_count
                        written["valuation_series"] += series_count
                except Exception as exc:
                    _add_error(result, "VALUATION_WRITE_FAILED", "valuation", exc)
            if not history_only:
                if products:
                    try:
                        with _savepoint(conn, "issuer_product_evidence"):
                            record_product_evidence(conn, code, products, end)
                            written["observations"] += 1
                    except Exception as exc:
                        _add_error(result, "PRODUCT_EVIDENCE_FAILED", "products", exc)
                if verified_etf_codes(code):
                    try:
                        with _savepoint(conn, "issuer_tracker_funds"):
                            written["tracker_funds"] += write_tracker_funds(conn, code, products, end)
                    except Exception as exc:
                        _add_error(result, "TRACKER_FUND_WRITE_FAILED", "tracker_funds", exc)
            if basic is not None or methodology is not None:
                try:
                    with _savepoint(conn, "issuer_master_audit"):
                        record_master_audit(conn, code, basic, methodology, end)
                        written["observations"] += 1
                except Exception as exc:
                    _add_error(result, "MASTER_AUDIT_FAILED", "master_audit", exc)
            try:
                with _savepoint(conn, "issuer_alignment"):
                    alignment = calibrate_alignment(conn, code, start, end, apply=True)
                    result["alignment"] = alignment
                    written["observations"] += int(alignment.get("observation_inserted") or 0)
                    written["quality_logs"] += int(alignment.get("quality_log_inserted") or 0)
            except Exception as exc:
                _add_error(result, "ALIGNMENT_FAILED", "alignment", exc)
    except Exception as exc:
        _add_error(result, "CODE_TRANSACTION_FAILED", "apply", exc, fatal=True)
        result["status"] = "failed"
        result["failure_codes"] = sorted(set(result["failure_codes"]))
        return result
    result["written"] = written
    result["status"] = "failed" if result["fatal"] else ("partial" if result["failure_codes"] else "ok")
    result["failure_codes"] = sorted(set(result["failure_codes"]))
    return result


def effective_start(
    checkpoint_last_end: Optional[date],
    requested_start: Optional[date],
    end: date,
) -> date:
    if requested_start is not None:
        return requested_start
    if checkpoint_last_end is not None:
        if checkpoint_last_end >= end:
            return end
        return max(MIN_DATE, checkpoint_last_end)
    return MIN_DATE


def default_checkpoint_path() -> str:
    env = os.getenv("BP_ISSUER_INDEX_CHECKPOINT")
    if env:
        return env
    root = Path(__file__).resolve().parents[1]
    return str(root / "var" / "checkpoints" / "issuer_indices.json")


class Checkpoint:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.data: dict[str, Any] = {"version": 1, "codes": {}}

    def load(self) -> "Checkpoint":
        if self.path.exists():
            try:
                payload = json.loads(self.path.read_text("utf-8"))
            except Exception as exc:
                raise ValidationError("checkpoint_corrupt") from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("codes"), dict):
                raise ValidationError("checkpoint_invalid")
            self.data = payload
            self.data.setdefault("version", 1)
            self.data.setdefault("codes", {})
        return self

    def get_last_end(self, code: str) -> Optional[date]:
        entry = (self.data.get("codes") or {}).get(code, {})
        if not isinstance(entry, Mapping):
            return None
        raw = entry.get("last_ok_end")
        if not raw and entry.get("status") != "partial":
            raw = entry.get("last_end")
        if not raw:
            return None
        try:
            return date.fromisoformat(str(raw)[:10])
        except ValueError:
            return None

    def update_success(self, code: str, last_end: Optional[date], status: str) -> None:
        entry = self.data.setdefault("codes", {}).setdefault(code, {})
        entry["status"] = status
        entry["last_attempt_at"] = now_iso()
        if status == "ok" and last_end is not None:
            entry["last_end"] = last_end.isoformat()
            entry["last_ok_end"] = last_end.isoformat()
        if status == "ok":
            entry["last_success_at"] = entry["last_attempt_at"]
            entry.pop("last_error", None)

    def update_failure(self, code: str, error_code: str) -> None:
        entry = self.data.setdefault("codes", {}).setdefault(code, {})
        entry["status"] = "failed"
        entry["last_attempt_at"] = now_iso()
        entry["last_error"] = error_code

    def get_breaker_state(self) -> Optional[dict[str, Any]]:
        state = self.data.get("circuit_breaker")
        return dict(state) if isinstance(state, Mapping) else None

    def set_breaker_state(self, state: Optional[Mapping[str, Any]]) -> None:
        if state is None:
            self.data.pop("circuit_breaker", None)
        else:
            self.data["circuit_breaker"] = dict(state)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=1, sort_keys=True),
            "utf-8",
        )
        os.replace(tmp, self.path)


def run_sync(
    conn: Any,
    codes: Sequence[str],
    *,
    all_codes: bool = False,
    start: Optional[date] = None,
    end: Optional[date] = None,
    apply: bool = False,
    history_only: bool = False,
    checkpoint_path: Optional[Path | str] = None,
    today: Optional[date] = None,
    client: Any = None,
) -> dict[str, Any]:
    started_at = now_iso()
    started_clock = time.perf_counter()
    today = today or today_cn()
    end = end or today
    if end > today:
        raise ValidationError("end_future")
    if end < MIN_DATE:
        raise ValidationError("end_too_old")
    if start is not None:
        if start < MIN_DATE:
            raise ValidationError("start_too_old")
        if start > end:
            raise ValidationError("start_after_end")
    if apply and conn is None:
        raise ValidationError("apply_requires_connection")
    if all_codes and conn is None:
        raise ValidationError("all_requires_connection")
    normalized_codes = [validate_code(item) for item in codes or []]
    whitelist = load_whitelist_map(conn) if all_codes and conn is not None else {}
    code_set = set(normalized_codes)
    if all_codes:
        code_set |= set(whitelist)
    code_list = sorted(code_set)
    if not code_list:
        return {
            "status": "empty",
            "counts": {"codes": 0},
            "codes": [],
            "failure_codes": [],
            "partial_failure_codes": [],
            "resume_codes": [],
            "batch_reason": None,
            "circuit_breaker": None,
            "errors": [],
            "source_timestamps": {},
            "audit": {
                "started_at": started_at,
                "finished_at": now_iso(),
                "database": current_database(conn) if conn is not None else None,
                "apply": apply,
                "history_only": history_only,
                "message": "no index codes selected",
            },
        }
    existing_masters = get_existing_masters(conn, code_list) if conn is not None else {}
    markets: dict[str, Optional[str]] = {}
    for code in code_list:
        markets[code] = (
            whitelist.get(code)
            or (existing_masters.get(code) or {}).get("market")
            or KNOWN_MARKETS.get(code)
        )
    cp = Checkpoint(checkpoint_path or default_checkpoint_path()).load()
    persisted_breaker = CircuitBreaker.from_state(cp.get_breaker_state())
    if client is None:
        breaker = persisted_breaker
        client = HttpClient(breaker=breaker)
    else:
        client_breaker = getattr(client, "breaker", None)
        if isinstance(client_breaker, CircuitBreaker):
            breaker = client_breaker
            persisted_for_clock = CircuitBreaker.from_state(
                cp.get_breaker_state(), clock=breaker.clock
            )
            if persisted_for_clock.is_open() and not breaker.is_open():
                breaker.trip(
                    persisted_for_clock.reason
                    or persisted_for_clock.last_reason
                    or "upstream_refusal",
                    cooldown=persisted_for_clock.remaining(),
                )
        else:
            breaker = persisted_breaker
    database_name = current_database(conn) if conn is not None else None
    code_results: list[dict[str, Any]] = []
    skipped_codes: list[str] = []
    checkpoint_errors: list[str] = []
    counts = {
        "codes": len(code_list),
        "codes_ok": 0,
        "codes_partial": 0,
        "codes_failed": 0,
        "quotes_fetched": 0,
        "valuation_fetched": 0,
        "products_fetched": 0,
        "quotes_written": 0,
        "valuation_daily_written": 0,
        "valuation_series_written": 0,
        "tracker_funds_written": 0,
        "observations_written": 0,
        "quality_logs_written": 0,
    }
    calibration: dict[str, Any] = {}
    for code in code_list:
        last_end = cp.get_last_end(code)
        code_start = effective_start(last_end, start, end)
        try:
            breaker.check()
        except CircuitOpenError as exc:
            code_result = _empty_result(code, markets.get(code))
            _add_error(
                code_result,
                "CIRCUIT_OPEN",
                "circuit_breaker",
                exc,
                fatal=True,
                message=f"skipped_circuit_open:{exc.reason}",
            )
            code_result["status"] = "failed"
            code_result["skipped"] = True
            code_result["skip_reason"] = exc.reason
            code_result["failure_codes"] = sorted(set(code_result["failure_codes"]))
            skipped_codes.append(code)
        else:
            try:
                code_result = sync_code(
                    conn,
                    code,
                    markets.get(code),
                    code_start,
                    end,
                    apply=apply,
                    history_only=history_only,
                    client=client,
                    today=today,
                    existing=existing_masters.get(code),
                )
            except Exception as exc:
                code_result = _empty_result(code, markets.get(code))
                _add_error(code_result, "CODE_FAILED", "sync_code", exc, fatal=True)
                code_result["status"] = "failed"
                code_result["failure_codes"] = sorted(set(code_result["failure_codes"]))
            if code_result["status"] != "ok":
                refusal = _refusal_reason_from_result(code_result)
                if refusal and not breaker.is_open():
                    breaker.trip_for_status(int(refusal.split("_", 1)[1]))
        code_results.append(code_result)
        if code_result["status"] == "ok":
            counts["codes_ok"] += 1
        elif code_result["status"] == "partial":
            counts["codes_partial"] += 1
        else:
            counts["codes_failed"] += 1
        counts["quotes_fetched"] += int(code_result["fetched"].get("quotes") or 0)
        counts["valuation_fetched"] += int(code_result["fetched"].get("valuation") or 0)
        counts["products_fetched"] += int(code_result["fetched"].get("products") or 0)
        counts["quotes_written"] += int(code_result["written"].get("quotes") or 0)
        counts["valuation_daily_written"] += int(code_result["written"].get("valuation_daily") or 0)
        counts["valuation_series_written"] += int(code_result["written"].get("valuation_series") or 0)
        counts["tracker_funds_written"] += int(code_result["written"].get("tracker_funds") or 0)
        counts["observations_written"] += int(code_result["written"].get("observations") or 0)
        counts["quality_logs_written"] += int(code_result["written"].get("quality_logs") or 0)
        if code_result.get("alignment"):
            calibration[code] = code_result["alignment"]
        if apply:
            if code_result["status"] == "failed":
                first_error = (
                    code_result["failure_codes"][0] if code_result["failure_codes"] else "UNKNOWN"
                )
                cp.update_failure(code, first_error)
            else:
                cp.update_success(code, code_result.get("checkpoint_last_end"), code_result["status"])
            cp.set_breaker_state(breaker.to_state() if breaker.is_open() else None)
            try:
                cp.save()
            except Exception as exc:
                checkpoint_errors.append(f"{code}:{safe_message(exc)}")
    if not apply:
        desired_breaker_state = breaker.to_state() if breaker.is_open() else None
        if cp.get_breaker_state() != desired_breaker_state:
            cp.set_breaker_state(desired_breaker_state)
            try:
                cp.save()
            except Exception as exc:
                checkpoint_errors.append(f"circuit_breaker:{safe_message(exc)}")
    finished_at = now_iso()
    failed_codes = sorted(item["code"] for item in code_results if item["status"] == "failed")
    partial_codes = sorted(
        item["code"]
        for item in code_results
        if item["status"] == "partial" or item["failure_codes"]
    )
    all_failure_codes = sorted(
        {
            f"{item['code']}:{failure}"
            for item in code_results
            for failure in item["failure_codes"]
        }
    )
    errors = [
        dict(error, code=item["code"])
        for item in code_results
        for error in item["errors"]
    ]
    breaker_snapshot = breaker.snapshot()
    breaker_reason = breaker_snapshot.get("reason") or breaker_snapshot.get("last_reason")
    resume_codes = sorted(
        {
            item["code"]
            for item in code_results
            if item["status"] != "ok" or item["failure_codes"]
        }
    )
    if not code_results:
        status = "empty"
    elif len(failed_codes) == len(code_results) and not skipped_codes:
        status = "failed"
    elif failed_codes or partial_codes or checkpoint_errors or skipped_codes:
        status = "partial"
    else:
        status = "ok"
    if skipped_codes or breaker_snapshot.get("open") or (
        breaker_reason and status in ("partial", "failed")
    ):
        batch_reason = f"circuit_open:{breaker_reason or 'upstream_refusal'}"
    elif status == "partial":
        batch_reason = "partial_failures"
    elif status == "failed":
        batch_reason = "all_failed"
    else:
        batch_reason = None
    return {
        "status": status,
        "database": database_name,
        "apply": apply,
        "history_only": history_only,
        "counts": counts,
        "codes": code_results,
        "failed_codes": failed_codes,
        "partial_failure_codes": partial_codes,
        "failure_codes": all_failure_codes,
        "resume_codes": resume_codes,
        "batch_reason": batch_reason,
        "circuit_breaker": breaker_snapshot,
        "errors": errors,
        "source_timestamps": {
            item["code"]: item["source_timestamps"] for item in code_results
        },
        "calibration": calibration,
        "audit": {
            "started_at": started_at,
            "finished_at": finished_at,
            "duration_ms": max(0, int((time.perf_counter() - started_clock) * 1000)),
            "database": database_name,
            "apply": apply,
            "history_only": history_only,
            "checkpoint_path": str(cp.path),
            "checkpoint_save_errors": checkpoint_errors,
            "requested": {
                "codes": normalized_codes,
                "all": all_codes,
                "start": start.isoformat() if start else None,
                "end": end.isoformat(),
            },
            "batch_reason": batch_reason,
            "resume_codes": resume_codes,
            "circuit_breaker": breaker_snapshot,
            "alignment_threshold": ALIGNMENT_THRESHOLD,
            "rate_limit_rps": 1.0 / RATE_LIMIT_SECONDS,
            "source": SOURCE,
        },
    }
