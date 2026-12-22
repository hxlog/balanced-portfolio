# -*- coding: utf-8 -*-
"""Yahoo 全球主要指数日线同步（补齐 /valuation 中无行情/滞后的海外指数）。

覆盖：DJI/SPX/NDX/N225/FCHI/GDAXI/IBOVESPA/NBI。
Yahoo chart 5y 日线（CNY/USD/JPY/EUR 原币点位），source='yahoo_index'。
仅补行情（close/pct_change）；估值由其他口径负责。每日 2 次 cron；命中代理避免直连 429。
"""
from __future__ import annotations

import os
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

import requests

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import psycopg  # noqa: E402

SOURCE = "yahoo_index"
MAP = {
    "DJI": ("^DJI", "道琼斯工业指数"),
    "SPX": ("^GSPC", "标普500指数"),
    "NDX": ("^NDX", "纳斯达克100指数"),
    "N225": ("^N225", "日经225指数"),
    "FCHI": ("^FCHI", "法国CAC40指数"),
    "GDAXI": ("^GDAXI", "德国DAX指数"),
    "IBOVESPA": ("^BVSP", "巴西IBOVESPA指数"),
    "NBI": ("^NBI", "纳斯达克生物技术指数"),
}
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
      "Accept": "application/json"}
CN = ZoneInfo("Asia/Shanghai")


def load_env() -> dict:
    out = {}
    for line in open(os.path.join(REPO, ".env"), encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.split(" #")[0].strip().strip('"').strip("'")
    return out


def proxies():
    ps = [os.environ.get("BP_ETL_RELAY_SG"), os.environ.get("BP_ETL_RELAY2")]
    out = [p for p in ps if p] or []
    out.append(None)
    return out


def fetch_chart(symbol: str):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(symbol)}?range=5y&interval=1d"
    last = None
    for p in proxies():
        px = {"http": p, "https": p} if p else None
        for _ in range(2):
            try:
                r = requests.get(url, headers=UA, proxies=px, timeout=25)
                if r.status_code != 200:
                    last = f"http {r.status_code}"
                    continue
                res = r.json()["chart"]["result"][0]
                ts = res.get("timestamp") or []
                q = res["indicators"]["quote"][0]
                rows = []
                for i, t in enumerate(ts):
                    c = q["close"][i]
                    if c is None:
                        continue
                    d = datetime.fromtimestamp(int(t), tz=CN).date()
                    rows.append((d, float(c), q["open"][i], q["high"][i], q["low"][i], q.get("volume", [None] * len(ts))[i]))
                if rows:
                    return rows
            except Exception as exc:  # noqa: BLE001
                last = str(exc)[:120]
    raise RuntimeError(f"yahoo {symbol} failed: {last}")


def main() -> int:
    env = load_env()
    conn = psycopg.connect(host="127.0.0.1", port=int(env.get("PGPORT", "5432")),
                           dbname=env.get("PGDATABASE", "postgres"), user=env.get("PGUSER", "postgres"),
                           password=env.get("PGPASSWORD", ""))
    total = 0
    try:
        for code, (ysym, name) in MAP.items():
            rows = fetch_chart(ysym)
            prev = None
            payload = []
            for d, close, op, hi, lo, vol in rows:
                pct = None if prev in (None, 0) else close / prev - 1
                prev = close
                payload.append((d, code, SOURCE, "bfq", op, hi, lo, close,
                                int(vol) if vol not in (None, 0) else None, pct, "index", name))
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO bp_data_source (code, description, akshare_func, asset_class, has_volume,"
                    " supports_date_range, symbol_hint, is_enabled, vendor, logical_source, is_backup, is_addable)"
                    " VALUES (%s,%s,'yahoo_chart','index',true,true,%s,true,'Yahoo Finance','yahoo_index',false,false)"
                    " ON CONFLICT (code) DO NOTHING",
                    (SOURCE, "Yahoo Finance 全球主要指数日线（chart 5y）", "DJI/SPX/NDX/N225/FCHI/GDAXI/IBOVESPA/NBI"),
                )
                cur.executemany(
                    "INSERT INTO bp_index_quote_daily"
                    " (trade_date, symbol, source, adjust, open, high, low, close, volume, pct_change, category, name)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"
                    " ON CONFLICT (symbol, source, adjust, trade_date) DO UPDATE SET"
                    " open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low, close=EXCLUDED.close,"
                    " volume=EXCLUDED.volume, pct_change=EXCLUDED.pct_change, name=EXCLUDED.name, updated_at=now()",
                    payload,
                )
            total += len(payload)
            print(f"{code} <- {ysym}: {len(payload)} rows {rows[0][0]}..{rows[-1][0]} last={rows[-1][1]}")
        conn.commit()
        from bp_api.repositories_valuation import refresh_valuation_latest
        n = refresh_valuation_latest(conn, index_codes=list(MAP))
        conn.commit()
        token = env.get("BP_INTERNAL_REVALIDATE_TOKEN")
        if token:
            try:
                requests.post("http://127.0.0.1:3000/api/revalidate/valuation", headers={"X-Internal-Token": token}, timeout=15)
            except Exception:  # noqa: BLE001
                pass
        print(f"total {total}, refreshed latest {n}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
