# -*- coding: utf-8 -*-
"""按基金分页同步公募历史净值/增长/分红/货币收益到 bp_etl_observation。

只使用 psycopg.connect() 与 PG* 环境变量，不读取 .env；--apply 时显式校验
数据库为 bp_next 或 bp_next_*。旧表保留，NAV 主表仍由 writer.py 的既有主键写入。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Sequence

import psycopg
import requests

from bp_etl.adapters.base import NavRow, SourceUnavailable
from bp_etl.adapters.eastmoney import MoneyYieldRow, fetch_lsjz_page
from bp_etl.writer import write_money_yields, write_navs

logger = logging.getLogger(__name__)
BARE_CODE = re.compile(r"[0-9]{6}")
DEFAULT_PAGE_SIZE = 20
MIN_INTERVAL = 0.2
MAX_RETRIES = 3
BASE_BACKOFF = 1.0
MAX_PAGES = 2000


class UnsafeDatabaseError(RuntimeError):
    """目标库不在 bp_next / bp_next_* 白名单内。"""


class SyncStopped(RuntimeError):
    """源站明确要求停止（429/403）。"""


class RateLimited(SyncStopped):
    def __init__(self, retry_after: float | None = None, message: str = "HTTP 429") -> None:
        super().__init__(message)
        self.retry_after = retry_after


def database_is_writable(name: str) -> bool:
    return name == "bp_next" or name.startswith("bp_next_")


def ensure_writable_database(conn: Any) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
    name = str(row[0]) if row and row[0] is not None else ""
    if not database_is_writable(name):
        raise UnsafeDatabaseError(
            f"拒绝写库：当前数据库 {name!r} 不是 bp_next / bp_next_*"
        )
    return name


def connect_db() -> psycopg.Connection:
    """直接使用 PG* 环境变量，不读取 .env。"""
    return psycopg.connect()


class RateLimiter:
    def __init__(
        self,
        interval: float = MIN_INTERVAL,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.interval = max(0.0, interval)
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._last: float | None = None

    def wait(self) -> None:
        if self.interval <= 0:
            return
        with self._lock:
            now = self._clock()
            if self._last is not None:
                delay = self.interval - (now - self._last)
                if delay > 0:
                    self._sleep(delay)
                    now = self._clock()
            self._last = now


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
        return seconds if seconds >= 0 else None
    except (TypeError, ValueError):
        try:
            until = parsedate_to_datetime(value)
            return max(0.0, (until - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


class HttpChannel:
    """带全局限速、指数退避、429/403 立即停止的 HTTP 通道。"""

    def __init__(
        self,
        session: Any,
        *,
        limiter: RateLimiter | None = None,
        retries: int = MAX_RETRIES,
        base_delay: float = BASE_BACKOFF,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 25.0,
    ) -> None:
        self.session = session
        self.limiter = limiter or RateLimiter()
        self.retries = max(0, retries)
        self.base_delay = max(0.0, base_delay)
        self.sleep = sleep
        self.timeout = timeout

    def get(
        self,
        url: str,
        *,
        params: dict | None = None,
        headers: dict | None = None,
        timeout: float | None = None,
        **kwargs: Any,
    ) -> Any:
        method = getattr(self.session, "get")
        last_error = ""
        for attempt in range(self.retries + 1):
            self.limiter.wait()
            try:
                response = method(
                    url, params=params, headers=headers,
                    timeout=timeout or self.timeout, **kwargs,
                )
            except Exception as exc:  # noqa: BLE001
                last_error = type(exc).__name__
                if attempt >= self.retries:
                    raise SourceUnavailable(f"em_lsjz 请求失败: {last_error}") from exc
                self.sleep(self.base_delay * (2 ** attempt))
                continue
            status = int(getattr(response, "status_code", 200) or 200)
            if status == 429:
                response_headers = getattr(response, "headers", {}) or {}
                retry = _retry_after(
                    response_headers.get("Retry-After") or response_headers.get("retry-after")
                )
                raise RateLimited(retry, f"em_lsjz HTTP 429: {url}")
            if status == 403:
                raise SyncStopped(f"em_lsjz HTTP 403: {url}")
            if status >= 500 or status in (408, 425):
                last_error = f"HTTP {status}"
                if attempt >= self.retries:
                    raise SourceUnavailable(f"em_lsjz {last_error}")
                self.sleep(self.base_delay * (2 ** attempt))
                continue
            if status >= 400:
                raise SourceUnavailable(f"em_lsjz HTTP {status}")
            return response
        raise SourceUnavailable(f"em_lsjz 请求失败: {last_error}")


def checkpoint_path() -> Path:
    override = os.getenv("BP_FUND_HISTORY_CHECKPOINT")
    return Path(override) if override else Path("logs") / "fund_history_checkpoint.json"


def load_checkpoint(path: Path | None = None) -> dict:
    target = path or checkpoint_path()
    try:
        with target.open(encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {"ranges": {}}
    except FileNotFoundError:
        return {"ranges": {}}
    except (OSError, ValueError) as exc:
        logger.warning("checkpoint 读取失败 %s: %s", target, exc)
        return {"ranges": {}}


def save_checkpoint(state: dict, path: Path | None = None) -> None:
    target = path or checkpoint_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(target)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class FundTarget:
    code: str
    fund_type: str = ""
    source_code: str = ""


@dataclass
class SyncOutcome:
    code: str
    status: str  # done / partial / failed / unsupported
    nav_rows: int = 0
    money_rows: int = 0
    oldest_date: date | None = None
    newest_date: date | None = None
    error: str | None = None
    stopped: bool = False
    retry_after: float | None = None


def _lookup_alias(conn: Any, alias: str, start: date, end: date) -> str | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT a.fund_code FROM bp_fund_alias a"
            " WHERE a.alias = %s AND a.verified_at IS NOT NULL"
            " AND a.verified_at <= now()"
            " AND a.valid_from <= %s AND (a.valid_to IS NULL OR a.valid_to >= %s)"
            " ORDER BY a.valid_from DESC",
            (alias, start, end),
        )
        rows = cur.fetchall()
    codes = {
        str(row[0]) for row in rows
        if row and row[0] is not None and BARE_CODE.fullmatch(str(row[0]))
    }
    return next(iter(codes)) if len(codes) == 1 else None


def _lookup_fund_type(conn: Any, code: str) -> str:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT COALESCE(fund_type, '') FROM bp_fund_master WHERE fund_code = %s",
            (code,),
        )
        row = cur.fetchone()
    return str(row[0] or "") if row else ""


def _resolve_one(conn: Any, raw: str, start: date, end: date) -> tuple[str | None, str | None]:
    raw = raw.strip()
    if not raw:
        return None, "空代码"
    resolved = _lookup_alias(conn, raw, start, end)
    if resolved:
        return resolved, None
    if BARE_CODE.fullmatch(raw):
        # 没有覆盖区间的已核实别名时，裸码只按自身处理，绝不推断合并。
        return raw, None
    return None, f"缺少覆盖区间的已核实别名: {raw}"


def resolve_targets(
    conn: Any,
    *,
    codes: str | None,
    tracked: bool,
    all_funds: bool,
    start: date,
    end: date,
) -> tuple[list[FundTarget], list[dict[str, str]]]:
    targets: dict[str, FundTarget] = {}
    errors: list[dict[str, str]] = []

    def add(raw: str) -> None:
        resolved, error = _resolve_one(conn, raw, start, end)
        if error:
            errors.append({"code": raw, "error": error})
            return
        assert resolved is not None
        if resolved in targets:
            return
        targets[resolved] = FundTarget(resolved, _lookup_fund_type(conn, resolved), raw)

    if codes is not None:
        for token in (part.strip() for part in codes.split(",")):
            if token:
                add(token)
    elif tracked:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT fund_code FROM bp_index_tracker_fund ORDER BY 1")
            raws = [str(row[0]) for row in cur.fetchall() if row and row[0]]
        for raw in raws:
            add(raw)
    elif all_funds:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT fund_code, COALESCE(fund_type, '') FROM bp_fund_master ORDER BY 1"
            )
            rows = cur.fetchall()
        for row in rows:
            raw = str(row[0])
            fund_type = str(row[1] or "") if len(row) > 1 else ""
            if BARE_CODE.fullmatch(raw):
                targets.setdefault(raw, FundTarget(raw, fund_type, raw))
                continue
            resolved, error = _resolve_one(conn, raw, start, end)
            if error:
                errors.append({"code": raw, "error": error})
                continue
            if resolved and resolved not in targets:
                targets[resolved] = FundTarget(
                    resolved, fund_type or _lookup_fund_type(conn, resolved), raw,
                )
    return sorted(targets.values(), key=lambda item: item.code), errors


def resume_end_date(entry: dict | None, start: date, end: date) -> date:
    if not entry:
        return end
    if entry.get("status") == "partial" and entry.get("oldest_date"):
        try:
            return date.fromisoformat(str(entry["oldest_date"])) - timedelta(days=1)
        except ValueError:
            return end
    return end


def sync_one_fund(
    conn: Any,
    channel: Any,
    target: FundTarget,
    start: date,
    end: date,
    *,
    apply: bool = True,
    page_size: int = DEFAULT_PAGE_SIZE,
    resume_end: date | None = None,
) -> SyncOutcome:
    fetch_end = end if resume_end is None else min(resume_end, end)
    if fetch_end < start:
        return SyncOutcome(target.code, "done")

    forced_money = True if "货币" in target.fund_type else None
    mode_money: bool | None = True if forced_money else None
    nav_rows: list[NavRow] = []
    money_rows: list[MoneyYieldRow] = []
    seen_dates: set[date] = set()
    seen_pages: set[tuple] = set()
    prev_oldest: date | None = None
    records_seen = 0
    total_count: int | None = None
    page = 1
    error: str | None = None
    stopped = False
    retry_after: float | None = None

    while True:
        if page > MAX_PAGES:
            error = f"历史分页超过上限 {MAX_PAGES}"
            break
        request_money = forced_money if page == 1 else mode_money
        try:
            batch = fetch_lsjz_page(
                channel, target.code, page=page, page_size=page_size,
                start=start, end=fetch_end, money=request_money,
            )
        except RateLimited as exc:
            error = str(exc)
            stopped = True
            retry_after = exc.retry_after
            break
        except SyncStopped as exc:
            error = str(exc)
            stopped = True
            break
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            break

        if page == 1:
            total_count = batch.total_count
            if mode_money is None:
                mode_money = bool(batch.is_money)
        elif batch.is_money and not mode_money:
            error = "响应基金类型与首页不一致（货币基金）"
            break
        if mode_money is None:
            mode_money = False
        records_seen += batch.raw_count
        if batch.raw_count == 0:
            if total_count is not None and records_seen < total_count and page > 1:
                error = f"历史分页中间为空: 已取 {records_seen}/{total_count} 行"
            break

        page_items = list(batch.money_rows if mode_money else batch.rows)
        date_of = (lambda row: row.effective_date) if mode_money else (lambda row: row.trade_date)
        page_dates = [date_of(row) for row in page_items]
        if not page_dates:
            if total_count is not None and records_seen >= total_count:
                break
            error = "历史页无有效日期/份额"
            break

        def fields(row: Any) -> tuple:
            return (
                date_of(row), getattr(row, "nav", None), getattr(row, "acc_nav", None),
                getattr(row, "growth_pct", None), getattr(row, "distribution", None),
                getattr(row, "ten_thousand_yield", None),
                getattr(row, "seven_day_annualized_pct", None),
            )

        signature = (tuple(fields(row) for row in page_items), batch.raw_count)
        if signature in seen_pages:
            error = f"重复历史页: page={page}"
            break
        seen_pages.add(signature)

        fresh = [row for row in page_items if date_of(row) not in seen_dates]
        fresh_dates = [date_of(row) for row in fresh]
        if not fresh_dates:
            error = f"重复历史页（日期全部已存在）: page={page}"
            break
        if prev_oldest is not None and any(day >= prev_oldest for day in fresh_dates):
            error = f"历史分页顺序异常/重叠: page={page} prev_oldest={prev_oldest}"
            break
        seen_dates.update(fresh_dates)
        if mode_money:
            money_rows.extend(fresh)
        else:
            nav_rows.extend(fresh)
        prev_oldest = (
            min(fresh_dates) if prev_oldest is None else min(prev_oldest, min(fresh_dates))
        )

        actual_page_size = batch.page_size or page_size
        if actual_page_size <= 0:
            actual_page_size = page_size
        if total_count is not None and records_seen >= total_count:
            break
        if batch.raw_count < actual_page_size:
            break
        page += 1

    write_ok = True
    if apply and (nav_rows or money_rows):
        try:
            if mode_money:
                write_money_yields(conn, money_rows)
            else:
                write_navs(conn, nav_rows)
            conn.commit()
        except Exception as exc:  # noqa: BLE001
            write_ok = False
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            write_error = f"write:{type(exc).__name__}: {exc}"
            error = f"{error}; {write_error}" if error else write_error

    committed_view = (not apply) or write_ok
    dates = (
        [row.effective_date for row in money_rows] if mode_money
        else [row.trade_date for row in nav_rows]
    ) if committed_view else []
    oldest = min(dates) if dates else None
    newest = max(dates) if dates else None
    unsupported_only = (
        bool(mode_money) and bool(money_rows)
        and all(not getattr(row, "supported", True) for row in money_rows)
    )
    if unsupported_only and error is None:
        status = "unsupported"
        error = "missing_money_yield_fields"
    elif error is None:
        status = "done"
    elif committed_view and (nav_rows or money_rows):
        status = "partial"
    else:
        status = "failed"

    return SyncOutcome(
        code=target.code,
        status=status,
        nav_rows=len(nav_rows) if committed_view else 0,
        money_rows=len(money_rows) if committed_view else 0,
        oldest_date=oldest,
        newest_date=newest,
        error=error,
        stopped=stopped,
        retry_after=retry_after,
    )


def _merge_entry(prev: dict, outcome: SyncOutcome, target: FundTarget) -> dict:
    entry = dict(prev)
    entry.update({
        "status": outcome.status,
        "error": outcome.error,
        "updated_at": _now_iso(),
        "nav_rows": outcome.nav_rows,
        "money_rows": outcome.money_rows,
        "source_code": target.source_code or target.code,
    })
    if outcome.oldest_date is not None:
        entry["oldest_date"] = outcome.oldest_date.isoformat()
    if outcome.newest_date is not None:
        entry["newest_date"] = outcome.newest_date.isoformat()
    if outcome.retry_after is not None:
        entry["retry_after"] = outcome.retry_after
    if outcome.status == "failed" and prev.get("status") == "partial":
        entry["status"] = "partial"
    return entry


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.sync_fund_history",
        description="分页同步公募净值/增长/分红/货币收益到 bp_etl_observation",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--codes", help="逗号分隔的六位裸码或已核实别名")
    group.add_argument("--tracked", action="store_true", help="同步 bp_index_tracker_fund")
    group.add_argument("--all", action="store_true", help="同步 bp_fund_master")
    parser.add_argument("--start", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    parser.add_argument("--apply", action="store_true", help="实际写库；缺省仅校验")
    parser.add_argument("--resume", action="store_true", help="按 checkpoint 断点续跑")
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.start > args.end:
        parser.error("--start 不能晚于 --end")
    if args.page_size < 1:
        parser.error("--page-size 必须为正整数")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    conn = connect_db()
    try:
        dbname: str | None = None
        if args.apply:
            try:
                dbname = ensure_writable_database(conn)
            except UnsafeDatabaseError as exc:
                print(str(exc), file=sys.stderr, flush=True)
                return 2
            conn.commit()

        targets, resolve_errors = resolve_targets(
            conn,
            codes=args.codes,
            tracked=args.tracked,
            all_funds=args.all,
            start=args.start,
            end=args.end,
        )
        try:
            conn.commit()
        except Exception:  # noqa: BLE001
            pass

        state_path = checkpoint_path()
        state = load_checkpoint(state_path) if args.resume else {"ranges": {}}
        ranges = state.setdefault("ranges", {})
        key = f"{args.start.isoformat()}..{args.end.isoformat()}"
        if args.resume and isinstance(ranges.get(key), dict):
            range_state = ranges[key]
            range_state.setdefault("codes", {})
        else:
            range_state = {"codes": {}}
            ranges[key] = range_state
        entries = range_state.get("codes")
        if not isinstance(entries, dict):
            entries = {}
            range_state["codes"] = entries

        for item in resolve_errors:
            entries[item["code"]] = {
                "status": "failed", "error": item["error"], "updated_at": _now_iso(),
            }
        if args.apply:
            range_state["updated_at"] = _now_iso()
            save_checkpoint(state, state_path)

        session = requests.Session()
        session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json,text/plain,*/*",
        })
        channel = HttpChannel(session, limiter=RateLimiter(MIN_INTERVAL))

        failures = 0
        skipped = 0
        processed = 0
        stopped = False
        stop_reason: str | None = None

        for index, target in enumerate(targets, 1):
            entry = entries.get(target.code) if args.resume else None
            resume_end: date | None = None
            if args.resume and isinstance(entry, dict):
                status = entry.get("status")
                if status in ("done", "unsupported"):
                    skipped += 1
                    continue
                if status == "partial":
                    resume_end = resume_end_date(entry, args.start, args.end)
                    if resume_end < args.start:
                        if args.apply:
                            entry["status"] = "done"
                            entry["updated_at"] = _now_iso()
                            save_checkpoint(state, state_path)
                        skipped += 1
                        continue

            try:
                outcome = sync_one_fund(
                    conn, channel, target, args.start, args.end,
                    apply=args.apply, page_size=args.page_size, resume_end=resume_end,
                )
            except Exception as exc:  # noqa: BLE001
                outcome = SyncOutcome(
                    target.code, "failed", error=f"{type(exc).__name__}: {exc}",
                )
            processed += 1

            if args.apply:
                prev = entries.get(target.code, {}) if args.resume else {}
                entries[target.code] = _merge_entry(prev, outcome, target)
                if outcome.stopped:
                    range_state["stop"] = {
                        "code": target.code,
                        "error": outcome.error,
                        "retry_after": outcome.retry_after,
                        "at": _now_iso(),
                    }
                else:
                    range_state.pop("stop", None)
                range_state["updated_at"] = _now_iso()
                save_checkpoint(state, state_path)

            print(
                f"[{index}/{len(targets)}] {target.code} status={outcome.status}"
                f" nav={outcome.nav_rows} money={outcome.money_rows}"
                f" oldest={outcome.oldest_date} newest={outcome.newest_date}"
                f" error={outcome.error or '-'}",
                flush=True,
            )
            if outcome.status in ("failed", "partial"):
                failures += 1
            if outcome.stopped:
                stopped = True
                stop_reason = outcome.error
                break

        summary = {
            "db": dbname,
            "apply": args.apply,
            "targets": len(targets),
            "processed": processed,
            "skipped": skipped,
            "failures": failures,
            "resolve_errors": len(resolve_errors),
            "stopped": stopped,
            "stop_reason": stop_reason,
        }
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True), flush=True)
        return 1 if failures or stopped or resolve_errors else 0
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    raise SystemExit(main())
