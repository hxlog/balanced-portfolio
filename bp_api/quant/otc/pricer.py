"""顶层定价编排: 由请求字典构建产品 → 运行引擎 → 计算 Greeks → 现状判定 → 示意图数据。"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Optional

import numpy as np
import pandas as pd

from . import engine as eng
from .calendar import (
    TradingCalendarView,
    gen_ko_observation_dates,
    year_fraction,
)
from .enums import (
    CallPut,
    DayCount,
    DealStatus,
    Direction,
    EngineType,
    InOut,
    ProductType,
    UpDown,
    sign_of,
)


@dataclass
class PriceResult:
    price: float
    present_notional: float
    status: str
    greeks: dict[str, float]
    chart: dict[str, Any]
    meta: dict[str, Any] = field(default_factory=dict)
    current_pnl: Optional[float] = None

    def to_dict(self) -> dict:
        d = {
            "price": self.price,
            "present_notional": self.present_notional,
            "status": self.status,
            "greeks": self.greeks,
            "chart": self.chart,
            "meta": self.meta,
        }
        if self.current_pnl is not None:
            d["current_pnl"] = self.current_pnl
        return d


def _f(spec: dict, key: str, default=None):
    v = spec.get(key, default)
    return default if v is None else v


def _parse_date(v) -> date:
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def _df(
    r: float,
    day_count: DayCount | str,
    d0: date,
    d1: date,
    cal: TradingCalendarView,
) -> float:
    """现金流贴现因子: 使用所选 day_count 年化 (与票息应计口径一致)。

    GBM 路径仍用交易日网格 (business_offset / t_step); 扩散时钟与 DF 刻度可不同。
    """
    if d1 <= d0:
        return 1.0
    return float(math.exp(-r * year_fraction(day_count, d0, d1, cal)))


def _effective_start(start: date, cal: TradingCalendarView) -> date:
    return cal.roll(start, "following") or start


def _effective_maturity(maturity: date, cal: TradingCalendarView) -> date:
    """到期日按 following 递延到交易日（与观察日递延口径一致）；周末/节假日到期顺延至下一交易日。"""
    return cal.roll(maturity, "following") or maturity


def _auto_s0(spec: dict, market: Optional[pd.Series], eff_start: date) -> float:
    """起始日(递延后)真实收盘价; 无行情则回退入参 s0。"""
    if market is not None and not market.empty:
        sub = market[market.index.date <= eff_start]
        if not sub.empty:
            return float(sub.iloc[-1])
    return float(spec["s0"])


@dataclass(frozen=True)
class _HistoryState:
    """四产品统一的历史状态模型 (只描述 <= 估值日/到期日已知的事实，不含未来函数)。"""

    product: ProductType
    valuation: date
    close_known: bool
    history_cutoff: date
    has_market: bool
    history_complete: bool
    spot: Optional[float]
    spot_date: Optional[date]
    expired: bool
    maturity_spot: Optional[float]
    ki_touched: bool = False
    first_ki_date: Optional[date] = None
    first_ki_level: Optional[float] = None
    ko_touched: bool = False
    ko_date: Optional[date] = None
    ko_level: Optional[float] = None
    barrier_touched: bool = False
    first_touch_date: Optional[date] = None
    first_touch_level: Optional[float] = None
    rebounded: bool = False
    status: str = DealStatus.ALIVE.value
    events: tuple[dict[str, Any], ...] = ()
    warnings: tuple[str, ...] = ()


def _parse_engine(spec: dict) -> EngineType:
    raw = spec.get("engine", "mc")
    try:
        return EngineType(raw)
    except ValueError as exc:
        raise ValueError(f"未知定价引擎: {raw}；可选 mc/analytic/quad（pde 尚未实现）") from exc


def _validate_engine_capabilities(spec: dict, product: ProductType, engine: EngineType) -> None:
    """明确引擎真实能力，禁止把不支持的能力静默降级或忽略。"""
    if engine == EngineType.PDE:
        raise ValueError(
            "PDE 定价引擎尚未实现，不能静默降级为蒙特卡洛；请显式选择 engine=mc/analytic/quad。"
        )
    if engine in (EngineType.ANALYTIC, EngineType.QUAD):
        if product in (ProductType.SNOWBALL, ProductType.PHOENIX):
            raise ValueError(
                "analytic/quad 引擎仅支持障碍与气囊；雪球/凤凰的路径依赖敲入敲出与多期派息请使用 engine=mc。"
            )
        if product == ProductType.BARRIER and str(spec.get("rebate_mode") or "fixed").lower() == "annualized":
            raise ValueError(
                "analytic/quad 引擎不支持 rebate_mode='annualized' 的年化累计返还与敲出返还时点；请使用 engine=mc。"
            )


def _valuation_close_known(spec: dict, cal: TradingCalendarView, valuation: date) -> bool:
    """估值日当天收盘是否已知；显式入参只作用于 spec 自身 valuation_date。"""
    explicit = spec.get("valuation_close_known")
    if explicit is not None:
        spec_vd = spec.get("valuation_date")
        if spec_vd is None or _parse_date(spec_vd) == valuation:
            return bool(explicit)
    today = date.today()
    if valuation < today:
        return True
    if valuation > today:
        return False
    # 当天: 周末/节假日无当日收盘; 交易日默认尚未确认（service 按 15:10 或显式入参确认）
    return not cal.is_trading_day(valuation)


def _history_cutoff_date(cal: TradingCalendarView, valuation: date, close_known: bool) -> date:
    if cal.is_trading_day(valuation):
        if close_known:
            return valuation
        prev = cal.prev_trading_day(valuation, inclusive=False)
        return prev or (valuation - timedelta(days=1))
    prev = cal.prev_trading_day(valuation, inclusive=True)
    return prev or valuation


def _validate_history_coverage(
    market: Optional[pd.Series],
    cal: TradingCalendarView,
    eff_start: date,
    cutoff: date,
) -> None:
    """历史行情不足时给出清晰中文错误，避免把缺失日误当作休市/未触碰。"""
    if market is None or market.empty or cutoff < eff_start:
        return
    m = market.dropna()
    if m.empty:
        raise ValueError(
            "历史行情不足：已提供行情序列但收盘价全部缺失，无法还原历史敲入/敲出状态。"
        )
    date_set: set[date] = set()
    for ts in m.index:
        if isinstance(ts, date) and not isinstance(ts, datetime):
            date_set.add(ts)
        else:
            date_set.add(pd.Timestamp(ts).date())
    sessions = cal.sessions_in(eff_start, cutoff, include_start=True, include_end=True)
    missing = [d for d in sessions if d not in date_set]
    if missing:
        head = ", ".join(d.isoformat() for d in missing[:3])
        raise ValueError(
            f"历史行情不足：缺少 {head} 等 {len(missing)} 个交易日的收盘价，"
            "无法还原历史敲入/敲出触碰；请补充完整行情或使用已确认的估值日。"
        )


def _series_levels(series: Optional[pd.Series]) -> dict[date, float]:
    levels: dict[date, float] = {}
    if series is None:
        return levels
    for ts, val in series.items():
        try:
            f = float(val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(f):
            continue
        d = ts.date() if hasattr(ts, "date") else pd.Timestamp(ts).date()
        levels[d] = f
    return levels


def _derive_history_state(
    spec: dict,
    cal: TradingCalendarView,
    s0: float,
    start: date,
    maturity: date,
    valuation: date,
    *,
    close_known: bool,
    history_cutoff: date,
    rebased: Optional[pd.Series],
    has_market: bool,
    history_complete: bool,
) -> _HistoryState:
    product = ProductType(spec["product_type"])
    levels_all = _series_levels(rebased)
    known_levels = {d: v for d, v in levels_all.items() if d <= history_cutoff}
    event_cutoff = min(history_cutoff, maturity) if valuation >= maturity else history_cutoff
    levels = {d: v for d, v in known_levels.items() if d <= event_cutoff}
    hist_items = sorted((d, v) for d, v in levels.items() if d >= start)
    event_items = [(d, v) for d, v in hist_items if d > start]

    spot_date = max(known_levels) if known_levels else None
    spot = known_levels[spot_date] if spot_date is not None else None
    expired = valuation >= maturity
    maturity_spot: Optional[float] = None
    if expired:
        mat_dates = [d for d in known_levels if d <= maturity]
        if mat_dates:
            maturity_spot = known_levels[max(mat_dates)]

    events: list[dict[str, Any]] = []
    ki_touched = False
    first_ki_date: Optional[date] = None
    first_ki_level: Optional[float] = None
    ko_touched = False
    ko_date: Optional[date] = None
    ko_level: Optional[float] = None
    barrier_touched = False
    first_touch_date: Optional[date] = None
    first_touch_level: Optional[float] = None
    rebounded = False
    already_ki_input = bool(spec.get("already_ki", False))

    def _lvl(pct_key: str, default: float) -> float:
        return s0 * float(_f(spec, pct_key, default)) / 100.0

    if product in (ProductType.SNOWBALL, ProductType.PHOENIX):
        ko_barrier = _lvl("ko_barrier_pct", 103.0)
        ki_barrier = _lvl("ki_barrier_pct", 75.0)
        ko_obs = _resolve_ko_dates(spec, cal, start, maturity)
        for od in ko_obs:
            if od > event_cutoff:
                break
            if od <= start:
                continue
            lvl = levels.get(od)
            if lvl is not None and lvl >= ko_barrier:
                ko_touched = True
                ko_date = od
                ko_level = lvl
                events.append({
                    "type": "knock_out", "date": od.isoformat(),
                    "level": round(lvl, 4), "terminated": True,
                })
                break
        ki_limit = ko_date if (ko_touched and ko_date is not None) else event_cutoff
        for d, v in event_items:
            if d > ki_limit:
                break
            if ko_touched and ko_date is not None and d >= ko_date:
                break
            if v < ki_barrier:
                first_ki_date = d
                first_ki_level = v
                break
        if ko_touched and first_ki_date is not None and ko_date is not None and first_ki_date >= ko_date:
            first_ki_date = None
            first_ki_level = None
        ki_touched = bool(already_ki_input or first_ki_date is not None)
        if first_ki_date is not None:
            events.insert(0, {
                "type": "knock_in", "date": first_ki_date.isoformat(),
                "level": round(float(first_ki_level), 4),
            })
        if ki_touched and not expired and not ko_touched and spot is not None:
            rebounded = spot > ki_barrier
        if ko_touched:
            status = DealStatus.KNOCKED_OUT.value
        elif expired:
            status = DealStatus.EXPIRED.value
        elif ki_touched:
            status = DealStatus.KNOCKED_IN.value
        else:
            status = DealStatus.ALIVE.value

    elif product == ProductType.AIRBAG:
        barrier = _lvl("barrier_pct", 70.0)
        for d, v in event_items:
            if v <= barrier:
                barrier_touched = True
                first_touch_date = d
                first_touch_level = v
                first_ki_date = d
                first_ki_level = v
                break
        if already_ki_input and not barrier_touched:
            barrier_touched = True
        ki_touched = bool(barrier_touched or already_ki_input)
        if first_ki_date is not None:
            events.append({
                "type": "knock_in", "date": first_ki_date.isoformat(),
                "level": round(float(first_ki_level), 4),
            })
        if barrier_touched and not expired and spot is not None:
            rebounded = spot > barrier
        if expired:
            status = DealStatus.EXPIRED.value
        elif ki_touched:
            status = DealStatus.KNOCKED_IN.value
        else:
            status = DealStatus.ALIVE.value

    else:  # BARRIER
        barrier = _lvl("barrier_pct", 110.0)
        updown = UpDown(spec.get("updown", "up"))
        inout = InOut(spec.get("inout", "out"))
        rebate_mode = str(spec.get("rebate_mode") or "fixed").lower()
        if rebate_mode == "annualized":
            obs = _resolve_ko_dates(spec, cal, start, maturity)
            candidates: list[tuple[date, float]] = []
            for od in obs:
                if od > event_cutoff:
                    break
                if od <= start:
                    continue
                if od in levels:
                    candidates.append((od, levels[od]))
        else:
            candidates = event_items
        touch_date: Optional[date] = None
        touch_level: Optional[float] = None
        for d, v in candidates:
            hit = (v >= barrier) if updown == UpDown.UP else (v <= barrier)
            if hit:
                touch_date = d
                touch_level = v
                break
        if touch_date is not None:
            barrier_touched = True
            first_touch_date = touch_date
            first_touch_level = touch_level
            if inout == InOut.OUT:
                ko_touched = True
                ko_date = touch_date
                ko_level = touch_level
                events.append({
                    "type": "knock_out", "date": touch_date.isoformat(),
                    "level": round(float(touch_level), 4), "terminated": True,
                })
            else:
                ki_touched = True
                first_ki_date = touch_date
                first_ki_level = touch_level
                events.append({
                    "type": "knock_in", "date": touch_date.isoformat(),
                    "level": round(float(touch_level), 4),
                })
        elif already_ki_input and inout == InOut.IN:
            ki_touched = True
            barrier_touched = True
        if barrier_touched and not expired and not ko_touched and spot is not None:
            rebounded = (spot < barrier) if updown == UpDown.UP else (spot > barrier)
        if ko_touched:
            status = DealStatus.KNOCKED_OUT.value
        elif expired:
            status = DealStatus.EXPIRED.value
        elif ki_touched:
            status = DealStatus.KNOCKED_IN.value
        else:
            status = DealStatus.ALIVE.value

    if expired and not ko_touched:
        events.append({
            "type": "expired",
            "date": maturity.isoformat(),
            "level": round(float(maturity_spot), 4) if maturity_spot is not None else None,
            "terminated": True,
        })

    warnings: list[str] = []
    if not has_market:
        warnings.append("未提供覆盖起始日至估值日的历史行情，无法核验历史触碰；仅按入参 already_ki/spot 定价")
    return _HistoryState(
        product=product,
        valuation=valuation,
        close_known=close_known,
        history_cutoff=history_cutoff,
        has_market=has_market,
        history_complete=bool(history_complete and has_market),
        spot=spot,
        spot_date=spot_date,
        expired=expired,
        maturity_spot=maturity_spot,
        ki_touched=ki_touched,
        first_ki_date=first_ki_date,
        first_ki_level=first_ki_level,
        ko_touched=ko_touched,
        ko_date=ko_date,
        ko_level=ko_level,
        barrier_touched=barrier_touched,
        first_touch_date=first_touch_date,
        first_touch_level=first_touch_level,
        rebounded=rebounded,
        status=status,
        events=tuple(events),
        warnings=tuple(warnings),
    )


def _build_history_state(
    spec: dict,
    cal: TradingCalendarView,
    market: Optional[pd.Series],
    valuation: date,
    *,
    s0: float,
    start: date,
    maturity: date,
    close_known: Optional[bool] = None,
    rebased: Optional[pd.Series] = None,
    validate: bool = True,
) -> _HistoryState:
    ck = _valuation_close_known(spec, cal, valuation) if close_known is None else bool(close_known)
    cutoff = _history_cutoff_date(cal, valuation, ck)
    needed_cutoff = min(cutoff, maturity) if valuation >= maturity else cutoff
    market_present = market is not None and not market.empty
    if validate and market_present and needed_cutoff >= start:
        _validate_history_coverage(market, cal, start, needed_cutoff)
    if cutoff < start:
        rebased = None
    elif rebased is None and market_present:
        rebased = _rebased_series(market, start, s0)
    has_market = rebased is not None and not rebased.empty
    return _derive_history_state(
        spec, cal, s0, start, maturity, valuation,
        close_known=ck, history_cutoff=cutoff, rebased=rebased,
        has_market=has_market, history_complete=has_market,
    )


def _state_meta(state: Optional[_HistoryState]) -> dict[str, Any]:
    if state is None:
        return {}
    return {
        "valuation_close_known": bool(state.close_known),
        "history_cutoff": state.history_cutoff.isoformat(),
        "history_complete": bool(state.history_complete),
        "already_ki": bool(state.ki_touched),
        "already_ko": bool(state.ko_touched),
        "barrier_touched": bool(state.barrier_touched),
        "historical_rebound": bool(state.rebounded),
        "historical_first_ki_date": state.first_ki_date.isoformat() if state.first_ki_date else None,
        "historical_first_touch_date": state.first_touch_date.isoformat() if state.first_touch_date else None,
        "history_warnings": list(state.warnings),
    }


# ---------------------------------------------------------------------------
# 单次定价 (给定估值日/spot/vol/r), 供 base + Greeks 复用
# ---------------------------------------------------------------------------
def _payment_date_iso(cal: TradingCalendarView, event_date: Any) -> Optional[str]:
    """事件对应的支付/结算日：观察日之后的下一个交易日（T+1，遇休市顺延）。

    若日历视图未覆盖到下一交易日（理论上不会发生：视图两端各留 21 天缓冲），返回 None
    而不是退化成观察日当日（T+0 会误导结算日期）。
    """
    if not event_date:
        return None
    try:
        d = date.fromisoformat(str(event_date)[:10])
    except ValueError:
        return None
    nxt = cal.next_trading_day(d, inclusive=False)
    return nxt.isoformat() if nxt is not None else None


def _price_once(
    spec: dict,
    cal: TradingCalendarView,
    *,
    spot: float,
    r: float,
    vol: float,
    q: float,
    valuation: date,
    seed: int,
    return_paths: bool = False,
    state: Optional[_HistoryState] = None,
):
    product = ProductType(spec["product_type"])
    engine = _parse_engine(spec)
    _validate_engine_capabilities(spec, product, engine)
    s0 = float(spec["s0"])
    notional = float(spec["notional"])
    maturity = _parse_date(spec["maturity_date"])
    start = _parse_date(spec["start_date"])
    # 起止日与观察日同口径：非交易日按 following 递延到交易日（周末/长假定节假日到期顺延）。
    maturity = _effective_maturity(maturity, cal)
    start = _effective_start(start, cal)
    day_count = DayCount(spec.get("day_count") or "ACT365")
    # 金标准双时钟：票息/补偿默认 ACT365，折现与路径步长默认 BUS252；显式指定时按指定口径。
    coupon_day_count = DayCount(spec.get("coupon_day_count") or "ACT365")
    discount_day_count = DayCount(spec.get("discount_day_count") or "BUS252")
    t_step = int(spec.get("t_step_per_year", 252))
    n_paths = int(spec.get("n_paths", 100_000))
    dt = 1.0 / t_step

    if valuation >= maturity:
        # 已到期: 返回 0 时间价值(内在价值在 status/chart 中另行处理)
        empty = np.full((1, 1), spot)
        return (0.0, empty) if return_paths else 0.0

    n_steps = cal.business_offset(valuation, maturity)
    if n_steps <= 0:
        return (0.0, None) if return_paths else 0.0
    # 扩散用交易日时钟; 现金流 DF 用 day_count (见 _df)
    t_year = n_steps / t_step
    mat_discount = _df(r, discount_day_count, valuation, maturity, cal)
    sgn = sign_of(spec.get("direction", "buy"))

    def _lvl(pct) -> float:
        return s0 * float(pct) / 100.0

    # ---- 解析解/积分法 (障碍/气囊) ----
    if engine in (EngineType.ANALYTIC, EngineType.QUAD) and product in (ProductType.BARRIER, ProductType.AIRBAG):
        t_year = year_fraction(discount_day_count, valuation, maturity, cal)
        strike = _lvl(_f(spec, "strike_pct", 100))
        barrier = _lvl(_f(spec, "barrier_pct", 110 if product == ProductType.BARRIER else 70))
        if product == ProductType.BARRIER:
            updown = UpDown(spec.get("updown", "up"))
            inout = InOut(spec.get("inout", "out"))
            callput = CallPut(spec.get("callput", "call"))
            parti = float(_f(spec, "parti", 1.0))
            touched_hist = bool(state.barrier_touched if state is not None else spec.get("already_ki", False))
            ko_hist = bool(state.ko_touched) if (state is not None and inout == InOut.OUT) else False
            if inout == InOut.OUT and ko_hist:
                pv = 0.0
            elif inout == InOut.IN and touched_hist:
                if engine == EngineType.QUAD:
                    pv_unit = eng.vanilla_quad(
                        s=spot, strike=strike, r=r, q=q, vol=vol, t=t_year, callput=callput,
                    )
                else:
                    pv_unit = eng.vanilla_bs(
                        s=spot, strike=strike, r=r, q=q, vol=vol, t=t_year, callput=callput,
                    )
                pv = sgn * parti * pv_unit / s0 * notional
            else:
                if engine == EngineType.QUAD:
                    pv_unit = eng.barrier_quad(
                        s=spot, strike=strike, barrier=barrier,
                        rebate=float(_f(spec, "rebate", 0.0)),
                        updown=updown, inout=inout, callput=callput,
                        r=r, q=q, vol=vol, t=t_year,
                    )
                else:
                    pv_unit = eng.barrier_analytic(
                        s=spot, strike=strike, barrier=barrier,
                        rebate=float(_f(spec, "rebate", 0.0)),
                        updown=updown, inout=inout, callput=callput,
                        r=r, q=q, vol=vol, t=t_year,
                    )
                pv = sgn * parti * pv_unit / s0 * notional
        else:
            knockin_parti = float(_f(spec, "knockin_parti", 1.0))
            call_parti = float(_f(spec, "call_parti", 1.0))
            reset_call_parti = float(_f(spec, "reset_call_parti", 1.0))
            touched_hist = bool(state.ki_touched if state is not None else spec.get("already_ki", False))
            if touched_hist:
                # 一旦历史触碰过敲入障碍，即使未到期反弹，后续只取决于到期价与行权价
                if engine == EngineType.QUAD:
                    c_val = eng.vanilla_quad(s=spot, strike=strike, r=r, q=q, vol=vol, t=t_year, callput=CallPut.CALL)
                    p_val = eng.vanilla_quad(s=spot, strike=strike, r=r, q=q, vol=vol, t=t_year, callput=CallPut.PUT)
                else:
                    c_val = eng.vanilla_bs(s=spot, strike=strike, r=r, q=q, vol=vol, t=t_year, callput=CallPut.CALL)
                    p_val = eng.vanilla_bs(s=spot, strike=strike, r=r, q=q, vol=vol, t=t_year, callput=CallPut.PUT)
                pv_unit = reset_call_parti * c_val - knockin_parti * p_val
            else:
                if engine == EngineType.QUAD:
                    pv_unit = eng.airbag_quad(
                        s=spot, strike=strike, barrier=barrier,
                        knockin_parti=knockin_parti, call_parti=call_parti,
                        reset_call_parti=reset_call_parti, r=r, q=q, vol=vol, t=t_year,
                    )
                else:
                    pv_unit = eng.airbag_analytic(
                        s=spot, strike=strike, barrier=barrier,
                        knockin_parti=knockin_parti, call_parti=call_parti,
                        reset_call_parti=reset_call_parti, r=r, q=q, vol=vol, t=t_year,
                    )
            pv = sgn * pv_unit / s0 * notional
        if return_paths:
            steps = np.arange(n_steps + 1)
            fwd = spot * np.exp((r - q) * steps * dt)
            return pv, fwd
        return pv

    # ---- 蒙特卡洛 (分批, 内存受控) ----
    if product == ProductType.SNOWBALL:
        ko_future = [d for d in _resolve_ko_dates(spec, cal, start, maturity) if d > valuation]
        ko_idx = np.array([cal.business_offset(valuation, d) for d in ko_future], dtype=int)
        coupon_out = float(_f(spec, "coupon_out", 0.0))
        coupon_div = float(_f(spec, "coupon_div", coupon_out))
        ko_amounts = np.array([coupon_out * year_fraction(coupon_day_count, start, d, cal) * notional for d in ko_future])
        ko_discounts = np.array([_df(r, discount_day_count, valuation, d, cal) for d in ko_future])
        maturity_div_amount = coupon_div * year_fraction(coupon_day_count, start, maturity, cal) * notional
        ko_barrier = _lvl(_f(spec, "ko_barrier_pct", 103))
        ki_barrier = _lvl(_f(spec, "ki_barrier_pct", 75))
        ki_strike = _lvl(_f(spec, "ki_strike_pct", 80))
        already = bool(state.ki_touched if state is not None else spec.get("already_ki", False))

        def payoff_fn(paths):
            return eng.snowball_payoff(
                paths, ko_obs_idx=ko_idx, ko_barrier=ko_barrier, ko_coupon_amounts=ko_amounts,
                ko_discounts=ko_discounts, ki_barrier=ki_barrier, ki_strike=ki_strike, s0=s0,
                notional=notional, maturity_div_amount=maturity_div_amount,
                maturity_discount=mat_discount, already_ki=already,
            )

    elif product == ProductType.PHOENIX:
        ko_future = [d for d in _resolve_ko_dates(spec, cal, start, maturity) if d > valuation]
        obs_idx = np.array([cal.business_offset(valuation, d) for d in ko_future], dtype=int)
        period_coupon = float(_f(spec, "period_coupon", 0.0)) * notional
        discounts = np.array([_df(r, discount_day_count, valuation, d, cal) for d in ko_future])
        ko_barrier = _lvl(_f(spec, "ko_barrier_pct", 103))
        coupon_barrier = _lvl(_f(spec, "coupon_barrier_pct", _f(spec, "ki_barrier_pct", 75)))
        ki_barrier = _lvl(_f(spec, "ki_barrier_pct", 75))
        ki_strike = _lvl(_f(spec, "ki_strike_pct", 80))
        already = bool(state.ki_touched if state is not None else spec.get("already_ki", False))

        def payoff_fn(paths):
            return eng.phoenix_payoff(
                paths, obs_idx=obs_idx, ko_barrier=ko_barrier, coupon_barrier=coupon_barrier,
                period_coupon_amount=period_coupon, period_discounts=discounts, ki_barrier=ki_barrier,
                ki_strike=ki_strike, s0=s0, notional=notional, maturity_discount=mat_discount,
                already_ki=already,
            )

    elif product == ProductType.AIRBAG:
        strike = _lvl(_f(spec, "strike_pct", 100))
        barrier = _lvl(_f(spec, "barrier_pct", 70))
        kip = float(_f(spec, "knockin_parti", 1.0))
        cp = float(_f(spec, "call_parti", 1.0))
        rcp = float(_f(spec, "reset_call_parti", 1.0))
        discrete = bool(spec.get("discrete_obs", True))
        already = bool(state.ki_touched if state is not None else spec.get("already_ki", False))

        def payoff_fn(paths):
            return eng.airbag_payoff(
                paths, strike=strike, barrier=barrier, knockin_parti=kip, call_parti=cp,
                reset_call_parti=rcp, s0=s0, notional=notional, discount=mat_discount, discrete=discrete,
                already_ki=already,
            )

    else:  # BARRIER
        strike = _lvl(_f(spec, "strike_pct", 100))
        barrier = _lvl(_f(spec, "barrier_pct", 110))
        parti = float(_f(spec, "parti", 1.0))
        rebate_mode = str(spec.get("rebate_mode") or "fixed").lower()
        updown = UpDown(spec.get("updown", "up"))
        inout = InOut(spec.get("inout", "out"))
        callput = CallPut(spec.get("callput", "call"))
        discrete = bool(spec.get("discrete_obs", True))
        already_touched = bool(state.barrier_touched if state is not None else False)

        if rebate_mode == "annualized":
            rebate_rate = float(_f(spec, "rebate_rate", _f(spec, "rebate", 0.0)))
            ko_future = [d for d in _resolve_ko_dates(spec, cal, start, maturity) if d > valuation]
            ko_obs_idx = np.array([cal.business_offset(valuation, d) for d in ko_future], dtype=int)
            ko_rebate_amounts = np.array([
                rebate_rate * year_fraction(coupon_day_count, start, d, cal) * notional
                for d in ko_future
            ], dtype=float)
            ko_discounts = np.array([
                _df(r, discount_day_count, valuation, d, cal)
                for d in ko_future
            ], dtype=float)
            rebate_amt = float(ko_rebate_amounts[-1]) if len(ko_rebate_amounts) else 0.0

            def payoff_fn(paths):
                return eng.barrier_payoff(
                    paths, strike=strike, barrier=barrier, rebate=rebate_amt, parti=parti,
                    updown=updown, inout=inout, callput=callput, s0=s0, notional=notional,
                    discount=mat_discount, discrete=discrete, rebate_mode="annualized",
                    ko_obs_idx=ko_obs_idx, ko_rebate_amounts=ko_rebate_amounts,
                    ko_discounts=ko_discounts, already_touched=already_touched,
                )
        else:
            # fixed 模式：rebate 与 analytic(parti * 含 rebate 的单位价)对齐: 也乘 parti
            rebate_amt = float(_f(spec, "rebate", 0.0)) / s0 * notional * parti
            step_discounts = None
            future_sessions = cal.sessions_in(valuation, maturity, include_start=False, include_end=True)
            if len(future_sessions) == n_steps:
                step_discounts = np.concatenate((
                    np.array([1.0], dtype=float),
                    np.array([_df(r, discount_day_count, valuation, d, cal) for d in future_sessions], dtype=float),
                ))

            def payoff_fn(paths):
                return eng.barrier_payoff(
                    paths, strike=strike, barrier=barrier, rebate=rebate_amt, parti=parti,
                    updown=updown, inout=inout, callput=callput, s0=s0, notional=notional,
                    discount=mat_discount, discrete=discrete, rebate_mode="fixed",
                    already_touched=already_touched, step_discounts=step_discounts,
                )

    batch = int(spec.get("mc_batch", 20000))
    mean_pv, mean_path = eng.mc_expectation(
        spot=spot, r=r, q=q, vol=vol, n_steps=n_steps, dt=dt, n_paths=n_paths,
        payoff_fn=payoff_fn, seed=seed, batch=batch, want_mean_path=return_paths,
    )
    pv = sgn * mean_pv
    if return_paths:
        return pv, mean_path
    return pv


def _resolve_ko_dates(spec: dict, cal: TradingCalendarView, start: date, maturity: date) -> list[date]:
    explicit = spec.get("ko_observation_dates")
    lock = int(spec.get("lock_term_months", 0))
    if explicit:
        lock_end = start
        if lock > 0:
            from .calendar import _add_months
            lock_end = _add_months(start, lock)
        dates = []
        seen = set()
        for v in explicit:
            d = _parse_date(v)
            if d <= lock_end:
                continue
            rd = cal.roll(d, "following")
            if rd and rd not in seen and rd <= maturity:
                seen.add(rd)
                dates.append(rd)
        mat = cal.roll(maturity, "following") or maturity
        if mat not in seen:
            dates.append(mat)
        dates.sort()
        return dates
    return gen_ko_observation_dates(
        start, maturity, cal,
        freq_months=int(spec.get("ko_freq_months", 1)),
        lock_term_months=lock,
    )


# ---------------------------------------------------------------------------
# Greeks (bump-and-reprice + 公共随机数)
# ---------------------------------------------------------------------------
def _compute_greeks(
    spec, cal, *, spot, r, vol, q, valuation, seed, base_pv, state: Optional[_HistoryState] = None
) -> dict[str, float]:
    """Greeks bump-and-reprice。

    差分口径说明：
    - Delta / Gamma / Vega / Rho 使用中心差分(两点对称扰动)，一阶截断项相互抵消，精度 O(h^2)，
      代价是需要两次重定价；Gamma 复用基准 PV。
    - Theta 使用向前一个交易日的单边差分：估值日向前移动会越过观察日/到期边界，且不能使用
      未来行情还原历史状态；单边差分截断误差为 O(h)，与中心差分口径不同，spot 保持不变。
    - 所有重定价共享 seed(公共随机数)并透传同一份历史状态(已敲入/已敲出/已触碰)，避免基准 PV 与 Greeks 状态不一致。
    """
    h = max(spot * 0.01, 1e-6)
    dv = 0.01
    dr = 1e-4

    def P(**kw):
        # 中心差分用于 spot/vol/r；theta 传入 valuation=nxt 时仍沿用基准历史状态，禁止读取估值日之后的行情
        return _price_once(
            spec, cal, spot=kw.get("spot", spot), r=kw.get("r", r),
            vol=kw.get("vol", vol), q=q, valuation=kw.get("valuation", valuation),
            seed=seed, state=state,
        )

    p_up = P(spot=spot + h)
    p_dn = P(spot=spot - h)
    delta = (p_up - p_dn) / (2 * h)
    gamma = (p_up - 2 * base_pv + p_dn) / (h * h)

    v_up = P(vol=vol + dv)
    v_dn = P(vol=max(vol - dv, 1e-4))
    vega = (v_up - v_dn) / 2.0            # 每 1 个百分点(0.01)波动率

    r_up = P(r=r + dr)
    r_dn = P(r=r - dr)
    rho = (r_up - r_dn) / (2 * dr) * 0.01  # 每 1 个百分点无风险利率

    # theta: 单边(向前)差分到下一交易日; spot 不变, 不使用未来行情
    nxt = cal.next_trading_day(valuation, inclusive=False)
    if nxt is not None and nxt < _parse_date(spec["maturity_date"]):
        days = max((nxt - valuation).days, 1)
        p_next = P(valuation=nxt)
        theta = (p_next - base_pv) / days   # 每自然日
    else:
        theta = 0.0

    return {
        "delta": float(delta),
        "gamma": float(gamma),
        "vega": float(vega),
        "theta": float(theta),
        "rho": float(rho),
    }


# ---------------------------------------------------------------------------
# 现状判定 + 示意图
# ---------------------------------------------------------------------------
def _rebased_series(market: Optional[pd.Series], start: date, s0: float) -> Optional[pd.Series]:
    if market is None or market.empty:
        return None
    m = market.dropna()
    if m.empty:
        return None
    base_idx = m.index[m.index <= pd.Timestamp(start)]
    if len(base_idx) == 0:
        # 起始日之前没有可用基价时不得取未来首个值做重基准
        return None
    base = float(m.loc[base_idx[-1]])
    if base == 0 or not math.isfinite(base):
        return None
    return m / base * s0


def _level_on_date(rebased: Optional[pd.Series], d: date) -> Optional[float]:
    """事件日挂钩指数(重基准后)收盘。"""
    if rebased is None or rebased.empty:
        return None
    ts = pd.Timestamp(d)
    if ts in rebased.index:
        return float(rebased.loc[ts])
    sub = rebased[rebased.index.date == d]
    if not sub.empty:
        return float(sub.iloc[-1])
    prior = rebased[rebased.index <= ts]
    if not prior.empty:
        return float(prior.iloc[-1])
    return None


def _spot_raw(market: Optional[pd.Series], vd: date, fallback: float) -> float:
    if market is None or market.empty:
        return fallback
    sub = market[market.index.date <= vd]
    if sub.empty:
        return fallback
    return float(sub.iloc[-1])


def _detect_status(
    spec, cal, s0, start, maturity, valuation, rebased: Optional[pd.Series]
) -> tuple[str, list[dict], Optional[float], Optional[date], Optional[date]]:
    """返回 (status, events, spot_val, ko_event_date, first_ki_date)。

    统一走 _derive_history_state；不原地修改入参 spec。
    """
    spec_copy = dict(spec)
    close_known = _valuation_close_known(spec_copy, cal, valuation)
    cutoff = _history_cutoff_date(cal, valuation, close_known)
    state = _derive_history_state(
        spec_copy, cal, float(s0), start, maturity, valuation,
        close_known=close_known, history_cutoff=cutoff, rebased=rebased,
        has_market=rebased is not None and not rebased.empty,
        history_complete=rebased is not None and not rebased.empty,
    )
    spot_val = state.spot if state.has_market else None
    return state.status, list(state.events), spot_val, state.ko_date, state.first_ki_date


def _phoenix_accrued_coupons_pv(
    spec: dict,
    cal: TradingCalendarView,
    rebased: Optional[pd.Series],
    s0: float,
    *,
    end_date: date,
    asof: date,
) -> float:
    """凤凰已派期间票息现值 (asof 视角); 观察日点位 >= 派息障碍则计入。"""
    start = _effective_start(_parse_date(spec["start_date"]), cal)
    maturity = _effective_maturity(_parse_date(spec["maturity_date"]), cal)
    discount_day_count = DayCount(spec.get("discount_day_count") or "BUS252")
    notional = float(spec["notional"])
    r = float(spec["r"])
    period = float(_f(spec, "period_coupon", 0.0)) * notional
    coupon_line = s0 * float(_f(spec, "coupon_barrier_pct", _f(spec, "ki_barrier_pct", 75))) / 100.0
    total = 0.0
    for od in _resolve_ko_dates(spec, cal, start, maturity):
        if od > end_date:
            break
        lvl = _level_on_date(rebased, od)
        if lvl is None:
            continue
        if lvl >= coupon_line:
            total += period * _df(r, discount_day_count, asof, od, cal)
    return total


def _knocked_out_pv(
    spec: dict,
    cal: TradingCalendarView,
    s0: float,
    ko_date: date,
    *,
    rebased: Optional[pd.Series] = None,
    state: Optional[_HistoryState] = None,
) -> float:
    """已敲出终止: 锁定票息/年化返还现值 (雪球/凤凰/障碍)。"""
    product = ProductType(spec["product_type"])
    start = _parse_date(spec["start_date"])
    coupon_day_count = DayCount(spec.get("coupon_day_count") or "ACT365")
    discount_day_count = DayCount(spec.get("discount_day_count") or "BUS252")
    notional = float(spec["notional"])
    r = float(spec["r"])
    sgn = sign_of(spec.get("direction", "buy"))
    if product == ProductType.PHOENIX:
        # 与 phoenix_payoff 一致: 观察日先派息再判定敲出; DF 相对起始日(与雪球锁定口径一致)
        return sgn * _phoenix_accrued_coupons_pv(
            spec, cal, rebased, s0, end_date=ko_date, asof=start,
        )
    if product == ProductType.BARRIER:
        rebate_mode = str(spec.get("rebate_mode") or "fixed").lower()
        if rebate_mode == "annualized":
            rebate_rate = float(_f(spec, "rebate_rate", _f(spec, "rebate", 0.0)))
            amt = rebate_rate * year_fraction(coupon_day_count, start, ko_date, cal) * notional
            return sgn * amt * _df(r, discount_day_count, start, ko_date, cal)
        rebate_amt = float(_f(spec, "rebate", 0.0)) / s0 * notional * float(_f(spec, "parti", 1.0))
        return sgn * rebate_amt * _df(r, discount_day_count, start, ko_date, cal)
    if product == ProductType.SNOWBALL:
        coupon_out = float(_f(spec, "coupon_out", 0.0))
        yf = year_fraction(coupon_day_count, start, ko_date, cal)
        return sgn * coupon_out * notional * yf * _df(r, discount_day_count, start, ko_date, cal)
    return 0.0


def _airbag_barrier_maturity_pv(
    spec: dict,
    market: Optional[pd.Series],
    s0: float,
    maturity: date,
) -> float:
    """气囊/障碍到期内在价值: 复用 payoff (discount=1)。"""
    product = ProductType(spec["product_type"])
    notional = float(spec["notional"])
    sgn = sign_of(spec.get("direction", "buy"))
    final_spot = _spot_raw(market, maturity, s0)
    # 单路径: [估值占位, 到期]; discrete 监控用 paths[:,1:]
    paths = np.array([[final_spot, final_spot]], dtype=float)

    def _lvl(pct) -> float:
        return s0 * float(pct) / 100.0

    if product == ProductType.AIRBAG:
        pay = eng.airbag_payoff(
            paths,
            strike=_lvl(_f(spec, "strike_pct", 100)),
            barrier=_lvl(_f(spec, "barrier_pct", 70)),
            knockin_parti=float(_f(spec, "knockin_parti", 1.0)),
            call_parti=float(_f(spec, "call_parti", 1.0)),
            reset_call_parti=float(_f(spec, "reset_call_parti", 1.0)),
            s0=s0,
            notional=notional,
            discount=1.0,
            discrete=bool(spec.get("discrete_obs", True)),
        )
    else:
        parti = float(_f(spec, "parti", 1.0))
        rebate_amt = float(_f(spec, "rebate", 0.0)) / s0 * notional * parti
        pay = eng.barrier_payoff(
            paths,
            strike=_lvl(_f(spec, "strike_pct", 100)),
            barrier=_lvl(_f(spec, "barrier_pct", 110)),
            rebate=rebate_amt,
            parti=parti,
            updown=UpDown(spec.get("updown", "up")),
            inout=InOut(spec.get("inout", "out")),
            callput=CallPut(spec.get("callput", "call")),
            s0=s0,
            notional=notional,
            discount=1.0,
            discrete=bool(spec.get("discrete_obs", True)),
        )
    return sgn * float(pay[0])


def _maturity_settlement_pv(
    spec: dict,
    cal: TradingCalendarView,
    market: Optional[pd.Series],
    s0: float,
    maturity: date,
    *,
    already_ki: bool,
    rebased: Optional[pd.Series] = None,
    state: Optional[_HistoryState] = None,
) -> float:
    """到期结算价值 (非 MC, 已实现 payoff; 使用历史触碰/敲入状态与到期日价格)。"""
    product = ProductType(spec["product_type"])
    start = _parse_date(spec["start_date"])
    eff_start = _effective_start(start, cal)
    maturity = _effective_maturity(maturity, cal)
    if state is None:
        raw_hist = market.dropna() if market is not None and not market.empty else None
        state = _build_history_state(
            spec, cal, market, maturity, s0=s0, start=eff_start,
            maturity=maturity, rebased=raw_hist,
        )
    final_spot = state.maturity_spot if state.maturity_spot is not None else _spot_raw(market, maturity, s0)
    final_spot = float(final_spot)
    notional = float(spec["notional"])
    sgn = sign_of(spec.get("direction", "buy"))

    def _lvl(pct) -> float:
        return s0 * float(pct) / 100.0

    if product == ProductType.AIRBAG:
        paths = np.array([[final_spot, final_spot]], dtype=float)
        pay = eng.airbag_payoff(
            paths,
            strike=_lvl(_f(spec, "strike_pct", 100)),
            barrier=_lvl(_f(spec, "barrier_pct", 70)),
            knockin_parti=float(_f(spec, "knockin_parti", 1.0)),
            call_parti=float(_f(spec, "call_parti", 1.0)),
            reset_call_parti=float(_f(spec, "reset_call_parti", 1.0)),
            s0=s0,
            notional=notional,
            discount=1.0,
            discrete=bool(spec.get("discrete_obs", True)),
            already_ki=bool(already_ki or state.ki_touched or state.barrier_touched),
        )
        return sgn * float(pay[0])

    if product == ProductType.BARRIER:
        strike = _lvl(_f(spec, "strike_pct", 100))
        barrier = _lvl(_f(spec, "barrier_pct", 110))
        parti = float(_f(spec, "parti", 1.0))
        updown = UpDown(spec.get("updown", "up"))
        inout = InOut(spec.get("inout", "out"))
        callput = CallPut(spec.get("callput", "call"))
        rebate_mode = str(spec.get("rebate_mode") or "fixed").lower()
        barrier_touched = bool((state.barrier_touched if state is not None else False) or already_ki)
        intrinsic = (
            max(final_spot - strike, 0.0)
            if callput == CallPut.CALL
            else max(strike - final_spot, 0.0)
        )
        if rebate_mode == "annualized":
            coupon_day_count = DayCount(spec.get("coupon_day_count") or "ACT365")
            rebate_rate = float(_f(spec, "rebate_rate", _f(spec, "rebate", 0.0)))
            if inout == InOut.OUT:
                if barrier_touched:
                    ko_d = state.ko_date if (state is not None and state.ko_date is not None) else maturity
                    pay = rebate_rate * year_fraction(coupon_day_count, start, ko_d, cal) * notional
                else:
                    pay = parti * intrinsic / s0 * notional
            else:
                if barrier_touched:
                    pay = parti * intrinsic / s0 * notional
                else:
                    pay = rebate_rate * year_fraction(coupon_day_count, start, maturity, cal) * notional
            return sgn * float(pay)
        rebate_amt = float(_f(spec, "rebate", 0.0)) / s0 * notional * parti
        paths = np.array([[final_spot, final_spot]], dtype=float)
        pay = eng.barrier_payoff(
            paths,
            strike=strike,
            barrier=barrier,
            rebate=rebate_amt,
            parti=parti,
            updown=updown,
            inout=inout,
            callput=callput,
            s0=s0,
            notional=notional,
            discount=1.0,
            discrete=bool(spec.get("discrete_obs", True)),
            rebate_mode="fixed",
            already_touched=barrier_touched,
        )
        return sgn * float(pay[0])

    coupon_day_count = DayCount(spec.get("coupon_day_count") or "ACT365")
    discount_day_count = DayCount(spec.get("discount_day_count") or "BUS252")
    r = float(spec["r"])
    ki_strike = s0 * float(_f(spec, "ki_strike_pct", 80)) / 100.0
    ki_effective = bool(already_ki or state.ki_touched)

    if product == ProductType.PHOENIX:
        coupons = _phoenix_accrued_coupons_pv(
            spec, cal, rebased, s0, end_date=maturity, asof=start,
        )
        if ki_effective:
            loss = max(ki_strike - final_spot, 0.0) / s0 * notional
            return sgn * coupons - sgn * loss
        return sgn * coupons

    if ki_effective:
        loss = max(ki_strike - final_spot, 0.0) / s0 * notional
        return -sgn * loss
    coupon_div = float(_f(spec, "coupon_div", _f(spec, "coupon_out", 0.0)))
    yf = year_fraction(coupon_day_count, start, maturity, cal)
    return sgn * coupon_div * notional * yf * _df(r, discount_day_count, start, maturity, cal)


def _lifecycle_pv(
    spec: dict,
    cal: TradingCalendarView,
    market: Optional[pd.Series],
    vd: date,
    *,
    s0: float,
    eff_start: date,
    maturity: date,
    ko_event_date: Optional[date],
    first_ki_date: Optional[date],
) -> float:
    """生命周期感知价值: 统一使用与基准 PV/Greeks 相同的历史状态，且每个 vd 只读取 <= vd 的行情。"""
    rebased = _rebased_series(market, eff_start, s0)
    state = _build_history_state(
        spec, cal, market, vd, s0=s0, start=eff_start, maturity=maturity, rebased=rebased,
    )
    effective_ko = state.ko_date if state.ko_touched else None
    if effective_ko is None and ko_event_date is not None and vd >= ko_event_date:
        effective_ko = ko_event_date
    if effective_ko is not None:
        return _knocked_out_pv(spec, cal, s0, effective_ko, rebased=rebased, state=state)
    if vd >= maturity:
        return _maturity_settlement_pv(
            spec, cal, market, s0, maturity,
            already_ki=bool(state.ki_touched or spec.get("already_ki")),
            rebased=rebased,
            state=state,
        )
    already_ki = bool(state.ki_touched or spec.get("already_ki"))
    spot = state.spot if state.spot is not None else _spot_raw(market, vd, s0)
    spot = float(spot)
    sub = copy.deepcopy(spec)
    sub["valuation_date"] = vd.isoformat()
    sub["already_ki"] = already_ki
    sub["spot"] = spot
    pnl_paths = min(int(spec.get("n_paths", 100_000)), int(spec.get("pnl_paths", 20_000)))
    pnl_paths = max(pnl_paths, 5_000)
    sub["n_paths"] = pnl_paths
    sub["greeks"] = False
    return _price_once(
        sub, cal, spot=spot, r=float(spec["r"]), vol=float(spec["vol"]),
        q=float(spec["q"]), valuation=vd, seed=int(spec.get("seed", 42)),
        state=state,
    )


def _downsample_dates(cal: TradingCalendarView, start: date, end: date, target: int = 50) -> list[date]:
    days = cal.sessions_in(start, end, include_start=True, include_end=True)
    if len(days) <= target:
        return days
    step = max(len(days) // target, 1)
    sampled = days[::step]
    if sampled[-1] != days[-1]:
        sampled.append(days[-1])
    return sampled


def _force_pnl_last(aligned: list[Optional[float]], value: float) -> list[Optional[float]]:
    """保证示意图末日盈亏 == 结果卡 current_pnl。"""
    if not aligned:
        return [value]
    out = list(aligned)
    out[-1] = value
    return out


def _compute_pnl_series(
    spec: dict,
    cal: TradingCalendarView,
    market: Optional[pd.Series],
    *,
    start: date,
    s0: float,
    eff_start: date,
    maturity: date,
    chart_dates: list[date],
    ko_event_date: Optional[date],
    first_ki_date: Optional[date],
    chart_end: Optional[date] = None,
) -> tuple[list[Optional[float]], float, float]:
    """降采样逐日盯市 盈亏(t) = round(生命周期价值(t) - 价值(期初), 2)。

    current_pnl 与图表末日对齐到同一交易日 trading_end, 并强制 aligned[-1] == current_pnl。
    """
    valuation = _parse_date(spec.get("valuation_date") or start)
    end = chart_end or min(valuation, maturity)
    trading_end = cal.prev_trading_day(end, inclusive=True) or end
    sample = _downsample_dates(cal, start, end, target=50)
    for extra in (trading_end, ko_event_date):
        if extra is not None and extra not in sample:
            sample.append(extra)
    if cal.is_trading_day(valuation) and valuation not in sample and valuation <= end:
        sample.append(valuation)
    sample.sort()

    pv_start = _lifecycle_pv(
        spec, cal, market, start, s0=s0, eff_start=eff_start, maturity=maturity,
        ko_event_date=ko_event_date, first_ki_date=first_ki_date,
    )

    pnl_map: dict[str, float] = {}
    for vd in sample:
        pv_t = _lifecycle_pv(
            spec, cal, market, vd, s0=s0, eff_start=eff_start, maturity=maturity,
            ko_event_date=ko_event_date, first_ki_date=first_ki_date,
        )
        pnl_map[vd.isoformat()] = round(pv_t - pv_start, 2)

    pv_end = _lifecycle_pv(
        spec, cal, market, trading_end, s0=s0, eff_start=eff_start, maturity=maturity,
        ko_event_date=ko_event_date, first_ki_date=first_ki_date,
    )
    current_pnl = round(pv_end - pv_start, 2)
    pnl_map[trading_end.isoformat()] = current_pnl

    aligned = [pnl_map.get(d.isoformat()) for d in chart_dates]
    aligned = _force_pnl_last(aligned, current_pnl)
    return aligned, pv_start, current_pnl


def _build_chart(spec, cal, s0, start, maturity, valuation, rebased, status, events, forward_mean,
                 pnl=None, pnl_start=0.0, chart_end: Optional[date] = None,
                 data_end: Optional[date] = None):
    """示意图仅覆盖 [start, chart_end], 默认截断到估值日 — 不注入未来均值。"""
    end = chart_end if chart_end is not None else min(valuation, maturity)
    all_days = cal.sessions_in(start, end, include_start=True, include_end=True)
    if not all_days:
        all_days = [start]
    dates = [d.isoformat() for d in all_days]
    date_set = set(dates)
    underlying: list[Optional[float]] = []
    realized_map: dict[date, float] = {}
    if rebased is not None:
        data_limit = min(end, data_end) if data_end is not None else end
        for ts, val in rebased.items():
            if ts.date() <= data_limit:
                realized_map[ts.date()] = float(val)
    for d in all_days:
        if d in realized_map:
            underlying.append(round(realized_map[d], 4))
        else:
            underlying.append(None)

    lock = int(spec.get("lock_term_months", 0))
    lock_area = None
    lock_end_iso: Optional[str] = None
    if lock > 0:
        from .calendar import _add_months
        le = cal.roll(_add_months(start, lock), "following") or _add_months(start, lock)
        le_clip = min(le, end)
        lock_area = [start.isoformat(), le_clip.isoformat()]
        lock_end_iso = le.isoformat()
    else:
        lock_end_iso = start.isoformat()

    # 仅保留落在图表日期内的事件; 敲出至多 1 个且须 terminated
    chart_events: list[dict] = []
    ko_seen = False
    for e in (events or []):
        if e.get("date") not in date_set:
            continue
        if e.get("type") == "knock_out":
            if ko_seen:
                continue
            ko_seen = True
            e = {**e, "terminated": True}
        chart_events.append(e)

    product = ProductType(spec["product_type"])
    ko_obs_iso: list[str] = []
    ko_obs_payments: list[dict] = []
    if product in (ProductType.SNOWBALL, ProductType.PHOENIX):
        for od in _resolve_ko_dates(spec, cal, start, maturity):
            if start <= od <= end:
                ko_obs_iso.append(od.isoformat())
                ko_obs_payments.append({
                    "observation_date": od.isoformat(),
                    "payment_date": _payment_date_iso(cal, od),
                })

    baseline = [round(s0, 4)] * len(all_days)
    # forward_mean / mean_path 已废弃: 示意图不展示 MC 预测, 保留空数组兼容前端
    _ = forward_mean
    _ = status

    return {
        "dates": dates,
        "underlying": underlying,
        "forward_mean": [],
        "mean_path": [],
        "ko_line": round(s0 * float(_f(spec, "ko_barrier_pct", 103)) / 100.0, 4)
        if product in (ProductType.SNOWBALL, ProductType.PHOENIX) else None,
        "ki_line": round(s0 * float(_f(spec, "ki_barrier_pct", 75)) / 100.0, 4)
        if product in (ProductType.SNOWBALL, ProductType.PHOENIX) else None,
        "baseline_line": baseline,
        "lock_area": lock_area,
        "lock_end": lock_end_iso,
        "ko_observation_dates": ko_obs_iso,
        "ko_observation_payments": ko_obs_payments,
        "events": chart_events,
        "s0": s0,
        "valuation_date": valuation.isoformat(),
        "pnl": pnl,
        "pnl_start": pnl_start,
    }


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------
def price_deal(
    spec: dict,
    cal: TradingCalendarView,
    market: Optional[pd.Series] = None,
    progress_cb=None,
) -> PriceResult:
    """定价 + Greeks + 现状 + 示意图。spec 为已校验的参数字典。"""
    start = _parse_date(spec["start_date"])
    raw_maturity = _parse_date(spec["maturity_date"])
    valuation = _parse_date(spec.get("valuation_date") or spec["start_date"])
    eff_start = _effective_start(start, cal)
    # 起止日递延到交易日：非交易日到期（周末/长假）按 following 顺延至下一交易日结算，
    # 历史状态、到期结算、示意图事件与 MC 路径全部使用同一 eff_start / maturity 口径。
    maturity = _effective_maturity(raw_maturity, cal)
    product = ProductType(spec["product_type"])
    engine = _parse_engine(spec)
    _validate_engine_capabilities(spec, product, engine)

    valuation_close_known = _valuation_close_known(spec, cal, valuation)
    history_cutoff = _history_cutoff_date(cal, valuation, valuation_close_known)
    needed_cutoff = min(history_cutoff, maturity) if valuation >= maturity else history_cutoff
    if valuation == maturity and cal.is_trading_day(maturity) and not valuation_close_known:
        raise ValueError(
            f"到期日 {maturity.isoformat()} 的收盘价尚未确认，无法确定到期结算价；"
            "请待收盘确认后估值，或仅在已确认时显式传 valuation_close_known=True。"
        )
    market_for_start = market if (
        market is not None and not market.empty and eff_start <= needed_cutoff
    ) else None
    s0 = _auto_s0(spec, market_for_start, eff_start)

    spec = copy.deepcopy(spec)
    spec["s0"] = s0
    spec["valuation_date"] = valuation.isoformat()
    spec["valuation_close_known"] = valuation_close_known
    spec["start_date"] = eff_start.isoformat()
    spec["maturity_date"] = maturity.isoformat()
    r = float(spec["r"])
    q = float(spec["q"])
    vol = float(spec["vol"])
    seed = int(spec.get("seed", 42))
    compute_pnl = bool(spec.get("compute_pnl", True))

    rebased = (
        _rebased_series(market, eff_start, s0)
        if market is not None and not market.empty and needed_cutoff >= eff_start
        else None
    )
    state = _build_history_state(
        spec, cal, market, valuation, s0=s0, start=eff_start, maturity=maturity,
        close_known=valuation_close_known, rebased=rebased,
    )

    spot = spec.get("spot")
    if spot is None:
        spot = state.spot if state.spot is not None else s0
    spot = float(spot)

    def report(cur, total, msg):
        if progress_cb:
            try:
                progress_cb(cur, total, msg)
            except Exception:  # noqa: BLE001
                pass

    report(1, 7, "存续判定")
    status = state.status
    # 每个触发/到期事件附「支付日」= 观察日次一交易日（T+1，遇休市顺延），与观察日分列展示。
    events = [
        {**e, "payment_date": _payment_date_iso(cal, e.get("date"))}
        for e in state.events
    ]
    ko_event_date = state.ko_date
    first_ki_date = state.first_ki_date
    engine_note = {
        EngineType.MC.value: "蒙特卡洛：支持四产品历史触碰、离散观察、年化返还与敲出终止",
        EngineType.ANALYTIC.value: "闭式解：仅障碍/气囊，连续观察与固定返还；已触碰按香草组合；不支持年化累计返还",
        EngineType.QUAD.value: "数值积分：仅障碍/气囊，日度离散网格近似与固定返还；已触碰按香草组合；不支持年化累计返还",
    }.get(engine.value, "")
    base_meta = {
        "engine": engine.value,
        "product_type": spec["product_type"],
        "spot": round(spot, 4),
        "valuation_date": valuation.isoformat(),
        "s0": round(s0, 4),
        "n_paths": int(spec.get("n_paths", 100_000)),
        "engine_note": engine_note,
        "coupon_day_count": str(spec.get("coupon_day_count") or "ACT365"),
        "discount_day_count": str(spec.get("discount_day_count") or "BUS252"),
        "calendar_confidence": getattr(cal, "calendar_confidence", None),
        "rebate_mode": str(spec.get("rebate_mode") or "fixed") if spec.get("product_type") == "barrier" else None,
        **_state_meta(state),
    }

    if status == DealStatus.KNOCKED_OUT.value and ko_event_date is not None:
        locked_coupon = _knocked_out_pv(spec, cal, s0, ko_event_date, rebased=rebased, state=state)
        chart_end = ko_event_date
        chart_days = cal.sessions_in(eff_start, chart_end, include_start=True, include_end=True) or [eff_start]
        current_pnl = round(locked_coupon, 2)
        pnl, pv_start = None, 0.0
        if compute_pnl:
            pnl, pv_start, _ = _compute_pnl_series(
                spec, cal, market, start=eff_start, s0=s0, eff_start=eff_start,
                maturity=maturity, chart_dates=chart_days,
                ko_event_date=ko_event_date, first_ki_date=first_ki_date,
                chart_end=chart_end,
            )
            pnl = _force_pnl_last(pnl or [], current_pnl)
        chart = _build_chart(
            spec, cal, s0, eff_start, maturity, valuation, rebased, status, events, None,
            pnl=pnl, pnl_start=pv_start, chart_end=chart_end, data_end=state.history_cutoff,
        )
        report(7, 7, "完成(已敲出)")
        return PriceResult(
            price=0.0,
            present_notional=0.0,
            status=status,
            greeks={},
            chart=chart,
            current_pnl=current_pnl,
            meta={
                **base_meta,
                "terminated": True,
                "ko_date": ko_event_date.isoformat(),
                "realized_profit": round(locked_coupon, 2),
            },
        )

    if status == DealStatus.EXPIRED.value:
        settlement = _maturity_settlement_pv(
            spec, cal, market, s0, maturity,
            already_ki=state.ki_touched, rebased=rebased, state=state,
        )
        chart_end = min(valuation, maturity)
        chart_days = cal.sessions_in(eff_start, chart_end, include_start=True, include_end=True) or [eff_start]
        pnl, pnl_start, current_pnl = None, 0.0, None
        if compute_pnl:
            pnl, pnl_start, current_pnl = _compute_pnl_series(
                spec, cal, market, start=eff_start, s0=s0, eff_start=eff_start,
                maturity=maturity, chart_dates=chart_days,
                ko_event_date=ko_event_date, first_ki_date=first_ki_date,
                chart_end=chart_end,
            )
        chart = _build_chart(
            spec, cal, s0, eff_start, maturity, valuation, rebased, status, events, None,
            pnl=pnl, pnl_start=pnl_start, chart_end=chart_end, data_end=state.history_cutoff,
        )
        greeks = (
            {k: 0.0 for k in ("delta", "gamma", "vega", "theta", "rho")}
            if bool(spec.get("greeks", True)) else {}
        )
        report(7, 7, "完成(已到期)")
        return PriceResult(
            price=round(float(settlement), 4),
            present_notional=float(spec["notional"]),
            status=status,
            greeks=greeks,
            chart=chart,
            current_pnl=round(current_pnl, 2) if current_pnl is not None else None,
            meta={
                **base_meta,
                "expired": True,
                "maturity_spot": round(float(state.maturity_spot), 4) if state.maturity_spot is not None else None,
            },
        )

    report(2, 7, "基准定价")
    base_pv = _price_once(
        spec, cal, spot=spot, r=r, vol=vol, q=q,
        valuation=valuation, seed=seed, return_paths=False, state=state,
    )

    report(3, 7, "计算 Delta/Gamma")
    want_greeks = bool(spec.get("greeks", True))
    if want_greeks:
        greeks = _compute_greeks(
            spec, cal, spot=spot, r=r, vol=vol, q=q,
            valuation=valuation, seed=seed, base_pv=base_pv, state=state,
        )
    else:
        greeks = {}

    # 示意图 / 盈亏仅截至估值日, 杜绝未来函数
    chart_end = min(valuation, maturity)
    chart_days = cal.sessions_in(eff_start, chart_end, include_start=True, include_end=True) or [eff_start]
    pnl, pnl_start, current_pnl = None, 0.0, None
    if compute_pnl:
        report(5, 7, "浮动盈亏序列")
        pnl, pnl_start, current_pnl = _compute_pnl_series(
            spec, cal, market, start=eff_start, s0=s0, eff_start=eff_start,
            maturity=maturity, chart_dates=chart_days,
            ko_event_date=ko_event_date, first_ki_date=first_ki_date,
            chart_end=chart_end,
        )

    report(6, 7, "示意图")
    chart = _build_chart(
        spec, cal, s0, eff_start, maturity, valuation, rebased, status, events, None,
        pnl=pnl, pnl_start=pnl_start, chart_end=chart_end, data_end=state.history_cutoff,
    )

    present_notional = 0.0 if status == DealStatus.KNOCKED_OUT.value else float(spec["notional"])
    report(7, 7, "完成")

    return PriceResult(
        price=round(float(base_pv), 4),
        present_notional=present_notional,
        status=status,
        greeks={k: round(v, 6) for k, v in greeks.items()},
        chart=chart,
        current_pnl=round(current_pnl, 2) if current_pnl is not None else None,
        meta=base_meta,
    )
