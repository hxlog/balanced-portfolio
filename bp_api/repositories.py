"""数据访问层: 资产清单、价格面板、组合 CRUD、回测编排与结果读写。"""

from __future__ import annotations

import logging
import math
import multiprocessing as mp
import os
import platform
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from types import SimpleNamespace
from typing import Optional

import numpy as np
import pandas as pd
import psycopg
from psycopg.types.json import Json

from .quant.attribution import compute_attribution
from .quant.backtest import BacktestResult, BenchmarkPortfolio, benchmark_path, run_backtest
from .quant.coverage import compute_coverage, valid_prices
from .quant.metrics import compute_metrics
from .quant.optimizer import build_quadrant_assets
from .quant.stress import compute_stress_windows
from .schemas import CreatePortfolioIn, UpdatePortfolioIn
from .settings import ApiSettings
from . import cache, tasking

logger = logging.getLogger(__name__)

STALE_TOLERANCE_DAYS = 10  # 某资产相对最新滞后超过该交易日数 → 视为停更并报错
DEFAULT_RISK_FREE_RATE = 0.015


def get_default_risk_free_rate(conn: Optional[psycopg.Connection] = None) -> float:
    """从 bp_admin_settings['default_risk_free_rate'] 读取全站默认无风险利率；缺失时回退 0.015。"""
    if conn is None:
        return DEFAULT_RISK_FREE_RATE
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT value FROM bp_admin_settings WHERE key = 'default_risk_free_rate' LIMIT 1"
            )
            row = cur.fetchone()
    except Exception:  # noqa: BLE001 - 测试桩或未迁移库无此表时安全回退
        return DEFAULT_RISK_FREE_RATE
    if not row or row[0] is None:
        return DEFAULT_RISK_FREE_RATE
    raw = row[0]
    val = raw.get("rate") if isinstance(raw, dict) else raw
    try:
        rf = float(val)
    except (TypeError, ValueError):
        return DEFAULT_RISK_FREE_RATE
    if not math.isfinite(rf) or rf < 0.0 or rf > 0.2:
        return DEFAULT_RISK_FREE_RATE
    return rf


def _json_safe(obj):
    """递归把 NaN/Inf 转 None, 防止 PG JSON 拒绝(NaN/Infinity 非合法 JSON token)。
    应用于所有 Json() 实参, 兜底指标级 NaN(如零波动率时 sharpe)。"""
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if obj is None or isinstance(obj, (int, bool, str)):
        return obj
    # numpy 标量等可转 float 的类型
    try:
        f = float(obj)
    except (TypeError, ValueError):
        return obj
    return None if (math.isnan(f) or math.isinf(f)) else f


def _in_daemon_process() -> bool:
    """当前是否运行在守护进程内(如 Celery prefork worker)。

    守护进程禁止再 fork 子进程, 此时不能使用 ProcessPoolExecutor,
    否则会抛 "daemonic processes are not allowed to have children"。
    """
    try:
        return bool(mp.current_process().daemon)
    except Exception:  # noqa: BLE001
        return False

# 预计算的全部优化方法
BACKTEST_METHODS = [
    "quadrant_inner_sharpe_outer_rp",
    "all_risk_parity",
    "all_max_sharpe",
    "sharpe_sq_risk_budget",
]

# 与前端 web/lib/api.ts METHOD_LABELS 对齐, 供进度展示。
METHOD_LABELS_CN = {
    "quadrant_inner_sharpe_outer_rp": "象限内最大化·象限间风险平价",
    "all_risk_parity": "全体风险平价",
    "all_max_sharpe": "全体最大化夏普",
    "sharpe_sq_risk_budget": "按优化指标的平方分配风险",
}

# 回测 6 步: 1=加载行情/参数, 2-5=四种方法, 6=写入结果。
TASK_TOTAL_STEPS = 4 * 100 + 2


def _step_label(method: str, idx: int) -> str:
    """idx 为方法在 BACKTEST_METHODS 中的 0-based 下标, 步骤号=idx+2。"""
    return f"步骤 {idx + 2}/6：回测 {METHOD_LABELS_CN.get(method, method)}"


def _backtest_metrics(result: BacktestResult, risk_free: float, trading_days: int) -> dict:
    """单进程和多进程用同一建仓前净值核算策略、买入持有及对照。"""
    bench = result.nav["benchmark_nav"]
    portfolio = compute_metrics(result.nav["nav"], bench, risk_free, trading_days, initial_nav=1.0)
    portfolio["buy_hold_metrics"] = compute_metrics(
        result.buy_hold_nav, None, risk_free, trading_days, initial_nav=1.0,
    )
    daily_weights = getattr(result, "daily_weights", None)
    daily_returns = getattr(result, "daily_returns", None)
    daily_costs = getattr(result, "daily_costs", None)
    if (
        daily_weights is not None and not daily_weights.empty
        and daily_returns is not None and not daily_returns.empty
    ):
        portfolio["stress_windows"] = compute_stress_windows(
            daily_weights, daily_returns, result.nav["nav"], daily_costs,
        )
    else:
        portfolio["stress_windows"] = None
    return {
        "portfolio": portfolio,
        "benchmark": compute_metrics(bench, None, risk_free, trading_days, initial_nav=1.0),
    }


def _compute_method_job(args) -> tuple[str, tuple[BacktestResult, dict], float]:
    (
        method,
        prices,
        bench,
        quadrant_assets,
        ratio,
        lookback_days,
        min_window,
        max_weight,
        rebalance_band,
        risk_free_rate,
        fee_rate,
        slippage_rate,
        stamp_duty_rate,
        trading_days,
        start_date,
    ) = args
    t0 = time.perf_counter()
    result = run_backtest(
        prices=prices,
        benchmark=bench,
        quadrant_assets=quadrant_assets,
        method=method,
        ratio=ratio,
        lookback=lookback_days,
        min_window=min_window,
        max_weight=max_weight,
        rebalance_band=rebalance_band,
        risk_free=risk_free_rate,
        fee_rate=fee_rate,
        slippage_rate=slippage_rate,
        stamp_duty_rate=stamp_duty_rate,
        trading_days=trading_days,
        user_start=start_date,
    )
    metrics = _backtest_metrics(result, risk_free_rate, trading_days)
    return method, (result, metrics), time.perf_counter() - t0

# 候选基准注册表: legs = [(权重, symbol, source), ...]; 多腿为按日再平衡的组合基准
# kind: price_return(价格指数,不含派息) / total_return(总收益,含派息/票息再投资) / mixed(混合口径)
# 个股资产源：默认抓 bfq/hfq 两口径，回测主口径用 hfq。
STOCK_SOURCES = frozenset({"stock_sina", "stock_tx"})


BENCHMARKS: dict[str, dict] = {
    "000300": {"name": "沪深300", "kind": "price_return", "legs": [(1.0, "000300", "cn_index_em")],
               "note": "价格指数,不含派息; 与含红利再投资(后复权)的组合对比时, 超额/IR 会被高估约指数股息率。"},
    "000510": {"name": "中证A500", "kind": "price_return", "legs": [(1.0, "000510", "cn_index_em")],
               "note": "价格指数,不含派息(同沪深300)。"},
    "000905": {"name": "中证500", "kind": "price_return", "legs": [(1.0, "000905", "cn_index_em")],
               "note": "价格指数,不含派息(同沪深300)。"},
    "HSI": {"name": "恒生指数", "kind": "price_return", "legs": [(1.0, "HSI", "hk_index_em")],
            "note": "价格指数,不含派息。"},
    "bond6040": {
        "name": "60/40经典股债", "kind": "mixed",
        "legs": [(0.6, "10Y", "bond_csi_treasury"), (0.4, "000300", "cn_index_em")],
        "note": "60% 中债国债财富指数(总收益,含票息再投资) + 40% 沪深300(价格指数,不含派息); 混合口径。",
    },
    "sp500_etf": {
        "name": "标普500ETF", "kind": "total_return",
        "legs": [(1.0, "513500", "etf_em")],
        "note": "人民币计价 QDII（博时513500），后复权含分红拆分，可与组合人民币收益直接比较；含汇率波动与场内折溢价噪声。",
    },
    "ndx100_etf": {
        "name": "纳斯达克100ETF", "kind": "total_return",
        "legs": [(1.0, "513100", "etf_em")],
        "note": "人民币计价 QDII（国泰513100，跟踪纳斯达克100），后复权；含汇率波动与场内折溢价噪声。",
    },
    "n225_etf": {
        "name": "日经225ETF", "kind": "total_return",
        "legs": [(1.0, "513520", "etf_em")],
        "note": "人民币计价 QDII（华夏513520），后复权；2019-06-25 上市，早于该日的回测不显示此基准；含汇率波动与场内折溢价噪声。",
    },
}
DEFAULT_BENCHMARK_KEY = "bond6040"


def asset_key(symbol: str, source: str) -> str:
    return f"{symbol}@{source}"


def _r4(x):
    """数值统一 round4 口径, 与迁移 39 回填(PG numeric round, half-away-from-zero)一致,
    避免假阳性 stale。注意 Python 内建 round 是银行家舍入且受浮点表示影响:
    round(0.00015, 4)=0.0001 而 PG round(0.00015::numeric,4)=0.0002。"""
    if x is None:
        return None
    d = Decimal(str(float(x))).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    return float(d)


def _r6(x):
    """费率字段按 DB numeric(6 位小数)口径归一，避免 0.00015 被误舍入为 0.0002。"""
    if x is None:
        return None
    d = Decimal(str(float(x))).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    return float(d)


def canonical_params(pdef) -> dict:
    """规范化回测参数快照, 用于对比 last_run_params 判定 stale。"""
    return {
        "method": pdef.method,
        "ratio": pdef.ratio,
        "lookback_days": int(pdef.lookback_days) if pdef.lookback_days is not None else None,
        "start_date": pdef.start_date.isoformat() if pdef.start_date else None,
        "benchmark_key": _resolve_benchmark_key(pdef.benchmark_key),
        "max_weight": _r4(pdef.max_weight),
        "rebalance_band": _r4(pdef.rebalance_band),
        "risk_free_rate": _r4(pdef.risk_free_rate),
        "fee_rate": _r6(pdef.fee_rate),
        "slippage_rate": _r6(pdef.slippage_rate),
        "stamp_duty_rate": _r6(pdef.stamp_duty_rate),
        "assets": sorted([a["symbol"], a["source"], a["quadrant"]] for a in pdef.assets),
    }


def is_params_stale(current: dict, snapshot) -> bool:
    """snapshot 为 None/空(从未回测或历史数据)视为 stale。

    兼容迁移 39 回填快照的 assets 排序: PG ORDER BY 受 collation 影响
    ('0-10Y' 与 '000688' 次序不同于 Python 码点排序), 快照侧重排后比较。"""
    if not snapshot:
        return True
    snap = dict(snapshot)
    if isinstance(snap.get("assets"), list):
        snap["assets"] = sorted(snap["assets"])
    return current != snap


def _unique_asset_pairs(assets: list[dict]) -> list[tuple[str, str]]:
    """去重后的 (symbol, source) 列表, 保持首次出现顺序。"""
    seen: set[tuple[str, str]] = set()
    pairs: list[tuple[str, str]] = []
    for a in assets:
        t = (a["symbol"], a["source"])
        if t not in seen:
            seen.add(t)
            pairs.append(t)
    return pairs


def _asset_quadrants(assets: list[dict]) -> dict[str, list[str]]:
    """资产 key → 所属象限列表(可多个)。"""
    out: dict[str, list[str]] = {}
    for a in assets:
        k = asset_key(a["symbol"], a["source"])
        q = a["quadrant"]
        if q not in out.get(k, []):
            out.setdefault(k, []).append(q)
    return out


