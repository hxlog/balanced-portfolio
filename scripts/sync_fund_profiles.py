"""基金概况（jbgk）公开页同步：安全 HTML 解析、gzip ODS 缓存、按基金原子入库。"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path
from typing import Mapping

from bp_ingest.fund_catalog import (
    CATALOG_URL,
    CODE_RE,
    DEFAULT_HOST_POLICIES,
    MAX_CATALOG_BYTES,
    SH_TZ,
    SOURCE_CATALOG,
    CacheStore,
    FundCatalogError,
    HostPolicy,
    PoliteHttpClient,
    UpstreamStop,
    atomic_write_bytes,
    classify_fund,
    connect_db,
    ensure_writable_database,
    parse_catalog_js,
)

DATASET = "fund_profile"
SOURCE = "em_fund_profile"
PROFILE_URL_TEMPLATE = "https://fundf10.eastmoney.com/jbgk_{}.html"
MAX_HTML_BYTES = 2 * 1024 * 1024
_UTC = timezone.utc
_DATE_RE = re.compile(r"(\d{4})\s*(?:年|-|/)\s*(\d{1,2})\s*(?:月|-|/)\s*(\d{1,2})\s*日?")
_AMOUNT_RE = re.compile(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*(亿元|万元|元)")
_FEE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[%％]")
_CACHE_RE = re.compile(r"^(\d{8}T\d{12}Z)_([0-9a-f]{64})\.html\.gz$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class ProfileValidationError(FundCatalogError):
    """基金概况页校验失败。"""


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=_UTC)
    return value.astimezone(_UTC)


def _parse_iso(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return _as_utc(datetime.fromisoformat(text))


def _clean(text: str) -> str:
    return " ".join(text.replace("\xa0", " ").split())


def _norm_key(text: str) -> str:
    return re.sub(r"[\s:：]+", "", text)


def _decode_html(raw: bytes | str) -> str:
    if isinstance(raw, str):
        if len(raw) > MAX_HTML_BYTES:
            raise ProfileValidationError("HTML 文本过长")
        return raw
    if not isinstance(raw, (bytes, bytearray)):
        raise ProfileValidationError("HTML 响应类型异常")
    data = bytes(raw)
    if len(data) > MAX_HTML_BYTES:
        raise ProfileValidationError("HTML 响应体过长")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return data.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise ProfileValidationError("HTML 编码无法识别") from exc


@dataclass
class _TableState:
    rows: list[list[tuple[str, str]]] = field(default_factory=list)
    row: list[tuple[str, str]] = field(default_factory=list)
    cell_tag: str | None = None
    parts: list[str] = field(default_factory=list)

    def flush_cell(self) -> None:
        if self.cell_tag is not None:
            self.row.append((self.cell_tag, _clean("".join(self.parts))))
            self.cell_tag = None
            self.parts = []

    def flush_row(self) -> None:
        self.flush_cell()
        if self.row:
            self.rows.append(self.row)
            self.row = []


class _TableParser(HTMLParser):
    """解析全部 table 的 th/td 文本，不执行脚本。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[tuple[str, str]]]] = []
        self._stack: list[_TableState] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag == "table":
            self._stack.append(_TableState())
            return
        if not self._stack:
            return
        state = self._stack[-1]
        if tag == "tr":
            state.flush_row()
        elif tag in ("th", "td"):
            state.flush_cell()
            state.cell_tag = tag
            state.parts = []
        elif tag in ("br", "a") and state.cell_tag is not None:
            state.parts.append(" ")

    def handle_startendtag(self, tag: str, attrs) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._stack and self._stack[-1].cell_tag is not None:
            self._stack[-1].parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if not self._stack:
            return
        state = self._stack[-1]
        if tag == "table":
            state.flush_row()
            self._stack.pop()
            if state.rows:
                self.tables.append(state.rows)
        elif tag in ("th", "td"):
            state.flush_cell()
        elif tag == "tr":
            state.flush_row()
        elif tag in ("br", "a") and state.cell_tag is not None:
            state.parts.append(" ")

    def finish(self) -> None:
        while self._stack:
            state = self._stack.pop()
            state.flush_row()
            if state.rows:
                self.tables.append(state.rows)


_SUBSTANTIVE_FIELDS = (
    "基金全称",
    "基金简称",
    "基金代码",
    "基金类型",
    "成立日期/规模",
    "净资产规模",
    "基金管理人",
    "基金经理人",
    "业绩比较基准",
    "管理费率",
    "托管费率",
)


def _pairs_from_rows(
    rows: list[list[tuple[str, str]]],
) -> tuple[dict[str, str], dict[str, int]]:
    pairs: dict[str, str] = {}
    counts: dict[str, int] = {}
    for row in rows:
        index = 0
        while index + 1 < len(row):
            key = _norm_key(row[index][1])
            val = row[index + 1][1]
            if key:
                counts[key] = counts.get(key, 0) + 1
                if val and key not in pairs:
                    pairs[key] = val
            index += 2
    return pairs, counts


