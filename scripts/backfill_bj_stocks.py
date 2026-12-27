# -*- coding: utf-8 -*-
"""北交所（BJ）个股历史行情回填：新浪日 K + hfq 因子 → bp_stock_quote_daily。

背景（2026-12-27 数据层审计 A3）：
- bp_stock_master 中 BJ 360 只个股，bp_stock_quote_daily 仅 1 只有历史（其余 359 只 0 行）；
- 腾讯 fqkline 对 bj 代码仅返回 1 个交易日；东财 push2his 经 relay 超时；
- 新浪 ``CN_MarketData.getKLineData`` 支持 ``bj`` 前缀（返回全部可用日线，bfq），
  新浪 ``hfq.js`` 亦提供 bj 因子 → hfq = bfq × 因子（与 bp_etl sina a_stock 适配器同口径）。

口径 / 安全：
- source='sina_kline'（bp_etl a_stock hfq 锚定源 / bfq 历史源命名），adjust ∈ {bfq, hfq}；
- hfq 由同日因子重建（缺失因子日 drop，不猜）；pct_change 由收盘价计算；
- 仅写 bp_stock_quote_daily（幂等 upsert），不触碰其它源/表；
- 目标库守卫 bp_next / bp_next_*；默认 dry-run，需显式 --apply；
- 每 25 只打印进度；网络线程并发、DB 写入在主线程（psycopg 连接非线程安全）。

用法：
    python -m scripts.backfill_bj_stocks --codes 920002 --apply
    python -m scripts.backfill_bj_stocks --apply --workers 4 --start 2020-01-01
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from typing import Any, Optional, Sequence

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from bp_etl.adapters import sina as sina_adapter  # noqa: E402
from bp_etl.adapters.base import Bar  # noqa: E402
from bp_etl.channels import ChannelManager  # noqa: E402
from bp_etl.config import load_etl_config  # noqa: E402
from bp_ingest.config import load_config  # noqa: E402

SOURCE = sina_adapter.SOURCE_A  # 'sina_kline'
SINA_KLINE_URL = (
    "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "CN_MarketData.getKLineData"
)
SINA_DATALEN = 2000
TARGET_DB = ("bp_next", "bp_next_x")

UPSERT_SQL = """
INSERT INTO bp_stock_quote_daily
    (symbol, trade_date, source, adjust, open, high, low, close, volume, amount, pct_change)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (symbol, trade_date, source, adjust) DO UPDATE SET
    open = EXCLUDED.open,
    high = EXCLUDED.high,
    low = EXCLUDED.low,
    close = EXCLUDED.close,
    volume = EXCLUDED.volume,
    amount = EXCLUDED.amount,
    pct_change = EXCLUDED.pct_change
"""

UPSERT_DO_NOTHING_SQL = """
INSERT INTO bp_stock_quote_daily
    (symbol, trade_date, source, adjust, open, high, low, close, volume, amount, pct_change)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (symbol, trade_date, source, adjust) DO NOTHING