# ---------------------------------------------------------------------
# 资产清单
# ---------------------------------------------------------------------
def _stale_frontier(conn: psycopg.Connection) -> Optional[date]:
    """平台行情「最新清洗日」: 非删除且在售资产中最大的 last_clean_date。

    用于判断品种是否「未更新到最新日期」——某资产 last_clean_date < 该前沿日
    (或为 NULL), 即落后于平台已推进到的最新交易日。以在售资产自身最大值作前沿,
    避免依赖交易日历/收盘确认, 且自然覆盖「07-09 断更」这类明显落后。
    """
    with conn.cursor() as cur:
        cur.execute(
            """SELECT MAX(st.last_clean_date)
               FROM bp_asset_data_status st
               JOIN bp_index_config c ON c.symbol = st.symbol AND c.source = st.source
               WHERE c.is_deleted = 0 AND c.is_selectable = TRUE"""
        )
        row = cur.fetchone()
        return row[0] if row else None


# 落后多少个「交易日」才算滞后。1 个交易日(即 T-1)属正常增量节奏, 不算滞后。
LAG_TRADING_DAYS_THRESHOLD = 2

# 单个资产相对平台最新清洗日(前沿)的落后交易日数, 以 A 股交易日历为准。
# last_clean_date 为 NULL(从未落过清洗数据)时返回 NULL —— 前端据此不显示滞后徽章。
_LAG_DAYS_SQL = """
    (SELECT COUNT(*)::int
       FROM bp_trading_calendar tc
      WHERE tc.market = 'CN' AND tc.is_trading
        AND tc.cal_date > {last_clean} AND tc.cal_date <= {frontier})
"""


def _lag_expr(frontier: Optional[date], last_clean_col: str) -> tuple[str, list]:
    """构造「落后交易日数」的 SQL 片段。

    frontier 为 NULL(平台没有任何清洗数据)时无参照系, 直接返回 NULL 常量。
    """
    if frontier is None:
        return "NULL::int", []
    sql = _LAG_DAYS_SQL.format(last_clean=last_clean_col, frontier="%s")
    return f"CASE WHEN {last_clean_col} IS NULL THEN NULL ELSE {sql} END", [frontier]


def list_assets(conn: psycopg.Connection) -> list[dict]:
    frontier = _stale_frontier(conn)
    lag_sql, lag_params = _lag_expr(frontier, "st.last_clean_date")
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT c.symbol, c.source, c.category, c.name, s.asset_class,
                   s.vendor, c.extra_params->>'adjust' AS adjust,
                   COALESCE(s.logical_source, c.source) AS logical_source,
                   st.last_clean_date,
                   c.currency,
                   {lag_sql} AS lag_trading_days,
                   st.first_clean_date
            FROM bp_index_config c
            JOIN bp_data_source s ON s.code = c.source
            LEFT JOIN bp_asset_data_status st
              ON st.symbol = c.symbol AND st.source = c.source
            WHERE c.is_deleted = 0 AND c.is_selectable = TRUE
            ORDER BY s.asset_class, c.symbol
            """,
            lag_params,
        )
        return [
            {
                "symbol": r[0], "source": r[1], "category": r[2], "name": r[3],
                "asset_class": r[4], "vendor": r[5], "adjust": r[6],
                "logical_source": r[7],
                "last_clean_date": r[8],
                "currency": r[9],
                "is_stale": (
                    frontier is not None
                    and (r[8] is None or r[8] < frontier)
                ),
                "lag_trading_days": r[10],
                # 与 list_admin_assets 同门槛: 永不产出行(NULL)不算滞后。/
                # builder 的资产池只含在售资产, 软删除/停用的本就不在此列表。
                "is_lagging": bool(r[10] is not None and r[10] >= LAG_TRADING_DAYS_THRESHOLD),
                # 50: 最早清洗日 —— builder 展示「起始日 - 截止日」区间用。
                # 只在 with_count 分支刷新, 故老行可能为 NULL(展示层降级为只显示截止日)。
                "first_clean_date": r[11],
            }
            for r in cur.fetchall()
        ]


# ---------------------------------------------------------------------
# 价格面板
# ---------------------------------------------------------------------
def _primary_adjusts(
    conn: psycopg.Connection, pairs: list[tuple[str, str]]
) -> dict[tuple[str, str], str]:
    """每个资产的回测主口径（bp_index_config.adjust）；缺失时回退 bfq。

    清洗表按 (symbol, source, adjust) 存多口径历史行；读取必须只取主口径，
    否则同一交易日会出现 bfq/hfq 两行 → Series 重复索引 → 回测 reindex 崩溃。
    """
    if not pairs:
        return {}
    symbols = [symbol for symbol, _ in pairs]
    sources = [source for _, source in pairs]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT c.symbol, c.source, COALESCE(c.adjust, 'bfq')"
            " FROM bp_index_config c"
            " WHERE c.is_deleted = 0 AND (c.symbol, c.source) IN"
            "       (SELECT s, src FROM unnest(%s::text[], %s::text[]) AS t(s, src))",
            (symbols, sources),
        )
        return {(row[0], row[1]): row[2] for row in cur.fetchall()}


def _load_series(
    conn: psycopg.Connection, symbol: str, source: str, adjust: str
) -> pd.Series:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, close, fill_flag FROM bp_quote_clean "
            "WHERE symbol = %s AND source = %s AND adjust = %s ORDER BY trade_date",
            (symbol, source, adjust),
        )
        rows = cur.fetchall()
    if not rows:
        return pd.Series(dtype="float64")
    idx = [r[0] for r in rows]
    # fill_flag='interp' 行(线性插值, 用了未来右锚)的 close 置 NaN, 防止未来函数泄漏到回测;
    # 回测引擎随后 ffill(左锚)使缺口日收益=0、复牌日收益=真实缺口收益, 均无未来依赖。
    vals = [float(r[1]) if r[2] != "interp" else float("nan") for r in rows]
    return pd.Series(vals, index=idx, name=asset_key(symbol, source))


def _compose_benchmark_series(
    legs: list[tuple[float, str, str]],
    loader,  # callable(symbol, source) -> pd.Series(close)
) -> pd.Series:
    """多腿按日再平衡合成基准净值(起点=1.0)。任一腿无数据返回空序列。"""
    series: list[tuple[float, pd.Series]] = []
    for w, sym, src in legs:
        s = loader(sym, src)
        if s.empty:
            return pd.Series(dtype=float)
        series.append((w, s))
    idx = series[0][1].index
    for _, s in series[1:]:
        idx = idx.intersection(s.index)
    total = pd.Series(0.0, index=idx)
    for w, s in series:
        # ffill(左锚): interp 行的 NaN 由前值填充 → 缺口日收益=0、复牌日收益=真实缺口收益,
        # 与回测引擎对基准的 ffill 口径一致; 不用 bfill 以免引入右锚(未来)。
        total = total.add(s.reindex(idx).ffill().pct_change().fillna(0.0) * w, fill_value=0.0)
    total.iloc[0] = 0.0
    return (1.0 + total).cumprod()


# 统一 ETL 资产（managed_by='bp_etl'）：清洗改为**按需惰性**，避免一次性清洗 9,430 只
# 全历史（约 1,300 万行）拖垮数据库；回测/构建器首次用到某只时才清洗该只。
_ETL_CLEAN_SOURCES = frozenset({"etl_a_stock", "etl_hk_stock", "etl_etf"})
_ETL_CALENDAR_CACHE: object | None = None


class _DbTradingCalendar:
    """DB 版 A 股交易日历（避免回测热路径走 akshare 新浪接口；后者在限流时会挂起）。"""

    def __init__(self, conn: psycopg.Connection) -> None:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT cal_date FROM bp_trading_calendar"
                " WHERE market='CN' AND is_trading ORDER BY cal_date"
            )
            self._dates = [row[0] for row in cur.fetchall()]
        self._set = set(self._dates)

    @property
    def dates(self) -> list:
        return self._dates

    def is_trading_day(self, d) -> bool:
        return d in self._set

    def trading_days_between(self, start, end) -> list:
        return [d for d in self._dates if start <= d <= end]

    def latest_trading_day_on_or_before(self, d):
        for candidate in reversed(self._dates):
            if candidate <= d:
                return candidate
        return None


def _etl_calendar(conn: psycopg.Connection) -> object:
    global _ETL_CALENDAR_CACHE
    if _ETL_CALENDAR_CACHE is None:
        _ETL_CALENDAR_CACHE = _DbTradingCalendar(conn)
    return _ETL_CALENDAR_CACHE


def _ensure_etl_clean(conn: psycopg.Connection, symbol: str, source: str) -> None:
    """ETL 资产按需清洗：清洗表缺失/落后于原始表时，用既有清洗口径补该只。"""
    if source not in _ETL_CLEAN_SOURCES:
        return
    with conn.cursor() as cur:
        cur.execute(
            "SELECT COALESCE(adjust, 'hfq') FROM bp_index_config"
            " WHERE symbol=%s AND source=%s AND is_deleted=0",
            (symbol, source),
        )
        row = cur.fetchone()
        if not row:
            return
        adjust = row[0]
        raw_sql, raw_extra = _raw_scan_sql(source, with_count=False)
        cur.execute(raw_sql, (symbol, *raw_extra))
        raw_max = cur.fetchone()[0]
        cur.execute(
            "SELECT MAX(trade_date) FROM bp_quote_clean WHERE symbol=%s AND source=%s",
            (symbol, source),
        )
        clean_max = cur.fetchone()[0]
    if raw_max is None:
        return
    if clean_max is not None and clean_max >= raw_max:
        return
    from bp_api.quant import cleaning

    cleaning.clean_one(conn, symbol, source, _etl_calendar(conn), adjust)  # type: ignore[arg-type]
    conn.commit()


def load_price_panel(
    conn: psycopg.Connection,
    pairs: list[tuple[str, str]],
    *,
    allow_clean: bool = True,
) -> pd.DataFrame:
    """构建宽表价格面板(列=symbol@source), 截断到"全体成分最近完整日"。

    取各成分 last_valid_index 的最小值作为面板末端 → 不存在尾部缺口,
    nav 物理上止于"所有成分都有数据的那一天"。某成分滞后则整组回退到该成分的最近完整日
    (T-N 回退); 不再用脏数据(fillna 0)延伸, 也不因滞后直接 raise。

    ``allow_clean=False`` 时不执行 ETL 资产按需清洗（``_ensure_etl_clean`` 会写
    bp_quote_clean 并 commit），供只读/审计/干跑路径使用。
    """
    adjusts = _primary_adjusts(conn, pairs)
    series = {}
    for symbol, source in pairs:
        if allow_clean and source in _ETL_CLEAN_SOURCES:
            try:
                _ensure_etl_clean(conn, symbol, source)
            except Exception:  # noqa: BLE001 - 清洗失败按原有「无数据」错误处理
                logger.warning("ETL 资产按需清洗失败 %s@%s", symbol, source, exc_info=True)
        s = _load_series(conn, symbol, source, adjusts.get((symbol, source), "bfq"))
        if s.empty:
            raise ValueError(f"{asset_key(symbol, source)} 无清洗行情数据, 请先运行 ingest/clean")
        series[asset_key(symbol, source)] = s

    panel = pd.DataFrame(series).sort_index()
    last_valids = {k: panel[k].last_valid_index() for k in panel.columns}
    end = min(last_valids.values())
    panel = panel.loc[:end]  # 截断尾部缺口: nav 止于全体最近完整日

    # 停更告警(仅日志, 不 raise: 截断已消除 NaN, 组合按 min 完整日回退是预期行为)
    freshest = max(last_valids.values())
    for k, lv in last_valids.items():
        gap_days = (freshest - lv).days if freshest and lv else 0
        if gap_days > STALE_TOLERANCE_DAYS * 2:
            logger.warning("资产 %s 疑似停更(最后 %s, 最新 %s, 差 %d 天)", k, lv, freshest, gap_days)
    return panel


# ---------------------------------------------------------------------
# 组合定义
# ---------------------------------------------------------------------
@dataclass
class PortfolioDef:
    portfolio_id: int
    name: str
    description: str
    method: str
    ratio: str
    lookback_days: int
    start_date: date
    benchmark_key: str
    max_weight: Optional[float]
    rebalance_band: float
    is_demo: bool
    owner_user_id: Optional[int]
    risk_free_rate: float
    fee_rate: float
    slippage_rate: float
    stamp_duty_rate: float
    result_version: int
    data_as_of_date: Optional[date]
    assets: list[dict]  # {symbol, source, quadrant, display_name}
    # 39: 最后一次成功回测时的参数快照(canonical_params 输出), None/空=从未回测
    last_run_params: Optional[dict] = None


def _read_def(conn: psycopg.Connection, pid: int) -> PortfolioDef:
    with conn.cursor() as cur:
        cur.execute(
            """SELECT portfolio_id, name, description, method, ratio, lookback_days, start_date,
                      benchmark_key, max_weight, rebalance_band, is_demo,
                      owner_user_id, risk_free_rate, fee_rate, slippage_rate, stamp_duty_rate,
                      result_version, data_as_of_date, last_run_params
               FROM bp_portfolio WHERE portfolio_id = %s""",
            (pid,),
        )
        r = cur.fetchone()
        if not r:
            raise KeyError(f"组合不存在: {pid}")
        cur.execute(
            "SELECT symbol, source, quadrant, display_name FROM bp_portfolio_asset "
            "WHERE portfolio_id = %s ORDER BY sort_order",
            (pid,),
        )
        assets = [
            {"symbol": a[0], "source": a[1], "quadrant": a[2], "display_name": a[3]}
            for a in cur.fetchall()
        ]
    return PortfolioDef(
        portfolio_id=r[0], name=r[1], description=r[2] or "组合描述",
        method=r[3], ratio=r[4], lookback_days=r[5],
        start_date=r[6], benchmark_key=r[7],
        max_weight=float(r[8]) if r[8] is not None else None,
        rebalance_band=float(r[9]), is_demo=r[10],
        owner_user_id=r[11],
        risk_free_rate=(
            float(r[12]) if r[12] is not None else get_default_risk_free_rate(conn)
        ),
        fee_rate=float(r[13] or 0),
        slippage_rate=float(r[14] or 0),
        stamp_duty_rate=float(r[15] or 0),
        result_version=int(r[16] or 1),
        data_as_of_date=r[17],
        assets=assets,
        last_run_params=r[18] or None,
    )


def read_def(conn: psycopg.Connection, pid: int) -> PortfolioDef:
    """_read_def 公共别名(编辑免重算流程使用)。"""
    return _read_def(conn, pid)


def _resolve_benchmark_key(key: str) -> str:
    return key if key in BENCHMARKS else DEFAULT_BENCHMARK_KEY


def _insert_portfolio_assets(
    cur: psycopg.Cursor, pid: int, assets: list
) -> None:
    for i, a in enumerate(assets):
        cur.execute(
            """INSERT INTO bp_portfolio_asset
                 (portfolio_id, symbol, source, quadrant, display_name, sort_order)
               VALUES (%s,%s,%s,%s,%s,%s)""",
            (pid, a.symbol, a.source, a.quadrant, a.display_name, i),
        )


def count_unique_assets(assets: list) -> int:
    return len(_unique_asset_pairs([{"symbol": a.symbol, "source": a.source} for a in assets]))


def create_portfolio(conn: psycopg.Connection, data: CreatePortfolioIn, owner_user_id: Optional[int] = None) -> int:
    bkey = _resolve_benchmark_key(data.benchmark_key)
    rf = (
        data.risk_free_rate
        if data.risk_free_rate is not None
        else get_default_risk_free_rate(conn)
    )
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO bp_portfolio
                 (name, description, method, ratio, lookback_days, start_date,
                  benchmark_key, max_weight, rebalance_band, risk_free_rate,
                  fee_rate, slippage_rate, stamp_duty_rate, owner_user_id, created_by, updated_by, status)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'running')
               RETURNING portfolio_id""",
            (data.name, data.description, data.method, data.ratio, data.lookback_days, data.start_date,
             bkey, data.max_weight, data.rebalance_band, rf,
             data.fee_rate, data.slippage_rate, data.stamp_duty_rate, owner_user_id, owner_user_id, owner_user_id),
        )
        pid = cur.fetchone()[0]
        _insert_portfolio_assets(cur, pid, data.assets)
    return pid


