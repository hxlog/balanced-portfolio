"""国证/深证（CNI）公开指数主档与日线导入库。

口径与边界：
- 仅访问公开 HTTPS 上游：www.cnindex.com.cn 与 hq.cnindex.com.cn 的已验证端点；
- 不读取 dotenv，不导入全局数据库模块，不创建全局数据库连接；
- 写库必须由调用方传入连接并显式 --apply，且数据库名仅允许 bp_next 或 bp_next_*；
- 主档 indexList 无确认日期：只作为「已观测」证据记录，绝不写成带日期的估值/TTM；
- 历史日线 source=cni_index、adjust=bfq，amount×1e8=元，volume×1e6=股，pct 统一为百分点；
- 复用现有 bp_index_master / bp_index_quote_daily / bp_etl_observation 模式，不执行 DDL；
- DDL 由独立迁移脚本（如 ddl/90_market_governance.sql）负责，本模块不修改原文件；
- 不声明任何数据权利，不设置 bp_source_policy 授权位。
"""
from __future__ import annotations

import email.utils
import hashlib
import json
import math
import os
import random
import re
import tempfile
import threading
import time
import traceback
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests

CN = ZoneInfo("Asia/Shanghai")
SOURCE = "cni_index"
ADJUST = "bfq"
CATEGORY = "index"
MASTER_URL = "https://www.cnindex.com.cn/index/indexList"
HISTORY_URL = "https://hq.cnindex.com.cn/market/market/getIndexDailyDataWithDataFormat"
TRUSTED_PATHS = {
    "www.cnindex.com.cn": frozenset({"/index/indexList"}),
    "hq.cnindex.com.cn": frozenset({"/market/market/getIndexDailyDataWithDataFormat"}),
}
TRUSTED_HOSTS = frozenset(TRUSTED_PATHS)
RATE_LIMIT_SECONDS = 1.0
HTTP_TIMEOUT = (5.0, 20.0)
MAX_RETRIES = 3
MAX_RETRY_AFTER = 120.0
MAX_BODY_BYTES = 64 * 1024 * 1024
MIN_DATE = date(1990, 1, 1)
MAX_DATE = date(2100, 12, 31)
DEFAULT_START = date(1994, 7, 20)
AMOUNT_FACTOR = 1e8   # 源 amount 单位：亿元 -> 元
VOLUME_FACTOR = 1e6   # 源 volume 单位：百万股 -> 股
CODE_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,63}$")
QUOTE_COLUMNS = (
    "category", "name", "open", "high", "low", "close",
    "volume", "amount", "turnover_rate", "pct_change",
)
MASTER_COLUMNS = ("market", "name", "short_name", "is_active", "is_tracked")
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


class CniError(Exception):
    """CNI 导入基础异常。"""


class ValidationError(CniError, ValueError):
    """输入或上游结构校验失败。"""


class CacheError(CniError):
    """本地缓存损坏或不可用。"""


class OfflineCacheMiss(CacheError):
    """离线模式缺少所需缓存。"""


class UpstreamError(CniError):
    """公开上游请求失败（可按单标的失败处理）。"""


class UpstreamStop(UpstreamError):
    """必须停止整个任务的 429/403/结构异常。"""

    def __init__(
        self,
        reason: str,
        *,
        url: Optional[str] = None,
        status: Optional[int] = None,
        attempts: Optional[int] = None,
    ) -> None:
        self.reason = reason
        self.url = url
        self.status = status
        self.attempts = attempts
        super().__init__(reason)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def today_cn() -> date:
    return datetime.now(CN).date()


def safe_message(exc: BaseException | None, fallback: str = "") -> str:
    text = fallback if exc is None else str(exc)
    return re.sub(r"\s+", " ", text).strip()[:500] or fallback[:500]


def safe_traceback(exc: BaseException) -> str:
    frames = traceback.extract_tb(exc.__traceback__)[-5:]
    joined = "; ".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in frames)
    return f"{type(exc).__name__}: {safe_message(exc)} | {joined}"[:1000]


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        seq = [_json_safe(v) for v in value]
        return sorted(seq, key=lambda x: json.dumps(x, ensure_ascii=False, sort_keys=True)) if isinstance(value, (set, frozenset)) else seq
    return str(value)


def validate_code(raw: Any) -> str:
    if isinstance(raw, bool) or raw is None:
        raise ValidationError("invalid_index_code")
    code = str(raw).strip()
    if not code or not CODE_RE.fullmatch(code):
        raise ValidationError("invalid_index_code")
    return code


normalize_code = validate_code


def market_for_code(code: str) -> str:
    """399 开头为深证 SZ，其余 CNI；不假设代码必须是 6 位。"""
    return "SZ" if code.startswith("399") else "CNI"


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
    text = value.strip().replace(",", "") if isinstance(value, str) else value
    try:
        number = float(text)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field}_invalid") from exc
    if not math.isfinite(number):
        raise ValidationError(f"{field}_invalid")
    if positive and number <= 0:
        raise ValidationError(f"{field}_not_positive")
    if nonneg and number < 0:
        raise ValidationError(f"{field}_negative")
    return number


def _optional_number(value: Any, field: str, *, positive: bool = False, nonneg: bool = False) -> Optional[float]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return _number(value, field, positive=positive, nonneg=nonneg)


def _safe_float(value: Any) -> Optional[float]:
    try:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _same_value(a: Any, b: Any) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) == bool(b)
    if isinstance(a, int) and isinstance(b, int):
        return a == b
    if isinstance(a, (int, float)) or isinstance(b, (int, float)):
        try:
            return math.isclose(float(a), float(b), rel_tol=1e-12, abs_tol=1e-6)
        except (TypeError, ValueError):
            return str(a) == str(b)
    return str(a) == str(b)


def _parse_cn_date(raw: Any, field: str = "date") -> date:
    """解析任意常见日期/时间戳，统一为中国时区日期；不依赖本机时区。"""
    if isinstance(raw, bool) or raw is None:
        raise ValidationError(f"{field}_invalid")
    if isinstance(raw, datetime):
        day = raw
    elif isinstance(raw, date):
        day = raw
    else:
        if isinstance(raw, (int, float)):
            if not math.isfinite(float(raw)):
                raise ValidationError(f"{field}_invalid")
            if isinstance(raw, int) or (isinstance(raw, float) and raw.is_integer()):
                integer = int(raw)
                text0 = str(abs(integer))
                if len(text0) == 8:
                    raw = text0
                elif len(text0) == 14:
                    raw = text0
                else:
                    raw = integer
            if isinstance(raw, (int, float)):
                ts = float(raw)
                if ts > 1e12:
                    ts /= 1000.0
                try:
                    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(CN).date()
                except (OverflowError, OSError, ValueError) as exc:
                    raise ValidationError(f"{field}_invalid") from exc
        text = str(raw).strip()
        if not text:
            raise ValidationError(f"{field}_invalid")
        if re.fullmatch(r"\d{8}", text):
            try:
                day = date(int(text[:4]), int(text[4:6]), int(text[6:8]))
            except ValueError as exc:
                raise ValidationError(f"{field}_invalid") from exc
        elif re.fullmatch(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", text):
            parts = re.split(r"[-/]", text)
            try:
                day = date(int(parts[0]), int(parts[1]), int(parts[2]))
            except ValueError as exc:
                raise ValidationError(f"{field}_invalid") from exc
        else:
            iso = text.replace("Z", "+00:00")
            parsed = None
            for candidate in (iso, iso.replace("/", "-")):
                try:
                    parsed = datetime.fromisoformat(candidate)
                    break
                except ValueError:
                    continue
            if parsed is None:
                for fmt in ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y%m%d%H%M%S", "%Y.%m.%d"):
                    try:
                        parsed = datetime.strptime(text, fmt)
                        break
                    except ValueError:
                        continue
            if parsed is None:
                raise ValidationError(f"{field}_invalid")
            day = parsed
    if isinstance(day, datetime):
        dt = day if day.tzinfo is not None else day.replace(tzinfo=CN)
        day = dt.astimezone(CN).date()
    if day < MIN_DATE or day > MAX_DATE:
        raise ValidationError(f"{field}_out_of_bounds")
    return day


def parse_date_arg(raw: Any, field: str = "date") -> date:
    text = str(raw or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}|\d{8}", text):
        raise ValidationError(f"{field}_invalid")
    return _parse_cn_date(text, field=field)


def _parse_percent_points(raw: Any, *, close: Optional[float] = None, chg: Optional[float] = None) -> Optional[float]:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, bool):
        raise ValidationError("percent_invalid")
    text = str(raw).strip()
    has_percent = text.endswith("%")
    if has_percent:
        text = text[:-1].strip()
    num = _number(text, "percent")
    if num is None:
        return None
    if has_percent:
        return num
    # 历史接口若给裸数字，用 chg/close 推断是比例还是百分点。
    if close is not None and chg is not None:
        prev = close - chg
        if prev > 0:
            expected = chg / prev * 100.0
            d_points = abs(num - expected)
            d_ratio = abs(num * 100.0 - expected)
            tol = max(0.05, abs(expected) * 0.02)
            if d_ratio + 1e-9 < d_points and (d_ratio <= max(tol, 0.5) or d_points > max(tol, 0.5)):
                return num * 100.0
            if d_points <= max(tol, 0.5):
                return num
            if d_ratio < d_points:
                return num * 100.0
    return num