"""


def market_prefix(code: str) -> str:
    """按代码首部推断交易所前缀（北交所 920xxx / 沪 6 / 深 0/1/3）。"""
    if code.startswith("920"):
        return "bj"
    if code.startswith("6"):
        return "sh"
    return "sz"


def connect_pg():
    import psycopg  # noqa: PLC0415

    return psycopg.connect(load_config().db.conninfo())


def ensure_target(conn: Any) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
    db = str(row[0]) if row else ""
    if db not in TARGET_DB:
        raise RuntimeError(f"refusing to run on database={db!r}, target={'/'.join(TARGET_DB)}")
    return db


def load_bj_codes(conn: Any, start_after: Optional[str] = None) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT stock_code FROM bp_stock_master WHERE market = 'BJ'"
            + (" AND stock_code > %s" if start_after else "")
            + " ORDER BY stock_code",
            (start_after,) if start_after else (),
        )
        return [str(r[0]) for r in cur.fetchall() if r and r[0]]


def _f(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and abs(out) != float("inf") else None


def parse_sina_stock_kline(
    payload: Any, symbol: str, *, start: date, end: date, source: str = SOURCE
) -> list[Bar]:
    """新浪 getKLineData JSON → bfq Bar 列表（按日期升序，pct_change 由收盘价计算）。"""
    if not isinstance(payload, list):
        return []
    raw: list[tuple[date, float, float, float, float, Optional[int]]] = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        try:
            d = date.fromisoformat(str(row.get("day"))[:10])
        except ValueError:
            continue
        if d < start or d > end:
            continue
        o, h, l, c = _f(row.get("open")), _f(row.get("high")), _f(row.get("low")), _f(row.get("close"))
        if c is None or c <= 0:
            continue
        vol = _f(row.get("volume"))
        raw.append((d, o if o is not None else c, h if h is not None else c, l if l is not None else c, c, int(vol) if vol is not None and vol >= 0 else None))
    raw.sort(key=lambda item: item[0])
    bars: list[Bar] = []
    prev: Optional[float] = None
    for d, o, h, l, c, v in raw:
        pct = ((c / prev - 1.0) * 100.0) if prev and prev > 0 else None
        bars.append(
            Bar(symbol=symbol, trade_date=d, open=o, high=h, low=l, close=c, volume=v, amount=None, pct_change=pct, source=source, adjust="bfq")
        )
        prev = c
    return bars


def _with_pct(bars: Sequence[Bar], source: str) -> list[Bar]:
    out: list[Bar] = []
    prev: Optional[float] = None
    for b in sorted(bars, key=lambda x: x.trade_date):
        if b.close is None or b.close <= 0:
            continue
        pct = ((b.close / prev - 1.0) * 100.0) if prev and prev > 0 else None
        out.append(
            Bar(symbol=b.symbol, trade_date=b.trade_date, open=b.open, high=b.high, low=b.low, close=b.close,
                volume=b.volume, amount=b.amount, pct_change=pct, source=source, adjust=b.adjust)
        )
        prev = b.close
    return out


def write_bars(conn: Any, code: str, adjust: str, bars: Sequence[Any], *, skip_existing: bool = False) -> int:
    if not bars:
        return 0
    rows = [
        (code, b.trade_date, b.source or SOURCE, adjust, b.open, b.high, b.low, b.close, b.volume, b.amount, b.pct_change)
        for b in bars
    ]
    sql = UPSERT_DO_NOTHING_SQL if skip_existing else UPSERT_SQL
    with conn.cursor() as cur:
        for i in range(0, len(rows), 500):
            cur.executemany(sql, rows[i : i + 500])
    conn.commit()
    return len(rows)


def _fetch_code(
    channel: Any, code: str, start: date, end: date, retries: int = 3
) -> tuple[list[Bar], list[Bar]]:
    sym = f"{market_prefix(code)}{code}"
    last_exc: Optional[Exception] = None
    for attempt in range(retries):
        try:
            response = channel.get(
                SINA_KLINE_URL,
                params={"symbol": sym, "scale": "240", "ma": "no", "datalen": str(SINA_DATALEN)},
                timeout=20,
            )
            text = getattr(response, "text", None)
            if text is None:
                text = getattr(response, "content", b"").decode("utf-8", errors="replace")
            payload = json.loads(text) if text.strip() else []
            bfq = parse_sina_stock_kline(payload, code, start=start, end=end)
            if not bfq:
                return [], []
            try:
                factors = sina_adapter.fetch_hfq_factor(channel, sym)
                hfq = _with_pct(sina_adapter.build_hfq_from_bfq(bfq, factors, source=SOURCE), SOURCE)
            except Exception:  # noqa: BLE001 - 如 CDR 无 hfq 因子 → 仅回填 bfq
                hfq = []
            return bfq, hfq
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt + 1 < retries:
                time.sleep(min(15.0, 2.0 * (2 ** attempt)))
    assert last_exc is not None
    raise last_exc


def run(args: argparse.Namespace) -> int:
    conn = connect_pg()
    try:
        db = ensure_target(conn) if args.apply else "dry-run"
        codes = [c.strip() for c in args.codes.split(",") if c.strip()] if args.codes else load_bj_codes(conn, args.start_after)
        if args.limit:
            codes = codes[: args.limit]
        adjusts = [a.strip().lower() for a in args.adjusts.split(",") if a.strip()]
        for a in adjusts:
            if a not in ("bfq", "hfq"):
                raise SystemExit(f"非法 adjust: {a}")
        print(
            f"[bj-backfill] db={db} codes={len(codes)} adjusts={adjusts} range={args.start}..{args.end} "
            f"workers={args.workers} skip_existing={bool(args.skip_existing)} apply={bool(args.apply)}",
            flush=True,
        )
        etl_cfg = load_etl_config()
        manager = ChannelManager(etl_cfg)
        channel = manager.get("sina_kline")
        print(f"[bj-backfill] channel_kind={getattr(channel, 'channel_kind', '?')}", flush=True)

        stats = {"ok": 0, "empty": 0, "error": 0, "rows_bfq": 0, "rows_hfq": 0}

        def fetch_task(code: str) -> tuple[str, list[Bar], list[Bar], str]:
            try:
                bfq, hfq = _fetch_code(channel, code, args.start, args.end)
                return code, bfq, hfq, ""
            except Exception as exc:  # noqa: BLE001
                return code, [], [], f"error:{type(exc).__name__}:{str(exc)[:100]}"

        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = [pool.submit(fetch_task, code) for code in codes]
            for idx, fut in enumerate(as_completed(futures), 1):
                code, bfq, hfq, err = fut.result()
                n_bfq = n_hfq = 0
                if err:
                    status = err
                    stats["error"] += 1
                elif not bfq:
                    status = "empty"
                    stats["empty"] += 1
                else:
                    try:
                        if args.apply:
                            if "bfq" in adjusts:
                                n_bfq = write_bars(conn, code, "bfq", bfq, skip_existing=args.skip_existing)
                            if "hfq" in adjusts:
                                n_hfq = write_bars(conn, code, "hfq", hfq, skip_existing=args.skip_existing)
                            status = "ok" if (hfq or "hfq" not in adjusts) else "ok-nohfq"
                        else:
                            n_bfq = len(bfq) if "bfq" in adjusts else 0
                            n_hfq = len(hfq) if "hfq" in adjusts else 0
                            status = "ok-dry" if (hfq or "hfq" not in adjusts) else "ok-dry-nohfq"
                        stats["ok"] += 1
                        stats["rows_bfq"] += n_bfq
                        stats["rows_hfq"] += n_hfq
                    except Exception as exc:  # noqa: BLE001
                        conn.rollback()
                        status = f"write_error:{type(exc).__name__}:{str(exc)[:100]}"
                        stats["error"] += 1
                if idx % 25 == 0 or idx == len(codes) or status.startswith(("error", "write_error")):
                    print(
                        f"[{idx}/{len(codes)}] {code} {status} bfq={n_bfq} hfq={n_hfq} totals={stats}",
                        flush=True,
                    )
        print(f"[bj-backfill] done {stats}", flush=True)
        return 0 if stats["error"] == 0 else 1
    finally:
        conn.close()


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Backfill BJ stocks daily quotes (Sina kline + hfq factor)")
    p.add_argument("--codes", default="", help="逗号分隔 BJ 代码（缺省=master 全部 BJ）")
    p.add_argument("--adjusts", default="bfq,hfq", help="写入的口径（hfq 由 bfq×新浪因子重建）")
    p.add_argument("--start", type=date.fromisoformat, default=date(2020, 1, 1))
    p.add_argument("--end", type=date.fromisoformat, default=date(2026, 12, 25))
    p.add_argument("--start-after", default=None)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--skip-existing", action="store_true", help="ON CONFLICT DO NOTHING（只补缺口，不覆盖已有行）")
    p.add_argument("--apply", action="store_true")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