def _parse_date(text: str | None) -> date | None:
    if not text:
        return None
    match = _DATE_RE.search(text)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _parse_fee(value: str | None, label: str, errors: list[str]) -> str | None:
    if not value or value in ("--", "-", "—"):
        errors.append(f"{label}缺失")
        return None
    match = _FEE_RE.search(value)
    if not match:
        errors.append(f"{label}格式无效: {value!r}")
        return None
    try:
        number = Decimal(match.group(1))
    except InvalidOperation:
        errors.append(f"{label}数值无效: {value!r}")
        return None
    return f"{number}%"


def _fee_percentage_points(value: str | None) -> Decimal | None:
    """把数据类中保留的格式化费率转换为百分比点位数值；缺失为 None，零保留为 0。"""
    if value is None:
        return None
    match = _FEE_RE.fullmatch(value.strip())
    if match is None:
        raise ValueError(f"费率格式无效: {value!r}")
    try:
        return Decimal(match.group(1))
    except InvalidOperation as exc:
        raise ValueError(f"费率数值无效: {value!r}") from exc


def _parse_established(value: str | None, errors: list[str]) -> date | None:
    if not value or value in ("--", "-", "—"):
        errors.append("成立日期缺失")
        return None
    parsed = _parse_date(value)
    if parsed is None:
        errors.append(f"成立日期格式无效: {value!r}")
    return parsed


def _parse_scale(value: str | None, errors: list[str]) -> tuple[Decimal | None, date | None]:
    if not value or value in ("--", "-", "—"):
        errors.append("净资产规模缺失")
        return None, None
    match = _AMOUNT_RE.search(value)
    if not match:
        errors.append(f"净资产规模格式无效: {value!r}")
        return None, None
    try:
        amount = Decimal(match.group(1).replace(",", ""))
    except InvalidOperation:
        errors.append(f"净资产规模数值无效: {value!r}")
        return None, None
    if amount < 0:
        errors.append("净资产规模为负数")
        return None, None
    multiplier = {"亿元": Decimal("100000000"), "万元": Decimal("10000"), "元": Decimal("1")}
    scale = amount * multiplier[match.group(2)]
    as_of = _parse_date(value)
    if as_of is None:
        errors.append("净资产规模截止日期缺失或无效")
    return scale, as_of


def _extract_code(value: str) -> str | None:
    match = re.fullmatch(r"([0-9]{6})(?:\s*[（(][^（）()]*[）)])?", _clean(value))
    return match.group(1) if match else None


@dataclass(frozen=True)
class FundProfile:
    fund_code: str
    full_name: str | None
    short_name: str | None
    fund_type: str | None
    company_name: str | None
    manager: str | None
    established_date: date | None
    fund_scale: Decimal | None
    scale_as_of: date | None
    benchmark: str | None
    management_fee: str | None
    custody_fee: str | None
    is_etf: bool | None
    is_lof: bool | None
    is_feeder: bool | None
    errors: tuple[str, ...] = ()
    raw: Mapping[str, str] = field(default_factory=dict)

    @property
    def name(self) -> str | None:
        return self.short_name or self.full_name


def parse_profile_html(raw: bytes | str, expected_code: str) -> FundProfile:
    if not isinstance(expected_code, str) or not CODE_RE.fullmatch(expected_code):
        raise ValueError("expected_code 必须为严格六位数字")
    parser = _TableParser()
    parser.feed(_decode_html(raw))
    parser.close()
    parser.finish()

    candidates: list[tuple[int, dict[str, str], dict[str, int]]] = []
    for rows in parser.tables:
        pairs, counts = _pairs_from_rows(rows)
        if not pairs:
            continue
        substantive = sum(1 for key in _SUBSTANTIVE_FIELDS if key in pairs)
        candidates.append((substantive, pairs, counts))
    if not candidates:
        raise ProfileValidationError("未找到基金概况首表 th/td")
    candidates.sort(key=lambda item: item[0], reverse=True)
    _, pairs, counts = candidates[0]

    code_count = counts.get("基金代码", 0)
    if code_count != 1:
        if code_count == 0:
            raise ProfileValidationError("缺少基金代码")
        raise ProfileValidationError("基金代码不唯一")
    code_raw = pairs.get("基金代码")
    if not code_raw:
        raise ProfileValidationError("缺少基金代码")
    parsed_code = _extract_code(code_raw)
    if parsed_code is None:
        raise ProfileValidationError(f"基金代码格式无效: {code_raw!r}")
    if parsed_code != expected_code:
        raise ProfileValidationError(f"基金代码不匹配: {parsed_code} != {expected_code}")

    errors: list[str] = []

    def need(key: str) -> str | None:
        value = pairs.get(key)
        if not value or value in ("--", "-", "—"):
            errors.append(f"{key}缺失")
            return None
        return value

    full_name = need("基金全称")
    short_name = need("基金简称")
    fund_type = need("基金类型")
    company_name = need("基金管理人")
    manager = need("基金经理人")
    benchmark = need("业绩比较基准")  # 仅取业绩比较基准，绝不回退到跟踪标的
    management_fee = _parse_fee(pairs.get("管理费率"), "管理费率", errors)
    custody_fee = _parse_fee(pairs.get("托管费率"), "托管费率", errors)
    established_date = _parse_established(pairs.get("成立日期/规模"), errors)
    fund_scale, scale_as_of = _parse_scale(pairs.get("净资产规模"), errors)

    cls_name = short_name or full_name
    if cls_name:
        is_etf, is_lof, is_feeder = classify_fund(cls_name, fund_type or "")
    else:
        is_etf = is_lof = is_feeder = None

    return FundProfile(
        fund_code=expected_code,
        full_name=full_name,
        short_name=short_name,
        fund_type=fund_type,
        company_name=company_name,
        manager=manager,
        established_date=established_date,
        fund_scale=fund_scale,
        scale_as_of=scale_as_of,
        benchmark=benchmark,
        management_fee=management_fee,
        custody_fee=custody_fee,
        is_etf=is_etf,
        is_lof=is_lof,
        is_feeder=is_feeder,
        errors=tuple(errors),
        raw=dict(pairs),
    )