def update_portfolio(
    conn: psycopg.Connection, pid: int, data: UpdatePortfolioIn, updater_user_id: Optional[int] = None
) -> None:
    bkey = _resolve_benchmark_key(data.benchmark_key)
    rf = (
        data.risk_free_rate
        if data.risk_free_rate is not None
        else get_default_risk_free_rate(conn)
    )
    with conn.cursor() as cur:
        cur.execute(
            """UPDATE bp_portfolio SET
                 name=%s, description=%s, method=%s, ratio=%s, lookback_days=%s, start_date=%s,
                 benchmark_key=%s, max_weight=%s, rebalance_band=%s,
                 risk_free_rate=%s, fee_rate=%s, slippage_rate=%s, stamp_duty_rate=%s,
                 updated_by=COALESCE(%s, updated_by),
                 status='running', error=NULL, updated_at=now()
               WHERE portfolio_id=%s""",
            (data.name, data.description, data.method, data.ratio, data.lookback_days, data.start_date,
             bkey, data.max_weight, data.rebalance_band,
             rf, data.fee_rate, data.slippage_rate, data.stamp_duty_rate,
             updater_user_id, pid),
        )
        if cur.rowcount == 0:
            raise KeyError(f"组合不存在: {pid}")
        cur.execute("DELETE FROM bp_portfolio_asset WHERE portfolio_id = %s", (pid,))
        _insert_portfolio_assets(cur, pid, data.assets)


META_ONLY_FIELDS = {"name", "description"}


def diff_payload(pdef, payload) -> set[str]:
    """对比当前定义与提交 payload, 返回变化字段名集合(含 name/description/assets)。

    数值字段走 _r4 归一后比较(与 canonical_params 同口径),
    浮点 epsilon(前端 toFixed 产物如 0.07000000000000001)不产生假阳性。"""
    new = {
        "method": payload.method,
        "ratio": payload.ratio,
        "lookback_days": int(payload.lookback_days) if payload.lookback_days is not None else None,
        "start_date": payload.start_date.isoformat() if payload.start_date else None,
        "benchmark_key": _resolve_benchmark_key(payload.benchmark_key),
        "max_weight": _r4(payload.max_weight),
        "rebalance_band": _r4(payload.rebalance_band),
        "risk_free_rate": _r4(
            payload.risk_free_rate
            if payload.risk_free_rate is not None
            else pdef.risk_free_rate
        ),
        "fee_rate": _r6(payload.fee_rate),
        "slippage_rate": _r6(payload.slippage_rate),
        "stamp_duty_rate": _r6(payload.stamp_duty_rate),
        "assets": sorted([a.symbol, a.source, a.quadrant] for a in payload.assets),
    }
    current = canonical_params(pdef)
    changed = {k for k in new if current[k] != new[k]}
    if payload.name != (pdef.name or ""):
        changed.add("name")
    if (payload.description or "") != (pdef.description or ""):
        changed.add("description")
    return changed


def update_portfolio_def_only(
    conn: psycopg.Connection, pid: int, payload, updater_user_id: Optional[int] = None,
) -> None:
    """只更新组合定义与资产, 不改 status、不触发回测。列集与 update_portfolio 对齐
    (updated_by 同 COALESCE 审计口径, user_id 缺省时保留原值)。"""
    rf = (
        payload.risk_free_rate
        if payload.risk_free_rate is not None
        else get_default_risk_free_rate(conn)
    )
    with conn.cursor() as cur:
        cur.execute(
            """UPDATE bp_portfolio
               SET name=%s, description=%s, method=%s, ratio=%s, lookback_days=%s,
                   start_date=%s, benchmark_key=%s, max_weight=%s, rebalance_band=%s,
                   risk_free_rate=%s, fee_rate=%s, slippage_rate=%s, stamp_duty_rate=%s,
                   updated_by=COALESCE(%s, updated_by), updated_at=now()
               WHERE portfolio_id=%s""",
            (payload.name, payload.description, payload.method, payload.ratio,
             payload.lookback_days, payload.start_date,
             _resolve_benchmark_key(payload.benchmark_key),
             payload.max_weight, payload.rebalance_band, rf,
             payload.fee_rate, payload.slippage_rate, payload.stamp_duty_rate,
             updater_user_id, pid),
        )
        cur.execute("DELETE FROM bp_portfolio_asset WHERE portfolio_id=%s", (pid,))
        _insert_portfolio_assets(cur, pid, payload.assets)


def is_portfolio_stale(conn: psycopg.Connection, pid: int) -> bool:
    pdef = _read_def(conn, pid)
    return is_params_stale(canonical_params(pdef), pdef.last_run_params)


def list_recomputable_portfolio_ids(conn: psycopg.Connection) -> list[int]:
    """非 running 且有资产的组合(含 demo), 按 id 升序。供 recompute-all 强制重算。"""
    with conn.cursor() as cur:
        cur.execute(
            """SELECT p.portfolio_id FROM bp_portfolio p
               WHERE p.status <> 'running'
                 AND EXISTS (SELECT 1 FROM bp_portfolio_asset a
                             WHERE a.portfolio_id = p.portfolio_id)
               ORDER BY p.portfolio_id"""
        )
        return [r[0] for r in cur.fetchall()]


def list_portfolios(conn: psycopg.Connection, user_id: Optional[int] = None, is_admin: bool = False) -> list[dict]:
    # demo 按全局 display_order 排序(管理员调整, 访客/用户均生效);
    # 自建组合按当前用户 bp_user_portfolio_order 排序, 未排序的按 portfolio_id 降序兜底。
    order_clause = (
        "ORDER BY p.is_demo DESC, "
        "CASE WHEN p.is_demo THEN p.display_order ELSE NULL END ASC NULLS LAST, "
        "COALESCE(o.display_order, 2147483647) ASC, p.portfolio_id DESC"
    )
    # params_stale 判定所需列: canonical_params 的全部键 + last_run_params 快照。
    # 资产三元组用聚合子查询一次取齐(与迁移 39 回填口径一致), 避免 N+1。
    cols = (
        "p.portfolio_id, p.name, p.method, p.ratio, p.start_date, "
        "p.effective_start_date, p.is_demo, p.status, p.owner_user_id, "
        "p.lookback_days, p.benchmark_key, p.max_weight, p.rebalance_band, "
        "p.risk_free_rate, p.fee_rate, p.slippage_rate, p.stamp_duty_rate, "
        "p.last_run_params, "
        "(SELECT coalesce(jsonb_agg(jsonb_build_array(a.symbol, a.source, a.quadrant) "
        "ORDER BY a.symbol, a.source, a.quadrant), '[]'::jsonb) "
        "FROM bp_portfolio_asset a WHERE a.portfolio_id = p.portfolio_id) AS assets"
    )
    with conn.cursor() as cur:
        if is_admin:
            cur.execute(
                f"""SELECT {cols}
                    FROM bp_portfolio p
                    LEFT JOIN bp_user_portfolio_order o
                      ON o.portfolio_id = p.portfolio_id AND o.user_id = %s
                    {order_clause}""",
                (user_id,),
            )
        elif user_id is not None:
            cur.execute(
                f"""SELECT {cols}
                    FROM bp_portfolio p
                    LEFT JOIN bp_user_portfolio_order o
                      ON o.portfolio_id = p.portfolio_id AND o.user_id = %s
                    WHERE p.is_demo = TRUE OR p.owner_user_id = %s
                    {order_clause}""",
                (user_id, user_id),
            )
        else:
            # 匿名: 仅 demo, 无个人排序表, 资产子查询直接锚定主表 portfolio_id
            cur.execute(
                """SELECT portfolio_id, name, method, ratio, start_date,
                          effective_start_date, is_demo, status, owner_user_id,
                          lookback_days, benchmark_key, max_weight, rebalance_band,
                          risk_free_rate, fee_rate, slippage_rate, stamp_duty_rate,
                          last_run_params,
                          (SELECT coalesce(jsonb_agg(jsonb_build_array(a.symbol, a.source, a.quadrant)
                                                    ORDER BY a.symbol, a.source, a.quadrant), '[]'::jsonb)
                           FROM bp_portfolio_asset a
                           WHERE a.portfolio_id = bp_portfolio.portfolio_id) AS assets
                   FROM bp_portfolio
                   WHERE is_demo = TRUE
                   ORDER BY display_order NULLS LAST, portfolio_id DESC"""
            )
        out = []
        for r in cur.fetchall():
            # 与 canonical_params 键集完全同构地组装后复用同一函数, 保证 stale 判定口径一致。
            # assets 聚合子查询输出三元组数组, 转 dict 以对齐 pdef.assets 形态。
            current_canonical = canonical_params(SimpleNamespace(
                method=r[2], ratio=r[3], lookback_days=r[9],
                start_date=r[4], benchmark_key=r[10],
                max_weight=r[11], rebalance_band=r[12],
                risk_free_rate=r[13], fee_rate=r[14],
                slippage_rate=r[15], stamp_duty_rate=r[16],
                assets=[{"symbol": t[0], "source": t[1], "quadrant": t[2]}
                        for t in (r[18] or [])],
            ))
            out.append({
                "portfolio_id": r[0], "name": r[1], "method": r[2], "ratio": r[3],
                "start_date": r[4], "effective_start_date": r[5], "is_demo": r[6],
                "status": r[7], "owner_user_id": r[8],
                "params_stale": is_params_stale(current_canonical, r[17]),
            })
        return out


