"""A 股/ETF/LOF 主数据同步核心：新浪分页、严格校验、原子缓存、可审计落库。"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import os
import re
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

import psycopg
import requests

STOCK_URL = (
    "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "Market_Center.getHQNodeData"
)
FUND_URL = (
    "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "Market_Center.getHQNodeDataSimple"
)
STOCK_NODE = "hs_a"
FUND_NODES = {"etf": "etf_hq_fund", "lof": "lof_hq_fund"}
STOCK_PAGE_SIZE = 100
FUND_PAGE_SIZE = 5000
STOCK_MAX_PAGES = 100
FUND_MAX_PAGES = 10
MAX_ATTEMPTS = 3
MAX_BYTES = 8 * 1024 * 1024
MAX_RETRY_AFTER = 120.0
_TIMEOUT = (5, 20)
_HEADERS = {
    "User-Agent": "bp-next-cn-universe/1.0",
    "Accept": "application/json",
    "Referer": "https://finance.sina.com.cn/",
}
CN_TZ = timezone(timedelta(hours=8))

_MIN_INTERVAL = 1.0
_HOST_NEXT: dict[str, float] = {}
_HOST_LOCK = threading.Lock()
_sleep = time.sleep
_monotonic = time.monotonic

_RE_SYM = re.compile(r"([a-z]{2})(\d{6})")
_RE_SH = re.compile(r"(?:600|601|603|605|688)\d{3}")
_RE_SZ = re.compile(r"(?:000|001|002|003|300|301|302)\d{3}")
_RE_BJ = re.compile(r"(?:43\d{4}|83\d{4}|87\d{4}|920\d{3})")


class HTTPPolicyError(RuntimeError):
    """网络策略/限流错误（429、403 或重试耗尽）。"""


class ValidationError(RuntimeError):
    """源数据或分页校验失败。"""


class CacheError(RuntimeError):
    """本地缓存缺失、损坏或摘要不一致。"""


class DatabaseGuardError(RuntimeError):
    """当前数据库不在允许的 bp_next 范围内。"""


@dataclass(frozen=True)
class Stock:
    code: str
    market: str
    board: str
    name: str
    is_st: bool


@dataclass(frozen=True)
class Fund:
    code: str
    market: str
    name: str
    category: str
    source: str = "sina_fund_list"


@dataclass
class Universe:
    stocks: list[Stock]
    funds: list[Fund]
    failures: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures

    def counts(self) -> dict[str, Any]:
        sm = Counter(s.market for s in self.stocks)
        funds: dict[str, Any] = {}
        for category in ("etf", "lof"):
            cm = Counter(f.market for f in self.funds if f.category == category)
            funds[category] = {
                "SH": cm.get("SH", 0),
                "SZ": cm.get("SZ", 0),
                "total": sum(cm.values()),
            }
        return {
            "stocks": {m: sm.get(m, 0) for m in ("SH", "SZ", "BJ")},
            "funds": funds,
            "etf": funds["etf"]["total"],
            "lof": funds["lof"]["total"],
        }


@dataclass
class Snapshot:
    observed_at: str
    sha256: str
    raw: dict[str, Any]
    cache_file: Optional[str] = None
    from_cache: bool = False
    notes: list[str] = field(default_factory=list)


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _obs_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def observation_date(observed_at: str) -> date:
    """观测证据日期（Asia/Shanghai），不是行情交易日/收盘日。"""
    return _obs_dt(observed_at).astimezone(CN_TZ).date()


def _throttle(url: str) -> None:
    host = urlsplit(url).hostname or ""
    with _HOST_LOCK:
        now = _monotonic()
        slot = max(now, _HOST_NEXT.get(host, 0.0))
        _HOST_NEXT[host] = slot + _MIN_INTERVAL
    wait = slot - now
    if wait > 0:
        _sleep(wait)


def _parse_retry_after(value: Any) -> Optional[float]:
    if not value:
        return None
    try:
        return max(0.0, float(str(value).strip()))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(str(value))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def _http_json(url: str, params: Mapping[str, Any], session: Any = None) -> list[Any]:
    getter = (session or requests).get
    for attempt in range(1, MAX_ATTEMPTS + 1):
        _throttle(url)
        try:
            resp = getter(url, params=dict(params), headers=dict(_HEADERS), timeout=_TIMEOUT)
        except (requests.RequestException, OSError) as exc:
            if attempt >= MAX_ATTEMPTS:
                raise HTTPPolicyError(
                    f"network error after {attempt} attempts: {type(exc).__name__}"
                ) from exc
            _sleep(float(attempt))
            continue
        status = int(getattr(resp, "status_code", 200) or 200)
        headers = getattr(resp, "headers", {}) or {}
        if status == 403:
            raise HTTPPolicyError("HTTP 403; stopping without retry or evasion")
        if status in (429, 503):
            if attempt >= MAX_ATTEMPTS:
                raise HTTPPolicyError(f"persistent HTTP {status}; stopping")
            ra = _parse_retry_after(headers.get("Retry-After") or headers.get("retry-after"))
            wait = ra if ra is not None else float(attempt)
            if wait > MAX_RETRY_AFTER:
                raise HTTPPolicyError(
                    f"Retry-After {wait:.0f}s exceeds bound {MAX_RETRY_AFTER:.0f}s; stopping"
                )
            _sleep(wait)
            continue
        if status >= 500:
            if attempt >= MAX_ATTEMPTS:
                raise HTTPPolicyError(f"persistent HTTP {status}; stopping")
            _sleep(float(attempt))
            continue
        if status >= 400:
            raise HTTPPolicyError(f"HTTP {status}; stopping")
        content = getattr(resp, "content", None)
        if isinstance(content, (bytes, bytearray)) and len(content) > MAX_BYTES:
            raise ValidationError(f"response too large: {len(content)} bytes")
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 - 严格 JSON，不使用 eval
            raise ValidationError(f"invalid JSON: {type(exc).__name__}") from exc
        if not isinstance(data, list):
            raise ValidationError(f"expected JSON array, got {type(data).__name__}")
        return data
    raise HTTPPolicyError("HTTP request failed")


def _fetch_pages(
    url: str,
    node: str,
    page_size: int,
    max_pages: int,
    params_factory: Any,
    session: Any = None,
) -> list[list[Any]]:
    pages: list[list[Any]] = []
    for page in range(1, max_pages + 1):
        rows = _http_json(url, params_factory(page), session)
        if not rows:
            break
        pages.append(rows)
        if len(rows) < page_size:
            break
    else:
        raise ValidationError(f"{node}: exceeded {max_pages} pages without empty/short page")
    if not pages:
        raise ValidationError(f"{node}: empty first page")
    return pages


def _stock_params(page: int) -> dict[str, str]:
    return {
        "page": str(page),
        "num": str(STOCK_PAGE_SIZE),
        "sort": "symbol",
        "asc": "1",
        "node": STOCK_NODE,
        "symbol": "",
        "_s_r_a": "init" if page == 1 else "page",
    }


def _fund_params(node: str, page: int) -> dict[str, str]:
    return {
        "page": str(page),
        "num": str(FUND_PAGE_SIZE),
        "sort": "symbol",
        "asc": "0",
        "node": node,
    }


def fetch_stocks(session: Any = None) -> list[list[Any]]:
    return _fetch_pages(
        STOCK_URL, STOCK_NODE, STOCK_PAGE_SIZE, STOCK_MAX_PAGES, _stock_params, session
    )


def fetch_funds(session: Any = None) -> dict[str, list[list[Any]]]:
    return {
        category: _fetch_pages(
            FUND_URL,
            node,
            FUND_PAGE_SIZE,
            FUND_MAX_PAGES,
            lambda page, n=node: _fund_params(n, page),
            session,
        )
        for category, node in FUND_NODES.items()
    }


def fetch_raw(session: Any = None) -> dict[str, Any]:
    return {"stocks": fetch_stocks(session), **fetch_funds(session)}


def _is_st_name(name: str) -> bool:
    return name.upper().startswith(("ST", "*ST", "SST", "S*ST"))


def _board(market: str, code: str) -> str:
    if market == "BJ":
        return "bse"
    if market == "SH":
        return "star" if code.startswith("688") else "main"
    return "chinext" if code.startswith(("300", "301", "302")) else "main"


def normalize_stock_row(row: Any) -> tuple[Optional[Stock], Optional[str]]:
    if not isinstance(row, Mapping):
        return None, "invalid:not_object"
    sym = str(row.get("symbol") or "").strip().lower()
    code_raw = row.get("code")
    code = "" if code_raw is None else str(code_raw).strip()
    name = str(row.get("name") or "").strip()
    if not name:
        return None, "invalid:missing_name"
    m = _RE_SYM.fullmatch(sym)
    if not m:
        if sym.startswith("hk") or re.fullmatch(r"(?:hk|sh|sz|bj)?\d{1,5}", sym):
            return None, "excluded:hk_or_non_six_digit"
        return None, "invalid:symbol"
    market_raw, sym_code = m.groups()
    if code and code != sym_code:
        return None, "invalid:code_symbol_mismatch"
    code = code or sym_code
    market = market_raw.upper()
    if market not in ("SH", "SZ", "BJ"):
        return None, f"excluded:market_{market}"
    if market == "SH":
        valid = bool(_RE_SH.fullmatch(code))
    elif market == "SZ":
        valid = bool(_RE_SZ.fullmatch(code))
    else:
        valid = bool(_RE_BJ.fullmatch(code))
    if not valid:
        if (market == "SH" and code.startswith(("900", "689"))) or (
            market == "SZ" and code.startswith("200")
        ):
            return None, "excluded:b_share_or_cdr"
        return None, f"invalid:{market.lower()}_code"
    return Stock(code, market, _board(market, code), name, _is_st_name(name)), None


def normalize_fund_row(row: Any, category: str) -> tuple[Optional[Fund], Optional[str]]:
    if category not in ("etf", "lof"):
        return None, "invalid:category"
    if not isinstance(row, Mapping):
        return None, "invalid:not_object"
    sym = str(row.get("symbol") or "").strip().lower()
    code_raw = row.get("code")
    code = "" if code_raw is None else str(code_raw).strip()
    name = str(row.get("name") or "").strip()
    if not name:
        return None, "invalid:missing_name"
    m = _RE_SYM.fullmatch(sym)
    if not m:
        if sym.startswith("hk") or re.fullmatch(r"(?:hk|sh|sz|bj)?\d{1,5}", sym):
            return None, "excluded:hk_or_non_six_digit"
        return None, "invalid:symbol"
    market_raw, sym_code = m.groups()
    if code and code != sym_code:
        return None, "invalid:code_symbol_mismatch"
    code = code or sym_code
    market = market_raw.upper()
    if market not in ("SH", "SZ"):
        return None, f"excluded:market_{market}"
    if code.startswith(("900", "200", "689")):
        return None, "excluded:b_share_or_cdr"
    return Fund(code, market, name, category), None


def _page_issues(pages: Any, label: str, max_size: int) -> list[str]:
    if not isinstance(pages, list) or not pages:
        return [f"{label}:pages_missing"]
    issues: list[str] = []
    for idx, page in enumerate(pages, 1):
        if not isinstance(page, list):
            issues.append(f"{label}:page{idx}:not_array")
            continue
        if not page:
            issues.append(f"{label}:page{idx}:empty")
            continue
        if len(page) > max_size:
            issues.append(f"{label}:page{idx}:too_large:{len(page)}")
        if len(page) < max_size and idx != len(pages):
            issues.append(f"{label}:page{idx}:partial_before_last")
    return issues


def parse_universe(raw: Any) -> Universe:
    failures: list[str] = []
    excluded: list[str] = []
    if not isinstance(raw, Mapping):
        return Universe([], [], ["raw:not_object"], [])
    stock_pages = raw.get("stocks")
    failures.extend(_page_issues(stock_pages, "stocks", STOCK_PAGE_SIZE))
    stocks: dict[str, Stock] = {}
    for pi, page in enumerate(stock_pages if isinstance(stock_pages, list) else [], 1):
        if not isinstance(page, list):
            continue
        for ri, row in enumerate(page):
            stock, issue = normalize_stock_row(row)
            if issue:
                target = excluded if issue.startswith("excluded:") else failures
                target.append(f"stock:{issue}" if target is excluded else f"stock:p{pi}:r{ri}:{issue}")
                continue
            assert stock is not None
            if stock.code in stocks:
                failures.append(
                    f"duplicate_stock:{stock.code}:{stocks[stock.code].market}->{stock.market}"
                )
            else:
                stocks[stock.code] = stock
    market_counts = Counter(s.market for s in stocks.values())
    for market in ("SH", "SZ", "BJ"):
        if market_counts.get(market, 0) == 0:
            failures.append(f"stocks:missing_market:{market}")

    funds: dict[str, Fund] = {}
    for category in ("etf", "lof"):
        pages = raw.get(category)
        failures.extend(_page_issues(pages, f"funds:{category}", FUND_PAGE_SIZE))
        cat_count = 0
        for pi, page in enumerate(pages if isinstance(pages, list) else [], 1):
            if not isinstance(page, list):
                continue
            for ri, row in enumerate(page):
                fund, issue = normalize_fund_row(row, category)
                if issue:
                    target = excluded if issue.startswith("excluded:") else failures
                    target.append(
                        f"fund:{category}:{issue}"
                        if target is excluded
                        else f"fund:{category}:p{pi}:r{ri}:{issue}"
                    )
                    continue
                assert fund is not None
                if fund.code in funds:
                    failures.append(f"duplicate_fund:{fund.code}:{funds[fund.code].category}->{category}")
                else:
                    funds[fund.code] = fund
                    cat_count += 1
        if cat_count == 0:
            failures.append(f"funds:{category}:empty_category")
    return Universe(list(stocks.values()), list(funds.values()), failures, excluded)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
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
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def save_snapshot(cache_dir: str | Path, raw: Mapping[str, Any], observed_at: str) -> Snapshot:
    _obs_dt(observed_at)
    data = {k: raw.get(k) for k in ("stocks", "etf", "lof")}
    doc = {"schema": 1, "observed_at": observed_at, **data}
    blob = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    gz = gzip.compress(blob, compresslevel=6, mtime=0)
    digest = hashlib.sha256(gz).hexdigest()
    root = Path(cache_dir)
    root.mkdir(parents=True, exist_ok=True)
    stamp = re.sub(r"[^0-9A-Za-z]+", "", observed_at)[:24] or "obs"
    target = root / f"cn_universe_{stamp}_{os.urandom(4).hex()}.json.gz"
    _atomic_write_bytes(target, gz)
    manifest = {
        "schema": 1,
        "observed_at": observed_at,
        "sha256": digest,
        "file": target.name,
        "bytes": len(gz),
    }
    _atomic_write_bytes(
        root / "latest.json",
        json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode("utf-8"),
    )
    return Snapshot(observed_at, digest, data, cache_file=str(target), from_cache=False)


def load_snapshot(cache_dir: str | Path) -> Snapshot:
    root = Path(cache_dir)
    mp = root / "latest.json"
    if not mp.is_file():
        raise CacheError("no cache manifest")
    try:
        manifest = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CacheError(f"invalid cache manifest: {exc}") from exc
    if not isinstance(manifest, Mapping):
        raise CacheError("cache manifest is not an object")
    name, sha, obs = manifest.get("file"), manifest.get("sha256"), manifest.get("observed_at")
    if (
        not isinstance(name, str)
        or not name
        or ("/" in name or "\\" in name)
        or Path(name).name != name
        or not isinstance(sha, str)
        or len(sha) != 64
        or not isinstance(obs, str)
    ):
        raise CacheError("cache manifest fields invalid")
    try:
        observation_date(obs)
    except ValueError as exc:
        raise CacheError("cache observed_at invalid") from exc
    path = root / name
    try:
        gz = path.read_bytes()
    except OSError as exc:
        raise CacheError(f"cache file unreadable: {exc}") from exc
    if hashlib.sha256(gz).hexdigest() != sha:
        raise CacheError("cache sha256 mismatch")
    try:
        doc = json.loads(gzip.decompress(gz).decode("utf-8"))
    except (OSError, EOFError, ValueError) as exc:
        raise CacheError(f"cache gzip/json invalid: {exc}") from exc
    if not isinstance(doc, Mapping) or doc.get("observed_at") != obs:
        raise CacheError("cache observation time mismatch")
    raw = {k: doc.get(k) for k in ("stocks", "etf", "lof")}
    return Snapshot(obs, sha, raw, cache_file=str(path), from_cache=True)


def load_or_fetch(
    cache_dir: str | Path,
    *,
    offline: bool = False,
    refresh: bool = False,
    session: Any = None,
) -> Snapshot:
    if offline and refresh:
        raise ValueError("--offline and --refresh are mutually exclusive")
    if offline:
        return load_snapshot(cache_dir)
    note: Optional[str] = None
    if not refresh and (Path(cache_dir) / "latest.json").is_file():
        try:
            return load_snapshot(cache_dir)
        except CacheError as exc:
            note = f"cache_invalid:{exc}"
    raw = fetch_raw(session)
    snap = save_snapshot(cache_dir, raw, _now_iso())
    if note:
        snap.notes.append(note)
    return snap


def write_csv(universe: Universe, path: str | Path) -> Path:
    if not universe.ok:
        raise ValidationError("refusing export with validation failures: " + "; ".join(universe.failures[:3]))
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["kind", "code", "market", "name"])
    for s in sorted(universe.stocks, key=lambda x: (x.market, x.code)):
        writer.writerow(["stock", s.code, s.market, s.name])
    for f in sorted(universe.funds, key=lambda x: (x.category, x.market, x.code)):
        writer.writerow(["etf", f.code, f.market, f.name])
    target = Path(path)
    _atomic_write_bytes(target, buf.getvalue().encode("utf-8"))
    return target


STOCK_UPSERT = """
INSERT INTO public.bp_stock_master
  (stock_code, market, board, name, is_st, is_delisted, adjust_modes, updated_at)
