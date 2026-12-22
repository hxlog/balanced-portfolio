# -*- coding: utf-8 -*-
"""估值指数覆盖巡检：每日输出 525 只指数的行情/估值/跟踪基金缺口，供 SLO 告警与复盘。

只读，不改数据。指标口径与 GET /api/v1/valuation/indices 对齐（bp_index_valuation_latest + bp_index_quote_health）。
"""
from __future__ import annotations

import os
import sys
from collections import Counter
from datetime import datetime

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import psycopg  # noqa: E402


def load_env() -> dict:
    out = {}
    for line in open(os.path.join(REPO, ".env"), encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.split(" #")[0].strip().strip('"').strip("'")
    return out


def main() -> int:
    env = load_env()
    conn = psycopg.connect(host="127.0.0.1", port=int(env.get("PGPORT", "5432")),
                           dbname=env.get("PGDATABASE", "postgres"), user=env.get("PGUSER", "postgres"),
                           password=env.get("PGPASSWORD", ""))
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT l.index_code, m.market, COALESCE(m.publisher,''),
                       l.close_price, l.price_trade_date, l.pe_ttm, l.pb,
                       l.dividend_yield_ttm, l.erp,
                       COALESCE(h.status,'missing') AS status,
                       h.lag_trading_days,
                       EXISTS (SELECT 1 FROM bp_index_tracker_fund t WHERE t.index_code=l.index_code) AS has_tracker
                FROM bp_index_valuation_latest l
                JOIN bp_index_master m USING (index_code)
                LEFT JOIN bp_index_quote_health h ON h.symbol = l.index_code
                ORDER BY l.index_code
            """)
            rows = cur.fetchall()
    finally:
        conn.close()
    cols = ["index_code", "market", "publisher", "close_price", "price_trade_date", "pe_ttm", "pb",
            "dividend_yield_ttm", "erp", "status", "lag_trading_days", "has_tracker"]
    data = [dict(zip(cols, r)) for r in rows]
    status = Counter(r["status"] for r in data)
    null_close = [r["index_code"] for r in data if r["close_price"] is None]
    non_ok = [(r["index_code"], r["status"], r["lag_trading_days"]) for r in data if r["status"] != "ok"]
    miss_pe = sum(1 for r in data if r["pe_ttm"] is None)
    miss_pb = sum(1 for r in data if r["pb"] is None)
    miss_div = sum(1 for r in data if r["dividend_yield_ttm"] is None)
    no_tracker = sum(1 for r in data if not r["has_tracker"])
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] total={len(data)} status={dict(status)} "
          f"null_close={len(null_close)} missing_pe={miss_pe} missing_pb={miss_pb} missing_div={miss_div} no_tracker={no_tracker}")
    if non_ok:
        print("non_ok:", ",".join(f"{c}({s}{'' if l is None else ',lag'+str(l)})" for c, s, l in non_ok))
    if null_close:
        print("null_close:", ",".join(null_close))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