def filter_demo_ids(conn: psycopg.Connection, ids: list[int]) -> list[int]:
    """从给定 id 中挑出示例组合(demo)的 id —— 权限校验用(非管理员不得排 demo)。"""
    if not ids:
        return []
    with conn.cursor() as cur:
        cur.execute(
            "SELECT portfolio_id FROM bp_portfolio WHERE is_demo = TRUE AND portfolio_id = ANY(%s)",
            (ids,),
        )
        return [r[0] for r in cur.fetchall()]


def reorder_portfolios(
    conn: psycopg.Connection,
    user_id: int,
    ordered_ids: list[int],
    is_admin: bool = False,
) -> dict:
    """保存组合下拉顺序, 分两类:
    - 示例组合(demo): **只有管理员**能调整, 且调整的是**全局展示顺序**(写入
      bp_portfolio.display_order, 对匿名访客/所有用户生效); 非管理员传来的 demo id
      一律忽略(并原样回报在 skipped 里, 不再假装成功)。
    - 自建组合: 只有 owner 是自己且非 demo 的组合可排, 写入 bp_user_portfolio_order
      (仅其可见的自建组合生效)。别人的组合同属 skipped —— 越权与不存在同样处理,
      不泄露「该 id 存在但不属于你」。

    返回 {"demo_applied": [...], "own_applied": [...], "skipped": [...]} 供调用方
    如实反馈, 避免前端「拖了没生效却提示保存成功」。
    """
    if user_id is None:
        raise ValueError("缺少用户")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT portfolio_id, is_demo, owner_user_id FROM bp_portfolio WHERE portfolio_id = ANY(%s)",
            (ordered_ids,),
        )
        rows = {(r[0], r[1], r[2]) for r in cur.fetchall()}
        # 自建组合(含 admin 自有非 demo): 写当前用户个人顺序
        own_ids = [
            pid for pid in ordered_ids
            if any(r[0] == pid and not r[1] and r[2] == user_id for r in rows)
        ]
        demo_ids: list[int] = []
        if is_admin:
            # 管理员额外可写全局 demo 顺序(对访客/所有用户生效)
            demo_ids = [
                pid for pid in ordered_ids
                if any(r[0] == pid and r[1] for r in rows)
            ]
            # 全局顺序必须是**全量**的: 旧实现只对 payload 里出现的 demo 从 0 重新编号,
            # 未出现的 demo 保留旧 display_order, 于是新旧编号交错, 顺序变得不可预测。
            # 这里把未列出的 demo 按其现有相对次序追加到末尾, 保证任一 payload 都得到
            # 一个确定的全局排列。
            ordered_set = set(demo_ids)
            cur.execute(
                """SELECT portfolio_id FROM bp_portfolio
                   WHERE is_demo = TRUE AND NOT (portfolio_id = ANY(%s))
                   ORDER BY display_order ASC NULLS LAST, portfolio_id ASC""",
                (demo_ids,),
            )
            demo_ids = demo_ids + [r[0] for r in cur.fetchall() if r[0] not in ordered_set]
            for order, pid in enumerate(demo_ids):
                cur.execute(
                    "UPDATE bp_portfolio SET display_order=%s, updated_at=now() WHERE portfolio_id=%s AND is_demo=TRUE",
                    (order, pid),
                )
        for order, pid in enumerate(own_ids):
            cur.execute(
                """INSERT INTO bp_user_portfolio_order (user_id, portfolio_id, display_order)
                   VALUES (%s, %s, %s)
                   ON CONFLICT (user_id, portfolio_id)
                   DO UPDATE SET display_order = EXCLUDED.display_order, updated_at = now()""",
                (user_id, pid, order),
            )
    applied = set(own_ids) | set(demo_ids)
    return {
        "demo_applied": demo_ids if is_admin else [],
        "own_applied": own_ids,
        "skipped": [pid for pid in ordered_ids if pid not in applied],
    }


# ---------------------------------------------------------------------
# 回测编排
# ---------------------------------------------------------------------
def run_and_save(
    conn: psycopg.Connection,
    pid: int,
    settings: ApiSettings,
    task_id: Optional[str] = None,
    default_risk_free: Optional[float] = None,
) -> None:
    """对已存在的组合执行回测并落库; 预计算全部 4 种方法; 失败则置 status=error。"""
    pdef = _read_def(conn, pid)
    if pdef.risk_free_rate is None:
        pdef.risk_free_rate = (
            default_risk_free
            if default_risk_free is not None
            else get_default_risk_free_rate(conn)
        )
    try:
        task_total = TASK_TOTAL_STEPS
        tasking.update_progress(conn, task_id, 1, task_total, "步骤 1/6：加载行情数据与组合参数")
        conn.commit()

        def progress(done: int, total: int, msg: str) -> None:
            tasking.update_progress(conn, task_id, min(done, total), total, msg)
            conn.commit()

        computed, prices = _compute(conn, pdef, settings, progress)  # {method: (result, metrics)}, 价格面板
        tasking.update_progress(conn, task_id, task_total - 1, task_total, "步骤 6/6：写入回测结果与绩效归因")

        default_method = pdef.method if pdef.method in computed else next(iter(computed))
        eff = computed[default_method][0].effective_start
        # 50: 成分覆盖判定(「回测开始日是否覆盖该标的」)。与 method 无关 —— 四种方法共用
        # 同一价格面板与同一 effective_start, 故只算一次、只落一行/成分。
        coverage = _compute_coverage(pdef, prices, settings, eff)
        # 预计算候选基准净值(method 无关, 用默认方法的 nav 日期)
        dates = list(computed[default_method][0].nav.index)
        bench_navs = _compute_benchmark_navs(
            conn, dates, pdef.fee_rate + pdef.slippage_rate, pdef.stamp_duty_rate,
        )

        # 绩效归因复用资料: 资产日收益 + 名称/象限映射
        asset_returns = valid_prices(prices).ffill().pct_change(fill_method=None)
        name_map = {asset_key(a["symbol"], a["source"]): (a["display_name"] or a["symbol"]) for a in pdef.assets}
        quad_map = _asset_quadrants(pdef.assets)

        for method, (result, metrics) in computed.items():
            _save_results(conn, pdef, method, result, metrics)
            # 为每个可用基准预计算归因
            for bkey, bdf in bench_navs.items():
                try:
                    attr = compute_attribution(
                        result.daily_weights, asset_returns, bdf["ret"], result.nav["nav"],
                        [{"trade_date": rb.trade_date, "reason": rb.reason} for rb in result.rebalances],
                        name_map, quad_map,
                        daily_costs=result.daily_costs,
                    )
                    _save_attribution(conn, pid, method, bkey, attr)
                except Exception:  # noqa: BLE001 - 归因失败不应阻断回测落库
                    logger.exception("绩效归因计算失败 pid=%s method=%s benchmark=%s", pid, method, bkey)

        _save_benchmarks(conn, pid, bench_navs)
        _save_coverage(conn, pid, coverage)
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE bp_portfolio SET status='done', error=NULL, effective_start_date=%s, "
                "result_version=result_version+1, result_updated_at=now(), data_as_of_date=%s, "
                "last_run_params=%s "
                "WHERE portfolio_id=%s",
                (eff, dates[-1] if dates else eff,
                 Json(_json_safe(canonical_params(pdef))), pid),
            )
            cur.execute(
                """INSERT INTO bp_portfolio_update_state
                     (portfolio_id, last_result_trade_date, last_data_trade_date, last_task_id)
                   VALUES (%s,%s,%s,%s)
                   ON CONFLICT (portfolio_id) DO UPDATE SET
                     last_result_trade_date=EXCLUDED.last_result_trade_date,
                     last_data_trade_date=EXCLUDED.last_data_trade_date,
                     last_task_id=EXCLUDED.last_task_id,
                     updated_at=now()""",
                (pid, dates[-1] if dates else eff, dates[-1] if dates else eff, task_id),
            )
        tasking.update_progress(conn, task_id, task_total, task_total, "回测完成（6/6）")
        cache.delete_pattern(f"portfolio_result:{pid}:*")
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE bp_portfolio SET status='error', error=%s WHERE portfolio_id=%s",
                (str(exc)[:2000], pid),
            )
        conn.commit()
        raise


def _coverage_rows(prices: pd.DataFrame, lookback: int, min_window: int,
                   user_start, effective_start) -> list[dict]:
    """把 compute_coverage 的结果摊成落库行(带 symbol/source 拆分)。

    资产 key 形如 `symbol@source`; source 自身不含 '@', 故 rsplit 是安全的
    (与 _build_actual_holdings 里的既有写法一致)。
    """
    cov = compute_coverage(prices, lookback=lookback, min_window=min_window, user_start=user_start)
    # 自检: 覆盖判定用的起点必须与引擎实际采用的起点一致, 否则 UI 会报出引擎不认可的风险。
    if cov["effective_start"] is not None and effective_start is not None:
        assert cov["effective_start"] == effective_start, (
            f"coverage.effective_start={cov['effective_start']} != engine={effective_start}"
        )
    rows = []
    for a in cov["assets"]:
        symbol, _, source = a["key"].rpartition("@")
        rows.append({
            "symbol": symbol, "source": source,
            "first_date": a["first_date"], "last_date": a["last_date"],
            "first_covered_date": a["first_covered_date"],
            "covered_at_start": a["covered_at_start"],
        })
    return rows


def _compute_coverage(
    pdef: PortfolioDef, prices: pd.DataFrame, settings: ApiSettings, effective_start
) -> list[dict]:
    """回测落库路径用的覆盖判定(口径与变更对话框的 preview 端点完全同一份)。"""
    return _coverage_rows(
        prices, pdef.lookback_days, settings.min_window, pdef.start_date, effective_start
    )


