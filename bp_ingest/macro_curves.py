# -*- coding: utf-8 -*-
"""多源宏观曲线历史采集、增量更新与 PostgreSQL 18 版本化存储。

设计选择（实现约定）
--------------------
* 旧表 ``public.bp_macro_series`` 保持原样，不覆盖、不写入，尤其不触碰已有
  ``cn_10y_yield``；新数据全部进入 ``public.bp_macro_observation``。
* 每条观测的 ``observed_at`` 是数据库采集时间，不是发布时间；数据源没有明确
  发布时间时 ``published_at`` 必须为 ``NULL``，不拿采集时间冒充发布时间。
* 每次修订追加新版本；数据库触发器抑制同一 ``(series_code, trade_date, source)``
  相邻且值/单位/发布时间相同的重复版本。
* 日更默认只回看最近一段短窗口覆盖修订；月度 GZ/EBP 历史会被修订，因此每次都
  拉取整份 CSV 并按版本追加。历史区间按源分块，并可在同一
  ``(source, range_start, range_end)`` 内按块断点续跑。
* HTTP 使用共享 ``requests.Session``，透明 User-Agent，每主机默认最多 1 rps；
  请求显式关闭自动重定向并在源主机白名单内手动跟随；限制连接/读取截止时间与
  响应大小；429/5xx 尊重 Retry-After 并加指数抖动；403/451 视为封禁立即停止。
* 不打印 DSN、不打印响应体；异常只输出有限、结构化的错误码与短消息。
* 中国债券收益率以百分数保存并保留 4 位小数；SOFR 成交量单位为十亿美元；
  FRED 流动性单位为百万美元；GZ 使用 ``gz_spread`` 百分数，不使用 OAS。
* 派生利差仅使用同一交易日的原始观测，``observed_at`` 取参与计算的版本中最大
  采集时间；不把后来才知道的修订回填到更早时间。CPI 不合成、不写入。
"""

from __future__ import annotations

import csv
import io
import json
import math
import random
import re
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

import requests

# ---------------------------------------------------------------------------
# 常量与源元数据
# ---------------------------------------------------------------------------
USER_AGENT = "bp-macro-curves/1.0 (transparent; internal macro history ingest)"
DEFAULT_TAIL_DAYS = 30
MAX_RETRY_SLEEP = 120.0
MAX_RESPONSE_BYTES = 8 * 1024 * 1024

SOURCE_NAMES: tuple[str, ...] = (
    "treasury",
    "real",
    "cn",
    "cn2",
    "gz",
    "sofr",
    "liquidity",
)

TREASURY_XML_URL = (
    "https://home.treasury.gov/resource-center/data-chart-center/"
    "interest-rates/pages/xml"
)
TREASURY_DATA_NOMINAL = "daily_treasury_yield_curve"
TREASURY_DATA_REAL = "daily_treasury_real_yield_curve"
CN_BOND_URL = "https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/historyQuery"
CN2_URL = "https://yield.chinabond.com.cn/cbweb-mn/pgxh/historyQuery"
GZ_URL = "https://www.federalreserve.gov/econres/notes/feds-notes/ebp_csv.csv"
SOFR_URL = "https://markets.newyorkfed.org/api/rates/secured/sofr/search.json"
FRED_LIQUIDITY_URL = (
    "https://fred.stlouisfed.org/graph/fredgraph.csv"
    "?id=WALCL,WDTGAL,WRBWFRBL"
)

TREASURY_HOSTS = frozenset({"home.treasury.gov"})
CHINABOND_HOSTS = frozenset({"yield.chinabond.com.cn"})
GZ_HOSTS = frozenset({"www.federalreserve.gov"})
SOFR_HOSTS = frozenset({"markets.newyorkfed.org"})
FRED_HOSTS = frozenset({"fred.stlouisfed.org"})

NOMINAL_FIELDS: dict[str, str] = {
    "BC_1MONTH": "us_1m_yield",
    "BC_2MONTH": "us_2m_yield",
    "BC_3MONTH": "us_3m_yield",
    "BC_6MONTH": "us_6m_yield",
    "BC_1YEAR": "us_1y_yield",
    "BC_2YEAR": "us_2y_yield",
    "BC_3YEAR": "us_3y_yield",
    "BC_5YEAR": "us_5y_yield",
    "BC_7YEAR": "us_7y_yield",
    "BC_10YEAR": "us_10y_yield",
    "BC_20YEAR": "us_20y_yield",
    "BC_30YEAR": "us_30y_yield",
}

REAL_FIELDS: dict[str, str] = {
    "TC_5YEAR": "us_5y_real_yield",
    "TC_7YEAR": "us_7y_real_yield",
    "TC_10YEAR": "us_10y_real_yield",
    "TC_20YEAR": "us_20y_real_yield",
    "TC_30YEAR": "us_30y_real_yield",
}

CN_GOV_TENORS: tuple[str, ...] = (
    "3m", "6m", "1y", "3y", "5y", "7y", "10y", "30y",
)

CN_HEADER_TO_TENOR: dict[str, str] = {
    "3m": "3m",
    "3月": "3m",
    "3个月": "3m",
    "6m": "6m",
    "6月": "6m",
    "6个月": "6m",
    "1y": "1y",
    "1年": "1y",
    "12月": "1y",
    "3y": "3y",
    "3年": "3y",
    "5y": "5y",
    "5年": "5y",
    "7y": "7y",
    "7年": "7y",
    "10y": "10y",
    "10年": "10y",
    "30y": "30y",
    "30年": "30y",
}

DERIVED_SPREADS: tuple[tuple[str, str, str, float, str], ...] = (
    ("us_10y_2y_spread", "us_10y_yield", "us_2y_yield", 1.0, "pp"),
    ("cn_10y_2y_spread", "cn_10y_yield", "cn_2y_yield", 1.0, "pp"),
    ("cn_us_10y_spread", "cn_10y_yield", "us_10y_yield", 1.0, "pp"),
    ("cn_aaa_3y_spread_bp", "cn_aaa_3y_yield", "cn_3y_yield", 100.0, "bp"),
    ("us_10y_breakeven", "us_10y_yield", "us_10y_real_yield", 1.0, "pp"),
)

MISSING_TOKENS = {
    "", "-", "--", "—", "–", "－", ".", "na", "n/a", "nan", "none",
    "null", "…", "无",
}


# ---------------------------------------------------------------------------
# 安全错误模型
# ---------------------------------------------------------------------------
def _finite_message(message: Any, limit: int = 240) -> str:
    text = re.sub(r"[\r\n\t]+", " ", str(message or "")).strip()
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


class MacroIngestError(RuntimeError):
    """采集或校验错误，消息必须是有限、可输出的短文本。"""

    code = "macro_error"

    def __init__(self, message: str = "", *, code: Optional[str] = None, source: Optional[str] = None):
        self.code = code or self.code
        self.safe_message = _finite_message(message)
        self.source = source
        super().__init__(self.safe_message)

    def as_dict(self, *, source: Optional[str] = None) -> dict[str, Any]:
        result: dict[str, Any] = {"code": self.code, "message": self.safe_message}
        if source or self.source:
            result["source"] = source or self.source
        return result


class ConfigError(MacroIngestError):
    code = "config_error"


class HttpStatusError(MacroIngestError):
    code = "http_status"


class BannedError(MacroIngestError):
    code = "banned"


class RateLimitedError(MacroIngestError):
    code = "rate_limited"


class RedirectNotAllowed(MacroIngestError):
    code = "redirect_not_allowed"


class ResponseTooLargeError(MacroIngestError):
    code = "response_too_large"


class DeadlineExceeded(MacroIngestError):
    code = "deadline_exceeded"


class RequestFailed(MacroIngestError):
    code = "request_failed"


class ParseError(MacroIngestError):
    code = "parse_error"


class EmptyDataError(MacroIngestError):
    code = "empty_data"


class DatabaseGuardError(MacroIngestError):
    code = "database_not_allowed"


def _safe_error_payload(exc: BaseException, *, source: Optional[str] = None, **extra: Any) -> dict[str, Any]:
    if isinstance(exc, MacroIngestError):
        payload = exc.as_dict(source=source)
    else:
        module = exc.__class__.__module__
        if module.startswith("psycopg"):
            sqlstate = getattr(exc, "sqlstate", None) or getattr(exc, "code", None)
            payload = {
                "code": "database_error",
                "message": "database error" + (f" ({sqlstate})" if sqlstate else ""),
            }
        else:
            payload = {"code": "unexpected_error", "message": type(exc).__name__}
    if source and "source" not in payload:
        payload["source"] = source
    for key, value in extra.items():
        if value is not None:
            payload[key] = value
    return payload