@dataclass(frozen=True)
class CacheEntry:
    fund_code: str
    url: str
    observed_at: datetime
    body_sha256: str
    body_size: int
    gzip_size: int
    relpath: str


class ProfileCache:
    """append-only gzip ODS 缓存；文件名与 meta 同时保存观测时间与 SHA256。"""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def _dir(self, code: str) -> Path:
        if not CODE_RE.fullmatch(code):
            raise FundCatalogError("缓存代码必须为严格六位数字")
        return self.root / "ods" / "fund_profiles" / code

    def _rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _meta_for(self, path: Path, code: str) -> CacheEntry | None:
        name_match = _CACHE_RE.fullmatch(path.name)
        if not name_match:
            return None
        try:
            stat = path.stat()
            obj = json.loads(Path(str(path) + ".meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(obj, dict) or obj.get("version") != 1:
            return None
        if obj.get("source") != SOURCE or obj.get("fund_code") != code:
            return None
        url = PROFILE_URL_TEMPLATE.format(code)
        if obj.get("url") != url:
            return None
        sha = obj.get("body_sha256")
        if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha) or sha != name_match.group(2):
            return None
        gzip_size = obj.get("gzip_size")
        body_size = obj.get("body_size")
        if (
            not isinstance(gzip_size, int)
            or isinstance(gzip_size, bool)
            or gzip_size != stat.st_size
            or not isinstance(body_size, int)
            or isinstance(body_size, bool)
            or body_size < 0
            or body_size > MAX_HTML_BYTES
        ):
            return None
        try:
            relpath = self._rel(path)
        except ValueError:
            return None
        if obj.get("cache_relpath") != relpath:
            return None
        observed_text = obj.get("observed_at")
        if not isinstance(observed_text, str):
            return None
        try:
            observed_at = _parse_iso(observed_text)
        except ValueError:
            return None
        return CacheEntry(code, url, observed_at, sha, body_size, gzip_size, relpath)

    def save(self, code: str, raw: bytes | bytearray, observed_at: datetime) -> CacheEntry:
        if not CODE_RE.fullmatch(code):
            raise FundCatalogError("缓存代码必须为严格六位数字")
        if not isinstance(raw, (bytes, bytearray)):
            raise FundCatalogError("缓存响应必须为 bytes")
        data = bytes(raw)
        if len(data) > MAX_HTML_BYTES:
            raise FundCatalogError("HTML 响应体超过缓存上限")
        observed = _as_utc(observed_at)
        directory = self._dir(code)
        directory.mkdir(parents=True, exist_ok=True)
        sha = hashlib.sha256(data).hexdigest()
        stamp = observed
        while True:
            filename = f"{stamp.strftime('%Y%m%dT%H%M%S%fZ')}_{sha}.html.gz"
            gzip_path = directory / filename
            meta_path = Path(str(gzip_path) + ".meta.json")
            if not gzip_path.exists() and not meta_path.exists():
                break
            stamp += timedelta(microseconds=1)
        gzip_bytes = gzip.compress(data, compresslevel=6, mtime=0)
        atomic_write_bytes(gzip_path, gzip_bytes)
        relpath = self._rel(gzip_path)
        url = PROFILE_URL_TEMPLATE.format(code)
        meta_obj = {
            "version": 1,
            "source": SOURCE,
            "fund_code": code,
            "url": url,
            "observed_at": stamp.isoformat(),
            "body_sha256": sha,
            "body_size": len(data),
            "gzip_size": len(gzip_bytes),
            "cache_relpath": relpath,
        }
        atomic_write_bytes(
            meta_path,
            json.dumps(meta_obj, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8"),
        )
        return CacheEntry(code, url, stamp, sha, len(data), len(gzip_bytes), relpath)

    def read(self, entry: CacheEntry) -> bytes:
        root = self.root.resolve()
        try:
            path = (self.root / entry.relpath).resolve()
        except OSError as exc:
            raise FundCatalogError("缓存路径解析失败") from exc
        if not path.is_relative_to(root) or not path.is_file():
            raise FundCatalogError("缓存路径越界或不存在")
        try:
            with gzip.open(path, "rb") as handle:
                data = handle.read(entry.body_size + 1)
        except (OSError, EOFError) as exc:
            raise FundCatalogError(f"gzip 读取失败: {type(exc).__name__}") from exc
        if len(data) != entry.body_size:
            raise FundCatalogError("缓存解压长度不匹配")
        if hashlib.sha256(data).hexdigest() != entry.body_sha256:
            raise FundCatalogError("缓存 body_sha256 校验失败")
        return data

    def latest(self, code: str, *, verify: bool = True) -> CacheEntry | None:
        directory = self._dir(code)
        if not directory.is_dir():
            return None
        candidates = sorted(
            (p for p in directory.glob("*.html.gz") if _CACHE_RE.fullmatch(p.name)),
            key=lambda p: p.name,
            reverse=True,
        )
        for path in candidates:
            entry = self._meta_for(path, code)
            if entry is None:
                continue
            if verify:
                try:
                    self.read(entry)
                except FundCatalogError:
                    continue
            return entry
        return None


DDL_SCRIPT = """
CREATE TABLE IF NOT EXISTS public.bp_fund_master (
    fund_code text PRIMARY KEY,
    name text,
    company_name text,
    risk_grade text,
    is_etf boolean NOT NULL DEFAULT false,
    is_lof boolean NOT NULL DEFAULT false,
    is_feeder boolean NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL DEFAULT now(),
    manager text,
    fund_type text,
    management_fee numeric(6,3),
    custody_fee numeric(6,3),
    established_date date,
    fund_scale numeric(20,2),
    fund_scale_as_of date,
    benchmark text,
    catalog_captured_at timestamptz,
    profile_captured_at timestamptz
);
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS name text;
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS company_name text;
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS risk_grade text;
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS is_etf boolean NOT NULL DEFAULT false;
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS is_lof boolean NOT NULL DEFAULT false;
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS is_feeder boolean NOT NULL DEFAULT false;
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS manager text;
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS fund_type text;
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS management_fee numeric(6,3);
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS custody_fee numeric(6,3);
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS established_date date;
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS fund_scale numeric(20,2);
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS fund_scale_as_of date;
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS benchmark text;
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS catalog_captured_at timestamptz;
ALTER TABLE public.bp_fund_master ADD COLUMN IF NOT EXISTS profile_captured_at timestamptz;
COMMENT ON TABLE public.bp_fund_master IS '基金主数据表（单位：无；以基金代码为主键，保留最新规范化概况）';
COMMENT ON COLUMN public.bp_fund_master.fund_code IS '基金代码（严格六位数字文本，主键）';
COMMENT ON COLUMN public.bp_fund_master.name IS '基金简称（文本；缺失时回退基金全称，不臆造）';
COMMENT ON COLUMN public.bp_fund_master.company_name IS '基金管理人公司名称（文本）';
COMMENT ON COLUMN public.bp_fund_master.risk_grade IS '风险等级（文本；缺失保留 NULL，不推断）';
COMMENT ON COLUMN public.bp_fund_master.is_etf IS '是否 ETF（布尔值；ETF 联接基金为 FALSE）';
COMMENT ON COLUMN public.bp_fund_master.is_lof IS '是否 LOF（布尔值；LOF 不当作 ETF）';
COMMENT ON COLUMN public.bp_fund_master.is_feeder IS '是否 ETF 联接基金（布尔值；防止 ETF 与联接混用）';
COMMENT ON COLUMN public.bp_fund_master.updated_at IS '主数据最近写入时间（含时区时间戳）';
COMMENT ON COLUMN public.bp_fund_master.manager IS '基金经理人（文本）';
COMMENT ON COLUMN public.bp_fund_master.fund_type IS '基金类型（文本，如指数型-股票）';
COMMENT ON COLUMN public.bp_fund_master.management_fee IS '管理费年费率（单位：百分比数值，%/年；如 1.5 表示 1.5%/年；缺失 NULL）';
COMMENT ON COLUMN public.bp_fund_master.custody_fee IS '托管费年费率（单位：百分比数值，%/年；如 0.25 表示 0.25%/年；缺失 NULL）';
COMMENT ON COLUMN public.bp_fund_master.established_date IS '基金成立日期（日，来源成立日期/规模）';
COMMENT ON COLUMN public.bp_fund_master.fund_scale IS '基金规模（单位：元，人民币元；由亿元乘以 100000000 换算；缺失 NULL）';
COMMENT ON COLUMN public.bp_fund_master.fund_scale_as_of IS '净资产规模截止日期（日；不臆造历史日期）';
COMMENT ON COLUMN public.bp_fund_master.benchmark IS '业绩比较基准（文本；仅取业绩比较基准，不取跟踪标的）';
COMMENT ON COLUMN public.bp_fund_master.catalog_captured_at IS '最近一次基金目录观测时间（含时区时间戳）';
COMMENT ON COLUMN public.bp_fund_master.profile_captured_at IS '最近一次基金概况观测时间（含时区时间戳）';
CREATE TABLE IF NOT EXISTS public.bp_etl_observation (
    dataset text NOT NULL,
    symbol text NOT NULL,
    source text NOT NULL,
    effective_date date NOT NULL,
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    published_at timestamptz,
    run_id bigint,
    CONSTRAINT bp_etl_observation_pkey PRIMARY KEY (dataset, symbol, source, effective_date, observed_at)
);
ALTER TABLE public.bp_etl_observation ADD COLUMN IF NOT EXISTS observed_at timestamptz NOT NULL DEFAULT clock_timestamp();
ALTER TABLE public.bp_etl_observation ADD COLUMN IF NOT EXISTS payload jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE public.bp_etl_observation ADD COLUMN IF NOT EXISTS published_at timestamptz;
ALTER TABLE public.bp_etl_observation ADD COLUMN IF NOT EXISTS run_id bigint;
COMMENT ON TABLE public.bp_etl_observation IS 'ETL 观测证据表（单位：无；按观测时间保存原始快照与规范化证据）';
COMMENT ON COLUMN public.bp_etl_observation.dataset IS '逻辑数据集名称（文本；本脚本使用 fund_profile）';
COMMENT ON COLUMN public.bp_etl_observation.symbol IS '标的代码（文本；本脚本为基金代码）';
COMMENT ON COLUMN public.bp_etl_observation.source IS '来源标识（文本；本脚本为 em_fund_profile）';
COMMENT ON COLUMN public.bp_etl_observation.effective_date IS '观测业务日期（日；取实际观测时间的上海日期，不写历史生效日）';
COMMENT ON COLUMN public.bp_etl_observation.observed_at IS '实际观测时间（含时区时间戳）';
COMMENT ON COLUMN public.bp_etl_observation.payload IS '证据内容（JSONB；含规范化值、验证错误、缓存路径与 SHA256）';
COMMENT ON COLUMN public.bp_etl_observation.published_at IS '来源公开发布时间（含时区时间戳；未提供为 NULL）';
COMMENT ON COLUMN public.bp_etl_observation.run_id IS '关联 ETL 运行编号（bigint；可空）';
CREATE INDEX IF NOT EXISTS bp_etl_observation_profile_idx ON public.bp_etl_observation (dataset, symbol, observed_at DESC);
"""
_DDL_STATEMENTS = tuple(part.strip() for part in DDL_SCRIPT.split(";") if part.strip())

_UPSERT_SQL = """
INSERT INTO public.bp_fund_master AS m (
 fund_code, name, company_name, is_etf, is_lof, is_feeder, updated_at,
 manager, fund_type, management_fee, custody_fee, established_date,
 fund_scale, fund_scale_as_of, benchmark, profile_captured_at
) VALUES (
 %(fund_code)s, %(name)s, %(company_name)s, COALESCE(%(is_etf)s::boolean, false),
 COALESCE(%(is_lof)s::boolean, false), COALESCE(%(is_feeder)s::boolean, false), now(),
 %(manager)s, %(fund_type)s, %(management_fee)s::numeric(6,3), %(custody_fee)s::numeric(6,3),
 %(established_date)s::date, %(fund_scale)s::numeric(20,2), %(fund_scale_as_of)s::date,
 %(benchmark)s, %(observed_at)s::timestamptz
)
ON CONFLICT (fund_code) DO UPDATE SET
 name = CASE WHEN %(name)s IS NOT NULL AND (m.name IS NULL OR m.profile_captured_at IS NULL OR %(observed_at)s::timestamptz >= m.profile_captured_at) THEN %(name)s ELSE m.name END,
 company_name = CASE WHEN %(company_name)s IS NOT NULL AND (m.company_name IS NULL OR m.profile_captured_at IS NULL OR %(observed_at)s::timestamptz >= m.profile_captured_at) THEN %(company_name)s ELSE m.company_name END,
 is_etf = CASE WHEN %(is_etf)s::boolean IS NOT NULL AND (m.profile_captured_at IS NULL OR %(observed_at)s::timestamptz >= m.profile_captured_at) THEN %(is_etf)s::boolean ELSE m.is_etf END,
 is_lof = CASE WHEN %(is_lof)s::boolean IS NOT NULL AND (m.profile_captured_at IS NULL OR %(observed_at)s::timestamptz >= m.profile_captured_at) THEN %(is_lof)s::boolean ELSE m.is_lof END,
 is_feeder = CASE WHEN %(is_feeder)s::boolean IS NOT NULL AND (m.profile_captured_at IS NULL OR %(observed_at)s::timestamptz >= m.profile_captured_at) THEN %(is_feeder)s::boolean ELSE m.is_feeder END,
 manager = CASE WHEN %(manager)s IS NOT NULL AND (m.manager IS NULL OR m.profile_captured_at IS NULL OR %(observed_at)s::timestamptz >= m.profile_captured_at) THEN %(manager)s ELSE m.manager END,
 fund_type = CASE WHEN %(fund_type)s IS NOT NULL AND (m.fund_type IS NULL OR m.profile_captured_at IS NULL OR %(observed_at)s::timestamptz >= m.profile_captured_at) THEN %(fund_type)s ELSE m.fund_type END,
 management_fee = CASE WHEN %(management_fee)s::numeric(6,3) IS NOT NULL AND (m.management_fee IS NULL OR m.profile_captured_at IS NULL OR %(observed_at)s::timestamptz >= m.profile_captured_at) THEN %(management_fee)s::numeric(6,3) ELSE m.management_fee END,
 custody_fee = CASE WHEN %(custody_fee)s::numeric(6,3) IS NOT NULL AND (m.custody_fee IS NULL OR m.profile_captured_at IS NULL OR %(observed_at)s::timestamptz >= m.profile_captured_at) THEN %(custody_fee)s::numeric(6,3) ELSE m.custody_fee END,
 established_date = CASE WHEN %(established_date)s::date IS NOT NULL AND (m.established_date IS NULL OR m.profile_captured_at IS NULL OR %(observed_at)s::timestamptz >= m.profile_captured_at) THEN %(established_date)s::date ELSE m.established_date END,
 benchmark = CASE WHEN %(benchmark)s IS NOT NULL AND (m.benchmark IS NULL OR m.profile_captured_at IS NULL OR %(observed_at)s::timestamptz >= m.profile_captured_at) THEN %(benchmark)s ELSE m.benchmark END,
 fund_scale = CASE WHEN %(fund_scale)s::numeric(20,2) IS NOT NULL AND %(fund_scale_as_of)s::date IS NOT NULL AND (m.fund_scale_as_of IS NULL OR %(fund_scale_as_of)s::date > m.fund_scale_as_of OR (%(fund_scale_as_of)s::date = m.fund_scale_as_of AND (m.profile_captured_at IS NULL OR %(observed_at)s::timestamptz >= m.profile_captured_at))) THEN %(fund_scale)s::numeric(20,2) ELSE m.fund_scale END,
 fund_scale_as_of = CASE WHEN %(fund_scale)s::numeric(20,2) IS NOT NULL AND %(fund_scale_as_of)s::date IS NOT NULL AND (m.fund_scale_as_of IS NULL OR %(fund_scale_as_of)s::date > m.fund_scale_as_of OR (%(fund_scale_as_of)s::date = m.fund_scale_as_of AND (m.profile_captured_at IS NULL OR %(observed_at)s::timestamptz >= m.profile_captured_at))) THEN %(fund_scale_as_of)s::date ELSE m.fund_scale_as_of END,
 profile_captured_at = CASE WHEN m.profile_captured_at IS NULL OR %(observed_at)s::timestamptz >= m.profile_captured_at THEN %(observed_at)s::timestamptz ELSE m.profile_captured_at END,
 updated_at = now()
"""
_OBS_SQL = """
INSERT INTO public.bp_etl_observation (dataset, symbol, source, effective_date, observed_at, payload)
VALUES (%s, %s, %s, %s, %s, %s::jsonb)
ON CONFLICT DO NOTHING
"""


def ensure_schema(conn) -> None:
    try:
        with conn.cursor() as cur:
            for statement in _DDL_STATEMENTS:
                cur.execute(statement)
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise


def _profile_params(profile: FundProfile, meta: CacheEntry) -> dict[str, object]:
    scale = profile.fund_scale if profile.fund_scale is not None and profile.scale_as_of is not None else None
    as_of = profile.scale_as_of if scale is not None else None
    return {
        "fund_code": profile.fund_code,
        "name": profile.name,
        "company_name": profile.company_name,
        "manager": profile.manager,
        "fund_type": profile.fund_type,
        "management_fee": _fee_percentage_points(profile.management_fee),
        "custody_fee": _fee_percentage_points(profile.custody_fee),
        "established_date": profile.established_date,
        "fund_scale": scale,
        "fund_scale_as_of": as_of,
        "benchmark": profile.benchmark,
        "is_etf": profile.is_etf,
        "is_lof": profile.is_lof,
        "is_feeder": profile.is_feeder,
        "observed_at": _as_utc(meta.observed_at),
    }


def _evidence_payload(profile: FundProfile, meta: CacheEntry) -> dict[str, object]:
    return {
        "fund_code": profile.fund_code,
        "source_url": meta.url,
        "observed_at": _as_utc(meta.observed_at).isoformat(),
        "cache_relpath": meta.relpath,
        "body_sha256": meta.body_sha256,
        "body_size": meta.body_size,
        "full_name": profile.full_name,
        "name": profile.name,
        "fund_type": profile.fund_type,
        "company_name": profile.company_name,
        "manager": profile.manager,
        "established_date": profile.established_date.isoformat() if profile.established_date else None,
        "fund_scale_yuan": str(profile.fund_scale) if profile.fund_scale is not None else None,
        "scale_as_of": profile.scale_as_of.isoformat() if profile.scale_as_of else None,
        "benchmark": profile.benchmark,
        "management_fee": profile.management_fee,
        "custody_fee": profile.custody_fee,
        "is_etf": profile.is_etf,
        "is_lof": profile.is_lof,
        "is_feeder": profile.is_feeder,
        "validation_errors": list(profile.errors),
        "raw_fields": dict(profile.raw),
    }


def apply_profile(conn, profile: FundProfile, meta: CacheEntry) -> None:
    """单基金一个事务：主数据 upsert + bp_etl_observation 证据。"""
    observed = _as_utc(meta.observed_at)
    params = _profile_params(profile, meta)
    payload = json.dumps(
        _evidence_payload(profile, meta),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(_UPSERT_SQL, params)
            cur.execute(
                _OBS_SQL,
                (DATASET, profile.fund_code, SOURCE, observed.astimezone(SH_TZ).date(), observed, payload),
            )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise


def make_http_client() -> PoliteHttpClient:
    import requests

    session = requests.Session()
    session.trust_env = False
    try:
        session.cookies.clear()
    except Exception:
        pass
    policies = {
        **DEFAULT_HOST_POLICIES,
        "fundf10.eastmoney.com": HostPolicy(
            min_interval=1.0,
            max_bytes=MAX_HTML_BYTES,
            allowed_path_prefixes=(),
        ),
    }
    return PoliteHttpClient(session, policies=policies)


def _parse_codes(value: str) -> list[str]:
    codes: list[str] = []
    for part in value.split(","):
        code = part.strip()
        if not code:
            continue
        if not CODE_RE.fullmatch(code):
            raise ValueError(f"无效基金代码: {code!r}")
        if code not in codes:
            codes.append(code)
    if not codes:
        raise ValueError("未提供有效基金代码")
    return codes


def _catalog_codes(
    cache_dir: Path, client: PoliteHttpClient | None, offline: bool, refresh: bool, tracked_only: bool = False
) -> list[str]:
    store = CacheStore(cache_dir)
    meta = None if refresh else store.find_latest(SOURCE_CATALOG, verify_body=True)
    if meta is not None:
        raw = store.read_response(meta)
    elif offline:
        raise FundCatalogError("离线模式缺少基金目录缓存")
    else:
        if client is None:
            raise FundCatalogError("缺少 HTTP 客户端")
        raw = client.get_bytes(CATALOG_URL, max_bytes=MAX_CATALOG_BYTES)
        store.save_response(SOURCE_CATALOG, None, CATALOG_URL, raw, captured_at=datetime.now(_UTC))
    entries = parse_catalog_js(raw).entries
    if tracked_only:
        entries = [entry for entry in entries if entry.is_etf and not entry.is_feeder]
    return [entry.fund_code for entry in entries]


_PG_ALL_SQL = "SELECT fund_code FROM public.bp_fund_master ORDER BY fund_code"
_PG_TRACKED_SQL = (
    "SELECT fund_code FROM public.bp_fund_master "
    "WHERE is_etf IS TRUE AND COALESCE(is_feeder, false) = false ORDER BY fund_code"
)
_PG_TRACKED_SIMPLE_SQL = (
    "SELECT fund_code FROM public.bp_fund_master WHERE is_etf IS TRUE ORDER BY fund_code"
)


def _pg_codes(conn, sql: str) -> list[str]:
    own = conn is None
    if own:
        conn = connect_db()
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            rows = cur.fetchall()
        return sorted(
            {
                str(row[0])
                for row in rows
                if row and row[0] is not None and CODE_RE.fullmatch(str(row[0]))
            }
        )
    except Exception:
        if not own:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        if own:
            try:
                conn.close()
            except Exception:
                pass


def _all_codes(conn, cache_dir: Path, client, offline: bool, refresh: bool) -> list[str]:
    try:
        codes = _catalog_codes(cache_dir, client, offline, refresh, False)
        if codes:
            return codes
    except UpstreamStop:
        raise
    except Exception:
        pass
    return _pg_codes(conn, _PG_ALL_SQL)


def _tracked_codes(conn, cache_dir: Path, client, offline: bool, refresh: bool) -> list[str]:
    for sql in (_PG_TRACKED_SQL, _PG_TRACKED_SIMPLE_SQL):
        try:
            codes = _pg_codes(conn, sql)
            if codes:
                return codes
        except Exception:
            continue
    return _catalog_codes(cache_dir, client, offline, refresh, True)


def _select_codes(args, conn, client, cache_dir: Path) -> list[str]:
    if args.codes:
        codes = _parse_codes(args.codes)
        if args.tracked:
            tracked = set(_tracked_codes(conn, cache_dir, client, args.offline, args.refresh))
            codes = [code for code in codes if code in tracked]
        return sorted(set(codes))
    if args.all:
        codes = _all_codes(conn, cache_dir, client, args.offline, args.refresh)
        if args.tracked:
            tracked = set(_tracked_codes(conn, cache_dir, client, args.offline, args.refresh))
            codes = [code for code in codes if code in tracked]
        return sorted(set(codes))
    if args.tracked:
        return sorted(set(_tracked_codes(conn, cache_dir, client, args.offline, args.refresh)))
    raise ValueError("必须指定 --codes、--all 或 --tracked")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m scripts.sync_fund_profiles",
        description="同步公开基金概况（业绩基准、规模、费率、经理等）",
    )
    parser.add_argument("--cache-dir", required=True, type=Path)
    parser.add_argument("--codes", help="逗号分隔六位基金代码")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--fetch-only", action="store_true")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--max-codes", type=int)
    parser.add_argument("--tracked", action="store_true")
    args = parser.parse_args(argv)
    if args.codes and args.all:
        parser.error("--codes 与 --all 互斥")
    if not (args.codes or args.all or args.tracked):
        parser.error("必须指定 --codes、--all 或 --tracked")
    if args.max_codes is not None and args.max_codes <= 0:
        parser.error("--max-codes 必须为正整数")
    if args.offline and args.refresh:
        parser.error("--offline 与 --refresh 不能同时使用")
    return args


def main(argv=None) -> int:
    try:
        args = parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    write_mode = bool(args.apply and not args.fetch_only)
    cache = ProfileCache(args.cache_dir)
    client = None
    conn = None
    db_name = None
    try:
        if not args.offline:
            client = make_http_client()
        if write_mode:
            try:
                conn = connect_db()
                db_name = ensure_writable_database(conn)
                ensure_schema(conn)
            except Exception as exc:
                print(f"ERROR database: {type(exc).__name__}: {exc}", file=sys.stderr)
                return 2
        try:
            codes = _select_codes(args, conn, client, args.cache_dir)
        except UpstreamStop as exc:
            print(f"STOP {exc.reason}: {exc}", file=sys.stderr)
            return 2
        except Exception as exc:
            print(f"ERROR selection: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        codes = sorted(set(codes))
        if not codes:
            print("ERROR 未选择到基金代码", file=sys.stderr)
            return 1
        requested = len(codes)
        if args.max_codes is not None:
            codes = codes[: args.max_codes]

        observations: list[dict[str, object]] = []
        failures: dict[str, str] = {}
        stop_reason = None
        cache_hits = fetched = applied = validation_errors = 0
        for code in codes:
            used_cache = False
            applied_flag = False
            try:
                meta = None
                raw = None
                if not args.refresh:
                    entry = cache.latest(code, verify=True)
                    if entry is not None:
                        try:
                            raw = cache.read(entry)
                            meta = entry
                            used_cache = True
                            cache_hits += 1
                        except FundCatalogError:
                            raw = None
                if raw is None:
                    if args.offline or client is None:
                        raise FundCatalogError("离线模式缺少可用缓存")
                    url = PROFILE_URL_TEMPLATE.format(code)
                    raw = client.get_bytes(url, max_bytes=MAX_HTML_BYTES)
                    meta = cache.save(code, raw, datetime.now(_UTC))
                    fetched += 1
                profile = parse_profile_html(raw, code)
                if profile.errors:
                    validation_errors += len(profile.errors)
                    print(
                        f"{code} validation_errors={len(profile.errors)}: {' | '.join(profile.errors)}",
                        file=sys.stderr,
                    )
                if write_mode:
                    apply_profile(conn, profile, meta)
                    applied += 1
                    applied_flag = True
                scale_text = str(profile.fund_scale) if profile.fund_scale is not None else None
                observations.append(
                    {
                        "code": code,
                        "observed_at": meta.observed_at.isoformat(),
                        "scale_as_of": profile.scale_as_of.isoformat() if profile.scale_as_of else None,
                        "fund_scale": scale_text,
                        "cache_relpath": meta.relpath,
                        "body_sha256": meta.body_sha256,
                        "cache_hit": used_cache,
                        "applied": applied_flag,
                        "errors": list(profile.errors),
                    }
                )
                print(
                    f"{code} observed_at={meta.observed_at.isoformat()} "
                    f"scale_as_of={profile.scale_as_of.isoformat() if profile.scale_as_of else None} "
                    f"fund_scale={scale_text} errors={len(profile.errors)} applied={applied_flag}"
                )
            except UpstreamStop as exc:
                stop_reason = f"{exc.reason}: {exc}"
                print(f"STOP {stop_reason}", file=sys.stderr)
                break
            except Exception as exc:
                failures[code] = f"{type(exc).__name__}: {exc}"
                print(f"{code} FAIL {failures[code]}", file=sys.stderr)
                continue

        summary = {
            "requested": requested,
            "selected": len(codes),
            "database_applied": write_mode,
            "database": db_name,
            "cache_hits": cache_hits,
            "fetched": fetched,
            "applied": applied,
            "validation_error_count": validation_errors,
            "validation_failure_codes": sum(1 for item in observations if item["errors"]),
            "failures": failures,
            "stop": stop_reason,
            "observations": observations,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        if stop_reason:
            return 2
        if failures:
            return 1
        return 0
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