def preview_coverage(
    conn: psycopg.Connection,
    pairs: list[tuple[str, str]],
    start_date,
    lookback_days: int,
    settings: ApiSettings,
) -> list[dict]:
    """变更对话框用: 尚**未**落库的一批资产在给定回测起点下是否被行情覆盖。

    与回测落库路径调用同一个 `compute_coverage`, 故前端拿到的判定与 /dashboard
    严格一致(含「有数据但攒不够 min_window」这种靠 first_clean_date 近似会漏报的情形)。

    容忍「尚无清洗行情」的资产: `load_price_panel` 对这类资产会 raise, 但那恰恰是
    本次新增标的的典型状态 —— 必须能提示用户而不是 500。故把这类资产从面板里摘出去
    (面板只剩有数据的), 最后再补上 `first_date=None` 的占位行; 这样既不影响其余
    资产的窗口判定, 也不会丢掉「这个标的还没数据」这条信息。
    """
    seen: list[tuple[str, str]] = []
    for pair in pairs:
        if pair not in seen:
            seen.append(pair)

    loaded: dict[str, pd.Series] = {}
    missing: list[tuple[str, str]] = []
    preview_adjusts = _primary_adjusts(conn, seen)
    for symbol, source in seen:
        try:
            s = _load_series(
                conn, symbol, source, preview_adjusts.get((symbol, source), "bfq")
            )
        except Exception:  # noqa: BLE001 - 单个资产读取失败不应使整次预览失败
            logger.exception("preview_coverage 读取失败 symbol=%s source=%s", symbol, source)
            s = pd.Series(dtype="float64")
        if s.empty:
            missing.append((symbol, source))
        else:
            loaded[asset_key(symbol, source)] = s

    by_key: dict[str, dict] = {}
    if loaded:
        panel = pd.DataFrame(loaded).sort_index()
        for r in _coverage_rows(panel, lookback_days, settings.min_window, start_date, None):
            by_key[asset_key(r["symbol"], r["source"])] = r
    for symbol, source in missing:
        by_key[asset_key(symbol, source)] = {
            "symbol": symbol, "source": source,
            "first_date": None, "last_date": None,
            "first_covered_date": None, "covered_at_start": False,
        }

    # 保持入参顺序(与前端列表顺序一致, 便于逐行对照)
    return [by_key[asset_key(s, src)] for s, src in seen]


def _compute(
    conn: psycopg.Connection, pdef: PortfolioDef, settings: ApiSettings, progress_cb=None
) -> tuple[dict[str, tuple[BacktestResult, dict]], pd.DataFrame]:
    """对全部 4 种方法回测(价格面板/基准只加载一次)。

    返回 ({method: (result, metrics)}, 价格面板 prices) —— prices 供绩效归因复用。
    """
    pairs = _unique_asset_pairs(pdef.assets)
    panel = load_price_panel(conn, pairs)

    quadrant_assets = build_quadrant_assets(pdef.assets)
    keys = [asset_key(s, src) for s, src in pairs]
    prices = panel[keys]

    # 回测内部基准 = 注册表全腿合成(多腿按日再平衡), 与展示/归因口径一致
    bkey = _resolve_benchmark_key(pdef.benchmark_key)
    bench_legs = BENCHMARKS[bkey]["legs"]
    bench_adjusts = _primary_adjusts(
        conn, [(sym, src) for _w, sym, src in bench_legs]
    )
    bench = _load_benchmark_legs(conn, bench_legs, bench_adjusts)
    if bench is None:
        raise ValueError(f"配置基准 {BENCHMARKS[bkey]['name']} 无清洗数据")

    method_base = {m: i * 100 + 1 for i, m in enumerate(BACKTEST_METHODS)}

    def compute_one(method: str) -> tuple[str, tuple[BacktestResult, dict], float]:
        idx = BACKTEST_METHODS.index(method)
        step = _step_label(method, idx)
        t0 = time.perf_counter()
        if progress_cb:
            progress_cb(method_base[method], 402, step)

        def cb(cur: int, total: int, msg: str) -> None:
            if progress_cb:
                pct = cur / max(total, 1)
                sub = f"（{int(pct * 100)}%）" if msg else ""
                progress_cb(method_base[method] + int(pct * 80), 402, f"{step}{sub}")

        result = run_backtest(
            prices=prices, benchmark=bench, quadrant_assets=quadrant_assets,
            method=method, ratio=pdef.ratio, lookback=pdef.lookback_days,
            min_window=settings.min_window, max_weight=pdef.max_weight,
            rebalance_band=pdef.rebalance_band, risk_free=pdef.risk_free_rate,
            fee_rate=pdef.fee_rate, slippage_rate=pdef.slippage_rate,
            stamp_duty_rate=pdef.stamp_duty_rate,
            trading_days=settings.trading_days, user_start=pdef.start_date,
            progress_cb=cb,
        )
        metrics = _backtest_metrics(result, pdef.risk_free_rate, settings.trading_days)
        elapsed = time.perf_counter() - t0
        if progress_cb:
            progress_cb(method_base[method] + 99, 402, f"{step} 完成，用时 {elapsed:.1f}s")
        return method, (result, metrics), elapsed

    cpu_count = os.cpu_count() or 2
    max_cpu_fraction = float(os.getenv("BP_MAX_CPU_FRACTION", "0.75") or "0.75")
    cpu_budget = max(1, int(cpu_count * max_cpu_fraction))
    default_workers = max(1, min(4, cpu_budget - 1 if cpu_budget > 1 else 1))
    workers = max(1, int(os.getenv("BP_BACKTEST_METHOD_WORKERS", str(default_workers)) or str(default_workers)))
    workers = min(workers, len(BACKTEST_METHODS))
    out: dict[str, tuple[BacktestResult, dict]] = {}
    # Celery prefork worker 是守护进程, 禁止 fork 子进程; 此时回退到线程池
    use_process = (
        workers > 1
        and platform.system().lower() != "windows"
        and not _in_daemon_process()
    )
    if workers == 1:
        for method in BACKTEST_METHODS:
            k, v, _elapsed = compute_one(method)
            out[k] = v
    else:
        job_args = [
            (
                method,
                prices,
                bench,
                quadrant_assets,
                pdef.ratio,
                pdef.lookback_days,
                settings.min_window,
                pdef.max_weight,
                pdef.rebalance_band,
                pdef.risk_free_rate,
                pdef.fee_rate,
                pdef.slippage_rate,
                pdef.stamp_duty_rate,
                settings.trading_days,
                pdef.start_date,
            )
            for method in BACKTEST_METHODS
        ]
        executor_cls = ProcessPoolExecutor if use_process else ThreadPoolExecutor
        with executor_cls(max_workers=workers) as ex:
            futures = [ex.submit(_compute_method_job, args) for args in job_args]
            for fut in as_completed(futures):
                k, v, elapsed = fut.result()
                out[k] = v
                if progress_cb:
                    progress_cb(method_base[k] + 99, 402, f"{_step_label(k, BACKTEST_METHODS.index(k))} 完成，用时 {elapsed:.1f}s")
    return out, prices


def _load_benchmark_legs(conn, legs: list, adjusts: dict) -> Optional[BenchmarkPortfolio]:
    series = []
    for _, sym, src in legs:
        prices = _load_series(conn, sym, src, adjusts.get((sym, src), "bfq"))
        if prices.empty:
            return None
        series.append(prices)
    return BenchmarkPortfolio(
        pd.concat(series, axis=1, ignore_index=True),
        np.asarray([weight for weight, _, _ in legs], dtype=float),
    )


def _compute_benchmark_navs(
    conn: psycopg.Connection, dates: list, buy_rate: float = 0.0, stamp_rate: float = 0.0,
) -> dict[str, pd.DataFrame]:
    """按各腿真实交易日和组合费率计算，不向首个可交易日之前倒填。"""
    out: dict[str, pd.DataFrame] = {}
    bench_adjusts = _primary_adjusts(
        conn,
        [(sym, src) for spec in BENCHMARKS.values() for _w, sym, src in spec["legs"]],
    )
    for key, spec in BENCHMARKS.items():
        benchmark = _load_benchmark_legs(conn, spec["legs"], bench_adjusts)
        if benchmark is None:
            continue
        series = benchmark_path(benchmark, dates, buy_rate, stamp_rate)
        if not series.empty:
            out[key] = series
    return out


def _save_benchmarks(
    conn: psycopg.Connection, pid: int, bench_navs: dict[str, pd.DataFrame]
) -> None:
    with conn.cursor() as cur:
        cur.execute("DELETE FROM bp_backtest_benchmark WHERE portfolio_id=%s", (pid,))
        for key, df in bench_navs.items():
            rows = [
                (pid, key, idx, float(row["nav"]),
                 None if pd.isna(row["ret"]) else float(row["ret"]))
                for idx, row in df.iterrows()
            ]
            cur.executemany(
                "INSERT INTO bp_backtest_benchmark (portfolio_id, benchmark_key, trade_date, nav, ret) "
                "VALUES (%s,%s,%s,%s,%s)",
                rows,
            )


def _save_coverage(conn: psycopg.Connection, pid: int, coverage: list[dict]) -> None:
    """落库成分覆盖判定(50)。与 method 无关, 故每次回测整体替换一次。"""
    if not coverage:
        return
    with conn.cursor() as cur:
        cur.execute("DELETE FROM bp_backtest_coverage WHERE portfolio_id=%s", (pid,))
        cur.executemany(
            "INSERT INTO bp_backtest_coverage "
            "  (portfolio_id, symbol, source, first_date, last_date, first_covered_date, covered_at_start) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (portfolio_id, symbol, source) DO UPDATE SET "
            "  first_date=EXCLUDED.first_date, last_date=EXCLUDED.last_date, "
            "  first_covered_date=EXCLUDED.first_covered_date, covered_at_start=EXCLUDED.covered_at_start",
            [
                (pid, r["symbol"], r["source"], r["first_date"], r["last_date"],
                 r["first_covered_date"], r["covered_at_start"])
                for r in coverage
            ],
        )


