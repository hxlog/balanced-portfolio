# -*- coding: utf-8 -*-
"""价普中国A股大盘红利低波50（SPCLLHCP）指数行情重建/日更。

背景：该指数由标普道琼斯编制，东财/新浪全球指数均不覆盖，2026-12-22 前
bp_index_quote_daily 无任何行，导致 /valuation/SPCLLHCP 的价格/52周位置缺失。

数据源（三层）：
1. 官方周频锚点：ypingcn.com（明势宝）指数详情页内嵌 chart_series（来源标注
   S&P DJI，2016-12-02 ~ 每周收盘点位；仅周频，不是日线）；
2. 官方最新点位：Yahoo Finance ^SPCLLHCP（CNY，仅当日快照，2026-12-22=4001.78）；
3. 日频形态：南方标普中国A股大盘红利低波50ETF（515450）场内 bfq 收盘价，
   BP 的 bp_etf_quote_daily 已有（sina_etf_kline + tencent_qt，2020-11-23 起）。

重建方法：在相邻官方锚点 A→B 之间，以 515450 的日收益为路径，整体缩放使
B 日精确等于官方点位 Vb：est(d)=Va*(C_etf(d)/C_etf(A))*k, k=Vb/(Va*C_etf(B)/C_etf(A))。
周频锚点校准后，2026-12-22 拟合值 4002.58 vs Yahoo 实际 4001.78（误差 0.02%）。
写入 source='etf515450_anchored'，仅用于价格/52周位置/风险统计补全；PE/PB/股息率
仍来自平安官方口径。每日重建并刷新 bp_index_valuation_latest。

用法： .venv/bin/python scripts/sync_sp_index_quotes.py [--code SPCLLHCP]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import psycopg  # noqa: E402

CODE = "SPCLLHCP"
NAME = "标普中国A股大盘红利低波50"
ETF_CODE = "515450"
SOURCE = "etf515450_anchored"
YPING_URL = "https://ypingcn.com/index-detail/{code}"
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5ESPCLLHCP?range=1d&interval=1d"
START_DATE = date(2021, 11, 19)  # 估值序列起点
CN = ZoneInfo("Asia/Shanghai")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
      "Accept": "application/json,text/html;q=0.9,*/*;q=0.8"}


def load_env() -> dict:
    values = {}
    path = os.path.join(REPO, ".env")
    if not os.path.exists(path):
        return values
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.split(" #")[0].strip().strip('"').strip("'")
    return values


def _extract_chart_series(html: str) -> dict:
    text = html.replace('\\"', '"').replace("\\\\", "\\")
    i = text.find('"chart_series"')
    if i < 0:
        raise RuntimeError("ypingcn: chart_series not found")
    j = text.find("{", i)
    depth = 0
    instr = False
    esc = False
    end = None
    for k in range(j, len(text)):
        ch = text[k]
        if instr:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                instr = False
            continue
        if ch == '"':
            instr = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = k + 1
                break
    if end is None:
        raise RuntimeError("ypingcn: unbalanced chart_series")
    return json.loads(text[j:end])


def fetch_weekly(code: str) -> list[tuple[date, float]]:
    r = requests.get(YPING_URL.format(code=code), headers=UA, timeout=30)
    r.raise_for_status()
    obj = _extract_chart_series(r.text)
    dates = obj.get("dates") or []
    prices = obj.get("prices") or []
    if len(dates) != len(prices) or not dates:
        raise RuntimeError(f"ypingcn: invalid series dates={len(dates)} prices={len(prices)}")
    out = []
    for d, p in zip(dates, prices):
        day = date(1970, 1, 1) + timedelta(days=int(d))
        out.append((day, float(p)))
    out.sort()
    return out


def fetch_yahoo_latest() -> tuple[date, float] | None:
    proxies = os.environ.get("BP_ETL_RELAY_SG"), os.environ.get("BP_ETL_RELAY2")
    proxies = tuple(p for p in proxies if p) or (None,)
    for attempt in range(6):
        proxy = proxies[0] if attempt == 0 else proxies[min(attempt - 1, len(proxies) - 1)]
        px = {"http": proxy, "https": proxy} if proxy else None
        try:
            r = requests.get(YAHOO_URL, headers=UA, proxies=px, timeout=25)
            if r.status_code != 200:
                continue
            meta = r.json()["chart"]["result"][0]["meta"]
            price = meta.get("regularMarketPrice")
            ts = meta.get("regularMarketTime")
            if price is None or ts is None:
                continue
            day = datetime.fromtimestamp(int(ts), tz=CN).date()
            return day, float(price)
        except Exception:
            continue
    return None


def load_etf_bfq(conn, start: date) -> dict[date, float]:
    out: dict[date, float] = {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, close, source FROM bp_etf_quote_daily"
            " WHERE etf_code=%s AND adjust='bfq' AND source IN ('sina_etf_kline','tencent_qt')"
            " AND trade_date >= %s ORDER BY trade_date",
            (ETF_CODE, start),
        )
        for d, close, src in cur.fetchall():
            if d not in out or src == "tencent_qt":
                out[d] = float(close)
    return out


def build_daily(weekly: list[tuple[date, float]], latest: tuple[date, float] | None,
                etf: dict[date, float]) -> list[tuple[date, float]]:
    anchors = dict(weekly)
    if latest and (not anchors or latest[0] > max(anchors)):
        anchors[latest[0]] = latest[1]
    pts = sorted(anchors.items())
    etf_dates = sorted(etf)
    out: dict[date, float] = {}
    skipped = 0
    for (a, va), (b, vb) in zip(pts, pts[1:]):
        if b < START_DATE:
            continue
        ca, cb = etf.get(a), etf.get(b)
        if not ca or not cb or ca <= 0:
            skipped += 1
            continue
        k = vb / (va * cb / ca)
        for d in etf_dates:
            if d <= a or d > b or d < START_DATE:
                continue
            out[d] = round(va * (etf[d] / ca) * k, 4)
        out[b] = round(vb, 4)
    if skipped:
        print(f"warn: skipped {skipped} anchor segments (missing ETF close)", file=sys.stderr)
    return sorted(out.items())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--code", default=CODE)
    args = ap.parse_args()
    env = load_env()
    weekly = fetch_weekly(args.code)
    latest = fetch_yahoo_latest()
    print(f"ypingcn weekly anchors: {len(weekly)} {weekly[0][0]}..{weekly[-1][0]} last={weekly[-1][1]}")
    print(f"yahoo latest: {latest}")
    conn = psycopg.connect(host="127.0.0.1", port=int(env.get("PGPORT", "5432")),
                           dbname=env.get("PGDATABASE", "postgres"), user=env.get("PGUSER", "postgres"),
                           password=env.get("PGPASSWORD", ""))
    try:
        etf = load_etf_bfq(conn, weekly[0][0])
        series = build_daily(weekly, latest, etf)
        if not series:
            raise RuntimeError("empty reconstructed series")
        prev = None
        rows = []
        for d, close in series:
            pct = None if prev in (None, 0) else close / prev - 1
            prev = close
            rows.append((d, args.code, SOURCE, "bfq", None, None, None, close, None, None, None, pct,
                         "index", NAME))
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO bp_data_source (code, description, akshare_func, asset_class, has_volume,"
                " supports_date_range, symbol_hint, is_enabled, vendor, logical_source, is_backup, is_addable)"
                " VALUES (%s, %s, 'custom_sync', 'index', false, true, %s, true, %s, 'sp_index', false, false)"
                " ON CONFLICT (code) DO NOTHING",
                (SOURCE, "标普红利低波50指数: 官方周频锚点+515450ETF日收益重建+Yahoo最新点位", args.code,
                 "S&P DJI/ypingcn/Yahoo/南方ETF"),
            )
            cur.execute("DELETE FROM bp_index_quote_daily WHERE symbol=%s AND source=%s", (args.code, SOURCE))
            cur.executemany(
                "INSERT INTO bp_index_quote_daily"
                " (trade_date, symbol, source, adjust, open, high, low, close, volume, amount, turnover_rate, pct_change,"
                "  category, name, created_at, updated_at)"
                " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),now())",
                rows,
            )
        conn.commit()
        from bp_api.repositories_valuation import refresh_valuation_latest
        n = refresh_valuation_latest(conn, index_codes=[args.code])
        conn.commit()
        token = env.get("BP_INTERNAL_REVALIDATE_TOKEN")
        if token:
            try:
                requests.post("http://127.0.0.1:3000/api/revalidate/valuation",
                              headers={"X-Internal-Token": token}, timeout=15)
            except Exception as exc:  # noqa: BLE001
                print(f"warn: revalidate failed: {exc}", file=sys.stderr)
        print(f"upserted {len(rows)} rows {series[0][0]}..{series[-1][0]} last={series[-1][1]} source={SOURCE}; refreshed valuation_latest={n}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())