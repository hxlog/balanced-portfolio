"""雪球指数行情回填：补齐东财/中证官网被限流期间的指数日线。

雪球 v5 K 线接口境内直连可用（需先访问首页拿 cookie），且覆盖中证系 930xxx/H3xxxx：
    CSI930641 / CSIH30007 / SH000300 / SZ399006
返回完整 OHLCV 历史（count=-2000 约 8 年），可直接补齐 52 周高低所需样本。
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import date, datetime, time as dtime
from typing import Any, Sequence
from zoneinfo import ZoneInfo

sys.path.insert(0, "/opt/balanced-portfolio")

import requests

from bp_ingest.config import load_config, setup_logging
from bp_ingest.db import QuoteRow, connect, upsert_quotes
from bp_ingest.http_session import install_hardened_session

SOURCE = "cn_index_xueqiu"
CN = ZoneInfo("Asia/Shanghai")
HOME = "https://xueqiu.com/about"
KLINE = "https://stock.xueqiu.com/v5/stock/chart/kline.json"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
# 已知的「中文名 / 代码 → 雪球符号」映射（主要用于港股与海外指数）
NAME_TO_XQ = {
    "HSI": "HKHSI",
    "恒生指数": "HKHSI",
    "HSCEI": "HKHSCEI",
    "恒生中国企业指数": "HKHSCEI",
    "恒生国企指数": "HKHSCEI",
    "HSTECH": "HKHSTECH",
    "恒生科技指数": "HKHSTECH",
    "纳斯达克100": ".NDX",
    "纳斯达克100指数": ".NDX",
    "纳斯达克综合指数": ".IXIC",
    "标普500": ".INX",
    "标普500指数": ".INX",
    "道琼斯工业指数": ".DJI",
    "道琼斯工业平均指数": ".DJI",
    "费城半导体指数": ".SOX",
}
COUNT = int(os.getenv("BP_XQ_COUNT", "-2000"))
BUDGET_SECONDS = int(os.getenv("BP_XQ_BUDGET", "2400"))
ALL_SYMBOLS = os.getenv("BP_XQ_ALL", "").strip() in ("1", "true", "yes")
DELAY = float(os.getenv("BP_XQ_DELAY", "0.9"))


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": UA, "Referer": "https://xueqiu.com/"})
    session.get(HOME, timeout=20)
    return session


def candidate_symbols(symbol: str, name: str = "") -> list[str]:
    mapped = NAME_TO_XQ.get(symbol) or NAME_TO_XQ.get(name)
    if mapped:
        return [mapped]
    if symbol.startswith("H") and symbol[1:2].isdigit():
        return [f"CSI{symbol}", symbol]
    if symbol[:1] in ("0", "3") and symbol[:2] not in ("93", "95", "97", "98"):
        return [f"SH{symbol}", symbol]
    return [f"CSI{symbol}", f"SH{symbol}", f"SZ{symbol}", symbol]


def fetch_kline(session: requests.Session, xq_symbol: str) -> list[dict]:
    end_ms = int(time.time() * 1000)
    params = {
        "symbol": xq_symbol,
        "begin": str(end_ms),
        "period": "day",
        "type": "before",
        "count": str(COUNT),
        "indicator": "kline",
    }
    response = session.get(KLINE, params=params, timeout=30)
    if response.status_code != 200:
        raise RuntimeError(f"http {response.status_code}")
    payload = response.json()
    data = payload.get("data") or {}
    columns = data.get("column") or []
    items = data.get("item") or []
    return [dict(zip(columns, item)) for item in items]


def to_rows(symbol: str, items: list[dict]) -> list[QuoteRow]:
    rows: list[QuoteRow] = []
    for item in items:
        ts = item.get("timestamp")
        close = item.get("close")
        if ts is None or close is None:
            continue
        try:
            trade_date = datetime.fromtimestamp(int(ts) / 1000, tz=CN).date()
        except Exception:  # noqa: BLE001
            continue
        if trade_date.isoweekday() >= 6:
            # 指数均为工作日交易；周末行只会来自时间戳/时区错位（旧 UTC 版曾把周一
            # 记成周日，44k 行错位数据），按定义丢弃。
            continue
        rows.append(
            QuoteRow(
                trade_date=trade_date,
                symbol=symbol,
                source=SOURCE,
                category="index",
                name=symbol,
                open=item.get("open"),
                high=item.get("high"),
                low=item.get("low"),
                close=close,
                volume=int(item["volume"]) if item.get("volume") else None,
                amount=item.get("amount"),
                turnover_rate=item.get("turnoverrate"),
                pct_change=item.get("percent"),
                adjust="bfq",
            ),
        )
    rows.sort(key=lambda row: row.trade_date)
    return rows


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="雪球指数行情回填")
    parser.add_argument(
        "--date", default=None,
        help="只补指定交易日（YYYY-MM-DD）缺行的 tracked 指数（官方源未发布/被限流时）",
    )
    parser.add_argument(
        "--symbols-file", default=None,
        help="只回填文件中的 symbol（每行一个）——用于按备份表精确重建（如修复错位数据）",
    )
    return parser.parse_args(argv)


def filter_target(rows: list[QuoteRow], target: date | None) -> list[QuoteRow]:
    if target is None:
        return rows
    return [row for row in rows if row.trade_date == target]


def missing_on_date(cur: Any, target: date) -> list[tuple[str, str]]:
    """bp_index_master 中 is_tracked 且 target 日无任何 bfq 行情的指数。"""
    cur.execute(
        "SELECT m.index_code, coalesce(m.name, '') FROM bp_index_master m"
        " WHERE m.is_tracked = TRUE AND m.market IN ('CSI','SH','SZ','HK')"
        " AND NOT EXISTS (SELECT 1 FROM bp_index_quote_daily q"
        "   WHERE q.symbol = m.index_code AND q.adjust = 'bfq' AND q.trade_date = %s)"
        " ORDER BY m.index_code",
        (target,),
    )
    return [(row[0], row[1] or "") for row in cur.fetchall()]


def load_symbols_file(path: str) -> list[str]:
    with open(path, encoding="utf-8") as handle:
        return list(dict.fromkeys(line.strip() for line in handle if line.strip()))


CLOSE_CONFIRM = dtime(15, 10)


def date_is_confirmed(target: date, now: datetime | None = None) -> bool:
    """目标交易日是否已收盘确认：未来日期或当日 15:10（CST）前不接受（盘中今日行不入库）。"""
    wall = now or datetime.now(CN)
    if target > wall.date():
        return False
    if target == wall.date() and wall.timetz().replace(tzinfo=None) < CLOSE_CONFIRM:
        return False
    return True


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    target = date.fromisoformat(args.date) if args.date else None
    symbols_file = load_symbols_file(args.symbols_file) if args.symbols_file else None
    if target is not None and not date_is_confirmed(target):
        print("target date not confirmed (before 15:10 CST or in the future):", target, flush=True)
        return 2
    setup_logging()
    install_hardened_session()
    app = load_config()
    session = make_session()
    names: dict[str, str] = {}
    with connect(app.db) as conn, conn.cursor() as cur:
        if target is not None:
            pairs = missing_on_date(cur, target)
            if symbols_file is not None:
                # --date 与 --symbols-file 同时给出时取交集
                wanted = set(symbols_file)
                pairs = [pair for pair in pairs if pair[0] in wanted]
            missing = [code for code, _name in pairs]
            names = dict(pairs)
            print("date:", target.isoformat(), "targets:", len(missing), "mode: date", flush=True)
        elif symbols_file is not None:
            cur.execute(
                "select symbol, name from bp_index_config where is_deleted = 0 and category = %s",
                ("index",),
            )
            for row in cur.fetchall():
                names[row[0]] = row[1] or ""
            missing = symbols_file
            print("symbols-file:", args.symbols_file, "targets:", len(missing), "mode: symbols", flush=True)
        else:
            cur.execute(
                "select symbol from bp_index_config"
                " where is_deleted = 0 and category = %s and index_code is not null"
                " order by symbol",
                ("index",),
            )
            symbols = [row[0] for row in cur.fetchall()]
            cur.execute("select symbol, name from bp_index_config where is_deleted = 0 and category = %s", ("index",))
            for row in cur.fetchall():
                names[row[0]] = row[1] or ""
            cur.execute("select distinct symbol from bp_index_quote_daily where adjust = %s", ("bfq",))
            have = {row[0] for row in cur.fetchall()}
            missing = symbols if ALL_SYMBOLS else [symbol for symbol in symbols if symbol not in have]
            print("index symbols:", len(symbols), "targets:", len(missing), "mode:", "all" if ALL_SYMBOLS else "missing", flush=True)

    started = time.time()
    ok = 0
    skipped = 0
    for symbol in missing:
        if time.time() - started > BUDGET_SECONDS:
            print("budget exhausted", flush=True)
            break
        rows: list[QuoteRow] = []
        for xq_symbol in candidate_symbols(symbol, names.get(symbol, "")):
            try:
                items = fetch_kline(session, xq_symbol)
            except Exception as exc:  # noqa: BLE001
                print("fetch fail", symbol, xq_symbol, type(exc).__name__, flush=True)
                time.sleep(2)
                continue
            if items:
                rows = filter_target(to_rows(symbol, items), target)
                if rows:
                    break
            time.sleep(0.3)
        if not rows:
            skipped += 1
            print("skip", symbol, flush=True)
            time.sleep(DELAY)
            continue
        with connect(app.db) as conn:
            conn.autocommit = False
            for start in range(0, len(rows), 500):
                upsert_quotes(conn, rows[start : start + 500])
            conn.commit()
        ok += 1
        print("ok %s rows=%d ok_total=%d skip=%d elapsed=%.0fs" % (
            symbol, len(rows), ok, skipped, time.time() - started), flush=True)
        time.sleep(DELAY)
    print("done ok=%d skipped=%d elapsed=%.0fs" % (ok, skipped, time.time() - started), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