def _save_attribution(conn: psycopg.Connection, pid: int, method: str, benchmark_key: str, attribution: dict) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO bp_backtest_attribution (portfolio_id, method, benchmark_key, payload)
               VALUES (%s, %s, %s, %s)
               ON CONFLICT (portfolio_id, method, benchmark_key)
               DO UPDATE SET payload = EXCLUDED.payload""",
            (pid, method, benchmark_key, Json(_json_safe(attribution))),
        )


def _save_results(
    conn: psycopg.Connection, pdef: PortfolioDef, method: str,
    result: BacktestResult, metrics: dict,
) -> None:
    pid = pdef.portfolio_id
    name_map = {asset_key(a["symbol"], a["source"]): (a["display_name"] or a["symbol"]) for a in pdef.assets}
    quad_map = _asset_quadrants(pdef.assets)

    with conn.cursor() as cur:
        # 幂等: 按 (pid, method) 清理旧结果
        cur.execute("DELETE FROM bp_backtest_nav WHERE portfolio_id=%s AND method=%s", (pid, method))
        cur.execute("DELETE FROM bp_backtest_rebalance WHERE portfolio_id=%s AND method=%s", (pid, method))
        cur.execute("DELETE FROM bp_backtest_metric WHERE portfolio_id=%s AND method=%s", (pid, method))
        cur.execute("DELETE FROM bp_backtest_cov WHERE portfolio_id=%s AND method=%s", (pid, method))

        nav_rows = [
            (pid, method, idx, float(row["nav"]),
             None if pd.isna(row["benchmark_nav"]) else float(row["benchmark_nav"]),
             None if pd.isna(row["ret"]) else float(row["ret"]),
             None if pd.isna(row["bench_ret"]) else float(row["bench_ret"]))
            for idx, row in result.nav.iterrows()
        ]
        cur.executemany(
            "INSERT INTO bp_backtest_nav (portfolio_id, method, trade_date, nav, benchmark_nav, ret, bench_ret) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s)",
            nav_rows,
        )

        for rb in result.rebalances:
            cur.execute(
                """INSERT INTO bp_backtest_rebalance
                     (portfolio_id, method, trade_date, reason, target_weights, prev_weights,
                      delta, quadrant_weights, max_deviation)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (pid, method, rb.trade_date, rb.reason, Json(_json_safe(rb.target_weights)),
                 Json(_json_safe(rb.prev_weights)) if rb.prev_weights else None,
                 Json(_json_safe(rb.delta)) if rb.delta else None,
                 Json(_json_safe(rb.quadrant_weights)) if rb.quadrant_weights else None,
                 rb.max_deviation),
            )

        for scope in ("portfolio", "benchmark"):
            cur.execute(
                "INSERT INTO bp_backtest_metric (portfolio_id, method, scope, metrics) VALUES (%s,%s,%s,%s)",
                (pid, method, scope, Json(_json_safe(metrics[scope]))),
            )

        labels = [name_map.get(k, k) for k in result.corr_labels]
        cur.execute(
            """INSERT INTO bp_backtest_cov
                 (portfolio_id, method, as_of_date, labels, corr_matrix, cov_matrix,
                  optimal_weights, optimal_quadrant_weights)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (pid, method, result.as_of, Json(_json_safe(labels)),
             Json(_json_safe(result.corr_matrix)), Json(_json_safe(result.cov_matrix)),
             Json(_json_safe(result.end_optimal_target)),
             Json(_json_safe(result.end_optimal_quadrant_weights))),
        )


# ---------------------------------------------------------------------
# 结果读取
# ---------------------------------------------------------------------
def _build_holdings_list(
    weights: dict,
    name_map: dict[str, dict],
    quad_map: dict[str, list],
) -> list[dict]:
    return [
        {
            "key": k,
            "symbol": name_map.get(k, {}).get("symbol"),
            "source": name_map.get(k, {}).get("source"),
            "name": name_map.get(k, {}).get("display_name") or name_map.get(k, {}).get("symbol") or k,
            "quadrants": quad_map.get(k, []),
            "quadrant": quad_map.get(k, [None])[0] if quad_map.get(k) else None,
            "weight": w,
        }
        for k, w in sorted(weights.items(), key=lambda x: -x[1])
    ]


def _build_actual_holdings(
    conn: psycopg.Connection,
    weights: dict,
    name_map: dict[str, dict],
    quad_map: dict[str, list],
    from_date: date,
    as_of_date: date,
) -> dict | None:
    """计算 as_of 当日「实际持仓」：目标权重按自上次调仓以来逐日涨跌幅自然漂移。

    算法: 对每个持仓, 取 bp_quote_clean 在 (from_date, as_of_date] 区间的 ret(清洗口径),
    复利得到累计增长 g_i=\\prod(1+ret); 漂移权重 = target_i*g_i / \\sum(target_j*g_j)。
    同时返回每个持仓在 as_of 日的当日涨跌幅(ret)与累计涨跌幅(g_i-1)。

    区间内无 ret 数据(如停更)时 g_i=1(权重不漂移), 当日涨跌幅为 None。
    """
    if not weights or as_of_date <= from_date:
        return None
    pairs = []
    for k in weights:
        meta = name_map.get(k, {})
        sym, src = meta.get("symbol"), meta.get("source")
        if not sym or not src:
            symbols = k.rsplit("@", 1)
            if len(symbols) == 2:
                sym, src = symbols
        if sym and src:
            pairs.append((k, sym, src))

    adjusts = _primary_adjusts(conn, [(p[1], p[2]) for p in pairs])
    adjust_list = [adjusts.get((p[1], p[2]), "bfq") for p in pairs]
    with conn.cursor() as cur:
        cur.execute(
            """SELECT symbol, source, ret FROM bp_quote_clean
               WHERE trade_date > %s AND trade_date <= %s
                 AND fill_flag IS DISTINCT FROM 'interp'
                 AND (symbol, source, adjust) IN (
                    SELECT * FROM unnest(%s::text[], %s::text[], %s::text[])
                 )
               ORDER BY trade_date""",
            (
                from_date, as_of_date,
                [p[1] for p in pairs], [p[2] for p in pairs], adjust_list,
            ),
        )
        rows = cur.fetchall()

    ret_by_key: dict[str, list[float]] = {p[0]: [] for p in pairs}
    for sym, src, ret in rows:
        k = f"{sym}@{src}"
        if k in ret_by_key and ret is not None:
            ret_by_key[k].append(float(ret))

    drift: dict[str, float] = {}
    day_ret: dict[str, float | None] = {}
    cum_ret: dict[str, float] = {}
    for k in weights:
        rs = ret_by_key.get(k, [])
        if not rs:
            drift[k] = 1.0
            day_ret[k] = None
            cum_ret[k] = 0.0
            continue
        g = 1.0
        for r in rs:
            g *= 1.0 + r
        drift[k] = g
        day_ret[k] = rs[-1]
        cum_ret[k] = g - 1.0

    denom = sum(weights.get(k, 0.0) * drift.get(k, 1.0) for k in weights) or 1.0
    holdings = []
    for k, w in sorted(weights.items(), key=lambda x: -x[1]):
        actual_w = (w * drift.get(k, 1.0)) / denom
        holdings.append({
            "key": k,
            "symbol": name_map.get(k, {}).get("symbol"),
            "source": name_map.get(k, {}).get("source"),
            "name": name_map.get(k, {}).get("display_name") or name_map.get(k, {}).get("symbol") or k,
            "target_weight": w,
            "weight": actual_w,
            "day_return": day_ret.get(k),
            "period_return": cum_ret.get(k, 0.0),
        })
    return {"as_of_date": as_of_date.isoformat(), "holdings": holdings}


def get_portfolio_status(conn: psycopg.Connection, pid: int) -> dict:
    """轻量状态查询, 供轮询用。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT status, error, effective_start_date FROM bp_portfolio WHERE portfolio_id = %s",
            (pid,),
        )
        row = cur.fetchone()
        if not row:
            raise KeyError(f"组合不存在: {pid}")
    return {
        "portfolio_id": pid,
        "status": row[0],
        "error": row[1],
        "effective_start_date": row[2],
    }


def get_portfolio_dict(conn: psycopg.Connection, pid: int) -> dict:
    pdef = _read_def(conn, pid)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT effective_start_date, status, error, result_updated_at FROM bp_portfolio WHERE portfolio_id=%s",
            (pid,),
        )
        eff, status, error, result_updated_at = cur.fetchone()
    return {
        "portfolio_id": pid, "name": pdef.name, "description": pdef.description,
        "method": pdef.method, "ratio": pdef.ratio,
        "lookback_days": pdef.lookback_days, "start_date": pdef.start_date,
        "effective_start_date": eff, "benchmark_key": pdef.benchmark_key,
        "benchmark_name": BENCHMARKS.get(pdef.benchmark_key, {}).get("name", pdef.benchmark_key),
        "rebalance_band": pdef.rebalance_band, "max_weight": pdef.max_weight,
        "risk_free_rate": pdef.risk_free_rate,
        "fee_rate": pdef.fee_rate,
        "slippage_rate": pdef.slippage_rate,
        "stamp_duty_rate": pdef.stamp_duty_rate,
        "is_demo": pdef.is_demo, "owner_user_id": pdef.owner_user_id,
        "result_version": pdef.result_version, "result_updated_at": result_updated_at,
        "data_as_of_date": pdef.data_as_of_date,
        "status": status, "error": error, "assets": pdef.assets,
        "params_stale": is_params_stale(canonical_params(pdef), pdef.last_run_params),
    }


def get_result_version(conn: psycopg.Connection, pid: int) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT result_version FROM bp_portfolio WHERE portfolio_id=%s", (pid,))
        row = cur.fetchone()
        if not row:
            raise KeyError(f"组合不存在: {pid}")
        return int(row[0] or 1)


def can_view_portfolio(conn: psycopg.Connection, pid: int, user_id: Optional[int], is_admin: bool) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT is_demo, owner_user_id FROM bp_portfolio WHERE portfolio_id=%s", (pid,))
        row = cur.fetchone()
    if not row:
        raise KeyError(f"组合不存在: {pid}")
    return bool(row[0]) or is_admin or (user_id is not None and row[1] == user_id)


def can_edit_portfolio(conn: psycopg.Connection, pid: int, user_id: Optional[int], is_admin: bool) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT is_demo, owner_user_id FROM bp_portfolio WHERE portfolio_id=%s", (pid,))
        row = cur.fetchone()
    if not row:
        raise KeyError(f"组合不存在: {pid}")
    if is_admin:
        return True
    return (not row[0]) and user_id is not None and row[1] == user_id


def count_user_portfolios(conn: psycopg.Connection, user_id: int) -> int:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM bp_portfolio WHERE owner_user_id=%s AND is_demo=FALSE",
            (user_id,),
        )
        return int(cur.fetchone()[0])


def get_user_portfolio_limit(conn: psycopg.Connection, user_id: int) -> Optional[int]:
    """None = 无限(admin 或显式无限); int = 上限。"""
    with conn.cursor() as cur:
        cur.execute("SELECT role, portfolio_limit FROM bp_user WHERE user_id=%s", (user_id,))
        row = cur.fetchone()
    if not row:
        return 3
    role, limit = row
    if role == "admin":
        return None
    return limit


def copy_portfolio(
    conn: psycopg.Connection, pid: int, owner_user_id: int, new_name: Optional[str] = None
) -> int:
    p = _read_def(conn, pid)
    name = (new_name or "").strip() or f"{p.name} 副本"
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO bp_portfolio
                 (name, description, method, ratio, lookback_days, start_date,
                  benchmark_key, max_weight, rebalance_band, risk_free_rate,
                  fee_rate, slippage_rate, stamp_duty_rate, owner_user_id, created_by, updated_by, status)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'pending')
               RETURNING portfolio_id""",
            (
                name, p.description, p.method, p.ratio, p.lookback_days, p.start_date,
                p.benchmark_key, p.max_weight, p.rebalance_band, p.risk_free_rate,
                p.fee_rate, p.slippage_rate, p.stamp_duty_rate, owner_user_id, owner_user_id, owner_user_id,
            ),
        )
        new_pid = cur.fetchone()[0]
        for i, a in enumerate(p.assets):
            cur.execute(
                """INSERT INTO bp_portfolio_asset
                     (portfolio_id, symbol, source, quadrant, display_name, sort_order)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (new_pid, a["symbol"], a["source"], a["quadrant"], a["display_name"], i),
            )
    return new_pid