# ---------------------------------------------------------------------------
# HTTP 会话：透明 UA、1 rps/主机、截止时间、响应大小、白名单重定向与封禁
# ---------------------------------------------------------------------------
def _header(response: Any, name: str) -> Optional[str]:
    headers = getattr(response, "headers", None) or {}
    try:
        items = headers.items()
    except AttributeError:
        return None
    wanted = name.lower()
    for key, value in items:
        if str(key).lower() == wanted:
            return value
    return None


def _close_response(response: Any) -> None:
    close = getattr(response, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _parse_retry_after(value: Optional[str], wall_time: Callable[[], float]) -> Optional[float]:
    if value is None:
        return None
    token = str(value).strip()
    if not token:
        return None
    try:
        return max(0.0, float(token))
    except ValueError:
        pass
    try:
        parsed = parsedate_to_datetime(token)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return max(0.0, parsed.timestamp() - wall_time())
    except (TypeError, ValueError, OverflowError):
        return None


class HttpClient:
    """带礼貌限速与重试边界的 HTTP 文本客户端。"""

    REDIRECT_STATUS = {301, 302, 303, 307, 308}
    RETRY_STATUS = {429, 500, 502, 503, 504}
    BAN_STATUS = {403, 451}

    def __init__(
        self,
        session: Optional[requests.Session] = None,
        *,
        min_interval: float = 1.0,
        connect_timeout: float = 5.0,
        read_timeout: float = 20.0,
        deadline_seconds: float = 90.0,
        max_bytes: int = MAX_RESPONSE_BYTES,
        max_redirects: int = 4,
        max_attempts: int = 4,
        sleep: Optional[Callable[[float], None]] = None,
        monotonic: Optional[Callable[[], float]] = None,
        wall_time: Optional[Callable[[], float]] = None,
        random_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self.session = session if session is not None else requests.Session()
        headers = getattr(self.session, "headers", None)
        if headers is not None:
            try:
                headers.setdefault("User-Agent", USER_AGENT)
                headers.setdefault(
                    "Accept",
                    "application/json, text/csv, application/xml, text/html;q=0.9, */*;q=0.5",
                )
                headers.setdefault("Accept-Encoding", "identity")
            except Exception:
                pass
        # 不设置 trust_env=False、不覆盖 proxies，保留环境代理行为。
        self.min_interval = max(0.0, float(min_interval))
        self.connect_timeout = max(0.1, float(connect_timeout))
        self.read_timeout = max(0.1, float(read_timeout))
        self.deadline_seconds = max(1.0, float(deadline_seconds))
        self.max_bytes = max(1, int(max_bytes))
        self.max_redirects = max(0, int(max_redirects))
        self.max_attempts = max(1, int(max_attempts))
        self.sleep = sleep or time.sleep
        self.monotonic = monotonic or time.monotonic
        self.wall_time = wall_time or time.time
        self.random_fn = random_fn or random.random
        self._last_host: dict[str, float] = {}
        self._banned_hosts: set[str] = set()
        self._lock = threading.Lock()

    def _validate_url(self, url: str, allowed_hosts: set[str]) -> str:
        parsed = urlparse(url)
        if parsed.scheme != "https":
            raise RedirectNotAllowed("仅允许 https 请求")
        host = (parsed.hostname or "").lower()
        if not host or host not in allowed_hosts:
            raise RedirectNotAllowed("目标主机不在白名单")
        return host

    def _wait_host(self, host: str) -> None:
        with self._lock:
            last = self._last_host.get(host)
            banned = host in self._banned_hosts
        if banned:
            raise BannedError("host banned", source=None)
        if last is not None and self.min_interval > 0:
            delta = self.min_interval - (self.monotonic() - last)
            if delta > 0:
                self.sleep(delta)
        with self._lock:
            self._last_host[host] = self.monotonic()

    def _sleep_retry(self, attempt: int, retry_after: Optional[float], deadline: float) -> None:
        backoff = 0.5 * (2 ** (attempt - 1))
        jitter = self.random_fn() * backoff
        delay = max(backoff, retry_after or 0.0) + jitter
        if delay > MAX_RETRY_SLEEP:
            raise RateLimitedError("retry delay exceeds limit")
        if self.monotonic() + delay >= deadline:
            if retry_after is not None:
                raise RateLimitedError("retry-after exceeds deadline")
            raise DeadlineExceeded("retry deadline exceeded")
        self.sleep(delay)

    def _request_with_retries(
        self,
        url: str,
        *,
        params: Optional[Mapping[str, Any]],
        allowed_hosts: set[str],
        deadline: float,
    ) -> Any:
        host = self._validate_url(url, allowed_hosts)
        attempt = 0
        while True:
            attempt += 1
            if self.monotonic() >= deadline:
                raise DeadlineExceeded("request deadline exceeded")
            self._wait_host(host)
            remaining = deadline - self.monotonic()
            if remaining <= 0:
                raise DeadlineExceeded("request deadline exceeded")
            timeout = (min(self.connect_timeout, remaining), min(self.read_timeout, remaining))
            try:
                response = self.session.get(
                    url,
                    params=params,
                    timeout=timeout,
                    allow_redirects=False,
                    stream=True,
                )
            except Exception as exc:  # noqa: BLE001 - 只暴露异常类型，不暴露响应/连接细节
                if attempt >= self.max_attempts:
                    raise RequestFailed(f"request failed: {type(exc).__name__}") from None
                self._sleep_retry(attempt, None, deadline)
                continue

            status = int(getattr(response, "status_code", 0) or 0)
            if status in self.BAN_STATUS:
                with self._lock:
                    self._banned_hosts.add(host)
                _close_response(response)
                raise BannedError(f"HTTP {status} stop")
            if status in self.REDIRECT_STATUS:
                return response
            if status in self.RETRY_STATUS:
                retry_after = _parse_retry_after(
                    _header(response, "Retry-After"), self.wall_time
                )
                _close_response(response)
                if attempt >= self.max_attempts:
                    if status == 429:
                        raise RateLimitedError("rate limited")
                    raise HttpStatusError(f"HTTP {status}")
                self._sleep_retry(attempt, retry_after, deadline)
                continue
            if status >= 400:
                _close_response(response)
                raise HttpStatusError(f"HTTP {status}")
            return response

    def _read_bounded_bytes(self, response: Any, deadline: float) -> bytes:
        content_length = _header(response, "Content-Length")
        if content_length:
            try:
                if int(content_length) > self.max_bytes:
                    raise ResponseTooLargeError("response too large")
            except ValueError:
                pass

        iter_content = getattr(response, "iter_content", None)
        if callable(iter_content):
            chunks: list[bytes] = []
            total = 0
            try:
                for chunk in iter_content(chunk_size=65536):
                    if self.monotonic() >= deadline:
                        raise DeadlineExceeded("response deadline exceeded")
                    if not chunk:
                        continue
                    if isinstance(chunk, str):
                        chunk = chunk.encode("utf-8")
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise ResponseTooLargeError("response too large")
                    chunks.append(chunk)
                return b"".join(chunks)
            except MacroIngestError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise RequestFailed(f"read failed: {type(exc).__name__}") from None

        content = getattr(response, "content", None)
        if content is None:
            content = getattr(response, "text", None)
        if content is None:
            return b""
        if isinstance(content, str):
            content = content.encode("utf-8")
        if len(content) > self.max_bytes:
            raise ResponseTooLargeError("response too large")
        if self.monotonic() >= deadline:
            raise DeadlineExceeded("response deadline exceeded")
        return bytes(content)

    def _decode(self, response: Any, raw: bytes) -> str:
        candidates: list[str] = []
        content_type = _header(response, "Content-Type") or ""
        match = re.search(r"charset=([A-Za-z0-9_\-]+)", content_type, re.I)
        if match:
            candidates.append(match.group(1))
        encoding = getattr(response, "encoding", None)
        if encoding and str(encoding).lower() not in {"iso-8859-1", "latin-1"}:
            candidates.append(str(encoding))
        candidates.extend(["utf-8", "gb18030"])
        seen: set[str] = set()
        for encoding_name in candidates:
            key = encoding_name.lower()
            if key in seen:
                continue
            seen.add(key)
            try:
                return raw.decode(encoding_name)
            except (LookupError, UnicodeDecodeError):
                continue
        return raw.decode("utf-8", errors="replace")

    def get_text(
        self,
        url: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        allowed_hosts: Optional[Iterable[str]] = None,
        deadline_seconds: Optional[float] = None,
    ) -> str:
        if not allowed_hosts:
            raise ConfigError("缺少主机白名单")
        allowed = {str(host).lower() for host in allowed_hosts}
        deadline = self.monotonic() + (
            self.deadline_seconds if deadline_seconds is None else float(deadline_seconds)
        )
        current_url = url
        current_params = params
        redirects = 0

        while True:
            self._validate_url(current_url, allowed)
            response = self._request_with_retries(
                current_url,
                params=current_params,
                allowed_hosts=allowed,
                deadline=deadline,
            )
            status = int(getattr(response, "status_code", 0) or 0)
            if status in self.REDIRECT_STATUS:
                location = _header(response, "Location")
                _close_response(response)
                if not location:
                    raise RedirectNotAllowed("redirect missing location")
                redirects += 1
                if redirects > self.max_redirects:
                    raise RedirectNotAllowed("too many redirects")
                next_url = urljoin(current_url, location)
                self._validate_url(next_url, allowed)
                current_url = next_url
                current_params = None
                continue
            try:
                raw = self._read_bounded_bytes(response, deadline)
                return self._decode(response, raw)
            finally:
                _close_response(response)


# ---------------------------------------------------------------------------
# 解析辅助
# ---------------------------------------------------------------------------
def _parse_number(
    raw: Any,
    *,
    decimals: Optional[int] = None,
    allow_percent: bool = True,
) -> Optional[float]:
    if raw is None:
        return None
    if isinstance(raw, Decimal):
        number = raw
    elif isinstance(raw, (int, float)):
        try:
            number = Decimal(str(raw))
        except InvalidOperation:
            return None
    else:
        text = str(raw).strip().replace("\xa0", " ")
        text = text.replace(",", "")
        if allow_percent and text.endswith("%"):
            text = text[:-1].strip()
        text = text.replace(" ", "")
        if not text or text.lower() in MISSING_TOKENS:
            return None
        try:
            number = Decimal(text)
        except (InvalidOperation, ValueError):
            return None
    if not number.is_finite():
        return None
    value = float(number)
    if not math.isfinite(value):
        return None
    if decimals is not None:
        value = round(value, decimals)
    return value


def _parse_date(raw: Any) -> Optional[date]:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if raw is None:
        return None
    text = str(raw).strip().strip('"').strip("'")
    if not text:
        return None
    match = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    match = re.match(r"^(\d{4})[-/](\d{1,2})\s*$", text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), 1)
        except ValueError:
            return None
    match = re.match(r"^(\d{4})(\d{2})(\d{2})\s*$", text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    return None


def _make_observation(
    series_code: str,
    trade_date: date,
    value: float,
    unit: str,
    source: str,
    published_at: Optional[datetime] = None,
) -> dict[str, Any]:
    return {
        "series_code": series_code,
        "trade_date": trade_date,
        "value": value,
        "unit": unit,
        "source": source,
        "published_at": published_at,
    }


def _in_range(day: date, start: Optional[date], end: Optional[date]) -> bool:
    if start is not None and day < start:
        return False
    if end is not None and day > end:
        return False
    return True


def normalize_observations(
    rows: Iterable[Mapping[str, Any]],
    *,
    start: Optional[date] = None,
    end: Optional[date] = None,
) -> list[dict[str, Any]]:
    """校验、去重并排序观测；同一批内同一键保留最后一条。"""
    latest: dict[tuple[str, date, str], dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        code = str(row.get("series_code") or "").strip()
        day = _parse_date(row.get("trade_date"))
        value = _parse_number(row.get("value"))
        unit = str(row.get("unit") or "").strip()
        source = str(row.get("source") or "").strip()
        if not code or day is None or value is None or not unit or not source:
            continue
        if not _in_range(day, start, end):
            continue
        published_at = row.get("published_at")
        if isinstance(published_at, datetime):
            if published_at.tzinfo is None:
                published_at = published_at.replace(tzinfo=timezone.utc)
            else:
                published_at = published_at.astimezone(timezone.utc)
        else:
            published_at = None
        item = _make_observation(code, day, value, unit, source, published_at)
        observed_at = row.get("observed_at")
        if isinstance(observed_at, datetime):
            if observed_at.tzinfo is None:
                observed_at = observed_at.replace(tzinfo=timezone.utc)
            else:
                observed_at = observed_at.astimezone(timezone.utc)
            item["observed_at"] = observed_at
        latest[(code, day, source)] = item
    return sorted(
        latest.values(),
        key=lambda item: (item["trade_date"], item["series_code"], item["source"]),
    )


def _local_name(tag: Any) -> str:
    name = str(tag)
    if "}" in name:
        name = name.rsplit("}", 1)[-1]
    if ":" in name:
        name = name.rsplit(":", 1)[-1]
    return name


# ---------------------------------------------------------------------------
# 各源解析器（纯函数，便于固定夹具测试）
# ---------------------------------------------------------------------------
def parse_treasury_xml(
    text: str,
    *,
    start: Optional[date] = None,
    end: Optional[date] = None,
    kind: Optional[str] = None,
    source: Optional[str] = None,
) -> list[dict[str, Any]]:
    """解析美国财政部年度 Atom XML。

    ``kind='nominal'`` 读取 BC_*，``kind='real'`` 读取 TC_*；未指定时按字段自动
    识别。允许负实际利率，缺失字段跳过，不因单个缺失丢弃整日其他期限。
    """
    upper = text.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise ParseError("XML 声明不允许")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise ParseError("XML 解析失败") from None

    entries = [element for element in root.iter() if _local_name(element.tag) == "entry"]
    if _local_name(root.tag) == "entry":
        entries = [root]

    rows: list[dict[str, Any]] = []
    for entry in entries:
        values: dict[str, str] = {}
        for element in entry.iter():
            name = _local_name(element.tag)
            if name == "NEW_DATE" or name in NOMINAL_FIELDS or name in REAL_FIELDS:
                values[name] = (element.text or "").strip()
        day = _parse_date(values.get("NEW_DATE"))
        if day is None or not _in_range(day, start, end):
            continue

        nominal_present = any(field in values for field in NOMINAL_FIELDS)
        real_present = any(field in values for field in REAL_FIELDS)
        if kind == "real":
            mapping = REAL_FIELDS
            default_source = "real"
        elif kind == "nominal":
            mapping = NOMINAL_FIELDS
            default_source = "treasury"
        elif real_present and not nominal_present:
            mapping = REAL_FIELDS
            default_source = "real"
        else:
            mapping = NOMINAL_FIELDS
            default_source = "treasury"

        chosen_source = source or default_source
        for field, code in mapping.items():
            if field not in values:
                continue
            value = _parse_number(values[field])
            if value is None:
                continue
            rows.append(_make_observation(code, day, value, "%", chosen_source))
    return normalize_observations(rows, start=start, end=end)


def parse_treasury_nominal_xml(text: str, *, start: Optional[date] = None, end: Optional[date] = None) -> list[dict[str, Any]]:
    return parse_treasury_xml(text, start=start, end=end, kind="nominal", source="treasury")


def parse_treasury_real_xml(text: str, *, start: Optional[date] = None, end: Optional[date] = None) -> list[dict[str, Any]]:
    return parse_treasury_xml(text, start=start, end=end, kind="real", source="real")


class _HtmlTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self._table_stack: list[Optional[list[list[str]]]] = []
        self._current_table: Optional[list[list[str]]] = None
        self._current_row: Optional[list[str]] = None
        self._current_cell: Optional[list[str]] = None
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        name = tag.lower()
        if name in {"script", "style"}:
            self._skip_depth += 1
            return
        if name == "table":
            self._table_stack.append(self._current_table)
            self._current_table = []
            return
        if self._current_table is None:
            return
        if name == "tr":
            self._current_row = []
        elif name in {"td", "th"} and self._current_row is not None:
            self._current_cell = []
        elif name == "br" and self._current_cell is not None:
            self._current_cell.append(" ")

    def handle_endtag(self, tag: str) -> None:
        name = tag.lower()
        if name in {"script", "style"}:
            if self._skip_depth:
                self._skip_depth -= 1
            return
        if name in {"td", "th"} and self._current_cell is not None:
            if self._current_row is not None:
                self._current_row.append(_clean_cell("".join(self._current_cell)))
            self._current_cell = None
        elif name == "tr" and self._current_row is not None:
            if self._current_table is not None and any(cell for cell in self._current_row):
                self._current_table.append(self._current_row)
            self._current_row = None
        elif name == "table" and self._current_table is not None:
            if self._current_table:
                self.tables.append(self._current_table)
            self._current_table = self._table_stack.pop() if self._table_stack else None

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._current_cell is not None:
            self._current_cell.append(data)


def _clean_cell(text: str) -> str:
    return re.sub(r"\s+", " ", str(text).replace("\xa0", " ")).strip()


def _header_key(text: str) -> str:
    return re.sub(r"\s+", "", str(text).replace("\xa0", "")).lower()


def _extract_html_tables(text: str) -> list[list[list[str]]]:
    parser = _HtmlTableParser()
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        raise ParseError("HTML 解析失败") from None
    return parser.tables


def _classify_cn_curve(raw_name: str) -> Optional[str]:
    name = re.sub(r"\s+", "", str(raw_name or "").replace("\xa0", ""))
    if not name:
        return None
    upper = name.upper()
    if "国债" in name:
        return "gov"
    aaa_only = re.search(r"AAA(?![+\-])", upper) is not None
    if not aaa_only:
        return None
    if "商业银行" in name:
        if "二级资本" in name or "永续" in name:
            return None
        return "aaa_bank"
    if "中短期票据" in name or "中票" in name:
        return "aaa_mtn"
    return None


def _cn_series_code(curve_class: str, tenor: str) -> str:
    if curve_class == "gov":
        return f"cn_{tenor}_yield"
    if curve_class == "aaa_bank":
        return f"cn_aaa_{tenor}_yield"
    return f"cn_aaa_mtn_{tenor}_yield"


def parse_chinabond_html(
    text: str,
    *,
    start: Optional[date] = None,
    end: Optional[date] = None,
    source: str = "cn",
) -> list[dict[str, Any]]:
    """解析中债 historyQuery HTML 表格，取国债与 AAA 商业银行/中短期票据曲线。"""
    tables = _extract_html_tables(text)
    rows: list[dict[str, Any]] = []
    for table in tables:
        header_index: Optional[int] = None
        date_index: Optional[int] = None
        curve_index: Optional[int] = None
        tenor_columns: dict[int, str] = {}

        for index, row in enumerate(table):
            keys = [_header_key(cell) for cell in row]
            date_pos = next(
                (i for i, key in enumerate(keys) if key in {"日期", "交易日期", "date"}),
                None,
            )
            if date_pos is None:
                continue
            curve_pos = next(
                (i for i, key in enumerate(keys) if key in {"曲线名称", "曲线", "曲线名"}),
                None,
            )
            tenors: dict[int, str] = {}
            for col, key in enumerate(keys):
                tenor = CN_HEADER_TO_TENOR.get(key)
                if tenor:
                    tenors[col] = tenor
            if tenors:
                header_index = index
                date_index = date_pos
                curve_index = curve_pos
                tenor_columns = tenors
                break

        if header_index is None or date_index is None or not tenor_columns:
            continue

        for row in table[header_index + 1 :]:
            if date_index >= len(row):
                continue
            day = _parse_date(row[date_index])
            if day is None or not _in_range(day, start, end):
                continue
            curve_class: Optional[str]
            if curve_index is None or curve_index >= len(row):
                curve_class = "gov"
            else:
                curve_class = _classify_cn_curve(row[curve_index])
            if curve_class is None:
                continue
            for col, tenor in tenor_columns.items():
                if col >= len(row):
                    continue
                value = _parse_number(row[col], decimals=4)
                if value is None:
                    continue
                code = _cn_series_code(curve_class, tenor)
                rows.append(_make_observation(code, day, value, "%", source))
    return normalize_observations(rows, start=start, end=end)


def parse_cn_html(text: str, **kwargs: Any) -> list[dict[str, Any]]:
    return parse_chinabond_html(text, **kwargs)


def _as_value_list(value: Any) -> Optional[list[Any]]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        if "," in value:
            return [item.strip() for item in value.split(",") if item.strip()]
        return [value] if value.strip() else []
    if value is None:
        return None
    return [value]


def parse_cn2_json(
    text: str,
    *,
    start: Optional[date] = None,
    end: Optional[date] = None,
    source: str = "cn2",
) -> list[dict[str, Any]]:
    """解析中债 2 年期接口 JSON（workTime/twoYear，百分数，4 位小数）。

    兼容单对象并行数组与接口实际返回的行对象数组；非日期行与缺失的 twoYear
    跳过，不因个别缺值丢弃整个响应。
    """
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        raise ParseError("JSON 解析失败") from None

    pairs: list[tuple[Any, Any]] = []
    if isinstance(payload, Mapping):
        if "workTime" not in payload or "twoYear" not in payload:
            raise ParseError("缺少 workTime/twoYear")
        dates = _as_value_list(payload.get("workTime"))
        values = _as_value_list(payload.get("twoYear"))
        if dates is None or values is None:
            raise ParseError("workTime/twoYear 类型错误")
        if len(dates) != len(values):
            raise ParseError("workTime/twoYear 长度不一致")
        pairs = list(zip(dates, values))
    elif isinstance(payload, list):
        for item in payload:
            if isinstance(item, Mapping):
                pairs.append((item.get("workTime"), item.get("twoYear")))
    else:
        raise ParseError("缺少 workTime/twoYear")

    rows: list[dict[str, Any]] = []
    for raw_date, raw_value in pairs:
        day = _parse_date(raw_date)
        if day is None or not _in_range(day, start, end):
            continue
        value = _parse_number(raw_value, decimals=4)
        if value is None:
            continue
        rows.append(_make_observation("cn_2y_yield", day, value, "%", source))
    return normalize_observations(rows, start=start, end=end)


def parse_gz_csv(
    text: str,
    *,
    start: Optional[date] = None,
    end: Optional[date] = None,
    source: str = "gz",
) -> list[dict[str, Any]]:
    """解析美联储 EBP CSV：gz_spread 使用百分数，不使用 OAS。"""
    text = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    fields = reader.fieldnames or []
    normalized = {str(name).strip().lower(): name for name in fields}
    date_key = normalized.get("date") or normalized.get("observation_date")
    gz_key = normalized.get("gz_spread")
    if not date_key:
        raise ParseError("CSV 缺少 date 列")
    if not gz_key:
        raise ParseError("CSV 缺少 gz_spread 列")
    ebp_key = normalized.get("ebp")
    prob_key = normalized.get("est_prob")

    rows: list[dict[str, Any]] = []
    for raw in reader:
        day = _parse_date(raw.get(date_key))
        if day is None or not _in_range(day, start, end):
            continue
        gz_value = _parse_number(raw.get(gz_key))
        if gz_value is not None:
            rows.append(_make_observation("gz_spread", day, gz_value, "%", source))
        if ebp_key:
            ebp_value = _parse_number(raw.get(ebp_key))
            if ebp_value is not None:
                rows.append(_make_observation("ebp", day, ebp_value, "%", source))
        if prob_key:
            prob_value = _parse_number(raw.get(prob_key))
            if prob_value is not None:
                rows.append(_make_observation("est_prob", day, prob_value, "ratio", source))
    return normalize_observations(rows, start=start, end=end)


def parse_sofr_json(
    text: str,
    *,
    start: Optional[date] = None,
    end: Optional[date] = None,
    source: str = "sofr",
) -> list[dict[str, Any]]:
    """解析 NYFed SOFR JSON；percentRate 为 %，volumeInBillions 为十亿美元。"""
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        raise ParseError("JSON 解析失败") from None
    if isinstance(payload, Mapping):
        rates = payload.get("refRates")
    elif isinstance(payload, list):
        rates = payload
    else:
        rates = None
    if not isinstance(rates, list):
        raise ParseError("缺少 refRates")

    rows: list[dict[str, Any]] = []
    for item in rates:
        if not isinstance(item, Mapping):
            continue
        day = _parse_date(item.get("effectiveDate"))
        if day is None or not _in_range(day, start, end):
            continue
        rate = _parse_number(item.get("percentRate"))
        if rate is not None:
            rows.append(_make_observation("sofr", day, rate, "%", source))
        volume = _parse_number(item.get("volumeInBillions"))
        if volume is not None:
            rows.append(
                _make_observation("sofr_volume", day, volume, "USD billions", source)
            )
        # revisionIndicator 表示源修订；值变化会由版本表和相邻去重逻辑保留。
    return normalize_observations(rows, start=start, end=end)


def parse_liquidity_csv(
    text: str,
    *,
    start: Optional[date] = None,
    end: Optional[date] = None,
    source: str = "liquidity",
) -> list[dict[str, Any]]:
    """解析 FRED WALCL/WDTGAL/WRBWFRBL，仅保留周三，单位百万美元。"""
    text = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    fields = reader.fieldnames or []
    normalized = {str(name).strip().lower(): name for name in fields}
    date_key = normalized.get("observation_date") or normalized.get("date")
    if not date_key:
        raise ParseError("CSV 缺少 observation_date/date 列")
    id_keys: dict[str, str] = {}
    for series_id in ("walcl", "wdtgal", "wrbwfrbl"):
        if series_id in normalized:
            id_keys[series_id] = normalized[series_id]
    if not id_keys:
        raise ParseError("CSV 缺少流动性序列列")

    rows: list[dict[str, Any]] = []
    for raw in reader:
        day = _parse_date(raw.get(date_key))
        if day is None or day.weekday() != 2 or not _in_range(day, start, end):
            continue
        for series_code, key in id_keys.items():
            value = _parse_number(raw.get(key))
            if value is not None:
                rows.append(
                    _make_observation(series_code, day, value, "USD millions", source)
                )
    return normalize_observations(rows, start=start, end=end)


def parse_fred_csv(text: str, **kwargs: Any) -> list[dict[str, Any]]:
    return parse_liquidity_csv(text, **kwargs)


# ---------------------------------------------------------------------------
# 分块计划与取数
# ---------------------------------------------------------------------------
def _date_chunks(start: date, end: date, max_days: int) -> list[tuple[date, date]]:
    chunks: list[tuple[date, date]] = []
    current = start
    while current <= end:
        chunk_end = min(end, current + timedelta(days=max_days))
        chunks.append((current, chunk_end))
        if chunk_end >= end:
            break
        current = chunk_end + timedelta(days=1)
    return chunks


def plan_chunks(
    source: str,
    start: Optional[date],
    end: Optional[date],
) -> list[tuple[Optional[date], Optional[date]]]:
    """按源生成可复现的分块；Treasury 按自然年，CN/CN2/SOFR 按 <=1 年窗口。"""
    if source not in SOURCE_NAMES:
        raise ConfigError("未知数据源")
    if start is not None and end is not None and start > end:
        raise ConfigError("start 不能晚于 end")
    if source == "gz":
        return [(start, end)]
    if start is None or end is None:
        raise ConfigError("该数据源需要 start/end")
    if source in {"treasury", "real"}:
        chunks: list[tuple[date, date]] = []
        current = start
        while current <= end:
            year_end = date(current.year, 12, 31)
            chunk_end = min(end, year_end)
            chunks.append((current, chunk_end))
            if chunk_end >= end:
                break
            current = chunk_end + timedelta(days=1)
        return chunks
    if source in {"cn", "cn2", "sofr"}:
        return _date_chunks(start, end, 364)
    return [(start, end)]


def _get_client(client: Optional[HttpClient]) -> HttpClient:
    return client if client is not None else HttpClient()


def _fetch_treasury_year(
    year: int,
    start: date,
    end: date,
    kind: str,
    client: HttpClient,
) -> list[dict[str, Any]]:
    data_name = TREASURY_DATA_NOMINAL if kind == "nominal" else TREASURY_DATA_REAL
    params = {"data": data_name, "field_tdr_date_value": str(year)}
    text = client.get_text(TREASURY_XML_URL, params=params, allowed_hosts=TREASURY_HOSTS)
    return parse_treasury_xml(
        text,
        start=start,
        end=end,
        kind=kind,
        source="treasury" if kind == "nominal" else "real",
    )


def _fetch_treasury_window(
    start: date,
    end: date,
    *,
    kind: str,
    client: HttpClient,
) -> list[dict[str, Any]]:
    source_name = "treasury" if kind == "nominal" else "real"
    rows: list[dict[str, Any]] = []
    for chunk_start, chunk_end in plan_chunks(source_name, start, end):
        if chunk_start is None or chunk_end is None:
            continue
        rows.extend(_fetch_treasury_year(chunk_start.year, chunk_start, chunk_end, kind, client))
    return normalize_observations(rows, start=start, end=end)


def fetch_treasury(
    start: date,
    end: date,
    *,
    client: Optional[HttpClient] = None,
) -> list[dict[str, Any]]:
    client = _get_client(client)
    rows: list[dict[str, Any]] = []
    for chunk_start, chunk_end in plan_chunks("treasury", start, end):
        if chunk_start is None or chunk_end is None:
            continue
        rows.extend(_fetch_treasury_year(chunk_start.year, chunk_start, chunk_end, "nominal", client))
    result = normalize_observations(rows, start=start, end=end)
    if not result:
        raise EmptyDataError("treasury 无数据")
    return result


def fetch_real(
    start: date,
    end: date,
    *,
    client: Optional[HttpClient] = None,
) -> list[dict[str, Any]]:
    client = _get_client(client)
    rows: list[dict[str, Any]] = []
    for chunk_start, chunk_end in plan_chunks("real", start, end):
        if chunk_start is None or chunk_end is None:
            continue
        rows.extend(_fetch_treasury_year(chunk_start.year, chunk_start, chunk_end, "real", client))
    result = normalize_observations(rows, start=start, end=end)
    if not result:
        raise EmptyDataError("real 无数据")
    return result


def fetch_us_treasury(start: date, end: date, **kwargs: Any) -> list[dict[str, Any]]:
    return fetch_treasury(start, end, **kwargs)


def fetch_us_real(start: date, end: date, **kwargs: Any) -> list[dict[str, Any]]:
    return fetch_real(start, end, **kwargs)


def _fetch_cn_window(start: date, end: date, client: HttpClient) -> list[dict[str, Any]]:
    params = {
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "gjqx": "0",
        "qxId": "ycqx",
        "locale": "cn_ZH",
    }
    text = client.get_text(CN_BOND_URL, params=params, allowed_hosts=CHINABOND_HOSTS)
    return parse_chinabond_html(text, start=start, end=end, source="cn")


def fetch_cn(
    start: date,
    end: date,
    *,
    client: Optional[HttpClient] = None,
) -> list[dict[str, Any]]:
    client = _get_client(client)
    rows: list[dict[str, Any]] = []
    for chunk_start, chunk_end in plan_chunks("cn", start, end):
        if chunk_start is None or chunk_end is None:
            continue
        rows.extend(_fetch_cn_window(chunk_start, chunk_end, client))
    result = normalize_observations(rows, start=start, end=end)
    if not result:
        raise EmptyDataError("cn 无数据")
    return result


def fetch_chinabond(start: date, end: date, **kwargs: Any) -> list[dict[str, Any]]:
    return fetch_cn(start, end, **kwargs)


def _fetch_cn2_window(start: date, end: date, client: HttpClient) -> list[dict[str, Any]]:
    if (end - start).days > 365:
        raise ConfigError("cn2 请求窗口超过 1 年")
    params = {
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "gjqx": "0",
        "locale": "cn_ZH",
    }
    text = client.get_text(CN2_URL, params=params, allowed_hosts=CHINABOND_HOSTS)
    return parse_cn2_json(text, start=start, end=end, source="cn2")


def fetch_cn2(
    start: date,
    end: date,
    *,
    client: Optional[HttpClient] = None,
) -> list[dict[str, Any]]:
    client = _get_client(client)
    rows: list[dict[str, Any]] = []
    for chunk_start, chunk_end in plan_chunks("cn2", start, end):
        if chunk_start is None or chunk_end is None:
            continue
        rows.extend(_fetch_cn2_window(chunk_start, chunk_end, client))
    result = normalize_observations(rows, start=start, end=end)
    if not result:
        raise EmptyDataError("cn2 无数据")
    return result


def _fetch_gz_window(
    start: Optional[date],
    end: Optional[date],
    client: HttpClient,
) -> list[dict[str, Any]]:
    text = client.get_text(GZ_URL, allowed_hosts=GZ_HOSTS)
    all_rows = parse_gz_csv(text, source="gz")
    if not all_rows:
        raise EmptyDataError("gz 无数据")
    return [row for row in all_rows if _in_range(row["trade_date"], start, end)]


def fetch_gz(
    start: Optional[date],
    end: Optional[date],
    *,
    client: Optional[HttpClient] = None,
) -> list[dict[str, Any]]:
    client = _get_client(client)
    return _fetch_gz_window(start, end, client)


def _fetch_sofr_window(start: date, end: date, client: HttpClient) -> list[dict[str, Any]]:
    params = {"startDate": start.isoformat(), "endDate": end.isoformat()}
    text = client.get_text(SOFR_URL, params=params, allowed_hosts=SOFR_HOSTS)
    return parse_sofr_json(text, start=start, end=end, source="sofr")


def fetch_sofr(
    start: date,
    end: date,
    *,
    client: Optional[HttpClient] = None,
) -> list[dict[str, Any]]:
    client = _get_client(client)
    rows: list[dict[str, Any]] = []
    for chunk_start, chunk_end in plan_chunks("sofr", start, end):
        if chunk_start is None or chunk_end is None:
            continue
        rows.extend(_fetch_sofr_window(chunk_start, chunk_end, client))
    result = normalize_observations(rows, start=start, end=end)
    if not result:
        raise EmptyDataError("sofr 无数据")
    return result


def _fetch_liquidity_window(
    start: Optional[date],
    end: Optional[date],
    client: HttpClient,
) -> list[dict[str, Any]]:
    text = client.get_text(FRED_LIQUIDITY_URL, allowed_hosts=FRED_HOSTS)
    return parse_liquidity_csv(text, start=start, end=end, source="liquidity")


def fetch_liquidity(
    start: date,
    end: date,
    *,
    client: Optional[HttpClient] = None,
) -> list[dict[str, Any]]:
    client = _get_client(client)
    result = _fetch_liquidity_window(start, end, client)
    if not result:
        raise EmptyDataError("liquidity 无数据")
    return result


def fetch_source_window(
    source: str,
    start: Optional[date],
    end: Optional[date],
    *,
    client: Optional[HttpClient] = None,
) -> list[dict[str, Any]]:
    """抓取单个分块，不因空分块抛错；由上层统一判断 partial/empty。"""
    client = _get_client(client)
    if source == "treasury":
        if start is None or end is None:
            raise ConfigError("treasury 需要 start/end")
        return _fetch_treasury_window(start, end, kind="nominal", client=client)
    if source == "real":
        if start is None or end is None:
            raise ConfigError("real 需要 start/end")
        return _fetch_treasury_window(start, end, kind="real", client=client)
    if source == "cn":
        if start is None or end is None:
            raise ConfigError("cn 需要 start/end")
        return _fetch_cn_window(start, end, client)
    if source == "cn2":
        if start is None or end is None:
            raise ConfigError("cn2 需要 start/end")
        return _fetch_cn2_window(start, end, client)
    if source == "gz":
        return _fetch_gz_window(start, end, client)
    if source == "sofr":
        if start is None or end is None:
            raise ConfigError("sofr 需要 start/end")
        return _fetch_sofr_window(start, end, client)
    if source == "liquidity":
        if start is None or end is None:
            raise ConfigError("liquidity 需要 start/end")
        return _fetch_liquidity_window(start, end, client)
    raise ConfigError("未知数据源")


# ---------------------------------------------------------------------------
# 派生利差辅助（与 SQL 视图同语义，供单元测试与离线校验）
# ---------------------------------------------------------------------------
def as_of_observations(
    rows: Iterable[Mapping[str, Any]],
    as_of: datetime,
) -> list[dict[str, Any]]:
    """选择 as_of 时刻已存在的每键最新版本，不读取未来版本。"""
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)
    else:
        as_of = as_of.astimezone(timezone.utc)
    latest: dict[tuple[str, date, str], tuple[datetime, dict[str, Any]]] = {}
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    for row in rows:
        code = str(row.get("series_code") or "")
        day = _parse_date(row.get("trade_date"))
        source = str(row.get("source") or "")
        if not code or day is None or not source:
            continue
        observed = row.get("observed_at")
        if isinstance(observed, datetime):
            observed = observed.replace(tzinfo=timezone.utc) if observed.tzinfo is None else observed.astimezone(timezone.utc)
        else:
            observed = epoch
        if observed > as_of:
            continue
        key = (code, day, source)
        previous = latest.get(key)
        if previous is None or observed > previous[0]:
            item = dict(row)
            item["trade_date"] = day
            item["observed_at"] = observed
            latest[key] = (observed, item)
    return sorted(
        (item for _, item in latest.values()),
        key=lambda item: (item["trade_date"], item["series_code"], item["source"]),
    )


def derive_spreads(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """按同日观测推导 5 个利差；observed_at 取参与版本的最大值。"""
    latest: dict[tuple[str, date], tuple[datetime, Mapping[str, Any]]] = {}
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    for row in rows:
        code = str(row.get("series_code") or "")
        day = _parse_date(row.get("trade_date"))
        if not code or day is None:
            continue
        observed = row.get("observed_at")
        if isinstance(observed, datetime):
            observed = observed.replace(tzinfo=timezone.utc) if observed.tzinfo is None else observed.astimezone(timezone.utc)
        else:
            observed = epoch
        key = (code, day)
        previous = latest.get(key)
        if previous is None or observed > previous[0]:
            latest[key] = (observed, row)

    by_date: dict[date, dict[str, Mapping[str, Any]]] = {}
    for (code, day), (_, row) in latest.items():
        by_date.setdefault(day, {})[code] = row

    derived: list[dict[str, Any]] = []
    for day, values in sorted(by_date.items()):
        for code, left_code, right_code, multiplier, unit in DERIVED_SPREADS:
            left = values.get(left_code)
            right = values.get(right_code)
            if left is None or right is None:
                continue
            left_value = _parse_number(left.get("value"))
            right_value = _parse_number(right.get("value"))
            if left_value is None or right_value is None:
                continue
            left_obs = left.get("observed_at")
            right_obs = right.get("observed_at")
            obs_values = [
                value
                for value in (left_obs, right_obs)
                if isinstance(value, datetime)
            ]
            if len(obs_values) == 2:
                observed_at: Optional[datetime] = max(
                    value.replace(tzinfo=timezone.utc)
                    if value.tzinfo is None
                    else value.astimezone(timezone.utc)
                    for value in obs_values
                )
            else:
                observed_at = obs_values[0] if obs_values else None
            derived.append(
                {
                    "series_code": code,
                    "trade_date": day,
                    "value": (left_value - right_value) * multiplier,
                    "unit": unit,
                    "source": "derived",
                    "observed_at": observed_at,
                    "published_at": None,
                }
            )
    return sorted(derived, key=lambda item: (item["trade_date"], item["series_code"]))


# ---------------------------------------------------------------------------
# 目录元数据与数据库写入
# ---------------------------------------------------------------------------
def _tenor_label(field: str) -> str:
    match = re.match(r"^(?:BC|TC)_(\d+)(MONTH|YEAR)$", field)
    if not match:
        return field
    count, unit = match.groups()
    return f"{count} 个月" if unit == "MONTH" else f"{count} 年"


def _catalog_item(
    series_code: str,
    display_name: str,
    source: str,
    source_url: Optional[str],
    provenance: str,
    frequency: str,
    unit: str,
    tz_name: str,
    conventions: str,
    *,
    is_derived: bool = False,
) -> dict[str, Any]:
    return {
        "series_code": series_code,
        "display_name": display_name,
        "source": source,
        "source_url": source_url,
        "provenance": provenance,
        "frequency": frequency,
        "unit": unit,
        "timezone": tz_name,
        "conventions": conventions,
        "is_derived": bool(is_derived),
    }


def catalog_entries() -> dict[str, dict[str, Any]]:
    """返回所有可采集/派生序列的目录元数据。"""
    base = (
        "observed_at 为采集时间；published_at 未知时为 NULL，不伪造发布时间；"
        "相邻同值版本自动抑制，修订以新 observed_at 追加。"
    )
    treasury_url = f"{TREASURY_XML_URL}?data={TREASURY_DATA_NOMINAL}&field_tdr_date_value=YYYY"
    real_url = f"{TREASURY_XML_URL}?data={TREASURY_DATA_REAL}&field_tdr_date_value=YYYY"
    result: dict[str, dict[str, Any]] = {}

    for field, code in NOMINAL_FIELDS.items():
        result[code] = _catalog_item(
            code,
            f"美国国债 {_tenor_label(field)} 收益率",
            "treasury",
            treasury_url,
            f"美国财政部 {treasury_url}",
            "daily",
            "%",
            "America/New_York",
            "日频；收益率以百分数计，保留源值（可负）；缺失值不补。" + base,
        )
    for field, code in REAL_FIELDS.items():
        result[code] = _catalog_item(
            code,
            f"美国 TIPS {_tenor_label(field)} 实际收益率",
            "real",
            real_url,
            f"美国财政部 {real_url}",
            "daily",
            "%",
            "America/New_York",
            "日频；实际收益率以百分数计，允许负值；缺失值不补。" + base,
        )
    for tenor in CN_GOV_TENORS:
        code = f"cn_{tenor}_yield"
        result[code] = _catalog_item(
            code,
            f"中债国债收益率曲线 {tenor.upper()}",
            "cn",
            CN_BOND_URL,
            f"中债 {CN_BOND_URL}",
            "daily",
            "%",
            "Asia/Shanghai",
            "日频；百分数，保留 4 位小数；与 bp_macro_series 隔离，不覆盖旧表 cn_10y_yield。"
            + base,
        )
    for tenor in CN_GOV_TENORS:
        code = f"cn_aaa_{tenor}_yield"
        result[code] = _catalog_item(
            code,
            f"中债商业银行 AAA 债券收益率曲线 {tenor.upper()}",
            "cn",
            CN_BOND_URL,
            f"中债 {CN_BOND_URL}",
            "daily",
            "%",
            "Asia/Shanghai",
            "日频；AAAA 商业银行曲线筛选（排除二级资本/永续），百分数，保留 4 位小数。"
            + base,
        )
        mtn_code = f"cn_aaa_mtn_{tenor}_yield"
        result[mtn_code] = _catalog_item(
            mtn_code,
            f"中债中短期票据 AAA 收益率曲线 {tenor.upper()}",
            "cn",
            CN_BOND_URL,
            f"中债 {CN_BOND_URL}",
            "daily",
            "%",
            "Asia/Shanghai",
            "日频；中短期票据 AAA 曲线，供同期限信用利差使用；百分数，保留 4 位小数。"
            + base,
        )
    result["cn_2y_yield"] = _catalog_item(
        "cn_2y_yield",
        "中国财政部 2 年期国债收益率",
        "cn2",
        CN2_URL,
        f"中国债券信息网/财政部 {CN2_URL}",
        "daily",
        "%",
        "Asia/Shanghai",
        "日频；JSON workTime/twoYear，百分数，保留 4 位小数；单次请求窗口不超过 1 年。"
        + base,
    )
    result["gz_spread"] = _catalog_item(
        "gz_spread",
        "GZ 信用利差（GZ Spread，非 OAS）",
        "gz",
        GZ_URL,
        f"美联储 FEDS Notes {GZ_URL}",
        "monthly",
        "%",
        "America/New_York",
        "月频；使用 gz_spread 百分数，不使用 OAS；历史会被修订，每次全量抓取并按新 observed_at 追加。"
        + base,
    )
    result["ebp"] = _catalog_item(
        "ebp",
        "超额债券溢价（EBP）",
        "gz",
        GZ_URL,
        f"美联储 FEDS Notes {GZ_URL}",
        "monthly",
        "%",
        "America/New_York",
        "月频；百分数；历史会被修订，每次全量抓取并按新 observed_at 追加。" + base,
    )
    result["est_prob"] = _catalog_item(
        "est_prob",
        "估计衰退概率（est_prob）",
        "gz",
        GZ_URL,
        f"美联储 FEDS Notes {GZ_URL}",
        "monthly",
        "ratio",
        "America/New_York",
        "月频；源值比例，不擅自换算为百分数；历史会被修订，按版本追加。" + base,
    )
    result["sofr"] = _catalog_item(
        "sofr",
        "担保隔夜融资利率（SOFR）",
        "sofr",
        SOFR_URL,
        f"纽约联储 {SOFR_URL}",
        "daily",
        "%",
        "America/New_York",
        "日频；percentRate 以百分数计；revisionIndicator 表示源修订，值变化按版本追加。" + base,
    )
    result["sofr_volume"] = _catalog_item(
        "sofr_volume",
        "SOFR 成交量",
        "sofr",
        SOFR_URL,
        f"纽约联储 {SOFR_URL}",
        "daily",
        "USD billions",
        "America/New_York",
        "日频；volumeInBillions 单位为十亿美元；缺失不补。" + base,
    )
    liquidity_url_note = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=WALCL,WDTGAL,WRBWFRBL"
    for code, display in (
        ("walcl", "美联储总资产（WALCL）"),
        ("wdtgal", "美联储财政部账户余额（WDTGAL）"),
        ("wrbwfrbl", "美联储负债项（WRBWFRBL）"),
    ):
        result[code] = _catalog_item(
            code,
            display,
            "liquidity",
            liquidity_url_note,
            f"FRED {liquidity_url_note}",
            "weekly",
            "USD millions",
            "America/New_York",
            "周频；仅 WALCL/WDTGAL/WRBWFRBL，仅保留周三日期，单位百万美元；不使用受保护 ICE 数据。"
            + base,
        )

    derived_meta = {
        "us_10y_2y_spread": ("美债 10Y−2Y 利差", "pp"),
        "cn_10y_2y_spread": ("中债 10Y−2Y 利差", "pp"),
        "cn_us_10y_spread": ("中债 10Y−美债 10Y 利差", "pp"),
        "cn_aaa_3y_spread_bp": ("中债 AAA 3Y−国债 3Y 信用利差", "bp"),
        "us_10y_breakeven": ("美债 10Y 盈亏平衡通胀率（10Y 名义−实际）", "pp"),
    }
    for code, left, right, multiplier, unit in DERIVED_SPREADS:
        display, _ = derived_meta[code]
        result[code] = _catalog_item(
            code,
            display,
            "derived",
            None,
            "由 ads.macro_history 同日原始观测推导",
            "derived",
            unit,
            "UTC",
            f"由 {left} 与 {right} 同一交易日观测推导，乘以 {multiplier:g}；observed_at 取参与计算版本的最大值；"
            "不跨日填充、不把后来的修订回填到更早时间；published_at 为 NULL。",
            is_derived=True,
        )
    return result


def upsert_catalog(conn: Any) -> int:
    entries = list(catalog_entries().values())
    sql = """
        INSERT INTO public.bp_macro_catalog
            (series_code, display_name, source, source_url, provenance,
             frequency, unit, timezone, conventions, is_derived)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (series_code) DO UPDATE SET
            display_name = EXCLUDED.display_name,
            source = EXCLUDED.source,
            source_url = EXCLUDED.source_url,
            provenance = EXCLUDED.provenance,
            frequency = EXCLUDED.frequency,
            unit = EXCLUDED.unit,
            timezone = EXCLUDED.timezone,
            conventions = EXCLUDED.conventions,
            is_derived = EXCLUDED.is_derived,
            updated_at = clock_timestamp()
    """
    with conn.cursor() as cur:
        for entry in entries:
            cur.execute(
                sql,
                (
                    entry["series_code"],
                    entry["display_name"],
                    entry["source"],
                    entry["source_url"],
                    entry["provenance"],
                    entry["frequency"],
                    entry["unit"],
                    entry["timezone"],
                    entry["conventions"],
                    entry["is_derived"],
                ),
            )
    return len(entries)


def write_observations(conn: Any, rows: Sequence[Mapping[str, Any]]) -> int:
    """写入观测；不提交事务。触发器会抑制相邻同值版本。"""
    normalized = normalize_observations(rows)
    if not normalized:
        return 0
    sql = """
        INSERT INTO public.bp_macro_observation
            (series_code, trade_date, value, unit, source, published_at)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING 1
    """
    inserted = 0
    with conn.cursor() as cur:
        for row in normalized:
            value = Decimal(str(row["value"]))
            cur.execute(
                sql,
                (
                    row["series_code"],
                    row["trade_date"],
                    value,
                    row["unit"],
                    row["source"],
                    row.get("published_at"),
                ),
            )
            if cur.fetchone() is not None:
                inserted += 1
    return inserted


def is_allowed_database(name: Optional[str]) -> bool:
    """--apply 仅允许 bp_next、bp_next_*、bp_test。"""
    if not name:
        return False
    return re.fullmatch(r"(?:bp_next(?:_[A-Za-z0-9_]*)?|bp_test)", str(name)) is not None


def verify_apply_target(conn: Any) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
    database_name = row[0] if row else None
    if not is_allowed_database(database_name):
        raise DatabaseGuardError("数据库目标不在允许范围")


def _checkpointable(source: str, range_start: Optional[date]) -> bool:
    return source != "gz" and range_start is not None


def load_checkpoints(
    conn: Any,
    source: str,
    range_start: date,
    range_end: date,
) -> dict[tuple[date, date], str]:
    sql = """
        SELECT chunk_start, chunk_end, status
          FROM public.bp_macro_ingest_checkpoint
         WHERE source = %s AND range_start = %s AND range_end = %s
    """
    with conn.cursor() as cur:
        cur.execute(sql, (source, range_start, range_end))
        return {(row[0], row[1]): row[2] for row in cur.fetchall()}


def save_checkpoint(
    conn: Any,
    source: str,
    range_start: date,
    range_end: date,
    chunk_start: date,
    chunk_end: date,
    status: str,
    rows_written: int,
    error_code: Optional[str] = None,
) -> None:
    sql = """
        INSERT INTO public.bp_macro_ingest_checkpoint
            (source, range_start, range_end, chunk_start, chunk_end,
             status, rows_written, error_code)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (source, range_start, range_end, chunk_start, chunk_end)
        DO UPDATE SET
            status = EXCLUDED.status,
            rows_written = EXCLUDED.rows_written,
            error_code = EXCLUDED.error_code,
            updated_at = clock_timestamp()
    """
    with conn.cursor() as cur:
        cur.execute(
            sql,
            (
                source,
                range_start,
                range_end,
                chunk_start,
                chunk_end,
                status,
                int(rows_written),
                error_code,
            ),
        )


# ---------------------------------------------------------------------------
# 区间解析与主同步流程
# ---------------------------------------------------------------------------
def resolve_source_range(
    source: str,
    start: Optional[date],
    end: Optional[date],
    *,
    today: Optional[date] = None,
    tail_days: int = DEFAULT_TAIL_DAYS,
) -> tuple[Optional[date], Optional[date]]:
    """默认日更为最近短窗口；GZ 月度历史默认拉全量。"""
    current = today or datetime.now(timezone.utc).date()
    if start is not None and end is not None:
        if start > end:
            raise ConfigError("start 不能晚于 end")
        return start, end
    if source == "gz":
        if start is not None:
            if start > current:
                raise ConfigError("start 晚于今天")
            return start, end or current
        if end is not None:
            return None, end
        return None, current

    if start is not None:
        if start > current:
            raise ConfigError("start 晚于今天")
        return start, end or current
    if end is not None:
        return end - timedelta(days=max(0, tail_days)), end
    return current - timedelta(days=max(0, tail_days)), current


def _connect_default() -> Any:
    import psycopg  # noqa: PLC0415

    # 使用 libpq 环境变量 PGHOST/PGPORT/PGUSER/PGDATABASE/PGPASSWORD 默认值。
    return psycopg.connect()


def _close_connection(conn: Any) -> None:
    close = getattr(conn, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def run_sync(
    sources: Sequence[str],
    start: Optional[date] = None,
    end: Optional[date] = None,
    *,
    apply: bool = False,
    client: Optional[HttpClient] = None,
    today: Optional[date] = None,
    conn: Optional[Any] = None,
    connect_factory: Optional[Callable[[], Any]] = None,
) -> dict[str, Any]:
    """执行多源采集；--apply 时先校验数据库目标，再按块写入并落检查点。"""
    ordered_sources = list(dict.fromkeys(str(source).strip() for source in sources if str(source).strip()))
    if not ordered_sources:
        raise ConfigError("未指定数据源")
    unknown = [source for source in ordered_sources if source not in SOURCE_NAMES]
    if unknown:
        raise ConfigError("未知数据源")

    summary: dict[str, Any] = {
        "ok": False,
        "applied": False,
        "dry_run": not apply,
        "sources": {},
        "errors": [],
    }

    owned_connection = False
    if apply and conn is None:
        try:
            conn = (connect_factory or _connect_default)()
            owned_connection = True
        except Exception as exc:  # noqa: BLE001
            summary["errors"].append(_safe_error_payload(exc))
            return summary

    if apply:
        try:
            verify_apply_target(conn)
            upsert_catalog(conn)
            conn.commit()
            summary["applied"] = True
        except Exception as exc:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:
                pass
            summary["errors"].append(_safe_error_payload(exc))
            if owned_connection:
                _close_connection(conn)
            return summary

    shared_client = _get_client(client)
    try:
        for source in ordered_sources:
            range_start, range_end = resolve_source_range(
                source, start, end, today=today
            )
            chunks = plan_chunks(source, range_start, range_end)
            checkpoint_enabled = bool(
                apply and conn is not None and _checkpointable(source, range_start)
            )
            existing: dict[tuple[date, date], str] = {}
            if checkpoint_enabled:
                try:
                    existing = load_checkpoints(conn, source, range_start, range_end)  # type: ignore[arg-type]
                except Exception as exc:  # noqa: BLE001
                    error = _safe_error_payload(
                        exc,
                        source=source,
                        chunk_start=range_start,
                        chunk_end=range_end,
                    )
                    summary["errors"].append(error)
                    summary["sources"][source] = {
                        "status": "error",
                        "range_start": range_start.isoformat() if range_start else None,
                        "range_end": range_end.isoformat() if range_end else None,
                        "chunks": len(chunks),
                        "skipped_chunks": 0,
                        "rows_fetched": 0,
                        "rows_written": 0,
                    }
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    continue

            fetched = 0
            written = 0
            skipped = 0
            had_error = False

            for chunk_start, chunk_end in chunks:
                if (
                    checkpoint_enabled
                    and chunk_start is not None
                    and chunk_end is not None
                    and existing.get((chunk_start, chunk_end)) == "done"
                ):
                    skipped += 1
                    continue

                try:
                    rows = fetch_source_window(
                        source, chunk_start, chunk_end, client=shared_client
                    )
                    if not rows and source != "gz":
                        raise EmptyDataError("数据源返回空分块", source=source)
                    fetched += len(rows)
                    if apply:
                        inserted = write_observations(conn, rows)
                        written += inserted
                        if (
                            checkpoint_enabled
                            and chunk_start is not None
                            and chunk_end is not None
                            and range_start is not None
                            and range_end is not None
                        ):
                            save_checkpoint(
                                conn,
                                source,
                                range_start,
                                range_end,
                                chunk_start,
                                chunk_end,
                                "done",
                                inserted,
                            )
                        conn.commit()
                except Exception as exc:  # noqa: BLE001
                    had_error = True
                    summary["errors"].append(
                        _safe_error_payload(
                            exc,
                            source=source,
                            chunk_start=chunk_start,
                            chunk_end=chunk_end,
                        )
                    )
                    if apply and conn is not None:
                        try:
                            conn.rollback()
                        except Exception:
                            pass
                        if (
                            checkpoint_enabled
                            and chunk_start is not None
                            and chunk_end is not None
                            and range_start is not None
                            and range_end is not None
                        ):
                            code = (
                                exc.code
                                if isinstance(exc, MacroIngestError)
                                else type(exc).__name__
                            )
                            try:
                                save_checkpoint(
                                    conn,
                                    source,
                                    range_start,
                                    range_end,
                                    chunk_start,
                                    chunk_end,
                                    "failed",
                                    0,
                                    _finite_message(code, 80),
                                )
                                conn.commit()
                            except Exception:
                                try:
                                    conn.rollback()
                                except Exception:
                                    pass
                    # 出错后停止该源，保留检查点，下一次同区间可续跑。
                    break

            if had_error:
                status = "partial" if (fetched > 0 or written > 0 or skipped > 0) else "error"
            elif fetched == 0 and skipped > 0:
                status = "skipped"
            else:
                status = "ok"

            summary["sources"][source] = {
                "status": status,
                "range_start": range_start.isoformat() if range_start else None,
                "range_end": range_end.isoformat() if range_end else None,
                "chunks": len(chunks),
                "skipped_chunks": skipped,
                "rows_fetched": fetched,
                "rows_written": written,
            }
    finally:
        if owned_connection:
            _close_connection(conn)

    summary["ok"] = not summary["errors"]
    return summary


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse  # noqa: PLC0415

    parser = argparse.ArgumentParser(prog="sync_macro_curves", description="多源宏观曲线历史增量同步")
    parser.add_argument("--start", default=None, help="起始日 YYYY-MM-DD")
    parser.add_argument("--end", default=None, help="结束日 YYYY-MM-DD")
    parser.add_argument(
        "--sources",
        default=",".join(SOURCE_NAMES),
        help="逗号分隔：treasury,real,cn,cn2,gz,sofr,liquidity",
    )
    parser.add_argument("--apply", action="store_true", help="显式写入数据库；目标须为 bp_next/bp_next_*/bp_test")
    args = parser.parse_args(argv)

    def fail(code: str, message: str) -> int:
        print(
            json.dumps(
                {"ok": False, "applied": False, "dry_run": not args.apply,
                 "sources": {}, "errors": [{"code": code, "message": message}]},
                ensure_ascii=False,
            )
        )
        return 2

    sources = [item.strip().lower() for item in str(args.sources).split(",") if item.strip()]
    sources = list(dict.fromkeys(sources))
    if not sources:
        return fail("invalid_sources", "未指定数据源")
    invalid = [source for source in sources if source not in SOURCE_NAMES]
    if invalid:
        return fail("invalid_sources", "包含未知数据源")

    start: Optional[date] = None
    end: Optional[date] = None
    try:
        if args.start:
            start = date.fromisoformat(args.start)
        if args.end:
            end = date.fromisoformat(args.end)
    except ValueError:
        return fail("invalid_date", "日期必须为 YYYY-MM-DD")
    if start is not None and end is not None and start > end:
        return fail("invalid_range", "start 不能晚于 end")

    try:
        summary = run_sync(sources, start, end, apply=bool(args.apply))
    except MacroIngestError as exc:
        summary = {
            "ok": False,
            "applied": False,
            "dry_run": not args.apply,
            "sources": {},
            "errors": [exc.as_dict()],
        }
    except Exception as exc:  # noqa: BLE001
        summary = {
            "ok": False,
            "applied": False,
            "dry_run": not args.apply,
            "sources": {},
            "errors": [_safe_error_payload(exc)],
        }

    print(json.dumps(summary, ensure_ascii=False, default=str))
    return 0 if summary.get("ok") else 1
