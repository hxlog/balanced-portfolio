"""A 股 / ETF / LOF 日线全量归档与增量重叠下载。

约束：
- 仅使用 requests 与 psycopg.connect()（libpq PG 环境变量）；
- 东财与腾讯各自保留独立 source，不跨源拼接，不做统一尺度换算；
- EM / TX 的 hfq 约定不同，绝不混用；只支持 bfq / hfq 两种口径；
- 不做 JS eval，不绕过访问控制，不访问私有来源；
- 单主机共享 1rps，遵守 Retry-After，持续 403/429 立即停止；
- 本地缓存原子写入 gzip ODS（含 observation time 与 SHA256），不删除旧观测。
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import urlsplit

ALLOWED_KINDS = ("stock", "etf")
ALLOWED_ADJUST = ("bfq", "hfq")
ALLOWED_PROVIDERS = ("em", "tx")
ALLOWED_MARKETS = ("SH", "SZ", "BJ")

DEFAULT_START = date(1990, 1, 1)
DEFAULT_END = date(2026, 12, 25)

EM_KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
TENCENT_KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"

EM_FQT = {"bfq": "0", "hfq": "2"}
TENCENT_KIND = {"bfq": "", "hfq": "hfq"}
TENCENT_DAY_KEY = {"bfq": "day", "hfq": "hfqday"}

TENCENT_MAX_COUNT = 640
TENCENT_WINDOW_YEARS = 2
TENCENT_EMPTY_STOP_WINDOWS = 3
TENCENT_MAX_PAGES = 128
OVERLAP_DAYS = 14
QUOTE_BATCH_ROWS = 1000

EM_FIELDS1 = "f1,f2,f3,f4,f5,f6,f7,f8"
EM_FIELDS2 = "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"

SOURCE_BY_KIND_PROVIDER = {
    ("stock", "em"): "em_kline",
    ("stock", "tx"): "tencent_kline",
    ("etf", "em"): "em_etf_kline",
    ("etf", "tx"): "tencent_etf_kline",
}
PROVIDER_BY_SOURCE = {v: k[1] for k, v in SOURCE_BY_KIND_PROVIDER.items()}

QUOTE_TABLE = {
    "stock": ("public.bp_stock_quote_daily", "symbol"),
    "etf": ("public.bp_etf_quote_daily", "etf_code"),
}
MASTER_TABLE = {
    "stock": ("bp_stock_master", "stock_code"),
    "etf": ("bp_etf_master", "etf_code"),
}

ODS_FORMAT = "bp_cn_price_ods_v1"
CACHE_MANIFEST_VERSION = 1

HTTP_CONNECT_TIMEOUT = 5.0
HTTP_READ_TIMEOUT = 20.0
MAX_TRANSIENT_RETRIES = 2
MAX_429_RETRIES = 1
MAX_RETRY_AFTER_SECONDS = 120.0
USER_AGENT = "bp-next-cn-price-archive/1.0"

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DECIMAL_EPS = Decimal("0.000001")


class ArchiveError(RuntimeError):
    """归档基础错误。"""


class ProviderError(ArchiveError):
    """行情提供方错误。"""


class ProviderUnavailable(ProviderError):
    """提供方暂时不可用或超过重试上限。"""


class ParseError(ProviderError):
    """响应为 HTML/WAF/非法 JSON，不得写入。"""


class HostBlockedError(ProviderError):
    """主机持续 403/429，必须立即停止。"""


class CacheError(ArchiveError):
    """本地缓存损坏或不完整。"""


class DatabaseGuardError(ArchiveError):
    """数据库写入保护条件不满足。"""


def source_for(kind: str, provider: str) -> str:
    if kind not in ALLOWED_KINDS:
        raise ValueError(f"非法 kind: {kind!r}")
    if provider not in ALLOWED_PROVIDERS:
        raise ValueError(f"非法 provider: {provider!r}")
    return SOURCE_BY_KIND_PROVIDER[(kind, provider)]


def provider_for_source(source: str) -> str:
    return PROVIDER_BY_SOURCE.get(source, "")


def parse_iso_date(value: str) -> date:
    text = str(value).strip()
    if not _DATE_RE.fullmatch(text):
        raise ValueError(f"非法日期: {value!r}，需 YYYY-MM-DD")
    return date.fromisoformat(text)


def _coerce_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()[:10]
    return parse_iso_date(text)


def _iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _parse_iso_datetime(value: str) -> datetime:
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_decimal(
    value: Any,
    *,
    field_name: str = "value",
    required: bool = False,
    positive: bool = False,
    nonnegative: bool = False,
) -> Decimal | None:
    if value is None:
        if required:
            raise ValueError(f"{field_name} 缺失")
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} 布尔值非法")
    text = str(value).strip()
    if text.lower() in ("", "-", "--", "null", "none", "nan"):
        if required:
            raise ValueError(f"{field_name} 缺失")
        return None
    try:
        number = Decimal(text)
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field_name} 非数字: {text!r}") from None
    if not number.is_finite():
        raise ValueError(f"{field_name} 非有限数")
    if positive and number <= 0:
        raise ValueError(f"{field_name} 必须为正")
    if nonnegative and number < 0:
        raise ValueError(f"{field_name} 不得为负")
    return number


def _parse_hands_to_shares(value: Any, *, field_name: str = "volume") -> int:
    hands = parse_decimal(value, field_name=field_name, required=True, nonnegative=True)
    assert hands is not None
    shares = hands * Decimal(100)
    if shares != shares.to_integral_value():
        raise ValueError(f"{field_name} 换算股数非整数: {value!r}")
    return int(shares)


def _validate_ohlc(open_p: Decimal, high: Decimal, low: Decimal, close: Decimal) -> None:
    for name, value in (("open", open_p), ("high", high), ("low", low), ("close", close)):
        if value is None or value <= 0:
            raise ValueError(f"{name} 非正价格")
    if high + _DECIMAL_EPS < low:
        raise ValueError("high < low")
    if high + _DECIMAL_EPS < max(open_p, close):
        raise ValueError("high < open/close")
    if low - _DECIMAL_EPS > min(open_p, close):
        raise ValueError("low > open/close")


def _sha256_json(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _ods_sha256(obj: Mapping[str, Any]) -> str:
    payload = {k: v for k, v in obj.items() if k != "sha256"}
    return _sha256_json(payload)


@dataclass(frozen=True)
class Candle:
    trade_date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int | None = None
    amount: Decimal | None = None
    pct_change: Decimal | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "trade_date": self.trade_date.isoformat(),
            "open": str(self.open),
            "high": str(self.high),
            "low": str(self.low),
            "close": str(self.close),
            "volume": self.volume,
            "amount": None if self.amount is None else str(self.amount),
            "pct_change": None if self.pct_change is None else str(self.pct_change),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Candle":
        if not isinstance(data, Mapping):
            raise ValueError("candle 非对象")
        trade_date = parse_iso_date(str(data.get("trade_date", "")))
        open_p = parse_decimal(data.get("open"), field_name="open", required=True, positive=True)
        high = parse_decimal(data.get("high"), field_name="high", required=True, positive=True)
        low = parse_decimal(data.get("low"), field_name="low", required=True, positive=True)
        close = parse_decimal(data.get("close"), field_name="close", required=True, positive=True)
        assert open_p is not None and high is not None and low is not None and close is not None
        _validate_ohlc(open_p, high, low, close)

        raw_volume = data.get("volume")
        volume: int | None
        if raw_volume is None:
            volume = None
        else:
            if isinstance(raw_volume, bool):
                raise ValueError("volume 布尔值非法")
            volume = int(raw_volume)
            if volume < 0:
                raise ValueError("volume 不得为负")
        amount = parse_decimal(data.get("amount"), field_name="amount", nonnegative=True)
        pct_change = parse_decimal(data.get("pct_change"), field_name="pct_change")
        return cls(
            trade_date=trade_date,
            open=open_p,
            high=high,
            low=low,
            close=close,
            volume=volume,
            amount=amount,
            pct_change=pct_change,
        )


@dataclass(frozen=True)
class Instrument:
    kind: str
    code: str
    market: str
    name: str = ""
    listed_at: date | None = None

    @property
    def listing_known(self) -> bool:
        return self.listed_at is not None


@dataclass
class IssueCollector:
    counts: dict[str, int] = field(default_factory=dict)
    examples: list[dict[str, Any]] = field(default_factory=list)
    max_examples: int = 12

    def add(self, code: str, detail: str, *, trade_date: date | str | None = None) -> None:
        self.counts[code] = self.counts.get(code, 0) + 1
        if len(self.examples) < self.max_examples:
            example: dict[str, Any] = {"code": code, "detail": str(detail)[:300]}
            if trade_date is not None:
                example["trade_date"] = trade_date.isoformat() if isinstance(trade_date, date) else str(trade_date)
            self.examples.append(example)

    def merge(self, other: "IssueCollector") -> None:
        for code, count in other.counts.items():
            self.counts[code] = self.counts.get(code, 0) + int(count)
        for example in other.examples:
            if len(self.examples) >= self.max_examples:
                break
            if example not in self.examples:
                self.examples.append(dict(example))

    def total(self) -> int:
        return sum(int(v) for v in self.counts.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "counts": dict(sorted(self.counts.items())),
            "examples": list(self.examples[: self.max_examples]),
        }

    @classmethod
    def from_dict(cls, data: Any) -> "IssueCollector":
        collector = cls()
        if not isinstance(data, dict):
            return collector
        counts = data.get("counts")
        if isinstance(counts, dict):
            for key, value in counts.items():
                try:
                    collector.counts[str(key)] = int(value)
                except (TypeError, ValueError):
                    continue
        examples = data.get("examples")
        if isinstance(examples, list):
            for item in examples:
                if isinstance(item, dict) and len(collector.examples) < collector.max_examples:
                    collector.examples.append(dict(item))
        return collector


@dataclass(frozen=True)
class JsonResponse:
    url: str
    status_code: int
    payload: Any
    raw_text: str
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class ProviderFetch:
    provider: str
    source: str
    bars: list[Candle]
    issues: IssueCollector
    raw_bodies: list[str]
    requests: list[dict[str, Any]]
    pages: int
    reached_lower_bound: bool
    stopped_by_empty: bool

    @property
    def backfill_complete(self) -> bool:
        return bool(self.reached_lower_bound or self.stopped_by_empty)


@dataclass
class InstrumentResult:
    kind: str
    code: str
    market: str
    name: str
    source: str
    provider: str
    adjust: str
    mode: str
    status: str
    requested_start: date
    requested_end: date
    bars: list[Candle] = field(default_factory=list)
    observed_start: date | None = None
    observed_end: date | None = None
    archive_start: date | None = None
    archive_end: date | None = None
    fetched_rows: int = 0
    valid_rows: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    issues: IssueCollector = field(default_factory=IssueCollector)
    listing_known: bool = False
    listing_unknown: bool = False
    listing_note: str | None = None
    needs_full: bool = False
    backfill_done: bool = False
    observed_at: str | None = None
    sha256: str | None = None
    cache_path: str | None = None
    should_write: bool = False
    up_to_date: bool = False
    error: str | None = None


@dataclass
class CacheManifest:
    kind: str
    code: str
    source: str
    adjust: str
    provider: str
    status: str = "ok"
    earliest_date: str | None = None
    latest_date: str | None = None
    last_observation_at: str | None = None
    last_sha256: str | None = None
    observation_file: str | None = None
    last_rows: list[dict[str, Any]] = field(default_factory=list)
    backfill_done: bool = False
    cursor_date: str | None = None
    listing_known: bool = False
    listing_unknown: bool = False
    listing_note: str | None = None
    validation_issues: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": CACHE_MANIFEST_VERSION,
            "kind": self.kind,
            "code": self.code,
            "source": self.source,
            "adjust": self.adjust,
            "provider": self.provider,
            "status": self.status,
            "earliest_date": self.earliest_date,
            "latest_date": self.latest_date,
            "last_observation_at": self.last_observation_at,
            "last_sha256": self.last_sha256,
            "observation_file": self.observation_file,
            "last_rows": self.last_rows,
            "backfill_done": self.backfill_done,
            "cursor_date": self.cursor_date,
            "listing_known": self.listing_known,
            "listing_unknown": self.listing_unknown,
            "listing_note": self.listing_note,
            "validation_issues": self.validation_issues,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CacheManifest":
        if not isinstance(data, Mapping):
            raise CacheError("manifest 非对象")
        required = ("kind", "code", "source", "adjust")
        for key in required:
            if not data.get(key):
                raise CacheError(f"manifest 缺少 {key}")
        source = str(data["source"])
        last_rows = data.get("last_rows") or []
        if not isinstance(last_rows, list):
            raise CacheError("manifest.last_rows 非列表")
        validation_issues = data.get("validation_issues") or {}
        if not isinstance(validation_issues, dict):
            raise CacheError("manifest.validation_issues 非对象")
        return cls(
            kind=str(data["kind"]),
            code=str(data["code"]),
            source=source,
            adjust=str(data["adjust"]),
            provider=str(data.get("provider") or provider_for_source(source)),
            status=str(data.get("status") or "ok"),
            earliest_date=str(data["earliest_date"]) if data.get("earliest_date") else None,
            latest_date=str(data["latest_date"]) if data.get("latest_date") else None,
            last_observation_at=str(data["last_observation_at"]) if data.get("last_observation_at") else None,
            last_sha256=str(data["last_sha256"]) if data.get("last_sha256") else None,
            observation_file=str(data["observation_file"]) if data.get("observation_file") else None,
            last_rows=[dict(x) for x in last_rows if isinstance(x, dict)],
            backfill_done=bool(data.get("backfill_done", False)),
            cursor_date=str(data["cursor_date"]) if data.get("cursor_date") else None,
            listing_known=bool(data.get("listing_known", False)),
            listing_unknown=bool(data.get("listing_unknown", False)),
            listing_note=str(data["listing_note"]) if data.get("listing_note") else None,
            validation_issues=dict(validation_issues),
        )


# ---------------------------------------------------------------------------
# 代码、交易所、URL 参数
# ---------------------------------------------------------------------------
def normalize_code(raw: Any) -> tuple[str, str | None]:
    text = str(raw or "").strip().lower()
    if text.startswith(("sh", "sz", "bj")) and len(text) == 8:
        prefix, text = text[:2], text[2:]
        prefix_market = {"sh": "SH", "sz": "SZ", "bj": "BJ"}[prefix]
    else:
        prefix_market = None
    if not re.fullmatch(r"\d{6}", text):
        raise ValueError(f"非法六位代码: {raw!r}")
    return text, prefix_market


def infer_market(code: str) -> str:
    code, _ = normalize_code(code)
    if code.startswith("920"):
        return "BJ"
    head = code[0]
    if head in ("5", "6"):
        return "SH"
    if head in ("0", "1", "3"):
        return "SZ"
    raise ValueError(f"无法按显式规则识别交易所: {code!r}（SH 5/6，SZ 0/1/3，BJ 920）")


def _normalize_market(value: Any) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip().upper()
    aliases = {"SH": "SH", "SSE": "SH", "SZ": "SZ", "SZSE": "SZ", "BJ": "BJ", "BSE": "BJ"}
    market = aliases.get(text)
    if market is None:
        raise ValueError(f"非法市场: {value!r}")
    return market


def make_instrument(
    kind: str,
    code: Any,
    *,
    market: Any = None,
    name: str = "",
    listed_at: date | None = None,
) -> Instrument:
    if kind not in ALLOWED_KINDS:
        raise ValueError(f"非法 kind: {kind!r}")
    norm, prefix_market = normalize_code(code)
    inferred = infer_market(norm)
    explicit = _normalize_market(market)
    if prefix_market is not None and prefix_market != inferred:
        raise ValueError(f"代码前缀市场与显式规则冲突: {code!r}")
    if explicit is not None and explicit != inferred:
        raise ValueError(f"market 冲突: 输入 {explicit} 与代码规则 {inferred} 不一致")
    return Instrument(kind=kind, code=norm, market=inferred, name=str(name or "").strip(), listed_at=listed_at)


def em_secid(instrument: Instrument) -> str:
    market_id = "1" if instrument.market == "SH" else "0"
    return f"{market_id}.{instrument.code}"


def tencent_symbol(instrument: Instrument) -> str:
    prefix = {"SH": "sh", "SZ": "sz", "BJ": "bj"}[instrument.market]
    return prefix + instrument.code


def em_kline_params(instrument: Instrument, adjust: str, start: date, end: date) -> dict[str, str]:
    if adjust not in ALLOWED_ADJUST:
        raise ValueError(f"非法 adjust: {adjust!r}")
    return {
        "secid": em_secid(instrument),
        "klt": "101",
        "fqt": EM_FQT[adjust],
        "beg": start.strftime("%Y%m%d"),
        "end": end.strftime("%Y%m%d"),
        "lmt": "100000",
        "fields1": EM_FIELDS1,
        "fields2": EM_FIELDS2,
    }


def tencent_kline_params(
    instrument: Instrument, adjust: str, start: date, end: date, count: int = TENCENT_MAX_COUNT
) -> dict[str, str]:
    if adjust not in ALLOWED_ADJUST:
        raise ValueError(f"非法 adjust: {adjust!r}")
    if count < 1 or count > TENCENT_MAX_COUNT:
        raise ValueError(f"腾讯 count 必须在 1..{TENCENT_MAX_COUNT}")
    param = ",".join(
        (
            tencent_symbol(instrument),
            "day",
            start.isoformat(),
            end.isoformat(),
            str(count),
            TENCENT_KIND[adjust],
        )
    )
    return {"param": param}


def _subtract_years(value: date, years: int) -> date:
    try:
        return value.replace(year=value.year - years)
    except ValueError:
        return value.replace(year=value.year - years, day=28)


# ---------------------------------------------------------------------------
# 响应解析
# ---------------------------------------------------------------------------
def _response_code(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if re.fullmatch(r"\d+(\.0+)?", text):
        if text.endswith(".0"):
            text = text[:-2]
        if text.isdigit() and len(text) < 6:
            text = text.zfill(6)
    return text


def _finalize_bars(candidates: Sequence[Candle], collector: IssueCollector) -> list[Candle]:
    counts: dict[date, int] = {}
    for candle in candidates:
        counts[candle.trade_date] = counts.get(candle.trade_date, 0) + 1
    duplicates = {d: c for d, c in counts.items() if c > 1}
    if duplicates:
        for day in sorted(duplicates):
            collector.add("duplicate", f"重复交易日 {duplicates[day]} 条，整日拒绝", trade_date=day)
    return sorted(
        [c for c in candidates if counts.get(c.trade_date, 0) == 1],
        key=lambda c: c.trade_date,
    )


def _check_date_range(
    trade_date: date,
    *,
    start: date,
    end: date,
    as_of: date,
    collector: IssueCollector,
) -> bool:
    if trade_date > as_of:
        collector.add("future_date", f"未来交易日 {trade_date} > as_of {as_of}", trade_date=trade_date)
        return False
    if trade_date > end or trade_date < start:
        collector.add("outside_range", f"交易日 {trade_date} 超出请求区间 {start}..{end}", trade_date=trade_date)
        return False
    return True


def _parse_em_row(
    item: Any,
    *,
    code: str,
    adjust: str,
    source: str,
    start: date,
    end: date,
    as_of: date,
    collector: IssueCollector,
) -> Candle | None:
    if not isinstance(item, str):
        collector.add("malformed", f"EM kline 行非字符串: {type(item).__name__}")
        return None
    parts = item.split(",")
    if len(parts) < 11:
        collector.add("malformed", f"EM kline 字段数不足: {len(parts)}")
        return None
    try:
        trade_date = parse_iso_date(parts[0].strip())
    except ValueError:
        collector.add("malformed", f"EM 日期非法: {parts[0]!r}")
        return None
    if not _check_date_range(trade_date, start=start, end=end, as_of=as_of, collector=collector):
        return None
    try:
        open_p = parse_decimal(parts[1], field_name="open", required=True, positive=True)
        close = parse_decimal(parts[2], field_name="close", required=True, positive=True)
        high = parse_decimal(parts[3], field_name="high", required=True, positive=True)
        low = parse_decimal(parts[4], field_name="low", required=True, positive=True)
        assert open_p is not None and close is not None and high is not None and low is not None
        _validate_ohlc(open_p, high, low, close)
        volume = _parse_hands_to_shares(parts[5], field_name="volume")
        amount = parse_decimal(parts[6], field_name="amount", nonnegative=True)
        pct_change = parse_decimal(parts[8], field_name="pct_change")
    except ValueError as exc:
        collector.add("malformed", f"EM kline 非法: {exc}", trade_date=trade_date)
        return None
    return Candle(
        trade_date=trade_date,
        open=open_p,
        high=high,
        low=low,
        close=close,
        volume=volume,
        amount=amount,
        pct_change=pct_change,
    )


def parse_em_payload(
    payload: Any,
    *,
    code: str,
    adjust: str,
    source: str,
    start: date,
    end: date,
    as_of: date,
) -> tuple[list[Candle], IssueCollector]:
    if adjust not in ALLOWED_ADJUST:
        raise ValueError(f"非法 adjust: {adjust!r}")
    collector = IssueCollector()
    if not isinstance(payload, dict):
        collector.add("malformed", f"EM 顶层类型异常: {type(payload).__name__}")
        return [], collector
    rc = payload.get("rc")
    if rc not in (None, 0, "0", ""):
        collector.add("api_error", f"EM rc={rc!r}")
        return [], collector
    data = payload.get("data")
    if data is None:
        collector.add("empty_data", "EM data 为 null")
        return [], collector
    if not isinstance(data, dict):
        collector.add("malformed", f"EM data 类型异常: {type(data).__name__}")
        return [], collector
    actual_code = _response_code(data.get("code"))
    if not actual_code or actual_code != code:
        collector.add("misidentified", f"EM data.code={data.get('code')!r} 与请求 {code!r} 不符")
        return [], collector
    klines = data.get("klines")
    if klines is None:
        collector.add("empty_data", "EM klines 为空")
        return [], collector
    if not isinstance(klines, list):
        collector.add("malformed", f"EM klines 类型异常: {type(klines).__name__}")
        return [], collector
    if not klines:
        collector.add("empty_data", "EM klines 列表为空")
        return [], collector
    candidates: list[Candle] = []
    for item in klines:
        candle = _parse_em_row(
            item,
            code=code,
            adjust=adjust,
            source=source,
            start=start,
            end=end,
            as_of=as_of,
            collector=collector,
        )
        if candle is not None:
            candidates.append(candle)
    return _finalize_bars(candidates, collector), collector


def _parse_tencent_row(
    row: Any,
    *,
    code: str,
    adjust: str,
    source: str,
    start: date,
    end: date,
    as_of: date,
    collector: IssueCollector,
) -> Candle | None:
    if not isinstance(row, (list, tuple)):
        collector.add("malformed", f"腾讯 kline 行非数组: {type(row).__name__}")
        return None
    if len(row) < 6:
        collector.add("malformed", f"腾讯 kline 字段数不足: {len(row)}")
        return None
    try:
        trade_date = parse_iso_date(str(row[0]).strip())
    except ValueError:
        collector.add("malformed", f"腾讯日期非法: {row[0]!r}")
        return None
    if not _check_date_range(trade_date, start=start, end=end, as_of=as_of, collector=collector):
        return None
    try:
        open_p = parse_decimal(row[1], field_name="open", required=True, positive=True)
        close = parse_decimal(row[2], field_name="close", required=True, positive=True)
        high = parse_decimal(row[3], field_name="high", required=True, positive=True)
        low = parse_decimal(row[4], field_name="low", required=True, positive=True)
        assert open_p is not None and close is not None and high is not None and low is not None
        _validate_ohlc(open_p, high, low, close)
        volume = _parse_hands_to_shares(row[5], field_name="volume")
    except ValueError as exc:
        collector.add("malformed", f"腾讯 kline 非法: {exc}", trade_date=trade_date)
        return None
    return Candle(
        trade_date=trade_date,
        open=open_p,
        high=high,
        low=low,
        close=close,
        volume=volume,
        amount=None,
        pct_change=None,
    )


def parse_tencent_payload(
    payload: Any,
    *,
    code: str,
    market: str,
    adjust: str,
    source: str,
    start: date,
    end: date,
    as_of: date,
    empty_issue: bool = True,
) -> tuple[list[Candle], IssueCollector]:
    if adjust not in ALLOWED_ADJUST:
        raise ValueError(f"非法 adjust: {adjust!r}")
    collector = IssueCollector()
    if not isinstance(payload, dict):
        collector.add("malformed", f"腾讯顶层类型异常: {type(payload).__name__}")
        return [], collector
    rc = payload.get("code")
    if rc not in (None, 0, "0", ""):
        collector.add("api_error", f"腾讯 code={rc!r} msg={payload.get('msg')!r}")
        return [], collector
    data = payload.get("data")
    if data is None:
        if empty_issue:
            collector.add("empty_data", "腾讯 data 为 null")
        return [], collector
    if not isinstance(data, dict):
        collector.add("malformed", f"腾讯 data 类型异常: {type(data).__name__}")
        return [], collector
    instrument = Instrument(kind="stock", code=code, market="SH" if market == "SH" else ("BJ" if market == "BJ" else "SZ"))
    symbol = tencent_symbol(instrument)
    expected = data.get(symbol)
    if expected is None:
        others = [k for k in data if isinstance(k, str) and re.fullmatch(r"(sh|sz|bj)\d{6}", k)]
        if others:
            collector.add("misidentified", f"腾讯返回 {others[:3]} 与请求 {symbol} 不符")
        elif empty_issue:
            collector.add("empty_data", f"腾讯缺少 {symbol}")
        return [], collector
    if not isinstance(expected, dict):
        collector.add("malformed", f"腾讯 {symbol} 类型异常: {type(expected).__name__}")
        return [], collector
    key = TENCENT_DAY_KEY[adjust]
    if key not in expected:
        if not expected:
            if empty_issue:
                collector.add("empty_data", f"腾讯 {symbol} 空对象")
            return [], collector
        collector.add("adjust_data_missing", f"腾讯缺少 {key}；禁止回退 raw.day；现有键={sorted(expected.keys())}")
        return [], collector
    rows = expected.get(key)
    if rows is None:
        if empty_issue:
            collector.add("empty_data", f"腾讯 {key} 为 null")
        return [], collector
    if not isinstance(rows, list):
        collector.add("malformed", f"腾讯 {key} 非列表")
        return [], collector
    if not rows:
        if empty_issue:
            collector.add("empty_data", f"腾讯 {key} 列表为空")
        return [], collector
    candidates: list[Candle] = []
    for row in rows:
        candle = _parse_tencent_row(
            row,
            code=code,
            adjust=adjust,
            source=source,
            start=start,
            end=end,
            as_of=as_of,
            collector=collector,
        )
        if candle is not None:
            candidates.append(candle)
    return _finalize_bars(candidates, collector), collector


# ---------------------------------------------------------------------------
# 本地原子缓存 / gzip ODS
# ---------------------------------------------------------------------------
def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class CacheStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def manifest_path(self, kind: str, code: str, source: str, adjust: str) -> Path:
        return self.root / "manifests" / kind / source / adjust / f"{code}.json"

    def load_manifest(self, kind: str, code: str, source: str, adjust: str) -> CacheManifest | None:
        path = self.manifest_path(kind, code, source, adjust)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise CacheError(f"manifest 读取失败 {path}: {exc}") from exc
        manifest = CacheManifest.from_dict(data)
        if (manifest.kind, manifest.code, manifest.source, manifest.adjust) != (kind, code, source, adjust):
            raise CacheError("manifest 键与路径不一致")
        return manifest

    def save_manifest(self, manifest: CacheManifest) -> None:
        path = self.manifest_path(manifest.kind, manifest.code, manifest.source, manifest.adjust)
        raw = json.dumps(manifest.to_dict(), ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
        _atomic_write_bytes(path, raw)

    def write_observation(
        self,
        observation: Mapping[str, Any],
        *,
        stamp: str,
        kind: str,
        code: str,
        source: str,
        adjust: str,
    ) -> tuple[str, Path, str]:
        if not re.fullmatch(r"[0-9A-Za-z_.\-]+", stamp):
            raise CacheError(f"非法 observation 时间戳: {stamp!r}")
        obj = dict(observation)
        obj.pop("sha256", None)
        sha = _ods_sha256(obj)
        obj["sha256"] = sha
        raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        gz = gzip.compress(raw, compresslevel=6, mtime=0)
        rel = "/".join(("observations", kind, source, adjust, code, f"{stamp}_{sha[:16]}.json.gz"))
        path = self.root.joinpath(*rel.split("/"))
        _atomic_write_bytes(path, gz)
        return rel, path, sha

    def load_observation(self, relative_path: str) -> dict[str, Any]:
        if not isinstance(relative_path, str) or not re.fullmatch(r"[0-9A-Za-z_.\-/]+", relative_path):
            raise CacheError("非法 observation 路径")
        parts = relative_path.split("/")
        if not parts or relative_path.startswith("/") or any(p in ("", ".", "..") for p in parts):
            raise CacheError("非法 observation 路径片段")
        path = self.root.joinpath(*parts)
        if not path.is_file():
            raise CacheError(f"observation 不存在: {relative_path}")
        try:
            raw = gzip.decompress(path.read_bytes())
            obj = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise CacheError(f"observation 解压/解析失败: {exc}") from exc
        if not isinstance(obj, dict):
            raise CacheError("observation 顶层非对象")
        if obj.get("format") != ODS_FORMAT:
            raise CacheError(f"observation format 异常: {obj.get('format')!r}")
        sha = obj.get("sha256")
        if not isinstance(sha, str) or len(sha) != 64:
            raise CacheError("observation 缺少 SHA256")
        if sha != _ods_sha256(obj):
            raise CacheError("observation SHA256 校验失败")
        raw_bodies = obj.get("raw_bodies")
        if isinstance(raw_bodies, list):
            raw_sha = obj.get("raw_sha256")
            if raw_sha is not None and raw_sha != _sha256_json(raw_bodies):
                raise CacheError("observation raw_sha256 校验失败")
        return obj

    def load_observation_bars(self, observation: Mapping[str, Any]) -> list[Candle]:
        bars_data = observation.get("bars")
        if not isinstance(bars_data, list):
            raise CacheError("observation.bars 非列表")
        bars: list[Candle] = []
        for item in bars_data:
            try:
                bars.append(Candle.from_dict(item))
            except Exception as exc:
                raise CacheError(f"observation candle 非法: {exc}") from exc
        return sorted(bars, key=lambda c: c.trade_date)


# ---------------------------------------------------------------------------
# 速率限制与 HTTP
# ---------------------------------------------------------------------------
class HostRateLimiter:
    """同一进程内按 host 共享的最小请求间隔（默认 1rps）。"""

    def __init__(
        self,
        min_interval: float = 1.0,
        *,
        clock=time.monotonic,
        sleep=time.sleep,
    ) -> None:
        self.min_interval = float(min_interval)
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next_slot: dict[str, float] = {}

    def wait(self, host: str) -> None:
        key = (host or "").lower()
        with self._lock:
            now = float(self._clock())
            next_slot = self._next_slot.get(key, 0.0)
            slot = max(now, next_slot)
            self._next_slot[key] = slot + self.min_interval
            delay = slot - now
        if delay > 0:
            self._sleep(delay)


_SHARED_HOST_RATE_LIMITER = HostRateLimiter(1.0)


def _response_text(resp: Any) -> str:
    content = getattr(resp, "content", None)
    if isinstance(content, (bytes, bytearray)):
        return content.decode("utf-8", errors="replace")
    return str(getattr(resp, "text", "") or "")


def _looks_html(text: str) -> bool:
    head = (text or "").lstrip()[:400].lower()
    if not head:
        return False
    return head.startswith("<") or "<html" in head or "<!doctype" in head


def _header_get(headers: Mapping[str, Any] | None, name: str) -> Any:
    if not headers:
        return None
    lower = name.lower()
    for key, value in headers.items():
        if str(key).lower() == lower:
            return value
    return None


def parse_retry_after(value: Any, *, now: datetime | None = None) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
        return max(0.0, seconds)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return max(0.0, (dt.astimezone(timezone.utc) - current.astimezone(timezone.utc)).total_seconds())


class HttpClient:
    def __init__(
        self,
        *,
        limiter: HostRateLimiter | None = None,
        session: Any = None,
        timeout: tuple[float, float] = (HTTP_CONNECT_TIMEOUT, HTTP_READ_TIMEOUT),
        user_agent: str = USER_AGENT,
    ) -> None:
        self._requests = None
        if session is None:
            try:
                import requests as _requests
            except ImportError as exc:
                raise ArchiveError("需要 requests 库执行网络请求") from exc
            self._requests = _requests
            session = _requests.Session()
        else:
            try:
                import requests as _requests
            except ImportError:
                self._requests = None
            else:
                self._requests = _requests
        self.session = session
        headers = getattr(session, "headers", None)
        if hasattr(headers, "update"):
            headers.update({"User-Agent": user_agent, "Accept": "application/json,text/plain,*/*"})
        self.limiter = limiter or _SHARED_HOST_RATE_LIMITER
        self.timeout = timeout
        self.blocked_hosts: set[str] = set()
        self._block_429: dict[str, int] = {}

    def _mark_blocked(self, host: str) -> None:
        self.blocked_hosts.add(host)
        self._block_429.pop(host, None)

    def _is_network_error(self, exc: Exception) -> bool:
        if self._requests is not None and isinstance(exc, self._requests.RequestException):
            return True
        return isinstance(exc, (TimeoutError, OSError))

    def get_json(self, url: str, *, params: Mapping[str, Any] | None = None, source: str = "http") -> JsonResponse:
        host = (urlsplit(url).hostname or "").lower()
        if host in self.blocked_hosts:
            raise HostBlockedError(f"{host} 已标记为封禁，停止请求")
        transient_attempt = 0
        while True:
            self.limiter.wait(host)
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)
            except Exception as exc:
                if self._is_network_error(exc) and transient_attempt < MAX_TRANSIENT_RETRIES:
                    transient_attempt += 1
                    time.sleep(min(2.0 * transient_attempt, 10.0))
                    continue
                raise ProviderUnavailable(f"{source}: 网络错误 {type(exc).__name__}") from exc
            status = int(getattr(resp, "status_code", 0))
            headers = getattr(resp, "headers", {}) or {}
            if status == 200:
                text = _response_text(resp)
                if _looks_html(text):
                    raise ParseError(source, "WAF/HTML 响应（非 JSON）")
                try:
                    payload = json.loads(text)
                except Exception as exc:
                    raise ParseError(source, f"JSON 解析失败: {type(exc).__name__}") from exc
                if not isinstance(payload, dict):
                    raise ParseError(source, f"JSON 顶层类型异常: {type(payload).__name__}")
                self._block_429[host] = 0
                final_url = str(getattr(resp, "url", url))
                return JsonResponse(
                    url=final_url,
                    status_code=status,
                    payload=payload,
                    raw_text=text,
                    headers={str(k): str(v) for k, v in dict(headers).items()},
                )
            if status == 403:
                self._mark_blocked(host)
                raise HostBlockedError(f"{source}: {host} 返回 HTTP 403，停止该主机请求")
            if status == 429:
                count = self._block_429.get(host, 0) + 1
                self._block_429[host] = count
                if count > MAX_429_RETRIES:
                    self._mark_blocked(host)
                    raise HostBlockedError(f"{source}: {host} 持续 HTTP 429，停止该主机请求")
                wait_s = parse_retry_after(_header_get(headers, "Retry-After"))
                if wait_s is None:
                    wait_s = 5.0
                if wait_s > MAX_RETRY_AFTER_SECONDS:
                    self._mark_blocked(host)
                    raise HostBlockedError(
                        f"{source}: {host} Retry-After={wait_s:.0f}s 超过上限 {MAX_RETRY_AFTER_SECONDS:.0f}s，停止"
                    )
                time.sleep(wait_s)
                continue
            if status in (408, 500, 502, 503, 504):
                if transient_attempt >= MAX_TRANSIENT_RETRIES:
                    raise ProviderUnavailable(f"{source}: HTTP {status} 重试耗尽")
                transient_attempt += 1
                wait_s = parse_retry_after(_header_get(headers, "Retry-After"))
                if wait_s is None:
                    wait_s = min(2.0 * transient_attempt, 10.0)
                if wait_s > MAX_RETRY_AFTER_SECONDS:
                    raise ProviderUnavailable(f"{source}: HTTP {status} Retry-After 过长")
                time.sleep(wait_s)
                continue
            raise ProviderUnavailable(f"{source}: HTTP {status}")


# ---------------------------------------------------------------------------
# 提供方抓取
# ---------------------------------------------------------------------------
def fetch_em(
    http: Any,
    instrument: Instrument,
    adjust: str,
    start: date,
    end: date,
    *,
    as_of: date,
    source: str | None = None,
) -> ProviderFetch:
    src = source or source_for(instrument.kind, "em")
    params = em_kline_params(instrument, adjust, start, end)
    resp = http.get_json(EM_KLINE_URL, params=params, source=src)
    bars, issues = parse_em_payload(
        resp.payload,
        code=instrument.code,
        adjust=adjust,
        source=src,
        start=start,
        end=end,
        as_of=as_of,
    )
    if not bars and not issues.counts:
        issues.add("empty_data", f"{src}: EM 未返回日线")
    return ProviderFetch(
        provider="em",
        source=src,
        bars=bars,
        issues=issues,
        raw_bodies=[str(resp.raw_text)],
        requests=[{"url": str(resp.url), "params": dict(params)}],
        pages=1,
        reached_lower_bound=True,
        stopped_by_empty=False,
    )


def fetch_tencent(
    http: Any,
    instrument: Instrument,
    adjust: str,
    start: date,
    end: date,
    *,
    as_of: date,
    full: bool,
    source: str | None = None,
) -> ProviderFetch:
    src = source or source_for(instrument.kind, "tx")
    collector = IssueCollector()
    raw_bodies: list[str] = []
    requests_meta: list[dict[str, Any]] = []
    all_bars: list[Candle] = []

    lower_bound = start
    if full and instrument.listed_at is not None:
        lower_bound = max(start, instrument.listed_at - timedelta(days=7))

    if end < lower_bound:
        collector.add("empty_data", f"{src}: 请求区间为空")
        return ProviderFetch("tx", src, [], collector, [], [], 0, False, False)

    cursor_end = end
    floor_override: date | None = None
    empty_streak = 0
    data_seen = False
    pages = 0
    reached_lower_bound = False
    stopped_by_empty = False

    while cursor_end >= lower_bound and pages < TENCENT_MAX_PAGES:
        if floor_override is not None:
            window_start = max(lower_bound, floor_override)
            floor_override = None
        else:
            window_start = _subtract_years(cursor_end, TENCENT_WINDOW_YEARS)
            if window_start < lower_bound:
                window_start = lower_bound
        if window_start > cursor_end:
            window_start = cursor_end

        params = tencent_kline_params(instrument, adjust, window_start, cursor_end, TENCENT_MAX_COUNT)
        resp = http.get_json(TENCENT_KLINE_URL, params=params, source=src)
        raw_bodies.append(str(resp.raw_text))
        requests_meta.append({"url": str(resp.url), "params": dict(params)})
        pages += 1

        page_bars, page_issues = parse_tencent_payload(
            resp.payload,
            code=instrument.code,
            market=instrument.market,
            adjust=adjust,
            source=src,
            start=window_start,
            end=cursor_end,
            as_of=as_of,
            empty_issue=False,
        )
        collector.merge(page_issues)

        if page_bars:
            all_bars.extend(page_bars)
            data_seen = True
            empty_streak = 0
            earliest = min(b.trade_date for b in page_bars)
            if len(page_bars) >= TENCENT_MAX_COUNT and earliest > window_start:
                cursor_end = earliest - timedelta(days=1)
                floor_override = window_start
                continue
            if window_start <= lower_bound:
                reached_lower_bound = True
                break
            cursor_end = window_start - timedelta(days=1)
        else:
            if window_start <= lower_bound:
                reached_lower_bound = True
                break
            if full and data_seen:
                empty_streak += 1
                if empty_streak >= TENCENT_EMPTY_STOP_WINDOWS:
                    stopped_by_empty = True
                    break
            cursor_end = window_start - timedelta(days=1)

    if not reached_lower_bound and not stopped_by_empty and cursor_end < lower_bound:
        reached_lower_bound = True
    if pages >= TENCENT_MAX_PAGES and cursor_end >= lower_bound and not reached_lower_bound:
        collector.add("pagination_limit", f"{src}: 达到分页上限 {TENCENT_MAX_PAGES}")

    all_bars = _finalize_bars(all_bars, collector)
    if not all_bars and not any(
        key in collector.counts
        for key in ("misidentified", "adjust_data_missing", "malformed", "api_error")
    ):
        collector.add("empty_data", f"{src}: 腾讯未返回 {adjust} 日线")

    return ProviderFetch(
        provider="tx",
        source=src,
        bars=all_bars,
        issues=collector,
        raw_bodies=raw_bodies,
        requests=requests_meta,
        pages=pages,
        reached_lower_bound=reached_lower_bound,
        stopped_by_empty=stopped_by_empty,
    )


# ---------------------------------------------------------------------------
# 重叠校验 / 锚点 / 缓存持久化
# ---------------------------------------------------------------------------
def last_rows_from_bars(bars: Sequence[Candle], limit: int = 20) -> list[dict[str, Any]]:
    ordered = sorted(bars, key=lambda c: c.trade_date)
    return [c.to_dict() for c in ordered[-limit:]]


def merge_last_rows(old_rows: Sequence[Mapping[str, Any]], new_bars: Sequence[Candle], limit: int = 20) -> list[dict[str, Any]]:
    by_date: dict[str, dict[str, Any]] = {}
    for row in old_rows:
        if isinstance(row, Mapping) and row.get("trade_date"):
            by_date[str(row["trade_date"])] = dict(row)
    for candle in new_bars:
        by_date[candle.trade_date.isoformat()] = candle.to_dict()
    return [by_date[day] for day in sorted(by_date)[-limit:]]


def _candle_matches_row(candle: Candle, row: Mapping[str, Any]) -> bool:
    try:
        if str(row.get("trade_date")) != candle.trade_date.isoformat():
            return False
        for name in ("open", "high", "low", "close"):
            if Decimal(str(row.get(name))) != getattr(candle, name):
                return False
        raw_volume = row.get("volume")
        if candle.volume is None:
            if raw_volume is not None:
                return False
        else:
            if raw_volume is None or int(raw_volume) != candle.volume:
                return False
        for name in ("amount", "pct_change"):
            raw = row.get(name)
            current = getattr(candle, name)
            if raw is None or current is None:
                if not (raw is None and current is None):
                    return False
            elif Decimal(str(raw)) != current:
                return False
        return True
    except (TypeError, ValueError, InvalidOperation):
        return False


def verify_overlap(old_rows: Sequence[Mapping[str, Any]], bars: Sequence[Candle], collector: IssueCollector) -> bool:
    old_map = {
        str(row["trade_date"]): row
        for row in old_rows
        if isinstance(row, Mapping) and row.get("trade_date")
    }
    if not old_map:
        collector.add("stale_alignment", "缺少已存重叠基准，无法增量对齐")
        return False
    new_map = {c.trade_date.isoformat(): c for c in bars}
    old_latest = max(old_map)
    if old_latest not in new_map:
        collector.add("stale_alignment", f"增量响应未覆盖已存最新交易日 {old_latest}", trade_date=old_latest)
        return False
    common = sorted(set(old_map) & set(new_map))
    if not common:
        collector.add("stale_alignment", "增量响应与已存数据无重叠日期")
        return False
    for day in common:
        if not _candle_matches_row(new_map[day], old_map[day]):
            collector.add("stale_alignment", f"重叠区间数值不一致（{day}）", trade_date=day)
            return False
    return True


def _listing_check(
    instrument: Instrument,
    bars: Sequence[Candle],
    fetch_start: date,
    fetch: ProviderFetch,
) -> tuple[bool, str | None]:
    notes: list[str] = []
    unknown = instrument.listed_at is None
    first = min((b.trade_date for b in bars), default=None)
    if unknown:
        notes.append("未提供上市日期，历史起点完整性未知")
    elif first is not None:
        if fetch_start <= instrument.listed_at and first > instrument.listed_at + timedelta(days=45):
            notes.append(f"首条观测 {first} 晚于上市日 {instrument.listed_at} 超过45天")
        if first < instrument.listed_at - timedelta(days=7):
            notes.append(f"首条观测 {first} 早于上市日 {instrument.listed_at}")
    if fetch.stopped_by_empty:
        notes.append("分页因连续空窗口停止，起点未独立验证" if unknown else "分页因连续空窗口停止")
    return unknown, ("；".join(notes) if notes else None)


class ArchiveRunner:
    def __init__(
        self,
        cache_dir: str | Path,
        *,
        http: Any = None,
        as_of: date | None = None,
        now_fn= _utc_now,
        provider: str = "auto",
    ) -> None:
        self.store = CacheStore(cache_dir)
        self._http = http
        self.as_of = as_of or date.today()
        self.now_fn = now_fn
        self.provider = provider

    def _get_http(self) -> Any:
        if self._http is None:
            self._http = HttpClient()
        return self._http

    def _new_result(
        self,
        instrument: Instrument,
        adjust: str,
        provider: str,
        source: str,
        requested_start: date,
        requested_end: date,
        *,
        mode: str,
        status: str,
        issues: IssueCollector | None = None,
    ) -> InstrumentResult:
        return InstrumentResult(
            kind=instrument.kind,
            code=instrument.code,
            market=instrument.market,
            name=instrument.name,
            source=source,
            provider=provider,
            adjust=adjust,
            mode=mode,
            status=status,
            requested_start=requested_start,
            requested_end=requested_end,
            issues=issues or IssueCollector(),
            listing_known=instrument.listing_known,
        )

    def failure_result(
        self,
        instrument: Instrument,
        adjust: str,
        provider: str,
        start: date,
        end: date,
        error: str,
        *,
        status: str = "failed",
    ) -> InstrumentResult:
        source = source_for(instrument.kind, provider)
        result = self._new_result(
            instrument,
            adjust,
            provider,
            source,
            start,
            min(end, self.as_of),
            mode="failed",
            status=status,
        )
        result.error = str(error)
        return result

    def _fetch_provider(
        self,
        instrument: Instrument,
        adjust: str,
        start: date,
        end: date,
        *,
        provider: str,
        full: bool,
        as_of: date,
    ) -> ProviderFetch:
        http = self._get_http()
        source = source_for(instrument.kind, provider)
        if provider == "em":
            return fetch_em(http, instrument, adjust, start, end, as_of=as_of, source=source)
        return fetch_tencent(http, instrument, adjust, start, end, as_of=as_of, full=full, source=source)

    def _mark_needs_full(self, manifest: CacheManifest) -> None:
        manifest.status = "needs_full"
        self.store.save_manifest(manifest)

    def _up_to_date_result(
        self,
        instrument: Instrument,
        adjust: str,
        provider: str,
        source: str,
        start: date,
        effective_end: date,
        manifest: CacheManifest,
    ) -> InstrumentResult:
        result = self._new_result(
            instrument,
            adjust,
            provider,
            source,
            start,
            effective_end,
            mode="up_to_date",
            status="up_to_date",
        )
        result.up_to_date = True
        result.archive_start = _coerce_date(manifest.earliest_date)
        result.archive_end = _coerce_date(manifest.latest_date)
        result.backfill_done = manifest.backfill_done
        result.listing_known = manifest.listing_known
        result.listing_unknown = manifest.listing_unknown
        result.listing_note = manifest.listing_note
        result.observed_at = manifest.last_observation_at
        result.sha256 = manifest.last_sha256
        result.cache_path = manifest.observation_file
        return result

    def _persist_observation(
        self,
        *,
        instrument: Instrument,
        adjust: str,
        provider: str,
        source: str,
        bars: Sequence[Candle],
        mode: str,
        requested_start: date,
        requested_end: date,
        fetch_start: date,
        fetch_end: date,
        archive_start: date,
        archive_end: date,
        issues: IssueCollector,
        fetch: ProviderFetch,
        listing_known: bool,
        listing_unknown: bool,
        listing_note: str | None,
        backfill_done: bool,
        previous_manifest: CacheManifest | None,
        merge_old_last_rows: bool,
    ) -> tuple[CacheManifest, str, str, str, str]:
        now_dt = self.now_fn()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        observed_at = _iso_utc(now_dt)
        raw_bodies = [str(x) for x in fetch.raw_bodies]
        observation: dict[str, Any] = {
            "format": ODS_FORMAT,
            "observed_at": observed_at,
            "provider": provider,
            "kind": instrument.kind,
            "code": instrument.code,
            "source": source,
            "adjust": adjust,
            "mode": mode,
            "requested_start": requested_start.isoformat(),
            "requested_end": requested_end.isoformat(),
            "fetch_start": fetch_start.isoformat(),
            "fetch_end": fetch_end.isoformat(),
            "archive_earliest": archive_start.isoformat(),
            "archive_latest": archive_end.isoformat(),
            "listing_known": bool(listing_known),
            "listing_unknown": bool(listing_unknown),
            "listing_note": listing_note,
            "bars": [c.to_dict() for c in bars],
            "validation_issues": issues.to_dict(),
            "raw_bodies": raw_bodies,
            "raw_sha256": _sha256_json(raw_bodies),
            "requests": fetch.requests,
        }
        stamp = now_dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        rel_path, _path, sha = self.store.write_observation(
            observation,
            stamp=stamp,
            kind=instrument.kind,
            code=instrument.code,
            source=source,
            adjust=adjust,
        )
        last_rows = (
            merge_last_rows(previous_manifest.last_rows if previous_manifest else [], bars)
            if merge_old_last_rows
            else last_rows_from_bars(bars)
        )
        status = "ok" if not issues.counts else "ok_with_issues"
        manifest = CacheManifest(
            kind=instrument.kind,
            code=instrument.code,
            source=source,
            adjust=adjust,
            provider=provider,
            status=status,
            earliest_date=archive_start.isoformat(),
            latest_date=archive_end.isoformat(),
            last_observation_at=observed_at,
            last_sha256=sha,
            observation_file=rel_path,
            last_rows=last_rows,
            backfill_done=backfill_done,
            cursor_date=archive_start.isoformat(),
            listing_known=bool(listing_known),
            listing_unknown=bool(listing_unknown),
            listing_note=listing_note,
            validation_issues=issues.to_dict(),
        )
        self.store.save_manifest(manifest)
        return manifest, rel_path, sha, observed_at, status

    def _finish_full(
        self,
        instrument: Instrument,
        adjust: str,
        provider: str,
        requested_start: date,
        requested_end: date,
        *,
        manifest: CacheManifest | None,
        collector: IssueCollector,
        needs_full: bool,
        as_of: date,
    ) -> InstrumentResult:
        source = source_for(instrument.kind, provider)
        result = self._new_result(
            instrument,
            adjust,
            provider,
            source,
            requested_start,
            requested_end,
            mode="full",
            status="pending",
            issues=collector,
        )
        result.needs_full = bool(needs_full)
        old_earliest = _coerce_date(manifest.earliest_date) if manifest else None
        old_latest = _coerce_date(manifest.latest_date) if manifest else None
        full_start = min(requested_start, old_earliest) if old_earliest else requested_start
        full_end = max(requested_end, old_latest) if old_latest else requested_end
        if full_start > full_end:
            collector.add("outside_range", f"全量请求区间倒置: {full_start}..{full_end}")
            result.status = "failed"
            result.error = "empty_range"
            return result

        fetch = self._fetch_provider(
            instrument,
            adjust,
            full_start,
            full_end,
            provider=provider,
            full=True,
            as_of=as_of,
        )
        collector.merge(fetch.issues)
        bars = fetch.bars
        result.fetched_rows = len(bars)

        if not bars:
            if "empty_data" not in collector.counts:
                collector.add("empty_data", f"{source}: 全量请求未返回有效日线")
            if manifest is not None:
                collector.add("stale_alignment", "全量响应为空，拒绝覆盖现有归档")
            result.status = "failed"
            result.error = "empty_full"
            return result

        fetched_earliest = min(b.trade_date for b in bars)
        fetched_latest = max(b.trade_date for b in bars)
        if manifest is not None and old_earliest is not None and fetched_earliest > old_earliest:
            collector.add(
                "coverage_regression",
                f"全量响应最早交易日 {fetched_earliest} 晚于已存 {old_earliest}",
            )
            collector.add("stale_alignment", "全量刷新未覆盖已存最早交易日，拒绝混用")
            result.status = "failed"
            result.error = "coverage_regression"
            return result
        if manifest is not None and old_latest is not None and fetched_latest < old_latest:
            collector.add(
                "stale_alignment",
                f"全量响应最新交易日 {fetched_latest} 早于已存 {old_latest}",
            )
            result.status = "failed"
            result.error = "stale_alignment"
            return result

        listing_known = instrument.listing_known
        listing_unknown, listing_note = _listing_check(instrument, bars, full_start, fetch)
        archive_start = min(fetched_earliest, old_earliest) if old_earliest else fetched_earliest
        archive_end = max(fetched_latest, old_latest) if old_latest else fetched_latest
        backfill_done = bool(fetch.backfill_complete)
        if (
            manifest is not None
            and manifest.backfill_done
            and old_earliest is not None
            and fetched_earliest <= old_earliest
        ):
            backfill_done = True

        _manifest, rel_path, sha, observed_at, status = self._persist_observation(
            instrument=instrument,
            adjust=adjust,
            provider=provider,
            source=source,
            bars=bars,
            mode="full",
            requested_start=requested_start,
            requested_end=requested_end,
            fetch_start=full_start,
            fetch_end=full_end,
            archive_start=archive_start,
            archive_end=archive_end,
            issues=collector,
            fetch=fetch,
            listing_known=listing_known,
            listing_unknown=listing_unknown,
            listing_note=listing_note,
            backfill_done=backfill_done,
            previous_manifest=manifest,
            merge_old_last_rows=False,
        )
        result.mode = "full"
        result.status = status
        result.bars = list(bars)
        result.fetched_rows = len(bars)
        result.valid_rows = len(bars)
        result.observed_start = fetched_earliest
        result.observed_end = fetched_latest
        result.archive_start = archive_start
        result.archive_end = archive_end
        result.listing_known = listing_known
        result.listing_unknown = listing_unknown
        result.listing_note = listing_note
        result.needs_full = False
        result.backfill_done = backfill_done
        result.observed_at = observed_at
        result.sha256 = sha
        result.cache_path = rel_path
        result.should_write = True
        result.error = None
        return result

    def sync_provider(
        self,
        instrument: Instrument,
        adjust: str,
        start: date,
        end: date,
        *,
        provider: str,
        refresh: bool = False,
        as_of: date | None = None,
    ) -> InstrumentResult:
        if adjust not in ALLOWED_ADJUST:
            raise ValueError(f"非法 adjust: {adjust!r}")
        if provider not in ALLOWED_PROVIDERS:
            raise ValueError(f"非法 provider: {provider!r}")
        source = source_for(instrument.kind, provider)
        eff_as_of = as_of or self.as_of
        effective_end = min(end, eff_as_of)
        collector = IssueCollector()

        if start > effective_end:
            collector.add("outside_range", f"起始 {start} 晚于有效结束 {effective_end}")
            result = self._new_result(
                instrument, adjust, provider, source, start, effective_end, mode="failed", status="failed", issues=collector
            )
            result.error = "empty_range"
            return result

        try:
            manifest = self.store.load_manifest(instrument.kind, instrument.code, source, adjust)
        except CacheError:
            if not refresh:
                raise
            manifest = None

        full = bool(
            refresh
            or manifest is None
            or manifest.status in ("needs_full", "invalidated")
            or not manifest.earliest_date
            or not manifest.latest_date
        )

        if not full and manifest is not None:
            old_latest = _coerce_date(manifest.latest_date)
            if old_latest is not None and old_latest >= effective_end:
                return self._up_to_date_result(
                    instrument, adjust, provider, source, start, effective_end, manifest
                )

        if full:
            needs_full_flag = (
                manifest is not None
                and manifest.status in ("needs_full", "invalidated")
            )
            return self._finish_full(
                instrument,
                adjust,
                provider,
                start,
                effective_end,
                manifest=manifest,
                collector=collector,
                needs_full=needs_full_flag,
                as_of=eff_as_of,
            )

        assert manifest is not None
        old_earliest = _coerce_date(manifest.earliest_date)
        old_latest = _coerce_date(manifest.latest_date)
        if old_earliest is None or old_latest is None:
            return self._finish_full(
                instrument,
                adjust,
                provider,
                start,
                effective_end,
                manifest=manifest,
                collector=collector,
                needs_full=True,
                as_of=eff_as_of,
            )

        inc_start = max(start, old_latest - timedelta(days=OVERLAP_DAYS))
        fetch = self._fetch_provider(
            instrument,
            adjust,
            inc_start,
            effective_end,
            provider=provider,
            full=False,
            as_of=eff_as_of,
        )
        collector.merge(fetch.issues)
        if not fetch.bars:
            collector.add("stale_alignment", "增量窗口无有效观测，无法完成重叠校验")
            result = self._new_result(
                instrument,
                adjust,
                provider,
                source,
                start,
                effective_end,
                mode="incremental",
                status="failed",
                issues=collector,
            )
            result.error = "incremental_empty"
            return result

        overlap_ok = verify_overlap(manifest.last_rows, fetch.bars, collector)
        latest_fetched = max(b.trade_date for b in fetch.bars)
        if latest_fetched < old_latest:
            collector.add(
                "stale_alignment",
                f"增量响应最新 {latest_fetched} 早于已存 {old_latest}",
                trade_date=latest_fetched,
            )
            overlap_ok = False

        if not overlap_ok:
            self._mark_needs_full(manifest)
            return self._finish_full(
                instrument,
                adjust,
                provider,
                start,
                effective_end,
                manifest=manifest,
                collector=collector,
                needs_full=True,
                as_of=eff_as_of,
            )

        fetched_earliest = min(b.trade_date for b in fetch.bars)
        archive_start = min(old_earliest, fetched_earliest)
        archive_end = max(old_latest, latest_fetched)
        listing_known = instrument.listing_known
        if listing_known:
            listing_unknown = False
        else:
            listing_unknown = manifest.listing_unknown
        listing_note = manifest.listing_note
        backfill_done = manifest.backfill_done

        _manifest, rel_path, sha, observed_at, status = self._persist_observation(
            instrument=instrument,
            adjust=adjust,
            provider=provider,
            source=source,
            bars=fetch.bars,
            mode="incremental",
            requested_start=start,
            requested_end=effective_end,
            fetch_start=inc_start,
            fetch_end=effective_end,
            archive_start=archive_start,
            archive_end=archive_end,
            issues=collector,
            fetch=fetch,
            listing_known=listing_known,
            listing_unknown=listing_unknown,
            listing_note=listing_note,
            backfill_done=backfill_done,
            previous_manifest=manifest,
            merge_old_last_rows=True,
        )
        result = self._new_result(
            instrument,
            adjust,
            provider,
            source,
            start,
            effective_end,
            mode="incremental",
            status=status,
            issues=collector,
        )
        result.bars = list(fetch.bars)
        result.fetched_rows = len(fetch.bars)
        result.valid_rows = len(fetch.bars)
        result.observed_start = fetched_earliest
        result.observed_end = latest_fetched
        result.archive_start = archive_start
        result.archive_end = archive_end
        result.listing_known = listing_known
        result.listing_unknown = listing_unknown
        result.listing_note = listing_note
        result.needs_full = False
        result.backfill_done = backfill_done
        result.observed_at = observed_at
        result.sha256 = sha
        result.cache_path = rel_path
        result.should_write = True
        return result

    def replay_cached(
        self,
        instrument: Instrument,
        adjust: str,
        start: date,
        end: date,
        *,
        provider: str = "auto",
        as_of: date | None = None,
    ) -> list[InstrumentResult]:
        if adjust not in ALLOWED_ADJUST:
            raise ValueError(f"非法 adjust: {adjust!r}")
        eff_as_of = as_of or self.as_of
        effective_end = min(end, eff_as_of)
        providers = list(ALLOWED_PROVIDERS) if provider == "auto" else [provider]
        results: list[InstrumentResult] = []
        found = False
        for prov in providers:
            if prov not in ALLOWED_PROVIDERS:
                raise ValueError(f"非法 provider: {prov!r}")
            source = source_for(instrument.kind, prov)
            try:
                manifest = self.store.load_manifest(instrument.kind, instrument.code, source, adjust)
            except CacheError as exc:
                found = True
                res = self._new_result(
                    instrument, adjust, prov, source, start, effective_end, mode="offline", status="failed"
                )
                res.issues.add("cache_integrity", str(exc))
                res.error = f"缓存损坏: {exc}"
                results.append(res)
                continue
            if manifest is None:
                continue
            found = True
            if manifest.status in ("needs_full", "invalidated"):
                res = self._new_result(
                    instrument, adjust, prov, source, start, effective_end, mode="offline", status="needs_full"
                )
                res.archive_start = _coerce_date(manifest.earliest_date)
                res.archive_end = _coerce_date(manifest.latest_date)
                res.needs_full = True
                res.listing_known = manifest.listing_known
                res.listing_unknown = manifest.listing_unknown
                res.listing_note = manifest.listing_note
                res.issues.add("stale_alignment", "缓存归档已失效，必须全量刷新")
                res.error = "离线缓存要求全量刷新"
                results.append(res)
                continue
            if not manifest.observation_file:
                res = self._new_result(
                    instrument, adjust, prov, source, start, effective_end, mode="offline", status="failed"
                )
                res.issues.add("cache_miss", "manifest 未指向 observation 文件")
                res.error = "离线缓存缺少 observation"
                results.append(res)
                continue
            try:
                observation = self.store.load_observation(manifest.observation_file)
                if (
                    observation.get("kind") != instrument.kind
                    or observation.get("code") != instrument.code
                    or observation.get("source") != source
                    or observation.get("adjust") != adjust
                ):
                    raise CacheError("observation 与 manifest 键不一致")
                if manifest.last_observed_at_check if False else False:
                    pass
                if manifest.last_observation_at and observation.get("observed_at") != manifest.last_observation_at:
                    raise CacheError("observation 时间与 manifest 不一致")
                if manifest.last_sha256 and observation.get("sha256") != manifest.last_sha256:
                    raise CacheError("observation SHA256 与 manifest 不一致")
                bars = self.store.load_observation_bars(observation)
            except CacheError as exc:
                res = self._new_result(
                    instrument, adjust, prov, source, start, effective_end, mode="offline", status="failed"
                )
                res.issues.add("cache_integrity", str(exc))
                res.error = f"缓存校验失败: {exc}"
                results.append(res)
                continue

            collector = IssueCollector.from_dict(observation.get("validation_issues"))
            future = [b for b in bars if b.trade_date > eff_as_of]
            if future:
                collector.add("future_date", f"缓存含未来交易日 {future[0].trade_date}", trade_date=future[0].trade_date)
                res = self._new_result(
                    instrument, adjust, prov, source, start, effective_end, mode="offline", status="failed", issues=collector
                )
                res.error = "缓存含未来交易日"
                results.append(res)
                continue
            date_counts: dict[date, int] = {}
            for candle in bars:
                date_counts[candle.trade_date] = date_counts.get(candle.trade_date, 0) + 1
            if any(v > 1 for v in date_counts.values()):
                for day, count in sorted(date_counts.items()):
                    if count > 1:
                        collector.add("duplicate", f"缓存重复交易日 {count} 条", trade_date=day)
                res = self._new_result(
                    instrument, adjust, prov, source, start, effective_end, mode="offline", status="failed", issues=collector
                )
                res.error = "缓存含重复交易日"
                results.append(res)
                continue
            filtered = [b for b in bars if start <= b.trade_date <= effective_end]
            archive_start = _coerce_date(manifest.earliest_date) or _coerce_date(observation.get("archive_earliest"))
            archive_end = _coerce_date(manifest.latest_date) or _coerce_date(observation.get("archive_latest"))
            if not filtered:
                res = self._new_result(
                    instrument, adjust, prov, source, start, effective_end, mode="offline", status="empty_range", issues=collector
                )
                res.archive_start = archive_start
                res.archive_end = archive_end
                res.error = "缓存观测不覆盖请求日期范围"
                results.append(res)
                continue
            if archive_start is None:
                archive_start = min(b.trade_date for b in filtered)
            if archive_end is None:
                archive_end = max(b.trade_date for b in filtered)
            status = "ok" if not collector.counts else "ok_with_issues"
            res = self._new_result(
                instrument, adjust, prov, source, start, effective_end, mode="offline", status=status, issues=collector
            )
            res.bars = filtered
            res.fetched_rows = len(filtered)
            res.valid_rows = len(filtered)
            res.observed_start = min(b.trade_date for b in filtered)
            res.observed_end = max(b.trade_date for b in filtered)
            res.archive_start = archive_start
            res.archive_end = archive_end
            res.listing_known = manifest.listing_known
            res.listing_unknown = manifest.listing_unknown
            res.listing_note = manifest.listing_note
            res.backfill_done = manifest.backfill_done
            res.observed_at = observation.get("observed_at") or manifest.last_observation_at
            res.sha256 = observation.get("sha256") or manifest.last_sha256
            res.cache_path = manifest.observation_file
            res.should_write = True
            results.append(res)

        if not found:
            first = providers[0]
            source = source_for(instrument.kind, first)
            res = self._new_result(
                instrument, adjust, first, source, start, effective_end, mode="offline", status="cache_miss"
            )
            res.error = "离线缓存不存在"
            results.append(res)
        return results


# ---------------------------------------------------------------------------
# 数据库写入与 DDL
# ---------------------------------------------------------------------------
ARCHIVE_SCHEMA_STATEMENTS: tuple[str, ...] = (
    "CREATE SCHEMA IF NOT EXISTS ods",
    """
    CREATE TABLE IF NOT EXISTS ods.bp_cn_price_manifest (
        kind text NOT NULL,
        code text NOT NULL,
        source text NOT NULL,
        adjust text NOT NULL,
        provider text NOT NULL,
        status text NOT NULL,
        earliest_date date,
        latest_date date,
        last_observation_at timestamptz NOT NULL,
        last_sha256 text NOT NULL,
        observation_file text,
        listing_known boolean NOT NULL DEFAULT FALSE,
        listing_unknown boolean NOT NULL DEFAULT FALSE,
        listing_note text,
        backfill_done boolean NOT NULL DEFAULT FALSE,
        validation_issues jsonb NOT NULL DEFAULT '{}'::jsonb,
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT bp_cn_price_manifest_pkey PRIMARY KEY (kind, code, source, adjust),
        CONSTRAINT bp_cn_price_manifest_kind_chk CHECK (kind IN ('stock', 'etf')),
        CONSTRAINT bp_cn_price_manifest_adjust_chk CHECK (adjust IN ('bfq', 'hfq')),
        CONSTRAINT bp_cn_price_manifest_provider_chk CHECK (provider IN ('em', 'tx')),
        CONSTRAINT bp_cn_price_manifest_status_chk CHECK (status IN ('ok', 'ok_with_issues', 'needs_full', 'invalidated')),
        CONSTRAINT bp_cn_price_manifest_source_chk CHECK (
            (kind = 'stock' AND source IN ('em_kline', 'tencent_kline'))
            OR (kind = 'etf' AND source IN ('em_etf_kline', 'tencent_etf_kline'))
        ),
        CONSTRAINT bp_cn_price_manifest_provider_source_chk CHECK (
            (provider = 'em' AND source IN ('em_kline', 'em_etf_kline'))
            OR (provider = 'tx' AND source IN ('tencent_kline', 'tencent_etf_kline'))
        ),
        CONSTRAINT bp_cn_price_manifest_dates_chk CHECK (
            earliest_date IS NULL OR latest_date IS NULL OR latest_date >= earliest_date
        ),
        CONSTRAINT bp_cn_price_manifest_sha_chk CHECK (length(last_sha256) = 64)
    )
    """,
    "COMMENT ON TABLE ods.bp_cn_price_manifest IS 'A股与ETF/LOF日线归档清单（单位：无；记录各来源复权口径最新观测与校验问题）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.kind IS '证券类别（单位：无，文本；stock 股票或 etf 基金）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.code IS '证券六位代码（单位：无，文本）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.source IS '行情来源标识（单位：无，文本；em_kline/tencent_kline/em_etf_kline/tencent_etf_kline）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.adjust IS '复权口径（单位：无，文本；bfq/hfq）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.provider IS '抓取提供方（单位：无，文本；em 东财或 tx 腾讯）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.status IS '归档状态（单位：无，文本；ok/ok_with_issues/needs_full/invalidated）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.earliest_date IS '已归档最早交易日（单位：日，日期粒度）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.latest_date IS '已归档最新交易日（单位：日，日期粒度）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.last_observation_at IS '最近一次成功观测时间（单位：含时区时间戳）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.last_sha256 IS '最近一次ODS观测内容SHA256（单位：无，64位十六进制文本）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.observation_file IS '本地gzip ODS观测相对路径（单位：无，文本；可空）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.listing_known IS '上市日期是否已知（单位：无，布尔值）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.listing_unknown IS '历史起点是否因上市日期未知而未验证（单位：无，布尔值）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.listing_note IS '上市日期或历史起点说明（单位：无，文本；可空）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.backfill_done IS '全量回填是否已完成（单位：无，布尔值）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.validation_issues IS '校验问题汇总（单位：无，JSONB；计数与示例）'",
    "COMMENT ON COLUMN ods.bp_cn_price_manifest.updated_at IS '清单最近更新时间（单位：含时区时间戳）'",
    "CREATE INDEX IF NOT EXISTS bp_cn_price_manifest_code_idx ON ods.bp_cn_price_manifest (kind, code, adjust)",
    "CREATE INDEX IF NOT EXISTS bp_cn_price_manifest_fresh_idx ON ods.bp_cn_price_manifest (source, adjust, updated_at DESC)",
    "CREATE UNIQUE INDEX IF NOT EXISTS bp_cn_price_manifest_observation_uq ON ods.bp_cn_price_manifest (observation_file) WHERE observation_file IS NOT NULL",
    """
    CREATE TABLE IF NOT EXISTS ods.bp_cn_price_backfill_cursor (
        kind text NOT NULL,
        code text NOT NULL,
        source text NOT NULL,
        adjust text NOT NULL,
        cursor_date date,
        last_success_date date,
        backfill_done boolean NOT NULL DEFAULT FALSE,
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT bp_cn_price_backfill_cursor_pkey PRIMARY KEY (kind, code, source, adjust),
        CONSTRAINT bp_cn_price_backfill_cursor_manifest_fkey
            FOREIGN KEY (kind, code, source, adjust)
            REFERENCES ods.bp_cn_price_manifest (kind, code, source, adjust)
            ON UPDATE CASCADE ON DELETE RESTRICT,
        CONSTRAINT bp_cn_price_backfill_cursor_dates_chk CHECK (
            cursor_date IS NULL OR last_success_date IS NULL OR last_success_date >= cursor_date
        )
    )
    """,
    "COMMENT ON TABLE ods.bp_cn_price_backfill_cursor IS 'A股与ETF/LOF日线回填游标（单位：无；与归档清单一一对应，用于恢复与增量续跑）'",
    "COMMENT ON COLUMN ods.bp_cn_price_backfill_cursor.kind IS '证券类别（单位：无，文本；stock 或 etf）'",
    "COMMENT ON COLUMN ods.bp_cn_price_backfill_cursor.code IS '证券六位代码（单位：无，文本）'",
    "COMMENT ON COLUMN ods.bp_cn_price_backfill_cursor.source IS '行情来源标识（单位：无，文本）'",
    "COMMENT ON COLUMN ods.bp_cn_price_backfill_cursor.adjust IS '复权口径（单位：无，文本；bfq/hfq）'",
    "COMMENT ON COLUMN ods.bp_cn_price_backfill_cursor.cursor_date IS '已归档最早交易日游标（单位：日，日期粒度）'",
    "COMMENT ON COLUMN ods.bp_cn_price_backfill_cursor.last_success_date IS '最近成功归档交易日（单位：日，日期粒度）'",
    "COMMENT ON COLUMN ods.bp_cn_price_backfill_cursor.backfill_done IS '全量回填是否完成（单位：无，布尔值）'",
    "COMMENT ON COLUMN ods.bp_cn_price_backfill_cursor.updated_at IS '游标最近更新时间（单位：含时区时间戳）'",
    "CREATE INDEX IF NOT EXISTS bp_cn_price_backfill_cursor_pending_idx ON ods.bp_cn_price_backfill_cursor (kind, source, adjust, backfill_done)",
)

MANIFEST_UPSERT_SQL = """
INSERT INTO ods.bp_cn_price_manifest
    (kind, code, source, adjust, provider, status, earliest_date, latest_date,
     last_observation_at, last_sha256, observation_file, listing_known,
     listing_unknown, listing_note, backfill_done, validation_issues, updated_at)