def get_result(
    conn: psycopg.Connection, pid: int,
    method: Optional[str] = None, benchmark: Optional[str] = None,
) -> dict:
    pdef = _read_def(conn, pid)
    portfolio = get_portfolio_dict(conn, pid)
    name_map = {asset_key(a["symbol"], a["source"]): a for a in pdef.assets}
    quad_map = _asset_quadrants(pdef.assets)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT method FROM bp_backtest_nav WHERE portfolio_id=%s", (pid,)
        )
        available = sorted({r[0] for r in cur.fetchall()},
                           key=lambda m: BACKTEST_METHODS.index(m) if m in BACKTEST_METHODS else 99)
        sel = method if (method and method in available) else (
            pdef.method if pdef.method in available else (available[0] if available else pdef.method)
        )

        # 可用基准
        cur.execute(
            "SELECT DISTINCT benchmark_key FROM bp_backtest_benchmark WHERE portfolio_id=%s", (pid,)
        )
        bench_keys = sorted({r[0] for r in cur.fetchall()},
                            key=lambda k: list(BENCHMARKS).index(k) if k in BENCHMARKS else 99)
        bsel = benchmark if (benchmark and benchmark in bench_keys) else (
            pdef.benchmark_key if pdef.benchmark_key in bench_keys else (bench_keys[0] if bench_keys else pdef.benchmark_key)
        )

        # 所选基准净值序列
        cur.execute(
            "SELECT trade_date, nav, ret FROM bp_backtest_benchmark "
            "WHERE portfolio_id=%s AND benchmark_key=%s ORDER BY trade_date",
            (pid, bsel),
        )
        bench_map = {r[0]: (r[1], r[2]) for r in cur.fetchall()}

        cur.execute(
            "SELECT trade_date, nav, ret FROM bp_backtest_nav "
            "WHERE portfolio_id=%s AND method=%s ORDER BY trade_date",
            (pid, sel),
        )
        nav = [
            {"trade_date": r[0], "nav": r[1],
             "benchmark_nav": bench_map.get(r[0], (None, None))[0],
             "ret": r[2], "bench_ret": bench_map.get(r[0], (None, None))[1]}
            for r in cur.fetchall()
        ]

        cur.execute(
            """SELECT trade_date, reason, target_weights, prev_weights, delta,
                      quadrant_weights, max_deviation
               FROM bp_backtest_rebalance WHERE portfolio_id=%s AND method=%s ORDER BY trade_date""",
            (pid, sel),
        )
        rebalances = [
            {"trade_date": r[0], "reason": r[1], "target_weights": r[2], "prev_weights": r[3],
             "delta": r[4], "quadrant_weights": r[5], "max_deviation": r[6]}
            for r in cur.fetchall()
        ]

        cur.execute(
            "SELECT scope, metrics FROM bp_backtest_metric WHERE portfolio_id=%s AND method=%s",
            (pid, sel),
        )
        metrics = {row[0]: row[1] for row in cur.fetchall()}
        if isinstance(metrics.get("portfolio"), dict):
            metrics["portfolio"].setdefault("stress_windows", None)

        cur.execute(
            "SELECT method, metrics FROM bp_backtest_metric "
            "WHERE portfolio_id=%s AND scope='portfolio'",
            (pid,),
        )
        method_metric_rows = cur.fetchall()

        cur.execute(
            "SELECT as_of_date, labels, corr_matrix, cov_matrix, optimal_weights, optimal_quadrant_weights "
            "FROM bp_backtest_cov WHERE portfolio_id=%s AND method=%s",
            (pid, sel),
        )
        cov_row = cur.fetchone()

        # 50: 成分行情覆盖判定(与 method 无关, 全组合一行/成分)。请求路径只读表。
        cur.execute(
            "SELECT symbol, source, first_date, last_date, first_covered_date, covered_at_start "
            "FROM bp_backtest_coverage WHERE portfolio_id=%s ORDER BY covered_at_start, first_date NULLS LAST, symbol",
            (pid,),
        )
        coverage_rows = cur.fetchall()

        cur.execute(
            "SELECT payload FROM bp_backtest_attribution WHERE portfolio_id=%s AND method=%s AND benchmark_key=%s",
            (pid, sel, bsel),
        )
        attr_row = cur.fetchone()
        # 向后兼容: 若无匹配 benchmark_key 的归因, fallback 到旧数据(任意 benchmark_key)
        if not attr_row:
            cur.execute(
                "SELECT payload FROM bp_backtest_attribution WHERE portfolio_id=%s AND method=%s LIMIT 1",
                (pid, sel),
            )
            attr_row = cur.fetchone()
    attribution = attr_row[0] if attr_row else None
    corr = (
        {"labels": cov_row[1], "matrix": cov_row[2], "cov": cov_row[3]}
        if cov_row else {"labels": [], "matrix": [], "cov": []}
    )
    optimal_holdings = None
    if cov_row and cov_row[4]:
        optimal_holdings = {
            "as_of_date": cov_row[0],
            "holdings": _build_holdings_list(cov_row[4], name_map, quad_map),
            "quadrant_weights": cov_row[5],
        }

    # 基准指标按所选基准序列即时计算; 组合信息比率也按选中基准重算
    from .quant.metrics import compute_metrics as _cm, max_drawdown_recovery_days as _mdd_days
    if nav:
        pser = pd.Series({r["trade_date"]: r["nav"] for r in nav}).sort_index()
        if "portfolio" in metrics:
            metrics["portfolio"]["max_drawdown_recovery_days"] = _mdd_days(pser, initial_nav=1.0)
    if bench_map:
        bser = pd.Series({d: v[0] for d, v in bench_map.items()}).sort_index()
        # 即时重算 benchmark 指标
        metrics["benchmark"] = _cm(bser, None, pdef.risk_free_rate, initial_nav=1.0)
        # 用选中基准即时重算组合信息比率(跟随 dashboard 基准选择)
        if nav:
            remetrics = _cm(pser, bser, pdef.risk_free_rate, initial_nav=1.0)
            if "portfolio" in metrics:
                metrics["portfolio"]["information_ratio"] = remetrics.get("information_ratio")

    summaries = []
    best_method = None
    best_total = None
    for method_key, mm in method_metric_rows:
        total = (mm or {}).get("total_return")
        if total is not None and (best_total is None or total > best_total):
            best_total = total
            best_method = method_key
    for method_key, mm in sorted(
        method_metric_rows,
        key=lambda r: BACKTEST_METHODS.index(r[0]) if r[0] in BACKTEST_METHODS else 99,
    ):
        mm = mm or {}
        summaries.append(
            {
                "method": method_key,
                "total_return": mm.get("total_return"),
                "annualized_return": mm.get("annualized_return"),
                "sharpe": mm.get("sharpe"),
                "is_default": method_key == pdef.method,
                "is_best_total_return": method_key == best_method,
            }
        )

    # 当期持仓 = 最近一次再平衡的目标权重(「最近」调仓日)
    holdings: list[dict] = []
    quadrant_weights = None
    if rebalances:
        latest = rebalances[-1]
        quadrant_weights = latest["quadrant_weights"]
        holdings = _build_holdings_list(latest["target_weights"], name_map, quad_map)

    # 当天实际持仓 = 最近一次再平衡目标权重按清洗口径日涨跌幅自然漂移到 as_of
    actual_holdings = None
    as_of = pdef.data_as_of_date or pdef.result_updated_at
    if holdings and rebalances:
        latest_date = date.fromisoformat(str(rebalances[-1]["trade_date"]))
        as_of_date = as_of.date() if hasattr(as_of, "date") else as_of
        if isinstance(as_of_date, datetime):
            as_of_date = as_of_date.date()
        if as_of_date is not None:
            actual_holdings = _build_actual_holdings(
                conn,
                {h["key"]: h["weight"] for h in holdings},
                name_map,
                quad_map,
                latest_date,
                as_of_date,
            )

    coverage = [
        {
            "key": asset_key(r[0], r[1]),
            "symbol": r[0], "source": r[1],
            "name": name_map.get(asset_key(r[0], r[1]), {}).get("display_name") or r[0],
            "first_date": r[2], "last_date": r[3],
            "first_covered_date": r[4], "covered_at_start": bool(r[5]),
        }
        for r in coverage_rows
    ]

    return {
        "portfolio": portfolio, "nav": nav, "rebalances": rebalances,
        "metrics": metrics, "holdings": holdings,
        "optimal_holdings": optimal_holdings,
        "actual_holdings": actual_holdings,
        "quadrant_weights": quadrant_weights, "corr": corr,
        "attribution": attribution,
        "coverage": coverage,
        "method": sel, "available_methods": available,
        "method_summaries": summaries,
        "benchmark": bsel,
        "benchmark_name": BENCHMARKS.get(bsel, {}).get("name", bsel),
        "benchmarks": [{
            "key": k,
            "name": BENCHMARKS.get(k, {}).get("name", k),
            "kind": BENCHMARKS.get(k, {}).get("kind"),
            "note": BENCHMARKS.get(k, {}).get("note"),
        } for k in bench_keys],
    }


def get_demo_id(conn: psycopg.Connection, portfolio_id: Optional[int] = None) -> Optional[int]:
    """返回示例组合 id; 指定 portfolio_id 时须为 demo, 否则取 display_order 最小者(未设则回退最早创建)。

    display_order 是管理员调整的全局示例顺序(匿名访客/登录用户无个人顺序时的默认展示)。
    """
    with conn.cursor() as cur:
        if portfolio_id is not None:
            cur.execute(
                "SELECT portfolio_id FROM bp_portfolio WHERE portfolio_id = %s AND is_demo = TRUE",
                (portfolio_id,),
            )
        else:
            cur.execute(
                """SELECT portfolio_id FROM bp_portfolio
                   WHERE is_demo = TRUE
                   ORDER BY display_order NULLS LAST, portfolio_id ASC
                   LIMIT 1"""
            )
        r = cur.fetchone()
        return r[0] if r else None


def set_portfolio_demo(conn: psycopg.Connection, pid: int, is_demo: bool) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE bp_portfolio SET is_demo = %s, updated_at = now() WHERE portfolio_id = %s",
            (is_demo, pid),
        )
        if cur.rowcount == 0:
            raise KeyError(f"组合不存在: {pid}")


def list_data_sources(conn: psycopg.Connection) -> list[dict]:
    """行情源枚举(供资产管理下拉与 symbol 书写提示)。含逻辑源分组与备源标记。"""
    with conn.cursor() as cur:
        cur.execute(
            """SELECT code, description, asset_class, symbol_hint,
                      supports_date_range, is_enabled, vendor,
                      COALESCE(logical_source, code) AS logical_source,
                      COALESCE(is_backup, false) AS is_backup,
                      is_addable
               FROM bp_data_source
               ORDER BY asset_class, code"""
        )
        return [
            {
                "code": r[0],
                "description": r[1],
                "asset_class": r[2],
                "symbol_hint": r[3],
                "supports_date_range": r[4],
                "is_enabled": r[5],
                "vendor": r[6],
                "logical_source": r[7],
                "is_backup": r[8],
                "is_addable": bool(r[9]),
            }
            for r in cur.fetchall()
        ]


def list_admin_assets(conn: psycopg.Connection) -> list[dict]:
    frontier = _stale_frontier(conn)
    lag_sql, lag_params = _lag_expr(frontier, "st.last_clean_date")
    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT c.symbol, c.source, c.category, c.name, c.start_date, c.is_deleted,
                      s.asset_class, s.vendor,
                      st.last_raw_date, st.last_clean_date, st.raw_rows, st.clean_rows,
                      st.last_success_at, st.last_error, st.last_probe_ms,
                      c.is_selectable, c.extra_params->>'adjust' AS adjust,
                      COALESCE(s.logical_source, c.source) AS logical_source,
                      c.currency,
                      {lag_sql} AS lag_trading_days,
                      st.first_clean_date
               FROM bp_index_config c
               JOIN bp_data_source s ON s.code = c.source
               LEFT JOIN bp_asset_data_status st
                 ON st.symbol = c.symbol AND st.source = c.source
               ORDER BY c.is_deleted, s.asset_class, c.symbol""",
            lag_params,
        )
        return [
            {
                "symbol": r[0],
                "source": r[1],
                "category": r[2],
                "name": r[3],
                "start_date": r[4],
                "is_deleted": r[5],
                "asset_class": r[6],
                "vendor": r[7],
                "last_raw_date": r[8],
                "last_clean_date": r[9],
                "raw_rows": r[10] or 0,
                "clean_rows": r[11] or 0,
                "last_success_at": r[12],
                "last_error": r[13],
                "last_probe_ms": r[14],
                "is_selectable": bool(r[15]),
                "adjust": r[16],
                "logical_source": r[17],
                "currency": r[18],
                "is_stale": (
                    r[5] == 0
                    and r[15] is not False
                    and frontier is not None
                    and (r[9] is None or r[9] < frontier)
                ),
                # 管理端「滞后」口径: 落后 >= 2 个交易日才算滞后(差 1 日是正常增量节奏)。
                # 与上面的 is_stale 同门槛: 软删除 / 停用的资产不参与滞后判定 —— 它们本就
                # 不在调度范围内, 报"滞后"只会污染筛选与徽章(已软删除的断更标的最多)。
                "lag_trading_days": r[19],
                "is_lagging": bool(
                    r[5] == 0
                    and r[15] is not False
                    and r[19] is not None
                    and r[19] >= LAG_TRADING_DAYS_THRESHOLD
                ),
                # 50: 最早清洗日(管理端「状态」列展示日期区间用)
                "first_clean_date": r[20],
            }
            for r in cur.fetchall()
        ]


def upsert_asset_config(conn: psycopg.Connection, data) -> None:
    # adjust 写入 extra_params(仅 ETF 类目); 用 jsonb || 合并以保留既有键(如 bond 的 indicator),
    # adjust=None 时 patch='{}' 即不动既有 extra_params。
    #
    # 在 Python 侧构造 jsonb patch 串(而非 SQL 的 jsonb_build_object): %(adjust)s 若同时出现在
    # jsonb_build_object(anyelement) 与 IS NULL 两类上下文, PG 无法推断参数类型 →
    # "IndeterminateDatatype: could not determine data type of parameter"。改用 %(extra_patch)s::jsonb
    # 显式定型, 规避多态推断。
    import json as _json
    extra_patch = _json.dumps({"adjust": data.adjust}) if data.adjust else "{}"
    # 股票资产抓 bfq+hfq 两口径，回测主口径用后复权(hfq)；其余资产沿用单口径。
    if data.source in STOCK_SOURCES:
        primary_adjust = data.adjust or "hfq"
        adjust_modes = ["bfq", "hfq"]
    else:
        primary_adjust = data.adjust or "bfq"
        adjust_modes = [primary_adjust]
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO bp_index_config
                 (symbol, source, category, name, start_date, is_deleted, extra_params,
                  adjust, adjust_modes)
               VALUES (%(symbol)s, %(source)s, %(category)s, %(name)s, %(start_date)s,
                       %(is_deleted)s, %(extra_patch)s::jsonb,
                       %(adjust)s, %(adjust_modes)s)
               ON CONFLICT (symbol, source) DO UPDATE SET
                 category = EXCLUDED.category,
                 name = EXCLUDED.name,
                 start_date = EXCLUDED.start_date,
                 is_deleted = EXCLUDED.is_deleted,
                 extra_params = COALESCE(bp_index_config.extra_params, '{}'::jsonb) || %(extra_patch)s::jsonb,
                 adjust = EXCLUDED.adjust,
                 adjust_modes = EXCLUDED.adjust_modes,
                 updated_at = now()""",
            {
                "symbol": data.symbol, "source": data.source, "category": data.category,
                "name": data.name, "start_date": data.start_date,
                "is_deleted": data.is_deleted, "extra_patch": extra_patch,
                "adjust": primary_adjust, "adjust_modes": adjust_modes,
            },
        )


