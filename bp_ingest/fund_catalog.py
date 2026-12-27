"""基金目录、pingzhongdata 解析、本地 ODS 缓存与批量入库核心。

约束：不读取 .env，不依赖全局数据库导入；只解析 JSON/JS 字面量，不执行 JS；
所有上游请求使用公共 HTTPS、每主机独立令牌桶且最低间隔 1 秒。
"""
from __future__ import annotations

import gzip
import hashlib
import ipaddress
import json
import math
import os
import random
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

SOURCE_CATALOG = "em_fund_catalog"
SOURCE_PINGZHONG = "em_pingzhongdata"
CATALOG_URL = "https://fund.eastmoney.com/js/fundcode_search.js"
PINGZHONG_URL_TEMPLATE = "https://fund.eastmoney.com/pingzhongdata/{fund_code}.js"
SH_TZ = timezone(timedelta(hours=8), "Asia/Shanghai")
CODE_RE = re.compile(r"^[0-9]{6}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
CACHE_NAME_RE = re.compile(r"^(\d{8}T\d{12}Z)_([0-9a-f]{64})\.js\.gz$")
ETF_RE = re.compile(r"(?<![A-Z0-9])ETF(?![A-Z0-9])")
LOF_RE = re.compile(r"(?<![A-Z0-9])LOF(?![A-Z0-9])")
MAX_CATALOG_BYTES = 5 * 1024 * 1024
MAX_PINGZHONG_BYTES = 8 * 1024 * 1024
DEFAULT_OVERLAP_DAYS = 7
USER_AGENT = "BalancedPortfolioFundCatalog/1.0 (+https://fund.eastmoney.com/)"
_MISSING = object()
_DECODER = json.JSONDecoder(parse_float=Decimal)


class FundCatalogError(RuntimeError):
    """基金目录同步可预期错误。"""


class CacheError(FundCatalogError):
    """本地 ODS 缓存读写/完整性错误。"""


class SourceValidationError(FundCatalogError):
    """上游响应结构或语义校验失败。"""


class CatalogParseError(SourceValidationError):
    pass


class FundPayloadError(SourceValidationError):
    pass


class UpstreamProtocolError(FundCatalogError):
    """上游响应体超限等协议异常。"""


class TransportError(FundCatalogError):
    """重试耗尽后的网络/HTTP 传输失败。"""


class UpstreamStop(FundCatalogError):
    """遇到 429/403 或需停止的上游信号。"""

    def __init__(
        self,
        reason: str,
        message: str,
        *,
        retry_after: float | None = None,
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.retry_after = retry_after
        self.status = status


class UnsafeDatabaseError(FundCatalogError):
    """目标库不在 bp_next / bp_next_* 白名单。"""


def database_is_writable(name: str) -> bool:
    return name == "bp_next" or name.startswith("bp_next_")


def ensure_writable_database(conn: Any) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
    name = str(row[0]) if row and row[0] is not None else ""
    if not database_is_writable(name):
        raise UnsafeDatabaseError(
            f"拒绝写库：当前数据库 {name!r} 不是 bp_next 或 bp_next_ 前缀库"
        )
    return name


def connect_db() -> Any:
    """使用 libpq 的 PG* 环境变量，不读取 .env 或全局配置。"""
    import psycopg

    return psycopg.connect()


def shanghai_today() -> date:
    return datetime.now(SH_TZ).date()


def ms_to_shanghai_date(value: Any) -> date:
    """东财 x 为毫秒时间戳；按上海本地午夜取业务日期。"""
    if isinstance(value, bool):
        raise ValueError("时间戳不是布尔值")
    if isinstance(value, int):
        ms = value
    elif isinstance(value, Decimal):
        if value != value.to_integral_value():
            raise ValueError("毫秒时间戳必须为整数")
        ms = int(value)
    elif isinstance(value, float):
        if not math.isfinite(value) or value != int(value):
            raise ValueError("毫秒时间戳必须为整数")
        ms = int(value)
    else:
        raise ValueError("时间戳类型异常")
    if ms <= 0 or ms >= 4102444800000:
        raise ValueError("毫秒时间戳超出范围")
    dt = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=ms)
    return dt.astimezone(SH_TZ).date()


def _decode_text(raw: bytes | str, max_bytes: int, label: str) -> str:
    if isinstance(raw, str):
        if len(raw) > max_bytes:
            raise FundPayloadError(f"{label} 文本过长")
        text = raw
    elif isinstance(raw, (bytes, bytearray)):
        data = bytes(raw)
        if len(data) > max_bytes:
            raise FundPayloadError(f"{label} 响应体过长")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise FundPayloadError(f"{label} 非 UTF-8 文本") from exc
    else:
        raise FundPayloadError(f"{label} 响应类型异常")
    if text.lstrip().startswith("<"):
        raise FundPayloadError(f"{label} 返回 HTML/WAF 而非 JS")
    return text


def _decimal_value(
    value: Any, *, positive: bool = False, nonnegative: bool = False
) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            return None
        number = Decimal(str(value))
    elif isinstance(value, str):
        text = value.strip()
        if not text or text in ("--", "-", "null", "None", "nan", "NaN"):
            return None
        try:
            number = Decimal(text)
        except InvalidOperation:
            return None
    else:
        return None
    if not number.is_finite():
        return None
    if positive and number <= 0:
        return None
    if nonnegative and number < 0:
        return None
    return number


@dataclass(frozen=True)
class CatalogEntry:
    fund_code: str
    name: str
    fund_type: str | None
    is_etf: bool
    is_lof: bool
    is_feeder: bool


@dataclass(frozen=True)
class CatalogParseResult:
    entries: tuple[CatalogEntry, ...]
    invalid_rows: tuple[str, ...] = ()


def classify_fund(name: str, fund_type: str | None) -> tuple[bool, bool, bool]:
    """返回 (is_etf, is_lof, is_feeder)；普通指数基金/联接/LOF 不当作 ETF。"""
    raw_name = name or ""
    raw_type = fund_type or ""
    upper_name = raw_name.upper()
    upper_type = raw_type.upper()
    is_lof = bool(LOF_RE.search(upper_name) or LOF_RE.search(upper_type))
    is_feeder = any(x in raw_name or x in raw_type for x in ("联接", "连接"))
    etf_evidence = bool(ETF_RE.search(upper_name) or ETF_RE.search(upper_type))
    return bool(etf_evidence and not is_lof and not is_feeder), is_lof, is_feeder


def parse_catalog_js(raw: bytes | str) -> CatalogParseResult:
    text = _decode_text(raw, MAX_CATALOG_BYTES, "fundcode_search")
    match = re.match(r"^\s*var\s+r\s*=\s*", text)
    if not match:
        raise CatalogParseError("缺少 var r = [...] 结构")
    try:
        data, end = _DECODER.raw_decode(text, match.end())
    except json.JSONDecodeError as exc:
        raise CatalogParseError("基金目录 JSON 字面量解析失败") from exc
    tail = text[end:].strip()
    if tail not in ("", ";"):
        raise CatalogParseError("基金目录尾部存在未识别内容")
    if not isinstance(data, list) or not data:
        raise CatalogParseError("基金目录为空或类型异常")

    invalid: list[str] = []
    by_code: dict[str, CatalogEntry] = {}
    for index, row in enumerate(data):
        if not isinstance(row, list) or len(row) < 4:
            invalid.append(f"row {index}: 列数不足")
            continue
        code, name, fund_type = row[0], row[2], row[3]
        if not isinstance(code, str) or not CODE_RE.fullmatch(code):
            invalid.append(f"row {index}: 代码非严格六位数字")
            continue
        if not isinstance(name, str) or not name.strip():
            invalid.append(f"row {index}: 基金名称为空")
            continue
        if not isinstance(fund_type, str):
            invalid.append(f"row {index}: 分类类型异常")
            continue
        clean_name = name.strip()
        clean_type = fund_type.strip() or None
        is_etf, is_lof, is_feeder = classify_fund(clean_name, clean_type)
        entry = CatalogEntry(code, clean_name, clean_type, is_etf, is_lof, is_feeder)
        previous = by_code.get(code)
        if previous is not None:
            if previous != entry:
                raise CatalogParseError(f"基金目录代码冲突: {code}")
            continue
        by_code[code] = entry

    if invalid and len(invalid) > max(10, len(data) // 20):
        raise CatalogParseError(f"基金目录无效行过多: {len(invalid)}/{len(data)}")
    if not by_code:
        raise CatalogParseError("基金目录无有效记录")
    return CatalogParseResult(tuple(by_code.values()), tuple(invalid))


def ordered_catalog_entries(
    entries: Sequence[CatalogEntry], codes: Sequence[str] | None = None
) -> list[CatalogEntry]:
    """优先 ETF（指数跟踪 ETF），随后全量按代码排序。"""
    by_code = {entry.fund_code: entry for entry in entries}
    if codes is None:
        selected = list(by_code.values())
    else:
        selected = [by_code[code] for code in codes if code in by_code]
    return sorted(selected, key=lambda entry: (0 if entry.is_etf else 1, entry.fund_code))


@dataclass(frozen=True)
class FundProfile:
    fund_code: str
    name: str | None
    is_money_market: bool
    manager: str | None
    fund_scale: Decimal | None
    fund_scale_as_of: date | None


@dataclass(frozen=True)
class NavObservation:
    fund_code: str
    trade_date: date
    nav: Decimal
    acc_nav: Decimal | None
    growth_pct: Decimal | None = None
    unit_money: str | None = None
    source: str = SOURCE_PINGZHONG


@dataclass(frozen=True)
class PingzhongParseResult:
    profile: FundProfile
    nav_rows: tuple[NavObservation, ...]
    invalid_rows: int = 0
    skipped_reason: str | None = None


def _extract_json_var(text: str, name: str) -> Any:
    match = re.search(r"(?<![\w])var\s+" + re.escape(name) + r"\s*=\s*", text)
    if not match:
        return _MISSING
    pos = match.end()
    while pos < len(text) and text[pos].isspace():
        pos += 1
    try:
        value, end = _DECODER.raw_decode(text, pos)
    except json.JSONDecodeError as exc:
        raise FundPayloadError(f"{name} 不是合法 JSON 字面量") from exc
    tail_pos = end
    while tail_pos < len(text) and text[tail_pos].isspace():
        tail_pos += 1
    if tail_pos < len(text) and text[tail_pos] != ";":
        raise FundPayloadError(f"{name} 赋值后缺少分号")
    return value


def _optional_json_var(text: str, name: str) -> Any:
    try:
        return _extract_json_var(text, name)
    except FundPayloadError:
        return _MISSING


def _parse_manager(value: Any) -> str | None:
    if value is _MISSING or value is None or not isinstance(value, list):
        return None
    names: list[str] = []
    for item in value:
        if isinstance(item, dict):
            name = item.get("name")
            if isinstance(name, str):
                clean = name.strip()
                if clean and clean not in names:
                    names.append(clean)
    result = ", ".join(names)
    return result[:1000] if result else None


def _parse_fund_scale(value: Any) -> tuple[Decimal | None, date | None]:
    if value is _MISSING or value is None or not isinstance(value, dict):
        return None, None
    categories = value.get("categories")
    series = value.get("series")
    if (
        not isinstance(categories, list)
        or not isinstance(series, list)
        or not categories
        or len(categories) != len(series)
    ):
        return None, None
    by_date: dict[date, Decimal] = {}
    for category, item in zip(categories, series):
        if not isinstance(category, str) or len(category) < 10:
            continue
        try:
            day = date.fromisoformat(category[:10])
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        y = _decimal_value(item.get("y"), nonnegative=True)
        if y is None:
            continue  # 缺失不是 0
        yuan = y * Decimal("100000000")
        previous = by_date.get(day)
        if previous is not None and previous != yuan:
            return None, None
        by_date[day] = yuan
    if not by_date:
        return None, None
    latest_day = max(by_date)
    return by_date[latest_day], latest_day


def _parse_nav_trend(
    items: Sequence[Any], fund_code: str
) -> tuple[dict[date, NavObservation], int]:
    invalid = 0
    total = len(items)
    by_date: dict[date, NavObservation] = {}
    for item in items:
        if not isinstance(item, dict):
            invalid += 1
            continue
        try:
            day = ms_to_shanghai_date(item.get("x"))
        except (ValueError, TypeError):
            invalid += 1
            continue
        nav = _decimal_value(item.get("y"), positive=True)
        if nav is None:
            invalid += 1
            continue
        growth = _decimal_value(item.get("equityReturn"))  # 百分点，不乘 100
        raw_unit = item.get("unitMoney")
        unit_money = raw_unit.strip()[:500] if isinstance(raw_unit, str) and raw_unit.strip() else None
        observation = NavObservation(fund_code, day, nav, None, growth, unit_money, SOURCE_PINGZHONG)
        previous = by_date.get(day)
        if previous is not None:
            if previous.nav != observation.nav:
                raise FundPayloadError(f"净值趋势同一日期冲突: {day}")
            continue
        by_date[day] = observation
    if total and not by_date:
        raise FundPayloadError("净值趋势无有效行")
    if invalid > max(10, total // 20):
        raise FundPayloadError(f"净值趋势无效行过多: {invalid}/{total}")
    return by_date, invalid


def _parse_acc_trend(items: Sequence[Any]) -> tuple[dict[date, Decimal], int]:
    invalid = 0
    total = len(items)
    by_date: dict[date, Decimal] = {}
    for row in items:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            invalid += 1
            continue
        try:
            day = ms_to_shanghai_date(row[0])
        except (ValueError, TypeError):
            invalid += 1
            continue
        value = _decimal_value(row[1], positive=True)
        if value is None:
            invalid += 1
            continue
        previous = by_date.get(day)
        if previous is not None:
            if previous != value:
                raise FundPayloadError(f"累计净值同一日期冲突: {day}")
            continue
        by_date[day] = value
    if total and not by_date:
        raise FundPayloadError("累计净值趋势无有效行")
    if invalid > max(10, total // 20):
        raise FundPayloadError(f"累计净值趋势无效行过多: {invalid}/{total}")
    return by_date, invalid


def parse_pingzhongdata_js(raw: bytes | str, expected_code: str) -> PingzhongParseResult:
    if not isinstance(expected_code, str) or not CODE_RE.fullmatch(expected_code):
        raise ValueError("expected_code 必须为严格六位数字")
    text = _decode_text(raw, MAX_PINGZHONG_BYTES, "pingzhongdata")
    fs_code = _extract_json_var(text, "fS_code")
    if not isinstance(fs_code, str) or fs_code != expected_code:
        raise FundPayloadError(f"fS_code 不匹配: {fs_code!r} != {expected_code!r}")
    ishb = _extract_json_var(text, "ishb")
    if not isinstance(ishb, bool):
        raise FundPayloadError("ishb 非布尔值")
    fs_name = _optional_json_var(text, "fS_name")
    if fs_name is not _MISSING and fs_name is not None and not isinstance(fs_name, str):
        raise FundPayloadError("fS_name 非字符串")
    name = fs_name.strip() or None if isinstance(fs_name, str) else None

    manager = _parse_manager(_optional_json_var(text, "Data_currentFundManager"))
    scale_value, scale_as_of = _parse_fund_scale(_optional_json_var(text, "Data_fluctuationScale"))
    profile = FundProfile(expected_code, name, bool(ishb), manager, scale_value, scale_as_of)

    if ishb:
        return PingzhongParseResult(
            profile=profile,
            nav_rows=(),
            invalid_rows=0,
            skipped_reason="money_market_nav_unhandled",
        )

    trend = _extract_json_var(text, "Data_netWorthTrend")
    if trend is _MISSING or not isinstance(trend, list):
        raise FundPayloadError("缺少 Data_netWorthTrend 或类型异常")
    ac_raw = _extract_json_var(text, "Data_ACWorthTrend")
    if ac_raw is _MISSING or ac_raw is None:
        ac_list: list[Any] = []
    elif isinstance(ac_raw, list):
        ac_list = ac_raw
    else:
        raise FundPayloadError("Data_ACWorthTrend 类型异常")

    nav_by_date, nav_invalid = _parse_nav_trend(trend, expected_code)
    acc_by_date, acc_invalid = _parse_acc_trend(ac_list)
    rows = tuple(
        NavObservation(
            fund_code=expected_code,
            trade_date=day,
            nav=obs.nav,
            acc_nav=acc_by_date.get(day),
            growth_pct=obs.growth_pct,
            unit_money=obs.unit_money,
            source=SOURCE_PINGZHONG,
        )
        for day, obs in sorted(nav_by_date.items())
    )
    return PingzhongParseResult(profile, rows, nav_invalid + acc_invalid, None)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(
        f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}-{uuid.uuid4().hex}"
    )
    try:
        with open(tmp, "xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        try:
            directory_fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


@dataclass(frozen=True)
class CacheMeta:
    source: str
    fund_code: str | None
    url: str
    captured_at: datetime
    body_sha256: str
    body_size: int
    gzip_size: int
    relpath: str
    is_money_market: bool | None = None

    @property
    def captured_date_sh(self) -> date:
        return self.captured_at.astimezone(SH_TZ).date()


class CacheStore:
    """本地 ODS gzip 原始响应缓存；只新增修订，不修改既有原始文件。"""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def _dir_for(self, source: str, fund_code: str | None) -> Path:
        if source == SOURCE_CATALOG:
            if fund_code is not None:
                raise CacheError("目录缓存不允许 fund_code")
            return self.root / "ods" / "fund_catalog"
        if source == SOURCE_PINGZHONG:
            if not isinstance(fund_code, str) or not CODE_RE.fullmatch(fund_code):
                raise CacheError("pingzhongdata 缓存需要严格六位代码")
            return self.root / "ods" / "fund_pingzhongdata" / fund_code
        raise CacheError(f"未知缓存来源: {source}")

    def _relpath(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _load_meta_for_path(
        self, path: Path, expected_source: str, expected_code: str | None
    ) -> CacheMeta | None:
        name_match = CACHE_NAME_RE.fullmatch(path.name)
        if not name_match:
            return None
        meta_path = Path(str(path) + ".meta.json")
        try:
            stat = path.stat()
            obj = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(obj, dict) or obj.get("version") != 1:
            return None
        source = obj.get("source")
        code = obj.get("fund_code")
        if source != expected_source:
            return None
        if expected_source == SOURCE_CATALOG:
            if code is not None:
                return None
        elif expected_source == SOURCE_PINGZHONG:
            if not isinstance(code, str) or code != expected_code:
                return None
        else:
            return None
        sha = obj.get("body_sha256")
        if not isinstance(sha, str) or not SHA_RE.fullmatch(sha) or sha != name_match.group(2):
            return None
        gzip_size = obj.get("gzip_size")
        body_size = obj.get("body_size")
        if (
            not isinstance(gzip_size, int)
            or isinstance(gzip_size, bool)
            or not isinstance(body_size, int)
            or isinstance(body_size, bool)
            or gzip_size != stat.st_size
            or body_size < 0
        ):
            return None
        url = obj.get("url")
        if not isinstance(url, str) or not url.startswith("https://"):
            return None
        relpath = obj.get("cache_relpath")
        try:
            actual_rel = self._relpath(path)
        except ValueError:
            return None
        if relpath != actual_rel:
            return None
        captured_text = obj.get("captured_at")
        if not isinstance(captured_text, str):
            return None
        try:
            captured_at = _parse_iso_datetime(captured_text)
        except ValueError:
            return None
        is_money = obj.get("is_money_market")
        if is_money is not None and not isinstance(is_money, bool):
            return None
        return CacheMeta(
            source=source,
            fund_code=code,
            url=url,
            captured_at=captured_at,
            body_sha256=sha,
            body_size=body_size,
            gzip_size=gzip_size,
            relpath=relpath,
            is_money_market=is_money,
        )

    def save_response(
        self,
        source: str,
        fund_code: str | None,
        url: str,
        raw: bytes,
        *,
        captured_at: datetime,
        is_money_market: bool | None = None,
    ) -> CacheMeta:
        if not isinstance(url, str) or not url.startswith("https://"):
            raise CacheError("只允许缓存 HTTPS 公共响应")
        if not isinstance(raw, (bytes, bytearray)):
            raise CacheError("响应体必须为 bytes")
        raw_bytes = bytes(raw)
        directory = self._dir_for(source, fund_code)
        directory.mkdir(parents=True, exist_ok=True)
        sha = hashlib.sha256(raw_bytes).hexdigest()

        for existing in directory.glob(f"*_{sha}.js.gz"):
            meta = self._load_meta_for_path(existing, source, fund_code)
            if meta is None:
                continue
            try:
                if self.read_response(meta) == raw_bytes:
                    return meta
            except CacheError:
                continue

        if captured_at.tzinfo is None:
            captured = captured_at.replace(tzinfo=timezone.utc)
        else:
            captured = captured_at.astimezone(timezone.utc)
        while True:
            timestamp = captured.strftime("%Y%m%dT%H%M%S%fZ")
            filename = f"{timestamp}_{sha}.js.gz"
            gzip_path = directory / filename
            meta_path = Path(str(gzip_path) + ".meta.json")
            if not gzip_path.exists() and not meta_path.exists():
                break
            captured += timedelta(microseconds=1)

        gzip_bytes = gzip.compress(raw_bytes, compresslevel=6, mtime=0)
        atomic_write_bytes(gzip_path, gzip_bytes)
        relpath = self._relpath(gzip_path)
        meta = CacheMeta(
            source=source,
            fund_code=fund_code,
            url=url,
            captured_at=captured,
            body_sha256=sha,
            body_size=len(raw_bytes),
            gzip_size=len(gzip_bytes),
            relpath=relpath,
            is_money_market=is_money_market,
        )
        meta_obj = {
            "version": 1,
            "source": source,
            "fund_code": fund_code,
            "url": url,
            "captured_at": captured.isoformat(),
            "body_sha256": sha,
            "body_size": len(raw_bytes),
            "gzip_size": len(gzip_bytes),
            "cache_relpath": relpath,
            "is_money_market": is_money_market,
        }
        atomic_write_bytes(
            meta_path,
            json.dumps(meta_obj, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8"),
        )
        return meta

    def read_response(self, meta: CacheMeta) -> bytes:
        root = self.root.resolve()
        try:
            path = (self.root / meta.relpath).resolve()
        except OSError as exc:
            raise CacheError("缓存路径解析失败") from exc
        if not path.is_relative_to(root) or not path.is_file():
            raise CacheError("缓存路径越界或不存在")
        try:
            with gzip.open(path, "rb") as handle:
                data = handle.read(meta.body_size + 1)
        except (OSError, EOFError) as exc:
            raise CacheError(f"gzip 读取失败: {type(exc).__name__}") from exc
        if len(data) != meta.body_size:
            raise CacheError("缓存解压长度不匹配")
        if hashlib.sha256(data).hexdigest() != meta.body_sha256:
            raise CacheError("缓存 body_sha256 校验失败")
        return data

    def list_revisions(self, source: str, fund_code: str | None = None) -> list[CacheMeta]:
        directory = self._dir_for(source, fund_code)
        if not directory.is_dir():
            return []
        candidates = sorted(
            (p for p in directory.glob("*.js.gz") if CACHE_NAME_RE.fullmatch(p.name)),
            key=lambda p: p.name,
            reverse=True,
        )
        metas: list[CacheMeta] = []
        for path in candidates:
            meta = self._load_meta_for_path(path, source, fund_code)
            if meta is not None:
                metas.append(meta)
        return metas

    def find_latest(
        self, source: str, fund_code: str | None = None, *, verify_body: bool = False
    ) -> CacheMeta | None:
        directory = self._dir_for(source, fund_code)
        if not directory.is_dir():
            return None
        candidates = sorted(
            (p for p in directory.glob("*.js.gz") if CACHE_NAME_RE.fullmatch(p.name)),
            key=lambda p: p.name,
            reverse=True,
        )
        for path in candidates:
            meta = self._load_meta_for_path(path, source, fund_code)
            if meta is None:
                continue
            if verify_body:
                try:
                    self.read_response(meta)
                except CacheError:
                    return None
            return meta
        return None


def _parse_iso_datetime(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True)
class HostPolicy:
    min_interval: float = 1.0
    connect_timeout: float = 5.0
    read_timeout: float = 20.0
    max_retries: int = 3
    base_backoff: float = 1.0
    max_backoff: float = 30.0
    max_bytes: int = MAX_PINGZHONG_BYTES
    max_retry_after: float = 120.0
    allowed_path_prefixes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.min_interval < 1.0:
            raise ValueError("每主机最低请求间隔不得快于 1.0 秒")
        if self.connect_timeout <= 0 or self.read_timeout <= 0:
            raise ValueError("超时必须为正数")
        if self.max_retries < 0 or self.max_bytes <= 0:
            raise ValueError("重试/字节上限非法")
        if self.base_backoff < 0 or self.max_backoff < 0 or self.max_retry_after < 0:
            raise ValueError("退避/Retry-After 配置非法")


DEFAULT_HOST_POLICIES: dict[str, HostPolicy] = {
    "fund.eastmoney.com": HostPolicy(
        min_interval=1.0,
        allowed_path_prefixes=("/js/fundcode_search.js", "/pingzhongdata/"),
    )
}


class SharedRateLimiter:
    """线程安全的每主机共享限速器；最低间隔 >= 1.0 秒。"""

    def __init__(
        self,
        interval: float = 1.0,
        *,
        clock: Any = time.monotonic,
        sleep: Any = time.sleep,
    ) -> None:
        if interval < 1.0:
            raise ValueError("限速器间隔必须 >= 1.0 秒")
        self.interval = float(interval)
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def wait(self) -> None:
        with self._lock:
            now = float(self._clock())
            start = max(now, self._next_allowed)
            self._next_allowed = start + self.interval
        delay = start - float(self._clock())
        if delay > 0:
            self._sleep(delay)


def _parse_retry_after(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            dt = parsedate_to_datetime(text)
        except (TypeError, ValueError, OverflowError):
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    if not math.isfinite(seconds):
        return None
    return max(0.0, seconds)


def _header(headers: Any, name: str) -> Any:
    if not headers:
        return None
    getter = getattr(headers, "get", None)
    if callable(getter):
        for key in (name, name.lower(), name.upper(), name.title()):
            value = getter(key)
            if value is not None:
                return value
    try:
        for key, value in headers.items():
            if str(key).lower() == name.lower():
                return value
    except Exception:
        pass
    return None


def _read_bounded_response(response: Any, limit: int) -> bytes:
    content_length = _header(getattr(response, "headers", None), "Content-Length")
    if content_length is not None:
        try:
            if int(content_length) > limit:
                raise UpstreamProtocolError("响应 Content-Length 超过上限")
        except (TypeError, ValueError):
            pass
    data = bytearray()
    iter_content = getattr(response, "iter_content", None)
    if callable(iter_content):
        for chunk in iter_content(chunk_size=65536):
            if chunk:
                data.extend(chunk)
                if len(data) > limit:
                    raise UpstreamProtocolError("响应体超过字节上限")
    else:
        content = getattr(response, "content", b"")
        if isinstance(content, str):
            content = content.encode("utf-8")
        if not isinstance(content, (bytes, bytearray)):
            raise UpstreamProtocolError("响应体类型异常")
        if len(content) > limit:
            raise UpstreamProtocolError("响应体超过字节上限")
        data.extend(content)
    return bytes(data)


class PoliteHttpClient:
    """公共 HTTPS 客户端：每主机独立限速、有界超时、抖动重试、Retry-After。"""

    def __init__(
        self,
        session: Any,
        *,
        policies: Mapping[str, HostPolicy] | None = None,
        clock: Any = time.monotonic,
        sleep: Any = time.sleep,
        rng: Any = None,
    ) -> None:
        self.session = session
        self.policies = dict(policies or DEFAULT_HOST_POLICIES)
        self._clock = clock
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._limiters = {
            host: SharedRateLimiter(policy.min_interval, clock=clock, sleep=sleep)
            for host, policy in self.policies.items()
        }

    def close(self) -> None:
        close = getattr(self.session, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass

    def _validate_url(self, url: str) -> tuple[str, HostPolicy]:
        parts = urlsplit(url)
        if parts.scheme != "https":
            raise ValueError("只允许公共 HTTPS 请求")
        if parts.username is not None or parts.password is not None:
            raise ValueError("URL 不允许凭据")
        try:
            port = parts.port
        except ValueError as exc:
            raise ValueError("URL 端口非法") from exc
        if port not in (None, 443):
            raise ValueError("只允许 HTTPS 443 端口")
        host = (parts.hostname or "").lower()
        if not host or host == "localhost" or host.endswith(".local"):
            raise ValueError("只允许公共主机")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None and not ip.is_global:
            raise ValueError("只允许公网 IP")
        policy = self.policies.get(host)
        if policy is None:
            raise ValueError(f"主机未配置策略: {host}")
        if policy.allowed_path_prefixes:
            path = parts.path or "/"
            allowed = any(
                path == prefix or (prefix.endswith("/") and path.startswith(prefix))
                for prefix in policy.allowed_path_prefixes
            )
            if not allowed:
                raise ValueError(f"路径不在主机策略允许范围: {path}")
        return host, policy

    def _backoff(self, attempt: int, policy: HostPolicy) -> float:
        base = min(policy.max_backoff, policy.base_backoff * (2 ** attempt))
        if base <= 0:
            return 0.0
        return base * (0.5 + 0.5 * float(self._rng.random()))

    def get_bytes(self, url: str, *, max_bytes: int | None = None) -> bytes:
        host, policy = self._validate_url(url)
        limiter = self._limiters[host]
        limit = policy.max_bytes if max_bytes is None else min(policy.max_bytes, max_bytes)
        if limit <= 0:
            raise ValueError("字节上限非法")

        for attempt in range(policy.max_retries + 1):
            limiter.wait()
            response: Any = None
            try:
                try:
                    response = self.session.get(
                        url,
                        headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
                        timeout=(policy.connect_timeout, policy.read_timeout),
                        allow_redirects=False,
                        stream=True,
                    )
                except Exception as exc:
                    raise TransportError(f"请求异常: {type(exc).__name__}") from exc
                status = int(getattr(response, "status_code", 0) or 0)
                headers = getattr(response, "headers", {}) or {}

                if status == 403:
                    raise UpstreamStop("http_403", f"HTTP 403: {url}", status=403)
                if status == 429:
                    retry_after = _parse_retry_after(_header(headers, "Retry-After"))
                    if attempt >= policy.max_retries:
                        raise UpstreamStop(
                            "http_429",
                            f"持久 HTTP 429: {url}",
                            retry_after=retry_after,
                            status=429,
                        )
                    if retry_after is not None and retry_after > policy.max_retry_after:
                        raise UpstreamStop(
                            "http_429",
                            f"HTTP 429 Retry-After 过长: {url}",
                            retry_after=retry_after,
                            status=429,
                        )
                    delay = retry_after if retry_after is not None else self._backoff(attempt, policy)
                    if delay > 0:
                        self._sleep(delay)
                    continue
                if status == 503:
                    retry_after = _parse_retry_after(_header(headers, "Retry-After"))
                    if retry_after is not None:
                        if retry_after > policy.max_retry_after or attempt >= policy.max_retries:
                            raise UpstreamStop(
                                "http_503",
                                f"HTTP 503 不可重试: {url}",
                                retry_after=retry_after,
                                status=503,
                            )
                        if retry_after > 0:
                            self._sleep(retry_after)
                        continue
                if status >= 500 or status in (408, 425):
                    if attempt >= policy.max_retries:
                        raise TransportError(f"HTTP {status}: {url}")
                    delay = self._backoff(attempt, policy)
                    if delay > 0:
                        self._sleep(delay)
                    continue
                if status != 200:
                    raise UpstreamProtocolError(f"HTTP {status}: {url}")
                return _read_bounded_response(response, limit)
            except (UpstreamStop, UpstreamProtocolError):
                raise
            except TransportError as exc:
                if attempt >= policy.max_retries:
                    raise TransportError(f"请求失败({attempt + 1}次): {exc}") from exc
                delay = self._backoff(attempt, policy)
                if delay > 0:
                    self._sleep(delay)
            except Exception as exc:
                if attempt >= policy.max_retries:
                    raise TransportError(
                        f"请求失败({attempt + 1}次): {type(exc).__name__}: {exc}"
                    ) from exc
                delay = self._backoff(attempt, policy)
                if delay > 0:
                    self._sleep(delay)
            finally:
                if response is not None:
                    close = getattr(response, "close", None)
                    if callable(close):
                        try:
                            close()
                        except Exception:
                            pass
        raise TransportError(f"请求失败: {url}")


def make_http_client() -> PoliteHttpClient:
    import requests

    session = requests.Session()
    session.trust_env = False
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        session.cookies.clear()
    except Exception:
        pass
    return PoliteHttpClient(session)


def incremental_start(
    last_date: date | None,
    explicit_start: date | None,
    overlap_days: int = DEFAULT_OVERLAP_DAYS,
) -> date | None:
    if explicit_start is not None:
        return explicit_start
    if last_date is None:
        return None
    return last_date - timedelta(days=max(0, overlap_days))


def filter_nav_rows(
    rows: Sequence[NavObservation], start: date | None, end: date | None
) -> list[NavObservation]:
    return [
        row
        for row in rows
        if (start is None or row.trade_date >= start)
        and (end is None or row.trade_date <= end)
    ]


@dataclass(frozen=True)
class FundImportItem:
    entry: CatalogEntry
    cache_meta: CacheMeta | None = None
    parsed: PingzhongParseResult | None = None
    nav_rows: tuple[NavObservation, ...] = ()


@dataclass
class ImportStats:
    masters_inserted: int = 0
    masters_updated: int = 0
    snapshots: int = 0
    conflicts: int = 0
    nav_inserted: int = 0
    nav_updated: int = 0

    def merge(self, other: "ImportStats") -> None:
        self.masters_inserted += other.masters_inserted
        self.masters_updated += other.masters_updated
        self.snapshots += other.snapshots
        self.conflicts += other.conflicts
        self.nav_inserted += other.nav_inserted
        self.nav_updated += other.nav_updated

    def as_dict(self) -> dict[str, int]:
        return {
            "masters_inserted": self.masters_inserted,
            "masters_updated": self.masters_updated,
            "snapshots": self.snapshots,
            "conflicts": self.conflicts,
            "nav_inserted": self.nav_inserted,
            "nav_updated": self.nav_updated,
        }


@dataclass
class BatchImportResult:
    stats: ImportStats = field(default_factory=ImportStats)
    failures: dict[str, str] = field(default_factory=dict)


_TEMP_DDL = (
    "CREATE TEMP TABLE IF NOT EXISTS tmp_fund_master ("
    "fund_code text NOT NULL, name text, fund_type text, is_etf boolean NOT NULL, "
    "is_lof boolean NOT NULL, is_feeder boolean NOT NULL, manager text, "
    "fund_scale numeric, fund_scale_as_of date, catalog_captured_at timestamptz, "
    "profile_captured_at timestamptz)",
    "CREATE TEMP TABLE IF NOT EXISTS tmp_fund_nav ("
    "fund_code text NOT NULL, trade_date date NOT NULL, nav numeric NOT NULL, "
    "acc_nav numeric, source text NOT NULL, captured_at timestamptz NOT NULL)",
    "CREATE TEMP TABLE IF NOT EXISTS tmp_fund_snapshot ("
    "source text NOT NULL, fund_code text, captured_at timestamptz NOT NULL, "
    "body_sha256 text NOT NULL, body_size bigint NOT NULL, cache_relpath text NOT NULL, "
    "url text NOT NULL, is_money_market boolean NOT NULL)",
)

_MASTER_COLS = (
    "fund_code, name, fund_type, is_etf, is_lof, is_feeder, manager, "
    "fund_scale, fund_scale_as_of, catalog_captured_at, profile_captured_at"
)
_NAV_COLS = "fund_code, trade_date, nav, acc_nav, source, captured_at"
_SNAPSHOT_COLS = (
    "source, fund_code, captured_at, body_sha256, body_size, cache_relpath, url, is_money_market"
)

_MASTER_INSERT_SQL = """
INSERT INTO bp_fund_master (
    fund_code, name, fund_type, is_etf, is_lof, is_feeder,
    manager, fund_scale, fund_scale_as_of,
    catalog_captured_at, profile_captured_at, updated_at
)
SELECT fund_code, name, fund_type, is_etf, is_lof, is_feeder,
       manager, fund_scale, fund_scale_as_of,
       catalog_captured_at, profile_captured_at, now()
FROM tmp_fund_master
ON CONFLICT (fund_code) DO NOTHING
"""

_MASTER_UPDATE_SQL = """
WITH base AS (
    SELECT m.fund_code,
           m.name AS old_name, m.fund_type AS old_fund_type,
           m.is_etf AS old_is_etf, m.is_lof AS old_is_lof, m.is_feeder AS old_is_feeder,
           m.manager AS old_manager, m.fund_scale AS old_fund_scale,
           m.fund_scale_as_of AS old_fund_scale_as_of,
           m.catalog_captured_at AS old_catalog_captured_at,
           m.profile_captured_at AS old_profile_captured_at,
           s.name AS src_name, s.fund_type AS src_fund_type,
           s.is_etf AS src_is_etf, s.is_lof AS src_is_lof, s.is_feeder AS src_is_feeder,
           s.manager AS src_manager, s.fund_scale AS src_fund_scale,
           s.fund_scale_as_of AS src_fund_scale_as_of,
           s.catalog_captured_at AS src_catalog_captured_at,
           s.profile_captured_at AS src_profile_captured_at
    FROM bp_fund_master m
    JOIN tmp_fund_master s ON s.fund_code = m.fund_code
),
desired AS (
    SELECT b.*,
           CASE WHEN b.old_catalog_captured_at IS NULL
                     OR (b.src_catalog_captured_at IS NOT NULL
                         AND b.src_catalog_captured_at >= b.old_catalog_captured_at)
                THEN COALESCE(b.src_name, b.old_name) ELSE b.old_name END AS new_name,
           CASE WHEN b.old_catalog_captured_at IS NULL
                     OR (b.src_catalog_captured_at IS NOT NULL
                         AND b.src_catalog_captured_at >= b.old_catalog_captured_at)
                THEN COALESCE(b.src_fund_type, b.old_fund_type) ELSE b.old_fund_type END AS new_fund_type,
           CASE WHEN b.old_catalog_captured_at IS NULL
                     OR (b.src_catalog_captured_at IS NOT NULL
                         AND b.src_catalog_captured_at >= b.old_catalog_captured_at)
                THEN b.src_is_etf ELSE b.old_is_etf END AS new_is_etf,
           CASE WHEN b.old_catalog_captured_at IS NULL
                     OR (b.src_catalog_captured_at IS NOT NULL
                         AND b.src_catalog_captured_at >= b.old_catalog_captured_at)
                THEN b.src_is_lof ELSE b.old_is_lof END AS new_is_lof,
           CASE WHEN b.old_catalog_captured_at IS NULL
                     OR (b.src_catalog_captured_at IS NOT NULL
                         AND b.src_catalog_captured_at >= b.old_catalog_captured_at)
                THEN b.src_is_feeder ELSE b.old_is_feeder END AS new_is_feeder,
           CASE WHEN b.src_manager IS NOT NULL
                     AND (b.old_profile_captured_at IS NULL
                          OR (b.src_profile_captured_at IS NOT NULL
                              AND b.src_profile_captured_at >= b.old_profile_captured_at))
                THEN b.src_manager ELSE b.old_manager END AS new_manager,
           CASE WHEN b.src_fund_scale IS NOT NULL AND b.src_fund_scale_as_of IS NOT NULL
                     AND (b.old_fund_scale_as_of IS NULL
                          OR b.src_fund_scale_as_of > b.old_fund_scale_as_of
                          OR (b.src_fund_scale_as_of = b.old_fund_scale_as_of
                              AND (b.old_profile_captured_at IS NULL
                                   OR (b.src_profile_captured_at IS NOT NULL
                                       AND b.src_profile_captured_at >= b.old_profile_captured_at))))
                THEN b.src_fund_scale ELSE b.old_fund_scale END AS new_fund_scale,
           CASE WHEN b.src_fund_scale IS NOT NULL AND b.src_fund_scale_as_of IS NOT NULL
                     AND (b.old_fund_scale_as_of IS NULL
                          OR b.src_fund_scale_as_of > b.old_fund_scale_as_of
                          OR (b.src_fund_scale_as_of = b.old_fund_scale_as_of
                              AND (b.old_profile_captured_at IS NULL
                                   OR (b.src_profile_captured_at IS NOT NULL
                                       AND b.src_profile_captured_at >= b.old_profile_captured_at))))
                THEN b.src_fund_scale_as_of ELSE b.old_fund_scale_as_of END AS new_fund_scale_as_of
    FROM base b
),
final AS (
    SELECT d.fund_code, d.new_name AS name, d.new_fund_type AS fund_type,
           d.new_is_etf AS is_etf, d.new_is_lof AS is_lof, d.new_is_feeder AS is_feeder,
           d.new_manager AS manager, d.new_fund_scale AS fund_scale,
           d.new_fund_scale_as_of AS fund_scale_as_of,
           CASE WHEN d.new_name IS DISTINCT FROM d.old_name
                      OR d.new_fund_type IS DISTINCT FROM d.old_fund_type
                      OR d.new_is_etf IS DISTINCT FROM d.old_is_etf
                      OR d.new_is_lof IS DISTINCT FROM d.old_is_lof
                      OR d.new_is_feeder IS DISTINCT FROM d.old_is_feeder
                THEN COALESCE(d.src_catalog_captured_at, d.old_catalog_captured_at)
                ELSE d.old_catalog_captured_at END AS catalog_captured_at,
           CASE WHEN d.new_manager IS DISTINCT FROM d.old_manager
                      OR d.new_fund_scale IS DISTINCT FROM d.old_fund_scale
                      OR d.new_fund_scale_as_of IS DISTINCT FROM d.old_fund_scale_as_of
                THEN COALESCE(d.src_profile_captured_at, d.old_profile_captured_at)
                ELSE d.old_profile_captured_at END AS profile_captured_at
    FROM desired d
)
UPDATE bp_fund_master m
SET name = f.name,
    fund_type = f.fund_type,
    is_etf = f.is_etf,
    is_lof = f.is_lof,
    is_feeder = f.is_feeder,
    manager = f.manager,
    fund_scale = f.fund_scale,
    fund_scale_as_of = f.fund_scale_as_of,
    catalog_captured_at = f.catalog_captured_at,
    profile_captured_at = f.profile_captured_at,
    updated_at = now()
FROM final f
WHERE m.fund_code = f.fund_code
  AND (m.name IS DISTINCT FROM f.name
       OR m.fund_type IS DISTINCT FROM f.fund_type
       OR m.is_etf IS DISTINCT FROM f.is_etf
       OR m.is_lof IS DISTINCT FROM f.is_lof
       OR m.is_feeder IS DISTINCT FROM f.is_feeder
       OR m.manager IS DISTINCT FROM f.manager
       OR m.fund_scale IS DISTINCT FROM f.fund_scale
       OR m.fund_scale_as_of IS DISTINCT FROM f.fund_scale_as_of
       OR m.catalog_captured_at IS DISTINCT FROM f.catalog_captured_at
       OR m.profile_captured_at IS DISTINCT FROM f.profile_captured_at)
"""

_SNAPSHOT_INSERT_SQL = """
INSERT INTO bp_fund_source_snapshot (
    source, fund_code, captured_at, body_sha256, body_size,
    cache_relpath, url, is_money_market
)
SELECT source, fund_code, captured_at, body_sha256, body_size,
       cache_relpath, url, is_money_market
FROM tmp_fund_snapshot
ON CONFLICT DO NOTHING
"""

_CONFLICT_NAV_SQL = """
INSERT INTO bp_fund_nav_conflict (
    fund_code, trade_date, existing_source, incoming_source,
    existing_nav, existing_acc_nav, incoming_nav, incoming_acc_nav,
    incoming_captured_at, detected_at
)
SELECT s.fund_code, s.trade_date, n.source, s.source,
       n.nav, n.acc_nav, s.nav, s.acc_nav, s.captured_at, now()
FROM tmp_fund_nav s
JOIN bp_fund_nav_daily n
  ON n.fund_code = s.fund_code AND n.trade_date = s.trade_date
WHERE n.source <> 'em_pingzhongdata'
  AND (n.nav IS DISTINCT FROM s.nav OR n.acc_nav IS DISTINCT FROM s.acc_nav)
ON CONFLICT (fund_code, trade_date, existing_source, incoming_source)
DO UPDATE SET
    existing_nav = EXCLUDED.existing_nav,
    existing_acc_nav = EXCLUDED.existing_acc_nav,
    incoming_nav = EXCLUDED.incoming_nav,
    incoming_acc_nav = EXCLUDED.incoming_acc_nav,
    incoming_captured_at = EXCLUDED.incoming_captured_at,
    detected_at = EXCLUDED.detected_at
WHERE bp_fund_nav_conflict.existing_nav IS DISTINCT FROM EXCLUDED.existing_nav
   OR bp_fund_nav_conflict.existing_acc_nav IS DISTINCT FROM EXCLUDED.existing_acc_nav
   OR bp_fund_nav_conflict.incoming_nav IS DISTINCT FROM EXCLUDED.incoming_nav
   OR bp_fund_nav_conflict.incoming_acc_nav IS DISTINCT FROM EXCLUDED.incoming_acc_nav
   OR bp_fund_nav_conflict.incoming_captured_at IS DISTINCT FROM EXCLUDED.incoming_captured_at
"""

_NAV_INSERT_SQL = """
INSERT INTO bp_fund_nav_daily (
    fund_code, trade_date, nav, acc_nav, source, captured_at
)
SELECT fund_code, trade_date, nav, acc_nav, source, captured_at
FROM tmp_fund_nav
ON CONFLICT (fund_code, trade_date) DO NOTHING
"""

_NAV_UPDATE_SQL = """
UPDATE bp_fund_nav_daily n
SET nav = s.nav,
    acc_nav = COALESCE(s.acc_nav, n.acc_nav),
    captured_at = s.captured_at
FROM tmp_fund_nav s
WHERE n.fund_code = s.fund_code
  AND n.trade_date = s.trade_date
  AND n.source = 'em_pingzhongdata'
  AND s.source = 'em_pingzhongdata'
  AND (n.captured_at IS NULL OR s.captured_at >= n.captured_at)
  AND (n.nav IS DISTINCT FROM s.nav
       OR n.acc_nav IS DISTINCT FROM COALESCE(s.acc_nav, n.acc_nav))
"""


def _ensure_temp_tables(conn: Any) -> None:
    with conn.cursor() as cur:
        for ddl in _TEMP_DDL:
            cur.execute(ddl)


def _copy_rows(conn: Any, table: str, columns: str, rows: Sequence[tuple[Any, ...]]) -> None:
    if not rows:
        return
    statement = f"COPY {table} ({columns}) FROM STDIN"
    with conn.cursor() as cur:
        with cur.copy(statement) as copy:
            for row in rows:
                copy.write_row(row)


def _stage_and_apply(
    conn: Any,
    items: Sequence[FundImportItem],
    catalog_meta: CacheMeta | None,
) -> ImportStats:
    _ensure_temp_tables(conn)
    master_rows: list[tuple[Any, ...]] = []
    nav_rows: list[tuple[Any, ...]] = []
    snapshot_rows: list[tuple[Any, ...]] = []

    if catalog_meta is not None:
        snapshot_rows.append(
            (
                SOURCE_CATALOG,
                None,
                catalog_meta.captured_at,
                catalog_meta.body_sha256,
                catalog_meta.body_size,
                catalog_meta.relpath,
                catalog_meta.url,
                False,
            )
        )

    catalog_captured_at = catalog_meta.captured_at if catalog_meta is not None else None
    for item in items:
        entry = item.entry
        profile = item.parsed.profile if item.parsed is not None else None
        profile_captured_at = (
            item.cache_meta.captured_at
            if item.cache_meta is not None and profile is not None
            else None
        )
        master_rows.append(
            (
                entry.fund_code,
                entry.name,
                entry.fund_type,
                entry.is_etf,
                entry.is_lof,
                entry.is_feeder,
                profile.manager if profile is not None else None,
                profile.fund_scale if profile is not None else None,
                profile.fund_scale_as_of if profile is not None else None,
                catalog_captured_at,
                profile_captured_at,
            )
        )
        if item.parsed is not None and item.cache_meta is not None:
            snapshot_rows.append(
                (
                    SOURCE_PINGZHONG,
                    entry.fund_code,
                    item.cache_meta.captured_at,
                    item.cache_meta.body_sha256,
                    item.cache_meta.body_size,
                    item.cache_meta.relpath,
                    item.cache_meta.url,
                    bool(item.parsed.profile.is_money_market),
                )
            )
        if item.cache_meta is not None and item.nav_rows:
            captured_at = item.cache_meta.captured_at
            for row in item.nav_rows:
                nav_rows.append(
                    (
                        entry.fund_code,
                        row.trade_date,
                        row.nav,
                        row.acc_nav,
                        row.source or SOURCE_PINGZHONG,
                        captured_at,
                    )
                )

    with conn.cursor() as cur:
        cur.execute("TRUNCATE TABLE tmp_fund_master, tmp_fund_nav, tmp_fund_snapshot")

    _copy_rows(conn, "tmp_fund_master", _MASTER_COLS, master_rows)
    _copy_rows(conn, "tmp_fund_nav", _NAV_COLS, nav_rows)
    _copy_rows(conn, "tmp_fund_snapshot", _SNAPSHOT_COLS, snapshot_rows)

    stats = ImportStats()
    with conn.cursor() as cur:
        if master_rows:
            cur.execute(_MASTER_INSERT_SQL)
            stats.masters_inserted = max(cur.rowcount, 0)
            cur.execute(_MASTER_UPDATE_SQL)
            stats.masters_updated = max(cur.rowcount, 0)
        if snapshot_rows:
            cur.execute(_SNAPSHOT_INSERT_SQL)
            stats.snapshots = max(cur.rowcount, 0)
        if nav_rows:
            cur.execute(_CONFLICT_NAV_SQL)
            stats.conflicts = max(cur.rowcount, 0)
            cur.execute(_NAV_INSERT_SQL)
            stats.nav_inserted = max(cur.rowcount, 0)
            cur.execute(_NAV_UPDATE_SQL)
            stats.nav_updated = max(cur.rowcount, 0)
    return stats


def _fatal_db_error(exc: Exception) -> bool:
    state = getattr(exc, "sqlstate", None)
    return isinstance(state, str) and state[:2] in {"08", "28", "42", "53"}


def load_last_nav_dates(conn: Any, codes: Sequence[str]) -> dict[str, date]:
    unique_codes = list(dict.fromkeys(codes))
    if not unique_codes:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT fund_code, max(trade_date) FROM bp_fund_nav_daily "
            "WHERE fund_code = ANY(%s) GROUP BY fund_code",
            (unique_codes,),
        )
        rows = cur.fetchall()
    return {
        str(row[0]): row[1]
        for row in rows
        if row and row[0] is not None and row[1] is not None
    }


def import_batch_atomic(
    conn: Any,
    items: Sequence[FundImportItem],
    catalog_meta: CacheMeta | None,
) -> BatchImportResult:
    """整批事务 COPY；失败时回滚并逐基金原子重试，绝不逐行 SQL 插入。"""
    if not items:
        return BatchImportResult()
    try:
        stats = _stage_and_apply(conn, items, catalog_meta)
        conn.commit()
        return BatchImportResult(stats=stats, failures={})
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        first_error = f"{type(exc).__name__}: {exc}"
        if len(items) == 1 or _fatal_db_error(exc):
            return BatchImportResult(
                failures={item.entry.fund_code: first_error for item in items}
            )
        total = ImportStats()
        failures: dict[str, str] = {}
        for item in items:
            try:
                stats = _stage_and_apply(conn, [item], catalog_meta)
                conn.commit()
                total.merge(stats)
            except Exception as item_exc:
                try:
                    conn.rollback()
                except Exception:
                    pass
                failures[item.entry.fund_code] = (
                    f"{type(item_exc).__name__}: {item_exc}"
                )
        return BatchImportResult(stats=total, failures=failures)