VALUES (%s, %s, %s, %s, %s, FALSE, ARRAY['bfq','hfq']::text[], now())
ON CONFLICT (stock_code) DO UPDATE SET
  name = EXCLUDED.name, board = EXCLUDED.board, is_st = EXCLUDED.is_st, updated_at = now()
WHERE public.bp_stock_master.market = EXCLUDED.market
RETURNING stock_code
"""

ETF_UPSERT = """
INSERT INTO public.bp_etf_master
  (etf_code, name, market, category, source, updated_at)
VALUES (%s, %s, %s, %s, 'sina_fund_list', now())
ON CONFLICT (etf_code) DO UPDATE SET
  name = EXCLUDED.name, category = EXCLUDED.category,
  source = EXCLUDED.source, updated_at = now()
WHERE public.bp_etf_master.market = EXCLUDED.market
RETURNING etf_code
"""

OBS_SQL = """
INSERT INTO public.bp_etl_observation
  (dataset, symbol, source, effective_date, observed_at, payload)
VALUES (%s, 'ALL', %s, %s, %s, %s::jsonb)
ON CONFLICT DO NOTHING
"""

DDL = r"""
SET LOCAL statement_timeout = '30000ms';
SET LOCAL lock_timeout = '5000ms';
CREATE TABLE IF NOT EXISTS public.bp_stock_master (
  stock_code text NOT NULL, market text NOT NULL, board text, name text NOT NULL,
  industry_l1 text, industry_l2 text, is_st boolean NOT NULL DEFAULT false,
  is_delisted boolean NOT NULL DEFAULT false, listed_at date, delisted_at date,
  adjust_modes text[] NOT NULL DEFAULT ARRAY['bfq','hfq']::text[],
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT bp_stock_master_pkey PRIMARY KEY (stock_code),
  CONSTRAINT bp_stock_master_market_chk CHECK (market IN ('SH','SZ','BJ','HK')),
  CONSTRAINT bp_stock_master_code_chk CHECK (stock_code ~ '^[0-9]{6}$'),
  CONSTRAINT bp_stock_master_dates_chk CHECK (delisted_at IS NULL OR listed_at IS NULL OR delisted_at >= listed_at)
);
ALTER TABLE public.bp_stock_master
  ADD COLUMN IF NOT EXISTS market text, ADD COLUMN IF NOT EXISTS board text,
  ADD COLUMN IF NOT EXISTS name text, ADD COLUMN IF NOT EXISTS industry_l1 text,
  ADD COLUMN IF NOT EXISTS industry_l2 text, ADD COLUMN IF NOT EXISTS is_st boolean DEFAULT false,
  ADD COLUMN IF NOT EXISTS is_delisted boolean DEFAULT false,
  ADD COLUMN IF NOT EXISTS listed_at date, ADD COLUMN IF NOT EXISTS delisted_at date,
  ADD COLUMN IF NOT EXISTS adjust_modes text[] DEFAULT ARRAY['bfq','hfq']::text[],
  ADD COLUMN IF NOT EXISTS updated_at timestamptz DEFAULT now();
