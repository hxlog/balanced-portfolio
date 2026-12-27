# -*- coding: utf-8 -*-
"""跟踪误差（TE）独立对齐修复模块 → bp_fund_risk / bp_tracking_evidence。

修复要点：
- 基准只接受 csindex_perf + bfq 的连续同口径序列，排除未审计 xueqiu；
- 日期按交易所本地日期解释，过滤周末，不做 blanket date shift；
- 收益区间用 (start_date, end_date) 双日期对齐，缺失/停牌不会把不同跨度伪装成同日收益；
- 基金收益优先使用 em_lsjz 报告增长率（含分红/拆分），缺失时才回退累计净值；
- 已验证别名按 active window 归并到 bare 6 位，未验证别名保持独立；
- 无法确认真实收益时 TE 置 NULL 并写入缺失原因，不按百分比阈值压制；
- 仅写证据表与风险表 TE 字段，不覆盖原始表；写库目标库守卫 bp_next / bp_next_x。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
from datetime import date, datetime, time, timezone
from typing import Any, Iterable, Optional, Sequence

import pandas as pd

TRADING_DAYS = 252
TE_WINDOW = 252
MIN_OBS = 60
METHOD_VERSION = "te_aligned_v1"
TARGET_DB = ("bp_next", "bp_next_x")
BENCH_SOURCE = "csindex_perf"
BENCH_ADJUST = "bfq"
FUND_SOURCE = "em_lsjz"
BASIS_CONTRACT = "contract_benchmark"
BASIS_CLOSE = "close_index"

# 931743（中证半导体材料设备主题指数）已验证的合同基准显式映射：bare 6 位基金 -> 指数
CONTRACT_BENCHMARKS = {
    "560780": ("931743", BASIS_CONTRACT),
    "562590": ("931743", BASIS_CONTRACT),
    "159327": ("931743", BASIS_CONTRACT),
    "159516": ("931743", BASIS_CONTRACT),
    "159558": ("931743", BASIS_CONTRACT),
}
_BARE_RE = re.compile(r"(?:SH|SZ|OF)?(\d{6})$", re.I)


def bare_code(value: Any) -> str:
    s = str(value or "").strip()
    m = _BARE_RE.search(s)
    return m.group(1) if m else s


def to_exchange_date(value: Any) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    ts = pd.Timestamp(value)
    if ts.tzinfo is not None:
        return ts.tz_convert("Asia/Shanghai").date()
    return ts.date()


def is_weekend(d: date) -> bool:
    return d.weekday() >= 5


def _as_dt(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    else:
        ts = ts.tz_convert("UTC")
    return ts.to_pydatetime()


def parse_as_of(value: Any) -> tuple[Optional[date], Optional[datetime]]:
    if value is None:
        return None, None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value, datetime.combine(value, time(23, 59, 59, 999999), tzinfo=timezone.utc)
    if isinstance(value, str) and len(value.strip()) == 10:
        d = date.fromisoformat(value.strip())
        return d, datetime.combine(d, time(23, 59, 59, 999999), tzinfo=timezone.utc)
    ts = pd.Timestamp(value)
    d = ts.date()
    utc = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
    return d, utc.to_pydatetime()


def _payload(row: dict) -> dict:
    p = row.get("payload", {})
    if isinstance(p, str):
        try:
            p = json.loads(p)
        except Exception:
            p = {}
    return p if isinstance(p, dict) else {}


def _field(row: dict, name: str) -> Any:
    if name in row and row[name] is not None:
        return row[name]
    return _payload(row).get(name)


def _num(value: Any) -> Optional[float]:
    try:
        f = float(value)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def is_valid_growth_pct(value: Any) -> bool:
    v = _num(value)
    return v is not None and -100.0 < v <= 1000.0


def latest_observations_asof(
    rows: Iterable[dict], as_of_date: Optional[date] = None, as_of_ts: Any = None
) -> list[dict]:
    """按 as_of 选择每个 (symbol, effective_date) 的最新修订，未来观测不可见。"""
    cutoff_ts = _as_dt(as_of_ts)
    best: dict[tuple[str, date], tuple[datetime, dict]] = {}
    for row in rows:
        eff = to_exchange_date(row["effective_date"])
        if as_of_date is not None and eff > as_of_date:
            continue
        obs = _as_dt(row.get("observed_at"))
        if cutoff_ts is not None and obs is not None and obs > cutoff_ts:
            continue
        key = (str(row.get("symbol", "")), eff)
        rank = obs or datetime.min.replace(tzinfo=timezone.utc)
        if key not in best or rank >= best[key][0]:
            best[key] = (rank, row)
    ordered = sorted(best.values(), key=lambda x: (str(x[1].get("symbol", "")), to_exchange_date(x[1]["effective_date"])))
    return [x[1] for x in ordered]


def _alias_index(
    aliases: Sequence[dict], as_of_ts: Any = None
) -> dict[str, list[tuple[date, Optional[date], str]]]:
    """按 alias 名预建索引（verified + as_of 过滤）：避免逐行 O(rows×aliases) 扫描。

    bp_fund_alias 播种后可有上千个别名；逐行遍历 aliases 会让 60 万行观测慢到不可用
    （且连接 idle-in-transaction 超 5 分钟会被 PG 强杀）。
    """
    cutoff = _as_dt(as_of_ts)
    index: dict[str, list[tuple[date, Optional[date], str]]] = {}
    for a in aliases or ():
        verified = a.get("verified_at")
        if verified is None:
            continue
        vdt = _as_dt(verified)
        if cutoff is not None and vdt is not None and vdt > cutoff:
            continue
        alias = str(a.get("alias") or "")
        vf = to_exchange_date(a["valid_from"])
        vt = to_exchange_date(a["valid_to"]) if a.get("valid_to") else None
        entry = (vf, vt, bare_code(a.get("fund_code")))
        for key in {alias, bare_code(alias)}:
            if key:
                index.setdefault(key, []).append(entry)
    return index


def resolve_fund_symbol(
    symbol: Any,
    eff_date: date,
    aliases: Sequence[dict] = (),
    as_of_ts: Any = None,
    *,
    alias_index: Optional[dict[str, list[tuple[date, Optional[date], str]]]] = None,
) -> str:
    """仅 verified_at 且处于 valid_from/valid_to 窗口内的别名归并到 bare 6 位。"""
    raw = str(symbol or "")
    if alias_index is not None:
        for vf, vt, fund_code in alias_index.get(raw, ()):
            if vf <= eff_date and (vt is None or eff_date <= vt):
                return fund_code
        return raw
    cutoff = _as_dt(as_of_ts)
    for a in aliases or ():
        verified = a.get("verified_at")
        if verified is None:
            continue
        vdt = _as_dt(verified)
        if cutoff is not None and vdt is not None and vdt > cutoff:
            continue
        alias = str(a.get("alias") or "")
        if raw not in (alias, bare_code(alias)):
            continue
        vf = to_exchange_date(a["valid_from"])
        vt = to_exchange_date(a["valid_to"]) if a.get("valid_to") else None
        if vf <= eff_date and (vt is None or eff_date <= vt):
            return bare_code(a["fund_code"])
    return raw


def derive_fund_return(prev: dict, curr: dict) -> Optional[float]:
    """优先采用报告日增长率（percent points）；仅对拆分坏值用连续累计净值纠正。"""
    g = _num(_field(curr, "growth_pct"))
    acc_prev, acc_curr = _num(_field(prev, "acc_nav")), _num(_field(curr, "acc_nav"))
    nav_prev, nav_curr = _num(_field(prev, "nav")), _num(_field(curr, "nav"))
    acc_ret = nav_ret = None
    if acc_prev and acc_curr and acc_prev > 0 and acc_curr > 0:
        acc_ret = (acc_curr / acc_prev - 1.0) * 100.0
    if nav_prev and nav_curr and nav_prev > 0 and nav_curr > 0:
        nav_ret = (nav_curr / nav_prev - 1.0) * 100.0
    if is_valid_growth_pct(g):
        # 报告收益≈单位净值跌幅且累计净值连续：份额拆分/折算坏值
        if (abs(g) > 30.0 and nav_ret is not None and abs(nav_ret - g) < 20.0
                and acc_ret is not None and abs(acc_ret) < 10.0):
            return acc_ret if is_valid_growth_pct(acc_ret) else None
        return g
    if acc_ret is not None and is_valid_growth_pct(acc_ret):
        return acc_ret
    return None


def build_fund_intervals(observations: Iterable[dict], aliases: Sequence[dict] = (), as_of_ts: Any = None) -> pd.DataFrame:
    grouped: dict[str, list[tuple[date, dict]]] = {}
    index = _alias_index(aliases, as_of_ts)
    for row in observations:
        eff = to_exchange_date(row["effective_date"])
        if is_weekend(eff):
            continue
        sym = resolve_fund_symbol(row.get("symbol", ""), eff, alias_index=index)
        grouped.setdefault(sym, []).append((eff, row))
    recs = []
    for sym, items in grouped.items():
        items.sort(key=lambda x: x[0])
        dedup: list[tuple[date, dict]] = []
        for eff, row in items:
            if dedup and dedup[-1][0] == eff:
                dedup[-1] = (eff, row)
            else:
                dedup.append((eff, row))
        for (pdate, prev), (cdate, curr) in zip(dedup, dedup[1:]):
            g = derive_fund_return(prev, curr)
            if g is None:
                continue
            recs.append({"fund_code": sym, "start_date": pdate, "end_date": cdate, "fund_ret": g / 100.0})
    return pd.DataFrame(recs, columns=["fund_code", "start_date", "end_date", "fund_ret"])


def build_index_intervals(rows: Iterable[dict], symbol: Optional[str] = None) -> tuple[pd.DataFrame, Optional[str]]:
    """只接收 csindex_perf + bfq；过滤周末/重复日期，输出带起止日的收益区间。"""
    pts: list[tuple[date, float]] = []
    for row in rows:
        if symbol is not None and row.get("symbol") not in (None, symbol):
            continue
        src = row.get("source", BENCH_SOURCE)
        adj = row.get("adjust", BENCH_ADJUST)
        if src != BENCH_SOURCE or adj not in (None, BENCH_ADJUST):
            continue
        c = _num(row.get("close"))
        if c is None or c <= 0:
            continue
        ed = to_exchange_date(row.get("trade_date"))
        if is_weekend(ed):
            continue
        pts.append((ed, c))
    empty = pd.DataFrame(columns=["start_date", "end_date", "bench_ret"])
    if not pts:
        return empty, "missing_benchmark_series"
    if len({d for d, _ in pts}) != len(pts):
        return empty, "benchmark_duplicate_dates"
    pts.sort()
    recs = []
    for (sd, sp), (ed, ep) in zip(pts, pts[1:]):
        if ed <= sd:
            continue
        recs.append({"start_date": sd, "end_date": ed, "bench_ret": ep / sp - 1.0})
    if not recs:
        return empty, "missing_benchmark_returns"
    return pd.DataFrame(recs), None


def align_intervals(fund_df: Optional[pd.DataFrame], bench_df: Optional[pd.DataFrame]) -> pd.DataFrame:
    cols = ["fund_code", "start_date", "end_date", "fund_ret", "bench_ret"]
    if fund_df is None or fund_df.empty or bench_df is None or bench_df.empty:
        return pd.DataFrame(columns=cols)
    merged = fund_df.merge(bench_df, on=["start_date", "end_date"], how="inner")
    merged = merged.dropna(subset=["fund_ret", "bench_ret"])
    merged = merged[merged["start_date"] < merged["end_date"]]
    return merged.sort_values(["end_date", "fund_code"]).reset_index(drop=True)


def compute_tracking_error(
    aligned: Optional[pd.DataFrame], min_obs: int = MIN_OBS, window: int = TE_WINDOW
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "tracking_error_1y": None, "info_ratio_1y": None, "ann_vol_1y": None,
        "n_obs": 0, "denominator_sample": 0, "actual_start_date": None,
        "actual_end_date": None, "missing_status": "ok", "reason": None,
    }
    if aligned is None or aligned.empty:
        out["missing_status"], out["reason"] = "missing_aligned_obs", "no aligned start/end intervals"
        return out
    tail = aligned.tail(window).copy()
    n = len(tail)
    out["n_obs"] = out["denominator_sample"] = n
    out["actual_start_date"] = tail.iloc[0]["start_date"]
    out["actual_end_date"] = tail.iloc[-1]["end_date"]
    if n < min_obs:
        out["missing_status"], out["reason"] = "insufficient_aligned_obs", f"n_obs={n}<{min_obs}"
        return out
    diff = (tail["fund_ret"] - tail["bench_ret"]).astype(float)
    te_frac = float(diff.std(ddof=1) * math.sqrt(TRADING_DAYS))
    if not math.isfinite(te_frac):
        out["missing_status"], out["reason"] = "invalid_te", "te not finite"
        return out
    out["tracking_error_1y"] = round(te_frac * 100.0, 4)
    out["ann_vol_1y"] = round(float(tail["fund_ret"].std(ddof=1) * math.sqrt(TRADING_DAYS) * 100.0), 4)
    f_ann = float((1.0 + tail["fund_ret"]).prod()) ** (TRADING_DAYS / n) - 1.0
    b_ann = float((1.0 + tail["bench_ret"]).prod()) ** (TRADING_DAYS / n) - 1.0
    out["info_ratio_1y"] = round((f_ann - b_ann) / te_frac, 4) if te_frac > 1e-12 else None
    return out


def _iso(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, pd.Timestamp):
        return value.date().isoformat()
    return value


def evidence_version(ev: dict) -> str:
    keys = ("fund_code", "as_of_date", "benchmark_code", "benchmark_basis", "benchmark_source",
            "fund_return_source", "method_version", "actual_start_date", "actual_end_date",
            "denominator_sample", "missing_status", "tracking_error_1y")
    body = {k: _iso(ev.get(k)) for k in keys}
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


def build_evidence(
    fund_code: str, as_of_date: date, benchmark_code: Optional[str], benchmark_basis: str,
    metrics: dict, benchmark_source: str = BENCH_SOURCE, fund_source: str = FUND_SOURCE,
) -> dict[str, Any]:
    ok = metrics.get("missing_status") == "ok"
    actual_end = metrics.get("actual_end_date")
    ev: dict[str, Any] = {
        "fund_code": bare_code(fund_code),
        "as_of_date": actual_end if (ok and actual_end) else as_of_date,
        "actual_start_date": metrics.get("actual_start_date"),
        "actual_end_date": actual_end,
        "benchmark_code": benchmark_code,
        "benchmark_basis": benchmark_basis or BASIS_CLOSE,
        "benchmark_source": benchmark_source if benchmark_code else "missing",
        "fund_return_source": fund_source,
        "method_version": METHOD_VERSION,
        "denominator_sample": int(metrics.get("denominator_sample") or 0),
        "n_obs": int(metrics.get("n_obs") or 0),
        "missing_status": metrics.get("missing_status") or "unknown",
        "reason": metrics.get("reason"),
        "tracking_error_1y": metrics.get("tracking_error_1y") if ok else None,
        "info_ratio_1y": metrics.get("info_ratio_1y") if ok else None,
        "ann_vol_1y": metrics.get("ann_vol_1y") if ok else None,
        "is_vetted": True,
    }
    ev["version"] = evidence_version(ev)
    return ev


def resolve_benchmark(fund_code: str, primary_map: Optional[dict[str, str]] = None) -> tuple[Optional[str], str, str]:
    c = bare_code(fund_code)
    if c in CONTRACT_BENCHMARKS:
        idx, basis = CONTRACT_BENCHMARKS[c]
        return idx, basis, BENCH_SOURCE
    idx = (primary_map or {}).get(c) or (primary_map or {}).get(fund_code)
    if idx:
        return str(idx), BASIS_CLOSE, BENCH_SOURCE
    return None, BASIS_CLOSE, "missing"


# ---------------------------------------------------------------------------
# DB 访问（仅 apply 时写库；连接参数只来自 PG 环境变量，不读 dotenv）
# ---------------------------------------------------------------------------
def connect_pg():
    import psycopg  # lazy import: 单测不需要安装/连接
    kw: dict[str, Any] = {}
    for env, key in (("PGHOST", "host"), ("PGDATABASE", "dbname"), ("PGUSER", "user"), ("PGPASSWORD", "password"), ("PGSSLMODE", "sslmode")):
        if os.environ.get(env):
            kw[key] = os.environ[env]
    if os.environ.get("PGPORT"):
        kw["port"] = int(os.environ["PGPORT"])
    if not kw.get("dbname"):
        raise RuntimeError("PGDATABASE is required (no dotenv)")
    return psycopg.connect(**kw)


def ensure_target(conn) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        db = cur.fetchone()[0]
    if db not in TARGET_DB:
        allowed = "/".join(TARGET_DB)
        raise RuntimeError(f"refusing to run on database={db}, target={allowed}")
    return db


def load_aliases(conn, as_of_ts: Any) -> list[dict]:
    sql = "SELECT alias, fund_code, valid_from, valid_to, verified_at FROM bp_fund_alias WHERE verified_at IS NOT NULL"
    params: list[Any] = []
    if as_of_ts is not None:
        sql += " AND verified_at <= %s"
        params.append(as_of_ts)
    with conn.cursor() as cur:
        cur.execute(sql, tuple(params))
        rows = cur.fetchall()
    return [dict(zip(("alias", "fund_code", "valid_from", "valid_to", "verified_at"), r)) for r in rows]


def load_primary_indices(conn, codes: Sequence[str]) -> dict[str, str]:
    bare = sorted({bare_code(c) for c in codes if c})
    if not bare:
        return {}
    sql = (
        "SELECT fund_code, index_code, trade_date, aum FROM bp_index_tracker_fund"
        " WHERE regexp_replace(fund_code, '^(SH|SZ|OF)', '', 'i') = ANY(%s)"
        " ORDER BY trade_date DESC, aum DESC NULLS LAST"
    )
    with conn.cursor() as cur:
        cur.execute(sql, (bare,))
        rows = cur.fetchall()
    best: dict[str, tuple[tuple[date, float], str]] = {}
    for fc, idx, td, aum in rows:
        b = bare_code(fc)
        key = (to_exchange_date(td), _num(aum) or 0.0)
        if b not in best or key > best[b][0]:
            best[b] = (key, idx)
    return {b: v[1] for b, v in best.items()}


def load_observations(conn, symbols: Sequence[str], cutoff_date: Optional[date], cutoff_ts: Any) -> list[dict]:
    syms = sorted({str(s) for s in symbols if s})
    if not syms:
        return []
    sql = (
        "SELECT symbol, effective_date, observed_at, payload FROM bp_etl_observation"
        " WHERE dataset = 'fund_return' AND source = %s AND symbol = ANY(%s)"
    )
    params: list[Any] = [FUND_SOURCE, syms]
    if cutoff_date is not None:
        sql += " AND effective_date <= %s"
        params.append(cutoff_date)
    if cutoff_ts is not None:
        sql += " AND observed_at <= %s"
        params.append(cutoff_ts)
    sql += " ORDER BY symbol, effective_date, observed_at"
    with conn.cursor() as cur:
        cur.execute(sql, tuple(params))
        rows = cur.fetchall()
    return [{"symbol": r[0], "effective_date": r[1], "observed_at": r[2], "payload": r[3]} for r in rows]


def load_benchmark_quotes(conn, index_code: str, cutoff_date: Optional[date]) -> list[dict]:
    sql = (
        "SELECT symbol, trade_date, close, source, adjust FROM bp_index_quote_daily"
        " WHERE symbol = %s AND source = %s AND adjust = %s AND close IS NOT NULL"
    )
    params: list[Any] = [index_code, BENCH_SOURCE, BENCH_ADJUST]
    if cutoff_date is not None:
        sql += " AND trade_date <= %s"
        params.append(cutoff_date)
    sql += " ORDER BY trade_date"
    with conn.cursor() as cur:
        cur.execute(sql, tuple(params))
        rows = cur.fetchall()
    return [{"symbol": r[0], "trade_date": r[1], "close": r[2], "source": r[3], "adjust": r[4]} for r in rows]


def load_tracked_codes(conn) -> list[str]:
    with conn.cursor() as cur:
        cur.execute("SELECT DISTINCT fund_code FROM bp_index_tracker_fund")
        return [r[0] for r in cur.fetchall() if r[0]]


def insert_evidence(conn, ev: dict) -> None:
    sql = (
        "INSERT INTO bp_tracking_evidence"
        " (fund_code, as_of_date, actual_start_date, actual_end_date, benchmark_code,"
        "  benchmark_basis, benchmark_source, fund_return_source, method_version, version,"
        "  denominator_sample, n_obs, missing_status, reason, tracking_error_1y,"
        "  info_ratio_1y, ann_vol_1y, is_vetted)"
        " VALUES (%(fund_code)s, %(as_of_date)s, %(actual_start_date)s, %(actual_end_date)s,"
        "  %(benchmark_code)s, %(benchmark_basis)s, %(benchmark_source)s, %(fund_return_source)s,"
        "  %(method_version)s, %(version)s, %(denominator_sample)s, %(n_obs)s, %(missing_status)s,"
        "  %(reason)s, %(tracking_error_1y)s, %(info_ratio_1y)s, %(ann_vol_1y)s, %(is_vetted)s)"
        " ON CONFLICT (fund_code, as_of_date, version) DO NOTHING"
    )
    with conn.cursor() as cur:
        cur.execute(sql, ev)


def upsert_risk(conn, ev: dict) -> None:
    sql = (
        "INSERT INTO bp_fund_risk"
        " (fund_code, as_of, benchmark_code, tracking_error_1y, info_ratio_1y, n_obs, updated_at)"
        " VALUES (%(fund_code)s, %(as_of)s, %(benchmark_code)s, %(tracking_error_1y)s,"
        "  %(info_ratio_1y)s, %(n_obs)s, now())"
        " ON CONFLICT (fund_code) DO UPDATE SET"
        " as_of = EXCLUDED.as_of,"
        " benchmark_code = COALESCE(EXCLUDED.benchmark_code, bp_fund_risk.benchmark_code),"
        " tracking_error_1y = EXCLUDED.tracking_error_1y,"
        " info_ratio_1y = EXCLUDED.info_ratio_1y,"
        " n_obs = EXCLUDED.n_obs, updated_at = now()"
    )
    payload = dict(ev)
    payload["as_of"] = ev["as_of_date"]
    with conn.cursor() as cur:
        cur.execute(sql, payload)


def run_sync(
    conn, fund_codes: Optional[Sequence[str]] = None, as_of: Any = None,
    apply: bool = False, min_obs: int = MIN_OBS,
) -> list[dict[str, Any]]:
    cutoff_date, cutoff_ts = parse_as_of(as_of)
    aliases = load_aliases(conn, cutoff_ts)
    if fund_codes:
        codes = sorted({bare_code(c) for c in fund_codes if c})
    else:
        codes = sorted({bare_code(c) for c in load_tracked_codes(conn) if c})
    if not codes:
        return []
    symbols = set(codes)
    for a in aliases:
        if bare_code(a.get("fund_code")) in codes:
            symbols.add(str(a.get("alias")))
            symbols.add(bare_code(a.get("alias")))
    raw_obs = load_observations(conn, sorted(symbols), cutoff_date, cutoff_ts)
    observations = latest_observations_asof(raw_obs, cutoff_date, cutoff_ts)
    fund_all = build_fund_intervals(observations, aliases, cutoff_ts)
    primary = load_primary_indices(conn, codes)
    bench_cache: dict[str, tuple[pd.DataFrame, Optional[str]]] = {}
    out: list[dict[str, Any]] = []
    for code in codes:
        bench_code, basis, bench_source = resolve_benchmark(code, primary)
        fund_df = fund_all[fund_all["fund_code"] == code] if not fund_all.empty else fund_all
        if not bench_code:
            metrics = {"missing_status": "no_benchmark_mapping", "reason": "no verified contract or primary benchmark mapping", "n_obs": 0, "denominator_sample": 0}
        else:
            if bench_code not in bench_cache:
                quotes = load_benchmark_quotes(conn, bench_code, cutoff_date)
                bench_cache[bench_code] = build_index_intervals(quotes, symbol=bench_code)
            bench_df, err = bench_cache[bench_code]
            if err:
                metrics = {"missing_status": err, "reason": f"benchmark {bench_code} {err}", "n_obs": 0, "denominator_sample": 0}
            elif fund_df is None or fund_df.empty:
                metrics = {"missing_status": "missing_fund_returns", "reason": "no valid fund_return observations", "n_obs": 0, "denominator_sample": 0}
            else:
                metrics = compute_tracking_error(align_intervals(fund_df, bench_df), min_obs=min_obs)
        ev = build_evidence(code, cutoff_date or date.today(), bench_code, basis, metrics, benchmark_source=bench_source if bench_code else "missing")
        out.append(ev)
        if apply:
            insert_evidence(conn, ev)
            upsert_risk(conn, ev)
    if apply:
        conn.commit()
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fund-codes", default="", help="逗号分隔基金代码；缺省为跟踪基金全集")
    parser.add_argument("--as-of", default=None, help="截止日期/时间戳，默认今天")
    parser.add_argument("--apply", action="store_true", help="写 bp_tracking_evidence 与 bp_fund_risk")
    args = parser.parse_args(argv)
    codes = [bare_code(x) for chunk in args.fund_codes.split(",") for x in [chunk.strip()] if x] if args.fund_codes else None
    as_of = args.as_of or date.today().isoformat()
    conn = connect_pg()
    try:
        target = ensure_target(conn)
        evidence = run_sync(conn, fund_codes=codes, as_of=as_of, apply=args.apply)
    finally:
        conn.close()
    print(json.dumps({"target": target, "apply": args.apply, "count": len(evidence), "evidence": evidence}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
