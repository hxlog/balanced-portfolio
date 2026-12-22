# -*- coding: utf-8 -*-
"""国证指数(CNI)与上海黄金交易所 Au99.99 日线同步。

补齐 /valuation 中无行情的：
  - CN5075 国证信创、CN5082 国证航天：国证指数官网日线
    http://hq.cnindex.com.cn/market/market/getIndexDailyDataWithDataFormat
  - SGEAU9999 SGE黄金9999指数：上海黄金交易所 Au99.99 现货日线
    https://www.sge.com.cn/graph/Dailyhq
写入 bp_index_quote_daily (source=cni_index / sge_spot)，刷新 valuation_latest 与页面缓存。
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime

import requests

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import psycopg  # noqa: E402

CNI_URL = "http://hq.cnindex.com.cn/market/market/getIndexDailyDataWithDataFormat"
SGE_URL = "https://www.sge.com.cn/graph/Dailyhq"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
CNI_CODES = {"CN5075": "国证信创", "CN5082": "国证航天"}
SGE_CODE = "SGEAU9999"


def load_env() -> dict:
    out = {}
    for line in open(os.path.join(REPO, ".env"), encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.split(" #")[0].strip().strip('"').strip("'")
    return out


def _num(v):
    try:
        if v in (None, "", "-", "--"):
            return None
        return float(v)
    except Exception:  # noqa: BLE001
        return None


def fetch_cni(code: str) -> list[tuple]:
    today = date.today().isoformat()
    r = requests.get(CNI_URL, params={"indexCode": code, "startDate": "2005-01-01", "endDate": today, "frequency": "day"},
                     headers=UA, timeout=40)
    r.raise_for_status()
    rows = ((r.json().get("data") or {}).get("data")) or []
    out = {}
    for row in rows:
        try:
            d = date.fromisoformat(str(row[0])[:10])
        except Exception:  # noqa: BLE001
            continue
        close = _num(row[5])
        if close is None:
            continue
        out[d] = (_num(row[3]), _num(row[2]), _num(row[4]), close)  # open, high, low, close
    return sorted(out.items())


def fetch_sge() -> list[tuple]:
    h = dict(UA, Referer="https://www.sge.com.cn/sjzx/mrhq", Origin="https://www.sge.com.cn",
             **{"X-Requested-With": "XMLHttpRequest", "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})
    r = requests.post(SGE_URL, data={"instid": "Au99.99"}, headers=h, timeout=40)
    r.raise_for_status()
    rows = r.json().get("time") or []
    out = {}
    for row in rows:
        try:
            d = date.fromisoformat(str(row[0])[:10])
        except Exception:  # noqa: BLE001
            continue
        op, close, lo, hi = _num(row[1]), _num(row[2]), _num(row[3]), _num(row[4])
        if close is None:
            continue
        out[d] = (op, hi, lo, close)
    return sorted(out.items())


def ensure_source(conn, code, desc, func, vendor, hint):
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO bp_data_source (code, description, akshare_func, asset_class, has_volume,"
            " supports_date_range, symbol_hint, is_enabled, vendor, logical_source, is_backup, is_addable)"
            " VALUES (%s,%s,%s,'index',false,true,%s,true,%s,%s,false,false)"
            " ON CONFLICT (code) DO NOTHING",
            (code, desc, func, hint, vendor, code),
        )


def upsert(conn, code, name, source, series):
    if not series:
        return 0
    prev = None
    payload = []
    for d, (op, hi, lo, close) in series:
        pct = None if prev in (None, 0) else close / prev - 1
        prev = close
        payload.append((d, code, source, "bfq", op, hi, lo, close, pct, name))
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO bp_index_quote_daily"
            " (trade_date, symbol, source, adjust, open, high, low, close, pct_change, category, name)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'index',%s)"
            " ON CONFLICT (symbol, source, adjust, trade_date) DO UPDATE SET"
            " open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low, close=EXCLUDED.close,"
            " pct_change=EXCLUDED.pct_change, name=EXCLUDED.name, updated_at=now()",
            payload,
        )
    return len(payload)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", nargs="+", default=list(CNI_CODES) + [SGE_CODE])
    args = ap.parse_args()
    env = load_env()
    conn = psycopg.connect(host="127.0.0.1", port=int(env.get("PGPORT", "5432")),
                           dbname=env.get("PGDATABASE", "postgres"), user=env.get("PGUSER", "postgres"),
                           password=env.get("PGPASSWORD", ""))
    done = []
    try:
        ensure_source(conn, "cni_index", "国证指数官网日线（CNI getIndexDailyDataWithDataFormat）", "index_hist_cni", "国证指数", "CNI 指数代码，如 CN5075/CN5082")
        ensure_source(conn, "sge_spot", "上海黄金交易所现货日线（Au99.99 等）", "spot_hist_sge", "上海黄金交易所", "Au99.99")
        for code in args.codes:
            if code in CNI_CODES:
                series = fetch_cni(code)
                n = upsert(conn, code, CNI_CODES[code], "cni_index", series)
            elif code == SGE_CODE:
                series = fetch_sge()
                n = upsert(conn, code, "SGE黄金9999指数", "sge_spot", series)
            else:
                continue
            done.append(code)
            print(f"{code}: {n} rows {series[0][0] if series else None}..{series[-1][0] if series else None} last={series[-1][1][3] if series else None}")
        conn.commit()
        if done:
            from bp_api.repositories_valuation import refresh_valuation_latest
            k = refresh_valuation_latest(conn, index_codes=done)
            conn.commit()
            print("refreshed", k)
            token = env.get("BP_INTERNAL_REVALIDATE_TOKEN")
            if token:
                try:
                    requests.post("http://127.0.0.1:3000/api/revalidate/valuation", headers={"X-Internal-Token": token}, timeout=15)
                except Exception:  # noqa: BLE001
                    pass
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