def asset_probe_ok(conn: psycopg.Connection, symbol: str, source: str) -> bool:
    """保存资产的「先测试读取」门禁。

    放行条件: 曾经 probe 过, 且结论是 ok(=读到了) 或 unreachable(=接口可达但本次
    被反爬/限频挡住)。后者是本次新增的关键分支: 用户明知该品种用某个接口是通的,
    只是当下拿不到全量日行情, 不该被永久卡住 —— 落库后由后台 ingest 补拉。
    invalid(未知数据源 / 代码不存在) 与从未 probe(NULL) 仍然拦截。
    """
    with conn.cursor() as cur:
        cur.execute(
            """SELECT COALESCE(last_probe_kind, ''),
                      CASE WHEN last_probe_ms IS NOT NULL AND last_error IS NULL
                           THEN 'ok' ELSE '' END AS legacy_verdict
               FROM bp_asset_data_status
               WHERE symbol=%s AND source=%s""",
            (symbol, source),
        )
        row = cur.fetchone()
    if not row:
        return False
    kind, legacy = row[0], row[1]
    # 兼容 49 号迁移前写入的旧行: 那时只有 last_probe_ms/last_error, 成功即 legacy_verdict='ok'。
    # 迁移后新写入的行 last_probe_kind 恒非空, 走 kind 判据。
    return kind in ("ok", "unreachable") or legacy == "ok"


def asset_has_no_clean_data(conn: psycopg.Connection, symbol: str, source: str) -> bool:
    """该资产在清洗表里是否一行数据都没有 —— 新加资产(或被限频卡住的资产)为 True。

    用它来决定保存后要不要立刻排队补拉: 已有数据的资产(改名/换分类/换复权口径)
    不该因为一次保存就把整段历史重拉一遍。
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM bp_quote_clean WHERE symbol=%s AND source=%s LIMIT 1",
            (symbol, source),
        )
        return cur.fetchone() is None


def soft_delete_asset(conn: psycopg.Connection, source: str, symbol: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE bp_index_config SET is_deleted=1, updated_at=now() WHERE source=%s AND symbol=%s",
            (source, symbol),
        )
        if cur.rowcount == 0:
            raise KeyError(f"资产不存在: {symbol}@{source}")


def set_asset_selectable(conn: psycopg.Connection, source: str, symbol: str, selectable: bool) -> None:
    """停用/启用: 仅影响 builder 可选性, 不影响 ingest 定时更新。"""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE bp_index_config SET is_selectable=%s, updated_at=now() WHERE source=%s AND symbol=%s",
            (selectable, source, symbol),
        )
        if cur.rowcount == 0:
            raise KeyError(f"资产不存在: {symbol}@{source}")


def list_asset_portfolios(conn: psycopg.Connection) -> list[dict]:
    """按资产反查引用它的组合 —— 供管理端「删除/停用会波及哪些组合」的确认提示使用。

    返回 {'symbol@source': [{portfolio_id, name, is_demo}, ...]}, 一次查全表避免 N+1。
    删除是软删除, 历史回测结果仍可读; 但组合下次重算时会因该资产不可用而变化,
    因此确认框必须把受影响的组合如实列出来。
    """
    with conn.cursor() as cur:
        cur.execute(
            # DISTINCT: 同一资产可在组合里出现多行(不同象限各一行), 组合名只应出现一次
            """SELECT DISTINCT a.symbol, a.source, p.portfolio_id, p.name, p.is_demo
               FROM bp_portfolio_asset a
               JOIN bp_portfolio p ON p.portfolio_id = a.portfolio_id
               ORDER BY a.symbol, a.source, p.portfolio_id"""
        )
        out: dict[str, list[dict]] = {}
        for sym, src, pid, name, is_demo in cur.fetchall():
            out.setdefault(f"{sym}@{src}", []).append(
                {"portfolio_id": pid, "name": name, "is_demo": bool(is_demo)}
            )
        return [{"key": k, "portfolios": v} for k, v in out.items()]


# 统一 ETL 资产的原始行情在 v3 表；bp_asset_data_status 的 raw 侧统计按源路由。
_ETL_RAW_TABLE: dict[str, str] = {
    "etl_a_stock": "bp_stock_quote_daily",
    "etl_hk_stock": "bp_stock_quote_daily",
    "etl_etf": "bp_etf_quote_daily",
}


def _raw_scan_sql(source: str, *, with_count: bool) -> tuple[str, tuple]:
    """raw 侧 MAX/COUNT 查询与额外参数：ETL 源读 v3 表（hfq 口径），旧源读 bp_index_quote_daily。"""
    table = _ETL_RAW_TABLE.get(source)
    if table is not None:
        column = "etf_code" if table == "bp_etf_quote_daily" else "symbol"
        if with_count:
            return (
                f"SELECT MAX(trade_date), COUNT(*) FROM {table}"
                f" WHERE {column}=%s AND adjust='hfq'",
                (),
            )
        return (f"SELECT MAX(trade_date) FROM {table} WHERE {column}=%s AND adjust='hfq'", ())
    if with_count:
        return (
            "SELECT MAX(trade_date), COUNT(*) FROM bp_index_quote_daily"
            " WHERE symbol=%s AND source=%s",
            (source,),
        )
    return (
        "SELECT MAX(trade_date) FROM bp_index_quote_daily WHERE symbol=%s AND source=%s",
        (source,),
    )


def refresh_asset_status(
    conn: psycopg.Connection,
    symbol: str,
    source: str,
    error: Optional[str] = None,
    probe_ms: Optional[int] = None,
    *,
    with_count: bool = False,
    probe_kind: Optional[str] = None,
) -> None:
    """维护 bp_asset_data_status 单资产行。

    COUNT(*) 对 hypertable 是分区扫描, 是 probe/保存/巡检热路径要避开的开销, 故分级:
    - with_count=False(默认, 热路径): 只跑两条 MAX(trade_date)(hypertable 的 PK 是
      per-chunk 索引, 无时间谓词的 MAX 需跨 chunk 聚合——比 COUNT 便宜, 但并非
      index-cheap 的单索引点查);
      upsert 的 INSERT 列表与 DO UPDATE SET 均不含 raw_rows/clean_rows/first_clean_date ——
      既有行保留库中上次校准值(如 999 不被清零), 新行靠 DEFAULT/NULL。
    - with_count=True(数据推进后/管理端手动刷新): MIN+MAX+COUNT 一起查(同一次扫描,
      零额外查询), 写回真实行数与最早清洗日(50 号)。
    last_success_at 的 COALESCE 语义(失败刷新不清空上次成功时间)两条分支一致。

    probe_kind(49 号)同样用 COALESCE 保留: 它描述的是「(symbol, source) 这个接口能不能用」,
    与资产改名/换分类无关。若改成直接赋值, 那么每次 ingest 收尾的 refresh_all_asset_status
    (error=None, probe_kind=None)都会把 invalid 结论抹成 NULL, 门禁就被静默绕过了。
    只有 probe 端点传了新的结论时才覆盖。
    """
    with conn.cursor() as cur:
        success_at = datetime.now(timezone.utc) if error is None else None
        if with_count:
            raw_sql, raw_extra = _raw_scan_sql(source, with_count=True)
            cur.execute(raw_sql, (symbol, *raw_extra))
            raw_date, raw_rows = cur.fetchone()
            # 50: MIN 与 MAX/COUNT 同一次扫描随身取回, 不给热路径增加查询。
            cur.execute(
                "SELECT MIN(trade_date), MAX(trade_date), COUNT(*) FROM bp_quote_clean WHERE symbol=%s AND source=%s",
                (symbol, source),
            )
            clean_first, clean_date, clean_rows = cur.fetchone()
            cur.execute(
                """INSERT INTO bp_asset_data_status
                     (symbol, source, last_raw_date, last_clean_date, first_clean_date,
                      raw_rows, clean_rows,
                      last_success_at, last_error, last_probe_ms, last_probe_kind)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (symbol, source) DO UPDATE SET
                     last_raw_date=EXCLUDED.last_raw_date,
                     last_clean_date=EXCLUDED.last_clean_date,
                     first_clean_date=EXCLUDED.first_clean_date,
                     raw_rows=EXCLUDED.raw_rows,
                     clean_rows=EXCLUDED.clean_rows,
                     last_success_at=COALESCE(EXCLUDED.last_success_at, bp_asset_data_status.last_success_at),
                     last_error=EXCLUDED.last_error,
                     last_probe_ms=EXCLUDED.last_probe_ms,
                     last_probe_kind=COALESCE(EXCLUDED.last_probe_kind, bp_asset_data_status.last_probe_kind),
                     updated_at=now()""",
                (symbol, source, raw_date, clean_date, clean_first, raw_rows or 0, clean_rows or 0, success_at, error, probe_ms, probe_kind),
            )
        else:
            raw_sql, raw_extra = _raw_scan_sql(source, with_count=False)
            cur.execute(raw_sql, (symbol, *raw_extra))
            raw_date = cur.fetchone()[0]
            cur.execute(
                "SELECT MAX(trade_date) FROM bp_quote_clean WHERE symbol=%s AND source=%s",
                (symbol, source),
            )
            clean_date = cur.fetchone()[0]
            cur.execute(
                """INSERT INTO bp_asset_data_status
                     (symbol, source, last_raw_date, last_clean_date,
                      last_success_at, last_error, last_probe_ms, last_probe_kind)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (symbol, source) DO UPDATE SET
                     last_raw_date=EXCLUDED.last_raw_date,
                     last_clean_date=EXCLUDED.last_clean_date,
                     last_success_at=COALESCE(EXCLUDED.last_success_at, bp_asset_data_status.last_success_at),
                     last_error=EXCLUDED.last_error,
                     last_probe_ms=EXCLUDED.last_probe_ms,
                     last_probe_kind=COALESCE(EXCLUDED.last_probe_kind, bp_asset_data_status.last_probe_kind),
                     updated_at=now()""",
                (symbol, source, raw_date, clean_date, success_at, error, probe_ms, probe_kind),
            )


def delete_portfolio(conn: psycopg.Connection, pid: int) -> None:
    """删除组合(含 demo); 结果表通过 FK ON DELETE CASCADE 级联清理。"""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM bp_portfolio WHERE portfolio_id = %s", (pid,))
    conn.commit()