ALTER TABLE public.bp_stock_master ALTER COLUMN adjust_modes SET DEFAULT ARRAY['bfq','hfq']::text[];
CREATE TABLE IF NOT EXISTS public.bp_etf_master (
  etf_code text NOT NULL, name text NOT NULL, market text NOT NULL, category text NOT NULL,
  source text NOT NULL DEFAULT 'sina_fund_list', updated_at timestamptz NOT NULL DEFAULT now(),
  listed_at date, delisted_at date,
  CONSTRAINT bp_etf_master_pkey PRIMARY KEY (etf_code),
  CONSTRAINT bp_etf_master_category_chk CHECK (category IN ('etf','lof')),
  CONSTRAINT bp_etf_master_code_chk CHECK (etf_code ~ '^[0-9]{6}$'),
  CONSTRAINT bp_etf_master_dates_chk CHECK (delisted_at IS NULL OR listed_at IS NULL OR delisted_at >= listed_at)
);
ALTER TABLE public.bp_etf_master
  ADD COLUMN IF NOT EXISTS name text, ADD COLUMN IF NOT EXISTS market text,
  ADD COLUMN IF NOT EXISTS category text,
  ADD COLUMN IF NOT EXISTS source text DEFAULT 'sina_fund_list',
  ADD COLUMN IF NOT EXISTS updated_at timestamptz DEFAULT now(),
  ADD COLUMN IF NOT EXISTS listed_at date, ADD COLUMN IF NOT EXISTS delisted_at date;