VALUES
    (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, now())
ON CONFLICT (kind, code, source, adjust) DO UPDATE SET
    provider = EXCLUDED.provider,
    status = EXCLUDED.status,
    earliest_date = EXCLUDED.earliest_date,
    latest_date = EXCLUDED.latest_date,
    last_observation_at = EXCLUDED.last_observation_at,
    last_sha256 = EXCLUDED.last_sha256,
    observation_file = EXCLUDED.observation_file,
    listing_known = EXCLUDED.listing_known,
    listing_unknown = EXCLUDED.listing_unknown,
    listing_note = EXCLUDED.listing_note,
    backfill_done = EXCLUDED.backfill_done,
    validation_issues = EXCLUDED.validation_issues,
    updated_at = now()
"""

CURSOR_UPSERT_SQL = """
INSERT INTO ods.bp_cn_price_backfill_cursor
    (kind, code, source, adjust, cursor_date, last_success_date, backfill_done, updated_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, now())
ON CONFLICT (kind, code, source, adjust) DO UPDATE SET
    cursor_date = EXCLUDED.cursor_date,
    last_success_date = EXCLUDED.last_success_date,
    backfill_done = EXCLUDED.backfill_done,
    updated_at = now()
"""


def connect_pg():
    try:
        import psycopg
    except ImportError as exc:
        raise DatabaseGuardError("需要 psycopg 库连接 PostgreSQL") from exc
    try:
        return psycopg.connect()
    except Exception as exc:
        raise DatabaseGuardError(f"PG 连接失败: {exc}") from exc


def verify_target_database(conn: Any) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
    name = str(row[0]) if row and row[0] is not None else ""
    if not (name == "bp_next" or name.startswith("bp_next_")):
        raise DatabaseGuardError(
            f"拒绝写入：current_database()={name!r}，仅允许 bp_next 或 bp_next_ 前缀库"
        )
    return name


def ensure_archive_schema(conn: Any, *, commit: bool = True) -> None:
    with conn.cursor() as cur:
        for statement in ARCHIVE_SCHEMA_STATEMENTS:
            cur.execute(statement)
    if commit:
        conn.commit()


def build_quote_upsert_sql(kind: str, row_count: int) -> str:
    if kind not in QUOTE_TABLE:
        raise ValueError(f"非法 kind: {kind!r}")
    if row_count < 1 or row_count > QUOTE_BATCH_ROWS:
        raise ValueError(f"row_count 超出范围: {row_count}")
    table, key = QUOTE_TABLE[kind]
    template = "(" + ",".join(["%s"] * 11) + ",now())"
    values = ",".join([template] * row_count)
    data_cols = ("open", "high", "low", "close", "volume", "amount", "pct_change")
    set_clause = ", ".join(f"{col} = EXCLUDED.{col}" for col in data_cols)
    where_clause = " OR ".join(f"t.{col} IS DISTINCT FROM EXCLUDED.{col}" for col in data_cols)
    return f"""
        INSERT INTO {table} AS t
            ({key}, trade_date, source, adjust, open, high, low, close,
             volume, amount, pct_change, captured_at)
        VALUES {values}
        ON CONFLICT ({key}, trade_date, source, adjust) DO UPDATE SET
            {set_clause},
            captured_at = now()
        WHERE {where_clause}
        RETURNING trade_date, (xmax = 0) AS inserted
    """


def write_instrument(conn: Any, result: InstrumentResult, *, chunk_size: int = QUOTE_BATCH_ROWS) -> tuple[int, int, int]:
    if not result.should_write:
        return 0, 0, 0
    if not result.sha256 or not result.observed_at or result.archive_start is None or result.archive_end is None:
        raise ArchiveError("归档结果缺少 SHA256、观测时间或归档日期范围")
    table, key = QUOTE_TABLE[result.kind]
    bars = sorted(result.bars, key=lambda c: c.trade_date)
    inserted = updated = unchanged = 0
    size = max(1, min(int(chunk_size), QUOTE_BATCH_ROWS))
    for offset in range(0, len(bars), size):
        chunk = bars[offset:offset + size]
        sql = build_quote_upsert_sql(result.kind, len(chunk))
        params: list[Any] = []
        for candle in chunk:
            params.extend(
                [
                    result.code,
                    candle.trade_date,
                    result.source,
                    result.adjust,
                    candle.open,
                    candle.high,
                    candle.low,
                    candle.close,
                    candle.volume,
                    candle.amount,
                    candle.pct_change,
                ]
            )
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
        ins = sum(1 for row in rows if bool(row[1]))
        inserted += ins
        updated += max(0, len(rows) - ins)
        unchanged += max(0, len(chunk) - len(rows))

    observed_dt = _parse_iso_datetime(result.observed_at)
    issues_json = json.dumps(result.issues.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    with conn.cursor() as cur:
        cur.execute(
            MANIFEST_UPSERT_SQL,
            (
                result.kind,
                result.code,
                result.source,
                result.adjust,
                result.provider,
                result.status,
                result.archive_start,
                result.archive_end,
                observed_dt,
                result.sha256,
                result.cache_path,
                bool(result.listing_known),
                bool(result.listing_unknown),
                result.listing_note,
                bool(result.backfill_done),
                issues_json,
            ),
        )
        cur.execute(
            CURSOR_UPSERT_SQL,
            (
                result.kind,
                result.code,
                result.source,
                result.adjust,
                result.archive_start,
                result.archive_end,
                bool(result.backfill_done),
            ),
        )
    result.inserted = inserted
    result.updated = updated
    result.unchanged = unchanged
    return inserted, updated, unchanged


def apply_instrument_result(conn: Any, result: InstrumentResult, *, commit: bool = True) -> tuple[int, int, int]:
    try:
        counts = write_instrument(conn, result)
        if commit:
            conn.commit()
        return counts
    except Exception:
        if commit:
            conn.rollback()
        raise


def mark_manifest_needs_full(
    conn: Any,
    kind: str,
    code: str,
    source: str,
    adjust: str,
) -> None:
    sql = """
        UPDATE ods.bp_cn_price_manifest
           SET status = 'needs_full',
               updated_at = now()
         WHERE kind = %s AND code = %s AND source = %s AND adjust = %s
    """
    with conn.cursor() as cur:
        cur.execute(sql, (kind, code, source, adjust))


# ---------------------------------------------------------------------------
# 标的清单加载
# ---------------------------------------------------------------------------
def load_universe_csv(path: str | Path, kind: str) -> tuple[list[Instrument], list[str]]:
    if kind not in ALLOWED_KINDS:
        raise ValueError(f"非法 kind: {kind!r}")
    issues: list[str] = []
    instruments: list[Instrument] = []
    seen: dict[str, Instrument] = {}
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError("universe CSV 缺少表头")
        field_map = {str(name).strip().lower(): name for name in reader.fieldnames if name}
        if "kind" not in field_map or "code" not in field_map:
            raise ValueError("universe CSV 必须包含 kind,code 列")
        for line_no, row in enumerate(reader, start=2):
            row_kind = str(row.get(field_map["kind"]) or "").strip().lower()
            if row_kind != kind:
                continue
            raw_code = row.get(field_map["code"]) or ""
            market_raw = row.get(field_map["market"]) if "market" in field_map else None
            name = row.get(field_map["name"]) if "name" in field_map else ""
            listed_raw = row.get(field_map["listed_at"]) if "listed_at" in field_map else None
            listed_at: date | None = None
            if listed_raw not in (None, ""):
                try:
                    listed_at = parse_iso_date(str(listed_raw).strip()[:10])
                except ValueError as exc:
                    issues.append(f"CSV 第 {line_no} 行上市日期非法: {exc}")
            try:
                inst = make_instrument(
                    kind,
                    raw_code,
                    market=market_raw,
                    name=str(name or ""),
                    listed_at=listed_at,
                )
            except ValueError as exc:
                issues.append(f"CSV 第 {line_no} 行: {exc}")
                continue
            if inst.code in seen:
                issues.append(f"CSV 第 {line_no} 行重复代码 {inst.code}，保留首次出现")
                continue
            seen[inst.code] = inst
            instruments.append(inst)
    return instruments, issues


def load_pg_universe(conn: Any, kind: str) -> tuple[list[Instrument], list[str]]:
    if kind not in ALLOWED_KINDS:
        raise ValueError(f"非法 kind: {kind!r}")
    table, key_col = MASTER_TABLE[kind]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = %s"
            " ORDER BY ordinal_position",
            (table,),
        )
        columns = [str(row[0]) for row in cur.fetchall()]
    if not columns:
        raise ArchiveError(f"主数据表不存在: public.{table}")
    if key_col not in columns:
        raise ArchiveError(f"主数据表缺少代码列: public.{table}.{key_col}")

    market_col = "market" if "market" in columns else None
    name_candidates = (
        ("stock_name", "name", "security_name")
        if kind == "stock"
        else ("etf_name", "name", "fund_name")
    )
    name_col = next((c for c in name_candidates if c in columns), None)
    listed_candidates = ("listed_at", "list_date", "listing_date")
    listed_col = next((c for c in listed_candidates if c in columns), None)

    select_cols = [key_col]
    select_cols.append(market_col if market_col else "NULL")
    select_cols.append(name_col if name_col else "NULL")
    select_cols.append(listed_col if listed_col else "NULL")
    sql = f"SELECT {', '.join(select_cols)} FROM public.{table}"
    if market_col and kind == "stock":
        sql += f" WHERE UPPER({market_col}) IN ('SH', 'SZ', 'BJ')"
    sql += f" ORDER BY {key_col}"

    issues: list[str] = []
    instruments: list[Instrument] = []
    seen: dict[str, Instrument] = {}
    with conn.cursor() as cur:
        cur.execute(sql)
        rows = cur.fetchall()
    for index, row in enumerate(rows, start=1):
        raw_code = row[0] if len(row) > 0 else None
        market_raw = row[1] if len(row) > 1 else None
        name_raw = row[2] if len(row) > 2 else ""
        listed_raw = row[3] if len(row) > 3 else None
        listed_at: date | None = None
        if listed_raw not in (None, ""):
            try:
                listed_at = _coerce_date(listed_raw)
            except ValueError as exc:
                issues.append(f"{table} 第 {index} 行上市日期非法: {exc}")
        try:
            inst = make_instrument(
                kind,
                raw_code,
                market=market_raw,
                name=str(name_raw or ""),
                listed_at=listed_at,
            )
        except ValueError as exc:
            issues.append(f"{table} 第 {index} 行: {exc}")
            continue
        if inst.code in seen:
            issues.append(f"{table} 第 {index} 行重复代码 {inst.code}，保留首次出现")
            continue
        seen[inst.code] = inst
        instruments.append(inst)
    return instruments, issues