def parse_master_payload(payload: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    """解析 indexList 响应。

    返回 (rows, row_errors, meta)。主档 percent 为比例（-0.016 -> -1.60 百分点），
    仅作为观测值保存，不写带日期估值/TTM。
    """
    if not isinstance(payload, Mapping):
        raise ValidationError("master_payload_invalid")
    if payload.get("code") != 200:
        raise ValidationError(f"master_api_code:{payload.get('code')}")
    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise ValidationError("master_data_missing")
    raw_rows = data.get("rows")
    if not isinstance(raw_rows, list):
        raise ValidationError("master_rows_missing")
    total_raw = data.get("total")
    if total_raw is None:
        total = len(raw_rows)
    else:
        try:
            total = int(total_raw)
        except (TypeError, ValueError) as exc:
            raise ValidationError("master_total_invalid") from exc
        if total < 0:
            raise ValidationError("master_total_invalid")
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    for idx, item in enumerate(raw_rows):
        if not isinstance(item, Mapping):
            errors.append(f"row[{idx}]:not_mapping")
            continue
        try:
            code = validate_code(item.get("indexcode"))
        except ValidationError:
            errors.append(f"row[{idx}]:invalid_indexcode")
            continue
        indexname = _text(item.get("indexname"))
        indexfull = _text(item.get("indexfullcname"))
        name = indexfull or indexname
        if not name:
            errors.append(f"row[{idx}]:missing_name")
            continue
        notes: list[str] = []
        def opt(field: str, **kw: bool) -> Optional[float]:
            try:
                return _optional_number(item.get(field), field, **kw)
            except ValidationError:
                notes.append(f"{field}_invalid_preserved")
                return None
        master_close = opt("closeingPoint", positive=True)
        pe_static = opt("peStatic")
        pe_dynamic = opt("peDynamic")
        pb = opt("pb")
        volume_obs = opt("volume", nonneg=True)
        amount_obs = opt("amount", nonneg=True)
        percent_raw = item.get("percent")
        percent_points = None
        if percent_raw is not None and not (isinstance(percent_raw, str) and not percent_raw.strip()):
            try:
                if isinstance(percent_raw, str) and percent_raw.strip().endswith("%"):
                    percent_points = _number(percent_raw.strip()[:-1], "percent")
                else:
                    num = _number(percent_raw, "percent")
                    percent_points = num * 100.0 if num is not None else None
            except ValidationError:
                notes.append("percent_invalid_preserved")
        rows.append({
            "index_code": code,
            "market": market_for_code(code),
            "name": name,
            "short_name": indexname or indexfull,
            "raw": dict(item),
            "master_close": master_close,
            "percent_points_observed": percent_points,
            "pe_static_observed": pe_static,
            "pe_dynamic_observed": pe_dynamic,
            "pb_observed": pb,
            "volume_observed": volume_obs,
            "amount_observed": amount_obs,
            "samplesize_observed": _safe_float(item.get("samplesize")),
            "parse_notes": notes,
        })
    return rows, errors, {"total": total, "raw_rows": len(raw_rows), "row_errors": len(errors)}


def _check_ohlc(open_: Optional[float], high: Optional[float], low: Optional[float], close: float) -> None:
    if high is not None and low is not None and high < low:
        raise ValidationError("ohlc_high_low")
    if high is not None:
        tol = max(1e-9, abs(high) * 1e-9)
        for value in (open_, close):
            if value is not None and value > high + tol:
                raise ValidationError("ohlc_high")
    if low is not None:
        tol = max(1e-9, abs(low) * 1e-9)
        for value in (open_, close):
            if value is not None and value < low - tol:
                raise ValidationError("ohlc_low")


def parse_history_payload(
    payload: Mapping[str, Any],
    code: str,
    start: Optional[date] = None,
    end: Optional[date] = None,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    """按 item 表头对齐解析日线，缺失字段保持 None，绝不补 0。"""
    code = validate_code(code)
    if not isinstance(payload, Mapping):
        raise ValidationError("history_payload_invalid")
    if payload.get("code") != 200:
        raise ValidationError(f"history_api_code:{payload.get('code')}")
    data = payload.get("data")
    if data is None:
        return [], [], {"indexCode": None, "item": [], "raw_rows": 0, "empty": True}
    if not isinstance(data, Mapping):
        raise ValidationError("history_data_invalid")
    resp_code = _text(data.get("indexCode"))
    if resp_code is None or resp_code != code:
        raise ValidationError(f"history_code_mismatch:{resp_code or 'missing'}")
    header = data.get("item")
    if not isinstance(header, list) or not header:
        raise ValidationError("history_header_missing")
    names: list[str] = []
    for item in header:
        if not isinstance(item, str) or not item.strip():
            raise ValidationError("history_header_invalid")
        names.append(item.strip().lower())
    if len(set(names)) != len(names):
        raise ValidationError("history_header_duplicate")
    col = {name: idx for idx, name in enumerate(names)}
    if "timestamp" not in col:
        raise ValidationError("history_timestamp_missing")
    close_key = "close" if "close" in col else ("current" if "current" in col else None)
    if close_key is None:
        raise ValidationError("history_close_missing")
    raw_rows = data.get("data")
    if raw_rows is None:
        raw_rows = []
    if not isinstance(raw_rows, list):
        raise ValidationError("history_rows_invalid")
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    seen: set[date] = set()
    invalid_count = 0
    out_of_range = 0
    first_date: Optional[date] = None
    last_date: Optional[date] = None
    input_first_date: Optional[date] = None
    input_last_date: Optional[date] = None
    input_descending = True
    valid_input_count = 0
    for idx, item in enumerate(raw_rows):
        if not isinstance(item, (list, tuple)):
            errors.append(f"row[{idx}]:not_array")
            invalid_count += 1
            continue
        def cell(name: str) -> Any:
            j = col.get(name)
            return item[j] if j is not None and j < len(item) else None
        try:
            day = _parse_cn_date(cell("timestamp"), field="timestamp")
            if start is not None and day < start:
                out_of_range += 1
                errors.append(f"row[{idx}]:date_out_of_range")
                continue
            if end is not None and day > end:
                out_of_range += 1
                errors.append(f"row[{idx}]:date_out_of_range")
                continue
            if day in seen:
                raise ValidationError("duplicate_trade_date")
            close = _number(cell(close_key), "close", required=True, positive=True)
            open_ = _optional_number(cell("open"), "open", positive=True)
            high = _optional_number(cell("high"), "high", positive=True)
            low = _optional_number(cell("low"), "low", positive=True)
            _check_ohlc(open_, high, low, close)
            chg = _optional_number(cell("chg"), "chg")
            pct = _parse_percent_points(cell("percent"), close=close, chg=chg)
            if pct is not None and abs(pct) > 1000:
                raise ValidationError("percent_range")
            if chg is not None and pct is not None:
                prev = close - chg
                if prev > 0:
                    expected = chg / prev * 100.0
                    if abs(expected) > 0.001:
                        tol = max(0.25, abs(expected) * 0.1)
                        if abs(pct - expected) > tol:
                            raise ValidationError("percent_mismatch")
            amount_raw = _optional_number(cell("amount"), "amount", nonneg=True)
            volume_raw = _optional_number(cell("volume"), "volume", nonneg=True)
            amount = amount_raw * AMOUNT_FACTOR if amount_raw is not None else None
            volume = int(round(volume_raw * VOLUME_FACTOR)) if volume_raw is not None else None
            rows.append({
                "trade_date": day,
                "symbol": code,
                "source": SOURCE,
                "adjust": ADJUST,
                "category": CATEGORY,
                "name": None,
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
                "amount": amount,
                "turnover_rate": None,
                "pct_change": pct,
            })
            seen.add(day)
            if input_last_date is not None and not (input_last_date > day):
                input_descending = False
            if input_first_date is None:
                input_first_date = day
            input_last_date = day
            valid_input_count += 1
            first_date = day if first_date is None or day < first_date else first_date
            last_date = day if last_date is None or day > last_date else last_date
        except ValidationError as exc:
            if str(exc) == "duplicate_trade_date":
                raise
            errors.append(f"row[{idx}]:{exc}")
            invalid_count += 1
    if raw_rows and not rows and invalid_count > 0 and out_of_range == 0:
        raise ValidationError("history_no_valid_rows")
    rows.sort(key=lambda row: row["trade_date"])
    meta = {
        "indexCode": resp_code,
        "item": header,
        "raw_rows": len(raw_rows),
        "row_errors": len(errors),
        "first_date": first_date.isoformat() if first_date else None,
        "last_date": last_date.isoformat() if last_date else None,
        "descending_input": bool(
            valid_input_count > 1
            and input_descending
            and input_first_date is not None
            and input_last_date is not None
            and input_first_date > input_last_date
        ),
    }
    return rows, errors, meta


def verify_master_close(
    master_row: Mapping[str, Any],
    history_rows: Sequence[Mapping[str, Any]],
    *,
    fallback_latest: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """核对主档 closeingPoint 与最近历史 close；仅作证据，不写估值。"""
    master_close = _safe_float(master_row.get("master_close"))
    if master_close is None:
        return {"master_close": None, "verified": False, "reason": "master_close_missing"}
    ordered = list(history_rows or [])
    latest: Optional[Mapping[str, Any]] = None
    nearest: Optional[Mapping[str, Any]] = None
    if ordered:
        latest = ordered[-1]
        nearest = min(ordered, key=lambda r: abs((_safe_float(r.get("close")) or 0.0) - master_close))
    elif fallback_latest is not None:
        latest = fallback_latest
        nearest = fallback_latest
    if latest is None or _safe_float(latest.get("close")) is None:
        return {"master_close": master_close, "verified": False, "reason": "no_history"}
    latest_close = float(_safe_float(latest.get("close")) or 0.0)
    nearest_close = float(_safe_float(nearest.get("close")) or latest_close)
    def rel(a: float, b: float) -> float:
        return abs(a - b) / max(abs(b), 1e-12)
    latest_rel = rel(master_close, latest_close)
    nearest_rel = rel(master_close, nearest_close)
    return {
        "master_close": master_close,
        "latest_history_date": _json_safe(latest.get("trade_date")),
        "latest_history_close": latest_close,
        "latest_abs_diff": abs(master_close - latest_close),
        "latest_rel_diff": round(latest_rel, 12),
        "close_verified": latest_rel <= 1e-4,
        "nearest_close_date": _json_safe(nearest.get("trade_date")),
        "nearest_close": nearest_close,
        "nearest_abs_diff": abs(master_close - nearest_close),
        "nearest_rel_diff": round(nearest_rel, 12),
        "nearest_value_verified": nearest_rel <= 1e-4,
        "verified": latest_rel <= 1e-4,
        "note": "主档无确认日期；仅与最近/最相近历史 close 核对，不写入带日期估值或 TTM",
    }


# ---------- 限流、HTTP 与缓存 ----------

class HostRateLimiter:
    """按 host 共享的 1 req/sec 限流器；预留时间槽保证并发下也不超速。"""

    def __init__(
        self,
        min_interval: float = RATE_LIMIT_SECONDS,
        clock: Optional[Callable[[], float]] = None,
        sleep: Optional[Callable[[float], None]] = None,
    ) -> None:
        self.min_interval = float(min_interval)
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            slot = max(now, self._next_allowed)
            self._next_allowed = slot + self.min_interval
        delay = slot - self._clock()
        if delay > 0:
            self._sleep(delay)


_SHARED_LIMITERS: dict[str, HostRateLimiter] = {}
_SHARED_LIMITERS_LOCK = threading.Lock()


def get_shared_host_limiter(host: str) -> HostRateLimiter:
    with _SHARED_LIMITERS_LOCK:
        limiter = _SHARED_LIMITERS.get(host)
        if limiter is None:
            limiter = HostRateLimiter(RATE_LIMIT_SECONDS)
            _SHARED_LIMITERS[host] = limiter
        return limiter


def reset_shared_limiters() -> None:
    with _SHARED_LIMITERS_LOCK:
        _SHARED_LIMITERS.clear()


def validate_public_url(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise ValidationError("untrusted_url") from exc
    if parts.scheme != "https":
        raise ValidationError("untrusted_url_scheme")
    host = (parts.hostname or "").lower()
    if host not in TRUSTED_HOSTS:
        raise ValidationError("untrusted_host")
    if parts.username or parts.password or parts.port not in (None, 443):
        raise ValidationError("untrusted_url_credentials_or_port")
    path = parts.path or ""
    if path not in TRUSTED_PATHS[host]:
        raise ValidationError("untrusted_path")
    return url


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
        target = email.utils.parsedate_to_datetime(text)
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        return max(0.0, (target - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


def _header(response: Any, name: str) -> Any:
    headers = getattr(response, "headers", None) or {}
    if not hasattr(headers, "get"):
        return None
    value = headers.get(name)
    if value is None:
        value = headers.get(name.lower())
    if value is None:
        value = headers.get(name.title())
    return value


class HttpClient:
    """公开 HTTPS 客户端：每 host 共享限流、有界超时、抖动重试与 Retry-After。"""

    def __init__(
        self,
        session: Optional[Any] = None,
        limiters: Optional[Mapping[str, HostRateLimiter]] = None,
        timeout: Any = HTTP_TIMEOUT,
        max_retries: int = MAX_RETRIES,
        sleep: Optional[Callable[[float], None]] = None,
        jitter: Optional[Callable[[], float]] = None,
    ) -> None:
        self.session = session or requests.Session()
        if hasattr(self.session, "trust_env"):
            self.session.trust_env = False
        if hasattr(self.session, "headers"):
            self.session.headers.update({"User-Agent": UA, "Referer": "https://www.cnindex.com.cn/"})
        self._limiters = dict(limiters or {})
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.sleep = sleep or time.sleep
        self.jitter = jitter or (lambda: random.uniform(0.05, 0.25))

    def _limiter(self, host: str) -> HostRateLimiter:
        return self._limiters.get(host) or get_shared_host_limiter(host)

    def _backoff(self, attempt: int) -> float:
        return min(2.0 ** attempt, 8.0) + max(0.0, float(self.jitter()))

    def get_text(self, url: str, params: Optional[Mapping[str, Any]] = None) -> tuple[str, dict[str, Any]]:
        validate_public_url(url)
        host = (urlsplit(url).hostname or "").lower()
        limiter = self._limiter(host)
        last_error: Optional[BaseException] = None
        for attempt in range(self.max_retries + 1):
            limiter.wait()
            try:
                response = self.session.get(
                    url,
                    params=dict(params or {}),
                    timeout=self.timeout,
                    allow_redirects=False,
                )
            except (requests.RequestException, OSError) as exc:
                last_error = exc
                if attempt >= self.max_retries:
                    raise UpstreamError(f"request_failed:{type(exc).__name__}") from exc
                self.sleep(self._backoff(attempt))
                continue
            status = int(getattr(response, "status_code", 0) or 0)
            if status in (301, 302, 303, 307, 308):
                raise UpstreamStop("redirect_not_allowed", url=url, status=status, attempts=attempt + 1)
            if status == 403:
                raise UpstreamStop("forbidden_403", url=url, status=403, attempts=attempt + 1)
            if status == 429:
                retry_after = _parse_retry_after(_header(response, "Retry-After"))
                if attempt >= self.max_retries:
                    raise UpstreamStop("persistent_429", url=url, status=429, attempts=attempt + 1)
                if retry_after is not None:
                    if retry_after > MAX_RETRY_AFTER:
                        raise UpstreamStop("retry_after_exceeds_bound", url=url, status=429, attempts=attempt + 1)
                    self.sleep(retry_after)
                else:
                    self.sleep(self._backoff(attempt))
                continue
            if status in (500, 502, 503, 504):
                if attempt >= self.max_retries:
                    raise UpstreamError(f"http_{status}")
                retry_after = _parse_retry_after(_header(response, "Retry-After"))
                if retry_after is not None:
                    if retry_after > MAX_RETRY_AFTER:
                        raise UpstreamStop("retry_after_exceeds_bound", url=url, status=status, attempts=attempt + 1)
                    self.sleep(retry_after)
                else:
                    self.sleep(self._backoff(attempt))
                continue
            if status != 200:
                raise UpstreamError(f"http_{status}")
            content_type = _header(response, "Content-Type")
            content_length = _header(response, "Content-Length")
            if content_length is not None:
                try:
                    if int(content_length) > MAX_BODY_BYTES:
                        raise UpstreamStop("response_too_large", url=url, status=status, attempts=attempt + 1)
                except ValueError:
                    pass
            content = getattr(response, "content", None)
            if content is None:
                text_value = getattr(response, "text", "")
                raw = text_value.encode("utf-8") if isinstance(text_value, str) else bytes(text_value or b"")
            elif isinstance(content, str):
                raw = content.encode("utf-8")
            else:
                raw = bytes(content)
            if len(raw) > MAX_BODY_BYTES:
                raise UpstreamStop("response_too_large", url=url, status=status, attempts=attempt + 1)
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise UpstreamStop("invalid_utf8", url=url, status=status, attempts=attempt + 1) from exc
            return text, {
                "status_code": status,
                "content_type": content_type,
                "captured_at": now_iso(),
                "url": url,
            }
        raise UpstreamError(f"request_failed:{type(last_error).__name__ if last_error else 'unknown'}")


def _canonical_params(params: Optional[Mapping[str, Any]]) -> dict[str, str]:
    return {str(k): "" if v is None else str(v) for k, v in sorted((params or {}).items(), key=lambda p: str(p[0]))}


class ResponseCache:
    """每个成功且通过校验的公开响应的原子缓存；含 captured_at 与 body_sha256。"""

    def __init__(self, cache_dir: Path | str) -> None:
        self.dir = Path(cache_dir)

    def key_for(self, url: str, params: Optional[Mapping[str, Any]] = None) -> str:
        payload = {"url": url, "params": _canonical_params(params)}
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def path_for(self, key: str) -> Path:
        return self.dir / f"response-{key}.json"

    def _hash(self, body: str) -> str:
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    def load(self, key: str) -> Optional[dict[str, Any]]:
        path = self.path_for(key)
        if not path.exists():
            return None
        try:
            entry = json.loads(path.read_text("utf-8"))
        except Exception as exc:
            raise CacheError("cache_corrupt") from exc
        if not isinstance(entry, dict):
            raise CacheError("cache_corrupt")
        body = entry.get("body")
        if not isinstance(body, str):
            raise CacheError("cache_body_missing")
        if entry.get("body_sha256") != self._hash(body):
            raise CacheError("cache_hash_mismatch")
        captured_at = entry.get("captured_at")
        if not isinstance(captured_at, str) or not captured_at.strip():
            raise CacheError("cache_captured_at_missing")
        try:
            datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise CacheError("cache_captured_at_invalid") from exc
        if entry.get("cache_key") != key:
            raise CacheError("cache_key_mismatch")
        return entry

    def save(
        self,
        url: str,
        params: Optional[Mapping[str, Any]],
        captured_at: str,
        body: str,
        content_type: Optional[str] = None,
    ) -> dict[str, Any]:
        key = self.key_for(url, params)
        entry = {
            "version": 1,
            "cache_key": key,
            "url": validate_public_url(url),
            "params": _canonical_params(params),
            "captured_at": captured_at,
            "body_sha256": self._hash(body),
            "content_type": content_type,
            "body": body,
        }
        self.dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".cni-cache-", suffix=".tmp", dir=str(self.dir))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(entry, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.path_for(key))
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
            raise
        return {
            "cache_key": key,
            "url": entry["url"],
            "params": entry["params"],
            "captured_at": captured_at,
            "body_sha256": entry["body_sha256"],
            "content_type": content_type,
            "from_cache": False,
        }


class CniFetcher:
    def __init__(
        self,
        cache: ResponseCache,
        client: HttpClient,
        *,
        offline: bool = False,
        refresh: bool = False,
    ) -> None:
        self.cache = cache
        self.client = client
        self.offline = bool(offline)
        self.refresh = bool(refresh)
        if self.offline and self.refresh:
            raise ValidationError("offline_refresh_conflict")
        self.stats = {"hits": 0, "misses": 0, "writes": 0, "replays": 0, "cache_errors": 0}

    def fetch_validated(
        self,
        url: str,
        params: Optional[Mapping[str, Any]],
        validator: Callable[[Any], Any],
    ) -> tuple[Any, Any, dict[str, Any]]:
        url = validate_public_url(url)
        params = dict(params or {})
        key = self.cache.key_for(url, params)
        if not self.refresh:
            entry = None
            try:
                entry = self.cache.load(key)
            except CacheError:
                if self.offline:
                    raise
                self.stats["cache_errors"] += 1
            if entry is not None:
                valid_entry = entry.get("url") == url and _canonical_params(entry.get("params")) == _canonical_params(params)
                if not valid_entry:
                    if self.offline:
                        raise CacheError("cache_request_mismatch")
                    self.stats["cache_errors"] += 1
                else:
                    try:
                        payload = json.loads(entry["body"])
                        parsed = validator(payload)
                    except (ValueError, ValidationError) as exc:
                        if self.offline:
                            raise CacheError("cache_validation_failed") from exc
                        self.stats["cache_errors"] += 1
                    else:
                        self.stats["hits"] += 1
                        if self.offline:
                            self.stats["replays"] += 1
                        meta = {
                            "url": url,
                            "params": params,
                            "cache_key": key,
                            "captured_at": entry["captured_at"],
                            "body_sha256": entry["body_sha256"],
                            "content_type": entry.get("content_type"),
                            "from_cache": True,
                        }
                        return payload, parsed, meta
        if self.offline:
            self.stats["misses"] += 1
            raise OfflineCacheMiss(f"cache_miss:{key}")
        self.stats["misses"] += 1
        text, http_meta = self.client.get_text(url, params)
        try:
            payload = json.loads(text)
        except ValueError as exc:
            raise UpstreamStop("invalid_json", url=url) from exc
        try:
            parsed = validator(payload)
        except ValidationError as exc:
            raise UpstreamStop(f"anomaly:{exc}", url=url) from exc
        saved = self.cache.save(url, params, http_meta["captured_at"], text, http_meta.get("content_type"))
        self.stats["writes"] += 1
        saved["from_cache"] = False
        return payload, parsed, saved


# ---------- 数据库写入（全部参数绑定；仅 apply 且安全库） ----------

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


def _insert_observation(conn: Any, dataset: str, symbol: str, source: str, effective_date: date, payload: Mapping[str, Any]) -> None:
    body = json.dumps(_json_safe(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO bp_etl_observation
                (dataset, symbol, source, effective_date, payload)
            VALUES (%s, %s, %s, %s, %s::jsonb)
            """,
            (dataset, symbol, source, effective_date, body),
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
                (%s, %s, 'none', 'index', TRUE, TRUE, '399001', TRUE,
                 '国证/深证指数', 'index_quote', FALSE, FALSE)
            ON CONFLICT (code) DO NOTHING
            """,
            (SOURCE, "国证/深证官网 indexList + 日线（cni_index, bfq）"),
        )


def get_existing_masters(conn: Any, codes: Sequence[str]) -> dict[str, dict[str, Any]]:
    if not codes:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT index_code, market, name, short_name, is_active, is_tracked
            FROM bp_index_master
            WHERE index_code = ANY(%s)
            """,
            (list(codes),),
        )
        rows = cur.fetchall()
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        out[str(row[0])] = {
            "index_code": str(row[0]),
            "market": row[1],
            "name": row[2],
            "short_name": row[3],
            "is_active": bool(row[4]) if row[4] is not None else False,
            "is_tracked": bool(row[5]) if row[5] is not None else False,
        }
    return out


def get_existing_latest_quote(conn: Any, code: str) -> Optional[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT trade_date, close
            FROM bp_index_quote_daily
            WHERE symbol = %s AND source = %s AND adjust = %s AND close IS NOT NULL
            ORDER BY trade_date DESC
            LIMIT 1
            """,
            (code, SOURCE, ADJUST),
        )
        row = cur.fetchone()
    if not row or row[0] is None or _safe_float(row[1]) is None:
        return None
    return {"trade_date": row[0], "close": float(_safe_float(row[1]) or 0.0)}


def get_existing_quotes(conn: Any, code: str, dates: Sequence[date]) -> dict[date, dict[str, Any]]:
    if not dates:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT trade_date, category, name, open, high, low, close,
                   volume, amount, turnover_rate, pct_change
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
            "category": row[1],
            "name": row[2],
            "open": _safe_float(row[3]),
            "high": _safe_float(row[4]),
            "low": _safe_float(row[5]),
            "close": _safe_float(row[6]),
            "volume": int(row[7]) if row[7] is not None else None,
            "amount": _safe_float(row[8]),
            "turnover_rate": _safe_float(row[9]),
            "pct_change": _safe_float(row[10]),
        }
    return out


def _cache_ref(meta: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    if not isinstance(meta, Mapping):
        return None
    return {
        "cache_key": meta.get("cache_key"),
        "captured_at": meta.get("captured_at"),
        "body_sha256": meta.get("body_sha256"),
        "from_cache": bool(meta.get("from_cache")),
    }


def _captured_date(captured_at: Optional[str]) -> date:
    if captured_at:
        try:
            dt = datetime.fromisoformat(str(captured_at).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(CN).date()
        except ValueError:
            pass
    return today_cn()


def _update_sql(table: str, columns: Sequence[str], where: str) -> str:
    safe = set(MASTER_COLUMNS) | set(QUOTE_COLUMNS)
    for col in columns:
        if col not in safe:
            raise ValidationError("unsafe_column")
    assignments = ", ".join(f"{col} = %({col})s" for col in columns) + ", updated_at = now()"
    return f"UPDATE {table} SET {assignments} WHERE {where}"


def apply_code(
    conn: Any,
    code: str,
    master_row: Mapping[str, Any],
    history_rows: Sequence[Mapping[str, Any]],
    existing_master: Optional[Mapping[str, Any]],
    verified_date: Optional[date],
    *,
    master_metas: Sequence[Mapping[str, Any]],
    history_meta: Optional[Mapping[str, Any]],
    close_check: Mapping[str, Any],
    window: Mapping[str, Any],
    master_only: bool,
) -> dict[str, int]:
    """单标的原子写库：主档/行情/观测在同一事务内。"""
    assert_safe_database(conn)
    market = str(master_row["market"])
    name = str(master_row.get("name") or "")
    short_name = master_row.get("short_name")
    if not name:
        raise ValidationError("master_name_missing")

    existing_market = (existing_master or {}).get("market")
    existing_market_norm = str(existing_market or "").strip().upper()
    if existing_master is not None and existing_market_norm not in ("", market.upper()):
        raise ValidationError(f"market_conflict:{existing_market}")

    existing_active = bool((existing_master or {}).get("is_active"))
    existing_tracked = bool((existing_master or {}).get("is_tracked"))
    effective_active = existing_active or bool(verified_date)
    effective_tracked = existing_tracked or bool(verified_date)

    master_insert = existing_master is None
    master_updates: dict[str, Any] = {}
    if existing_master is not None:
        if not existing_market_norm:
            master_updates["market"] = market
        if existing_master.get("name") != name:
            master_updates["name"] = name
        if short_name is not None and existing_master.get("short_name") != short_name:
            master_updates["short_name"] = short_name
        if effective_active != existing_active:
            master_updates["is_active"] = effective_active
        if effective_tracked != existing_tracked:
            master_updates["is_tracked"] = effective_tracked

    rows = [dict(row) for row in history_rows]
    for row in rows:
        row["name"] = name
        row["source"] = SOURCE
        row["adjust"] = ADJUST
        row["category"] = CATEGORY
        row["symbol"] = code
        row["turnover_rate"] = row.get("turnover_rate")

    try:
        conn.commit()
    except Exception:
        pass

    with conn.transaction():
        dates = [row["trade_date"] for row in rows]
        existing_quotes = get_existing_quotes(conn, code, dates) if rows else {}
        new_rows: list[dict[str, Any]] = []
        changed_rows: list[tuple[dict[str, Any], dict[str, Any], list[str]]] = []
        unchanged = 0
        for row in rows:
            old = existing_quotes.get(row["trade_date"])
            if old is None:
                new_rows.append(row)
                continue
            cols = [col for col in QUOTE_COLUMNS if not _same_value(old.get(col), row.get(col))]
            if cols:
                changed_rows.append((row, old, cols))
            else:
                unchanged += 1

        if master_insert:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO bp_index_master
                        (index_code, market, name, short_name, base_date, base_point, intro,
                         is_active, is_tracked, methodology_url, methodology_summary,
                         methodology_checked_at)
                    VALUES (%s, %s, %s, %s, NULL, NULL, NULL, %s, %s, NULL, NULL, NULL)
                    ON CONFLICT (index_code) DO NOTHING
                    RETURNING index_code
                    """,
                    (code, market, name, short_name, effective_active, effective_tracked),
                )
                if cur.fetchone() is None:
                    raise ValidationError("master_conflict")
        elif master_updates:
            cols = [col for col in MASTER_COLUMNS if col in master_updates]
            params = dict(master_updates)
            params.update({"index_code": code, "target_market": market})
            sql = _update_sql(
                "bp_index_master",
                cols,
                "index_code = %(index_code)s AND (market IS NULL OR market = '' OR upper(market) = upper(%(target_market)s))",
            )
            with conn.cursor() as cur:
                cur.execute(sql, params)
                if cur.rowcount == 0:
                    raise ValidationError("master_update_conflict")

        if new_rows:
            payload = [
                {
                    "trade_date": row["trade_date"],
                    "symbol": code,
                    "source": SOURCE,
                    "adjust": ADJUST,
                    "category": CATEGORY,
                    "name": name,
                    "open": row.get("open"),
                    "high": row.get("high"),
                    "low": row.get("low"),
                    "close": row.get("close"),
                    "volume": row.get("volume"),
                    "amount": row.get("amount"),
                    "turnover_rate": row.get("turnover_rate"),
                    "pct_change": row.get("pct_change"),
                }
                for row in new_rows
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

        for row, old, cols in changed_rows:
            params = {col: row.get(col) for col in cols}
            params.update({
                "symbol": code,
                "source": SOURCE,
                "adjust": ADJUST,
                "trade_date": row["trade_date"],
            })
            sql = _update_sql(
                "bp_index_quote_daily",
                cols,
                "symbol = %(symbol)s AND source = %(source)s AND adjust = %(adjust)s AND trade_date = %(trade_date)s",
            )
            with conn.cursor() as cur:
                cur.execute(sql, params)
                if cur.rowcount == 0:
                    raise ValidationError("quote_update_missing")

        history_ref = _cache_ref(history_meta)
        for row, old, cols in changed_rows:
            _insert_observation(
                conn,
                "cni_index_quote_revision",
                code,
                SOURCE,
                row["trade_date"],
                {
                    "kind": "quote_revision",
                    "symbol": code,
                    "source": SOURCE,
                    "adjust": ADJUST,
                    "trade_date": row["trade_date"].isoformat(),
                    "changed_columns": cols,
                    "old": {col: old.get(col) for col in cols},
                    "new": {col: row.get(col) for col in cols},
                    "cache": history_ref,
                },
            )

        manifest_needed = bool(new_rows or changed_rows or master_insert or master_updates or master_only)
        if manifest_needed:
            observed_at = (master_metas[0].get("captured_at") if master_metas else None) or now_iso()
            effective_date = verified_date or (rows[-1]["trade_date"] if rows else _captured_date(observed_at))
            _insert_observation(
                conn,
                "cni_index_series_manifest",
                code,
                SOURCE,
                effective_date,
                {
                    "kind": "series_manifest",
                    "identity": {
                        "index_code": code,
                        "market": market,
                        "name": name,
                        "short_name": short_name,
                        "source": SOURCE,
                        "adjust": ADJUST,
                    },
                    "window": dict(window),
                    "units": {
                        "amount": "yuan (source amount * 1e8)",
                        "volume": "shares (source volume * 1e6)",
                        "pct_change": "percentage points",
                    },
                    "fetched": {
                        "history_rows": len(rows),
                        "master_rows": 1,
                        "master_only": bool(master_only),
                    },
                    "writes": {
                        "master_inserted": int(master_insert),
                        "master_updated": int(bool(master_updates)),
                        "quotes_new": len(new_rows),
                        "quotes_updated": len(changed_rows),
                        "quotes_unchanged": unchanged,
                    },
                    "verified_publication_date": verified_date.isoformat() if verified_date else None,
                    "active": bool(verified_date),
                    "cache": {
                        "master_pages": [_cache_ref(m) for m in master_metas],
                        "history": history_ref,
                    },
                    "master_observed": {
                        "observed_at": observed_at,
                        "valuation_dated": False,
                        "note": "主档无确认日期：仅记录为已观测，不写入带日期估值/TTM",
                        "raw": master_row.get("raw"),
                        "master_close": master_row.get("master_close"),
                        "percent_points_observed": master_row.get("percent_points_observed"),
                        "pe_static_observed": master_row.get("pe_static_observed"),
                        "pe_dynamic_observed": master_row.get("pe_dynamic_observed"),
                        "pb_observed": master_row.get("pb_observed"),
                        "volume_observed": master_row.get("volume_observed"),
                        "amount_observed": master_row.get("amount_observed"),
                        "samplesize_observed": master_row.get("samplesize_observed"),
                    },
                    "master_close_check": dict(close_check),
                },
            )

    return {
        "master_inserted": int(master_insert),
        "master_updated": int(bool(master_updates)),
        "quotes_new": len(new_rows),
        "quotes_updated": len(changed_rows),
        "quotes_unchanged": unchanged,
        "observations": int(manifest_needed) + len(changed_rows),
        "revisions": len(changed_rows),
    }


# ---------- 任务编排 ----------

def _emit(progress: Optional[Callable[[dict[str, Any]], None]], event: Mapping[str, Any]) -> None:
    if progress is None:
        return
    try:
        progress(dict(event, ts=now_iso()))
    except Exception:
        pass


def _cache_ref_list(metas: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [ref for ref in (_cache_ref(m) for m in metas) if ref is not None]


def fetch_master_list(
    fetcher: CniFetcher,
    *,
    page_size: int = 2000,
    progress: Optional[Callable[[dict[str, Any]], None]] = None,
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]], dict[str, Any]]:
    all_rows: list[dict[str, Any]] = []
    errors: list[str] = []
    metas: list[dict[str, Any]] = []
    total: Optional[int] = None
    page = 1
    while True:
        params = {"channelCode": "-1", "rows": page_size, "pageNum": page}
        _, parsed, meta = fetcher.fetch_validated(MASTER_URL, params, parse_master_payload)
        rows, page_errors, pmeta = parsed
        metas.append(meta)
        errors.extend(page_errors)
        if total is None:
            total = int(pmeta["total"])
        elif int(pmeta["total"]) != total:
            raise UpstreamStop("anomaly:master_total_changed")
        all_rows.extend(rows)
        _emit(progress, {
            "event": "master_page",
            "page": page,
            "rows": len(rows),
            "total": total,
            "from_cache": bool(meta.get("from_cache")),
        })
        if len(all_rows) >= total:
            break
        if not rows or int(pmeta.get("raw_rows") or 0) == 0:
            raise UpstreamStop("anomaly:master_incomplete")
        page += 1
        if page > 1000:
            raise UpstreamStop("anomaly:master_pages_exceeded")
    seen: set[str] = set()
    for row in all_rows:
        code = row["index_code"]
        if code in seen:
            raise UpstreamStop(f"anomaly:duplicate_master_code:{code}")
        seen.add(code)
    return all_rows, errors, metas, {"total": int(total or 0), "rows": len(all_rows), "pages": page}


def _new_code_result(code: str, market: Optional[str]) -> dict[str, Any]:
    return {
        "code": code,
        "market": market,
        "status": "ok",
        "fatal": False,
        "fetched": {"master": 0, "history_rows": 0, "history_raw_rows": 0},
        "written": {
            "master_inserted": 0,
            "master_updated": 0,
            "quotes_new": 0,
            "quotes_updated": 0,
            "quotes_unchanged": 0,
            "observations": 0,
            "revisions": 0,
        },
        "verified_publication_date": None,
        "master_close_check": None,
        "row_errors": [],
        "row_error_count": 0,
        "errors": [],
        "failure_codes": [],
    }


def _add_code_error(
    result: dict[str, Any],
    stage: str,
    error_code: str,
    *,
    exc: Optional[BaseException] = None,
    message: Optional[str] = None,
    fatal: bool = False,
) -> None:
    result["failure_codes"].append(error_code)
    if fatal:
        result["fatal"] = True
    entry: dict[str, Any] = {
        "error_code": error_code,
        "stage": stage,
        "message": message or safe_message(exc, error_code),
    }
    if exc is not None and not isinstance(exc, (ValidationError, UpstreamError, CacheError)):
        entry["traceback"] = safe_traceback(exc)
    result["errors"].append(entry)


def run_sync(
    conn: Any,
    *,
    all_codes: bool = False,
    codes: Sequence[str] = (),
    start: Optional[date] = None,
    end: Optional[date] = None,
    cache_dir: Path | str,
    apply: bool = False,
    fetch_only: bool = False,
    offline: bool = False,
    refresh: bool = False,
    master_only: bool = False,
    max_codes: Optional[int] = None,
    today: Optional[date] = None,
    client: Optional[HttpClient] = None,
    cache: Optional[ResponseCache] = None,
    progress: Optional[Callable[[dict[str, Any]], None]] = None,
) -> dict[str, Any]:
    started_at = now_iso()
    started_clock = time.perf_counter()
    today = today or today_cn()
    start = start or DEFAULT_START
    end = end or today
    if start < MIN_DATE or end > MAX_DATE or start > end:
        raise ValidationError("invalid_date_window")
    if offline and refresh:
        raise ValidationError("offline_refresh_conflict")
    if apply and fetch_only:
        raise ValidationError("apply_and_fetch_only_conflict")
    if not cache_dir or not str(cache_dir).strip():
        raise ValidationError("cache_dir_required")
    if max_codes is not None and int(max_codes) < 1:
        raise ValidationError("max_codes_invalid")
    if fetch_only:
        conn = None
    if apply:
        if conn is None:
            raise ValidationError("apply_requires_connection")
        assert_safe_database(conn)
    if not all_codes and not codes:
        raise ValidationError("codes_or_all_required")
    normalized_codes: list[str] = []
    for item in codes or []:
        code = validate_code(item)
        if code not in normalized_codes:
            normalized_codes.append(code)

    cache_obj = cache or ResponseCache(cache_dir)
    client_obj = client or HttpClient()
    fetcher = CniFetcher(cache_obj, client_obj, offline=offline, refresh=refresh)
    db_name = current_database(conn) if conn is not None else None
    global_failures: list[dict[str, Any]] = []
    code_results: list[dict[str, Any]] = []
    stop_reason: Optional[str] = None
    master_rows: list[dict[str, Any]] = []
    master_errors: list[str] = []
    master_meta: dict[str, Any] = {"total": 0, "rows": 0, "pages": 0}
    truncated = 0

    def add_global(stage: str, error_code: str, *, exc: Optional[BaseException] = None, message: Optional[str] = None) -> None:
        entry: dict[str, Any] = {
            "code": None,
            "error_code": error_code,
            "stage": stage,
            "message": message or safe_message(exc, error_code),
        }
        if exc is not None and not isinstance(exc, (ValidationError, UpstreamError, CacheError)):
            entry["traceback"] = safe_traceback(exc)
        global_failures.append(entry)

    def finalize() -> dict[str, Any]:
        counts = {
            "codes_total": len(code_results),
            "codes_ok": sum(1 for r in code_results if r["status"] == "ok"),
            "codes_partial": sum(1 for r in code_results if r["status"] == "partial"),
            "codes_failed": sum(1 for r in code_results if r["status"] == "failed"),
            "codes_skipped": sum(1 for r in code_results if r["status"] == "skipped"),
            "master_rows": len(master_rows),
            "master_row_errors": len(master_errors),
            "history_rows_fetched": sum(int(r["fetched"].get("history_rows") or 0) for r in code_results),
            "history_raw_rows": sum(int(r["fetched"].get("history_raw_rows") or 0) for r in code_results),
            "quotes_new": sum(int(r["written"].get("quotes_new") or 0) for r in code_results),
            "quotes_updated": sum(int(r["written"].get("quotes_updated") or 0) for r in code_results),
            "quotes_unchanged": sum(int(r["written"].get("quotes_unchanged") or 0) for r in code_results),
            "observations_written": sum(int(r["written"].get("observations") or 0) for r in code_results),
            "revisions_written": sum(int(r["written"].get("revisions") or 0) for r in code_results),
            "master_inserted": sum(int(r["written"].get("master_inserted") or 0) for r in code_results),
            "master_updated": sum(int(r["written"].get("master_updated") or 0) for r in code_results),
        }
        failures = list(global_failures)
        for result in code_results:
            for error in result["errors"]:
                failures.append(dict(error, code=result["code"]))
        failed_codes = sorted(r["code"] for r in code_results if r["status"] == "failed")
        skipped_codes = sorted(r["code"] for r in code_results if r["status"] == "skipped")
        partial_codes = sorted(r["code"] for r in code_results if r["status"] == "partial")
        if not code_results and not global_failures:
            status = "empty"
        elif stop_reason or (code_results and len(failed_codes) == len(code_results)) or (not code_results and global_failures):
            status = "failed"
        elif global_failures or failed_codes or partial_codes or skipped_codes:
            status = "partial" if counts["codes_ok"] or counts["codes_partial"] else "failed"
        else:
            status = "ok"
        finished_at = now_iso()
        result = {
            "status": status,
            "database": db_name,
            "mode": {
                "all": bool(all_codes),
                "codes": normalized_codes,
                "apply": bool(apply),
                "fetch_only": bool(fetch_only),
                "offline": bool(offline),
                "refresh": bool(refresh),
                "master_only": bool(master_only),
                "max_codes": max_codes,
            },
            "window": {"start": start.isoformat(), "end": end.isoformat(), "today_cn": today.isoformat()},
            "counts": counts,
            "codes": code_results,
            "failures": failures,
            "global_failures": global_failures,
            "failed_codes": failed_codes,
            "partial_codes": partial_codes,
            "skipped_codes": skipped_codes,
            "stop_reason": stop_reason,
            "truncated_codes": truncated,
            "cache": {"dir": str(cache_obj.dir), "stats": dict(fetcher.stats)},
            "audit": {
                "started_at": started_at,
                "finished_at": finished_at,
                "duration_ms": max(0, int((time.perf_counter() - started_clock) * 1000)),
                "source": SOURCE,
                "adjust": ADJUST,
                "rate_limit_rps": 1.0 / RATE_LIMIT_SECONDS,
                "http_timeout": HTTP_TIMEOUT,
                "max_retries": MAX_RETRIES,
                "master": master_meta,
                "master_row_errors": master_errors[:20],
                "rights_note": "仅使用公开端点；不对数据权利作任何假设",
            },
        }
        _emit(progress, {
            "event": "run_done",
            "status": status,
            "counts": counts,
            "failed_codes": failed_codes,
            "skipped_codes": skipped_codes,
            "stop_reason": stop_reason,
        })
        return result

    _emit(progress, {"event": "master_fetch_start", "url": MASTER_URL})
    try:
        master_rows, master_errors, master_metas, master_meta = fetch_master_list(fetcher, progress=progress)
    except UpstreamStop as exc:
        stop_reason = exc.reason
        add_global("master", "UPSTREAM_STOP", exc=exc)
        return finalize()
    except (UpstreamError, CacheError, ValidationError) as exc:
        add_global("master", "MASTER_FETCH_FAILED", exc=exc)
        return finalize()
    except Exception as exc:
        add_global("master", "MASTER_FETCH_FAILED", exc=exc)
        return finalize()
    _emit(progress, {
        "event": "master_fetch_done",
        "rows": len(master_rows),
        "total": master_meta.get("total"),
        "row_errors": len(master_errors),
    })

    master_by_code = {row["index_code"]: row for row in master_rows}
    selected: list[dict[str, Any]] = []
    if all_codes:
        selected = [master_by_code[c] for c in sorted(master_by_code)]
    else:
        for code in normalized_codes:
            row = master_by_code.get(code)
            if row is None:
                missing = _new_code_result(code, None)
                _add_code_error(missing, "master", "MASTER_NOT_FOUND", message=f"indexList 未返回 {code}")
                missing["status"] = "failed"
                code_results.append(missing)
            else:
                selected.append(row)
    if max_codes is not None and len(selected) > int(max_codes):
        truncated = len(selected) - int(max_codes)
        selected = selected[:int(max_codes)]

    try:
        existing_masters = get_existing_masters(conn, [r["index_code"] for r in selected]) if conn is not None and selected else {}
    except Exception as exc:
        add_global("db_read", "DB_READ_FAILED", exc=exc)
        if apply:
            stop_reason = "db_read_failed"
            return finalize()
        existing_masters = {}
    if apply and conn is not None and selected:
        try:
            try:
                conn.commit()
            except Exception:
                pass
            with conn.transaction():
                ensure_source(conn)
        except Exception as exc:
            add_global("db_source", "SOURCE_ENSURE_FAILED", exc=exc)
            stop_reason = "source_ensure_failed"
            return finalize()

    total_selected = len(selected)
    for idx, master_row in enumerate(selected, 1):
        code = master_row["index_code"]
        market = master_row["market"]
        existing = existing_masters.get(code)
        code_result = _new_code_result(code, market)
        _emit(progress, {
            "event": "code_start",
            "index": idx,
            "total": total_selected,
            "code": code,
            "market": market,
        })
        existing_market = str((existing or {}).get("market") or "").strip().upper()
        if existing_market and existing_market != market.upper():
            _add_code_error(
                code_result,
                "master",
                "MARKET_CONFLICT",
                message=f"existing market={existing_market} conflicts target={market}; skipped",
            )
            code_result["status"] = "skipped"
            code_results.append(code_result)
            _emit(progress, {"event": "code_done", "code": code, "status": "skipped"})
            continue

        rows: list[dict[str, Any]] = []
        row_errors: list[str] = []
        history_meta: Optional[dict[str, Any]] = None
        history_parsed_meta: Optional[dict[str, Any]] = None
        latest_existing: Optional[dict[str, Any]] = None
        try:
            if master_only:
                if conn is not None:
                    latest_existing = get_existing_latest_quote(conn, code)
                verified_date = latest_existing["trade_date"] if latest_existing else None
                close_check = verify_master_close(master_row, [], fallback_latest=latest_existing)
            else:
                params = {
                    "indexCode": code,
                    "startDate": start.isoformat(),
                    "endDate": end.isoformat(),
                    "frequency": "day",
                }
                _, parsed, history_meta = fetcher.fetch_validated(
                    HISTORY_URL,
                    params,
                    lambda p, c=code: parse_history_payload(p, c, start, end),
                )
                rows, row_errors, history_parsed_meta = parsed
                for row in rows:
                    row["name"] = master_row["name"]
                if row_errors:
                    code_result["row_errors"] = row_errors[:20]
                    code_result["row_error_count"] = len(row_errors)
                    code_result["failure_codes"].append("ROW_VALIDATION_SKIPPED")
                verified_date = max((row["trade_date"] for row in rows), default=None)
                if verified_date is None and conn is not None:
                    latest_existing = get_existing_latest_quote(conn, code)
                    verified_date = latest_existing["trade_date"] if latest_existing else None
                close_check = verify_master_close(
                    master_row,
                    rows,
                    fallback_latest=latest_existing if not rows else None,
                )
        except UpstreamStop as exc:
            _add_code_error(code_result, "history", "UPSTREAM_STOP", exc=exc, fatal=True)
            code_result["status"] = "failed"
            code_results.append(code_result)
            stop_reason = exc.reason
            _emit(progress, {
                "event": "code_done",
                "code": code,
                "status": "failed",
                "error": exc.reason,
                "stop": True,
            })
            break
        except OfflineCacheMiss as exc:
            _add_code_error(code_result, "history", "CACHE_MISS", exc=exc)
            code_result["status"] = "failed"
            code_results.append(code_result)
            _emit(progress, {"event": "code_done", "code": code, "status": "failed", "error": "cache_miss"})
            continue
        except (UpstreamError, CacheError) as exc:
            _add_code_error(code_result, "history", "HISTORY_FETCH_FAILED", exc=exc)
            code_result["status"] = "failed"
            code_results.append(code_result)
            _emit(progress, {"event": "code_done", "code": code, "status": "failed"})
            continue
        except Exception as exc:
            _add_code_error(code_result, "history", "HISTORY_FETCH_FAILED", exc=exc, fatal=True)
            code_result["status"] = "failed"
            code_results.append(code_result)
            _emit(progress, {"event": "code_done", "code": code, "status": "failed"})
            continue

        code_result["fetched"]["master"] = 1
        code_result["fetched"]["history_rows"] = len(rows)
        code_result["fetched"]["history_raw_rows"] = int((history_parsed_meta or {}).get("raw_rows") or 0)
        code_result["verified_publication_date"] = verified_date.isoformat() if verified_date else None
        code_result["master_close_check"] = close_check

        if apply and conn is not None:
            try:
                writes = apply_code(
                    conn,
                    code,
                    master_row,
                    rows,
                    existing,
                    verified_date,
                    master_metas=master_metas,
                    history_meta=history_meta,
                    close_check=close_check,
                    window={"start": start.isoformat(), "end": end.isoformat()},
                    master_only=master_only,
                )
                code_result["written"].update(writes)
            except ValidationError as exc:
                _add_code_error(code_result, "apply", "DB_WRITE_FAILED", exc=exc)
                code_result["status"] = "failed"
            except Exception as exc:
                _add_code_error(code_result, "apply", "DB_WRITE_FAILED", exc=exc, fatal=True)
                code_result["status"] = "failed"

        if code_result["status"] != "failed":
            if code_result["failure_codes"]:
                code_result["status"] = "partial"
            else:
                code_result["status"] = "ok"
        code_results.append(code_result)
        _emit(progress, {
            "event": "code_done",
            "code": code,
            "status": code_result["status"],
            "history_rows": len(rows),
            "quotes_new": code_result["written"].get("quotes_new", 0),
            "quotes_updated": code_result["written"].get("quotes_updated", 0),
            "observations": code_result["written"].get("observations", 0),
        })
    return finalize()