ALTER TABLE public.bp_etf_master ALTER COLUMN source SET DEFAULT 'sina_fund_list';
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.bp_stock_master'::regclass AND contype='p') THEN
    ALTER TABLE public.bp_stock_master ADD CONSTRAINT bp_stock_master_pkey PRIMARY KEY (stock_code);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.bp_etf_master'::regclass AND contype='p') THEN
    ALTER TABLE public.bp_etf_master ADD CONSTRAINT bp_etf_master_pkey PRIMARY KEY (etf_code);
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.bp_stock_master'::regclass AND conname='bp_stock_master_market_chk') THEN
    ALTER TABLE public.bp_stock_master ADD CONSTRAINT bp_stock_master_market_chk CHECK (market IN ('SH','SZ','BJ','HK')) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.bp_stock_master'::regclass AND conname='bp_stock_master_code_chk') THEN
    ALTER TABLE public.bp_stock_master ADD CONSTRAINT bp_stock_master_code_chk CHECK (stock_code ~ '^[0-9]{6}$') NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.bp_stock_master'::regclass AND conname='bp_stock_master_dates_chk') THEN
    ALTER TABLE public.bp_stock_master ADD CONSTRAINT bp_stock_master_dates_chk CHECK (delisted_at IS NULL OR listed_at IS NULL OR delisted_at >= listed_at) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.bp_etf_master'::regclass AND conname='bp_etf_master_category_chk') THEN
    ALTER TABLE public.bp_etf_master ADD CONSTRAINT bp_etf_master_category_chk CHECK (category IN ('etf','lof')) NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.bp_etf_master'::regclass AND conname='bp_etf_master_code_chk') THEN
    ALTER TABLE public.bp_etf_master ADD CONSTRAINT bp_etf_master_code_chk CHECK (etf_code ~ '^[0-9]{6}$') NOT VALID;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public.bp_etf_master'::regclass AND conname='bp_etf_master_dates_chk') THEN
    ALTER TABLE public.bp_etf_master ADD CONSTRAINT bp_etf_master_dates_chk CHECK (delisted_at IS NULL OR listed_at IS NULL OR delisted_at >= listed_at) NOT VALID;
  END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS bp_stock_master_market_code_uq
  ON public.bp_stock_master (market, stock_code);
