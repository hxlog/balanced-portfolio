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
    "SAIBOVESPA": ("^BVSP", "巴西IBOVESPA指数"),
    "CICSPSADRP": ("^CSPSADRP", "标普A股红利"),
    "XI830009": ("XIN9.FGI", "富时中国A50"),
    "SPCADMCP": ("^SPCADMCP", "标普中国A股红利100"),
    "SPACEVCP": ("^SPACEVCP", "标普沪港深中国增强价值(人民币)"),
    "SPAHLVCP": ("^SPAHLVCP", "标普港股通低波红利(人民币)"),
    "SPAHLVHP": ("^SPAHLVHP", "标普港股通低波红利(港元)"),
    "SPHCMSHP": ("^SPHCMSHP", "标普香港上市中国中小盘精选(人民币)"),
    "SPNCSCHN": ("^SPNCSCHN", "标普中国新经济行业"),
    "SPSIBI": ("^SPSIBI", "标普生物技术精选行业"),
    "SPSIOP": ("^SPSIOP", "标普石油天然气勘探及生产精选行业"),
    "SP500EW-35": ("^SP500EW-35", "标普500等权重医疗保健行业"),
    "SP5CSSUP": ("^SP5CSSUP", "标普500消费精选"),
    "IXY": ("^IXY", "标普可选消费品精选行业指数"),
    "NDXTMC": ("^NDXTMC", "纳斯达克科技市值加权指数"),
    "DJSOEP": ("^DJSOEP", "道琼斯美国石油开发与生产指数"),
    "DWRTF": ("^DWRTF", "道琼斯美国精选REIT指数"),
    "S5INFT": ("^SP500-45", "标普500信息技术指数"),
    "HSBIO": ("HSHKBIO.HK", "恒生生物科技指数"),
    "SPTR500N": ("^SP500NTR", "标普500净总回报"),
    "704843L": ("^704843-CNY-STRD", "MSCI中国A股国际(人民币)"),
    "707717L": ("^707717-CNY-STRD", "MSCI中国A股国际质量指数"),
    "716567L": ("^716567-CNY-STRD", "MSCI中国A股国际通(人民币)"),
    "718711L": ("^718711-CNY-STRD", "MSCI中国A股人民币指数"),
    "746059": ("^746059-CNY-STRD", "MSCI中国A50互联互通"),
    "750108": ("^750108-USD-STRD", "MSCI美国50指数"),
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
    limited = 0
    for p in proxies():
        px = {"http": p, "https": p} if p else None
        try:
            r = requests.get(url, headers=UA, proxies=px, timeout=12)
            if r.status_code == 429:
                last = "http 429 (rate limited)"
                limited += 1
                if limited >= 2:
                    break
                continue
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


def normalize_rows(rows: list[tuple]) -> list[tuple]:
    """过滤周末伪行并修正无效 OHLC（Yahoo 合成指数偶发周末行 / open=0）。

    - 周末行（周六/周日）：指数市场周末不休市也不交易，Yahoo 合成序列偶发给
      「停更残值」周末行（如 704843L 2026-12-26/27），入库会污染 raw_max 与审计；
    - 无效 OHLC：open/high/low 缺失或 <=0 时以 close 兜底，并保证
      high >= max(open, close)、low <= min(open, close)（如 750108 open=0）。
    """
    out: list[tuple] = []
    for d, close, op, hi, lo, vol in rows:
        if close is None or float(close) <= 0:
            continue
        if d.isoweekday() >= 6:
            continue
        c = float(close)

        def _pos(v):
            try:
                fv = float(v)
            except (TypeError, ValueError):
                return None
            return fv if fv > 0 else None

        o = _pos(op) or c
        h = _pos(hi) or c
        l = _pos(lo) or c
        h = max(h, o, c)
        l = min(l, o, c)
        out.append((d, c, o, h, l, vol))
    return out


def main() -> int:
    env = load_env()
    conn = psycopg.connect(host="127.0.0.1", port=int(env.get("PGPORT", "5432")),
                           dbname=env.get("PGDATABASE", "postgres"), user=env.get("PGUSER", "postgres"),
                           password=env.get("PGPASSWORD", ""))
    total = 0
    try:
        for code, (ysym, name) in MAP.items():
            try:
                rows = fetch_chart(ysym)
            except Exception as exc:  # noqa: BLE001
                print(f"warn: {code} skipped: {exc}", file=sys.stderr)
                if "http 429" in str(exc):
                    print("warn: Yahoo rate limited, abort remaining symbols this run", file=sys.stderr)
                    break
                continue
            rows = normalize_rows(rows)
            if not rows:
                print(f"warn: {code} no valid rows after normalization", file=sys.stderr)
                continue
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