CREATE UNIQUE INDEX IF NOT EXISTS bp_etf_master_market_code_uq
  ON public.bp_etf_master (market, etf_code);
COMMENT ON TABLE public.bp_stock_master IS 'A 股/港股证券主数据表（单位：无；保留原始上市与行业信息，不删除原始记录）';
COMMENT ON COLUMN public.bp_stock_master.stock_code IS '证券代码（单位：无，6 位数字文本；不含市场前缀，主键）';
COMMENT ON COLUMN public.bp_stock_master.market IS '交易市场（单位：无，文本枚举；SH/SZ/BJ/HK）';
COMMENT ON COLUMN public.bp_stock_master.board IS '板块（单位：无，文本；main/chinext/star/bse 等）';
COMMENT ON COLUMN public.bp_stock_master.name IS '证券简称（单位：无，文本；来源最新观测，不据此自动退市）';
COMMENT ON COLUMN public.bp_stock_master.industry_l1 IS '一级行业（单位：无，文本；保留原值，不由本同步覆盖）';
COMMENT ON COLUMN public.bp_stock_master.industry_l2 IS '二级行业（单位：无，文本；保留原值，不由本同步覆盖）';
COMMENT ON COLUMN public.bp_stock_master.is_st IS '是否风险警示/ST（单位：无，布尔值；仅按当前简称前缀判定）';
COMMENT ON COLUMN public.bp_stock_master.is_delisted IS '是否已退市（单位：无，布尔值；保留原值，不因本次缺失置真）';
COMMENT ON COLUMN public.bp_stock_master.listed_at IS '上市日期（单位：日，日期粒度；保留原值，不由本同步覆盖）';
COMMENT ON COLUMN public.bp_stock_master.delisted_at IS '退市日期（单位：日，日期粒度；保留原值，不由本同步覆盖）';
COMMENT ON COLUMN public.bp_stock_master.adjust_modes IS '可用复权模式列表（单位：无，文本数组；默认包含 bfq/hfq 两口径）';
COMMENT ON COLUMN public.bp_stock_master.updated_at IS '主数据最近更新时间（单位：含时区的时间戳；本同步写入时间）';
COMMENT ON TABLE public.bp_etf_master IS 'ETF/LOF 基金主数据表（单位：无；保留上市/退市信息，不删除原始记录）';
COMMENT ON COLUMN public.bp_etf_master.etf_code IS '基金代码（单位：无，6 位数字文本；不含市场前缀，主键）';
COMMENT ON COLUMN public.bp_etf_master.name IS '基金简称（单位：无，文本）';
COMMENT ON COLUMN public.bp_etf_master.market IS '交易市场（单位：无，文本；SH/SZ）';
COMMENT ON COLUMN public.bp_etf_master.category IS '基金类别（单位：无，文本枚举；etf 或 lof）';
COMMENT ON COLUMN public.bp_etf_master.source IS '来源标识（单位：无，文本；默认 sina_fund_list）';
COMMENT ON COLUMN public.bp_etf_master.updated_at IS '主数据最近更新时间（单位：含时区的时间戳）';
COMMENT ON COLUMN public.bp_etf_master.listed_at IS '上市日期（单位：日，日期粒度；保留原值）';
COMMENT ON COLUMN public.bp_etf_master.delisted_at IS '退市日期（单位：日，日期粒度；未退市为 NULL，保留原值）';
"""


def verify_database(conn: Any) -> str:
    cur = conn.cursor()
    try:
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
    finally:
        cur.close()
    name = str(row[0]) if row else ""
    if not (name == "bp_next" or name.startswith("bp_next_")):
        raise DatabaseGuardError(
            f"refusing database {name!r}; requires bp_next or bp_next_*"
        )
    return name


def apply_universe(conn: Any, universe: Universe, snapshot: Snapshot) -> dict[str, Any]:
    db = verify_database(conn)
    if not universe.ok:
        raise ValidationError(
            "refusing apply with validation failures: " + "; ".join(universe.failures[:3])
        )
    cur = conn.cursor()
    try:
        cur.execute(DDL)
        conflicts: list[str] = []
        stock_n = fund_n = 0
        for s in universe.stocks:
            cur.execute(STOCK_UPSERT, (s.code, s.market, s.board, s.name, s.is_st))
            if cur.fetchone() is None:
                conflicts.append(f"stock_market_conflict:{s.code}:{s.market}")
            else:
                stock_n += 1
        for f in universe.funds:
            cur.execute(ETF_UPSERT, (f.code, f.name, f.market, f.category))
            if cur.fetchone() is None:
                conflicts.append(f"fund_market_conflict:{f.code}:{f.market}")
            else:
                fund_n += 1
        obs_dt = _obs_dt(snapshot.observed_at)
        eff = observation_date(snapshot.observed_at)
        base = {
            "observed_at": snapshot.observed_at,
            "sha256": snapshot.sha256,
            "counts": universe.counts(),
            "excluded_count": len(universe.excluded),
            "excluded_sample": universe.excluded[:20],
            "conflicts": conflicts,
            "validation_failures": list(universe.failures) + conflicts,
            "note": "observation evidence; effective_date is Asia/Shanghai observation date, not a daily close/trade date",
        }
        for dataset, source in (
            ("cn_stock_master", "sina_market_center"),
            ("cn_etf_master", "sina_fund_list"),
        ):
            payload = json.dumps(
                {**base, "dataset": dataset}, ensure_ascii=False, separators=(",", ":")
            )
            cur.execute(OBS_SQL, (dataset, source, eff, obs_dt, payload))
        return {
            "database": db,
            "stocks_upserted": stock_n,
            "funds_upserted": fund_n,
            "conflicts": conflicts,
            "evidence_date": eff.isoformat(),
        }
    finally:
        cur.close()


def apply_to_database(universe: Universe, snapshot: Snapshot) -> dict[str, Any]:
    """仅通过 libpq PG* 环境变量连接，不读取 dotenv 或生产密钥。"""
    with psycopg.connect() as conn:
        return apply_universe(conn, universe, snapshot)
