"""组合权重优化器。

输入: 窗口内日收益 DataFrame(index=日期, columns=资产), 象限映射, 方法, 比率。
输出: 权重 Series(Σ=1, 长仓) + (象限法)象限权重。

方法:
  - all_risk_parity              : 全体等风险贡献(ERC)
  - all_max_sharpe              : 全体最大夏普/索提诺
  - sharpe_sq_risk_budget       : 风险预算 ∝ 各资产夏普²(或索提诺²)
  - quadrant_inner_sharpe_outer_rp(默认): 象限内最大夏普 × 象限间风险平价(ERC)
比率: sharpe / sortino (影响最大夏普类目标与单资产风险预算)。
约束: 长仓 w>=0, Σw=1; 可选单标的上限 max_weight。

性能:
  - ERC / 风险预算用 Spinu 循环坐标下降(CCD)闭式迭代, 远快于 SLSQP 且更精确;
  - 最大夏普 / 索提诺仍用 SLSQP, 但支持 cov/mean 预算入参与上次权重热启动(x0),
    回测逐日调用时仅需单次热启动求解, 大幅减少迭代;
  - optimize 接受预计算的 cov / mean(由回测的滚动增量协方差提供), 避免每日重算。
"""

from __future__ import annotations

import os
import warnings
from typing import Optional

import numpy as np
import pandas as pd
from scipy.optimize import minimize

DEFAULT_TRADING_DAYS = 244
DEFAULT_RISK_FREE = 0.015

QUADRANTS = ["overheat", "stagflation", "recovery", "recession"]


# ---------------------------------------------------------------------
# 协方差良态化: 在进入求解器前修复正定性
# ---------------------------------------------------------------------
def _regularize_cov(
    cov: np.ndarray,
    *,
    shrink: float = 0.05,
    diag_floor_rel: float = 1e-8,
    ridge_frac: float = 1e-5,
    n_obs: Optional[int] = None,
) -> np.ndarray:
    """协方差良态化: 对称化 + 对角下限 + Ledoit-Wolf / OAS 收缩 + Tikhonov Ridge。

    治本: 防止 N>T/多重共线性/停牌零方差导致的奇异或病态 Σ 使 SLSQP/CCD
    在零空间方向步长失控、约束振荡不收敛、产出 NaN 权重。

    - 对称化: 消除浮点不对称。
    - 对角下限: 零方差(停牌/常数)品种方差抬到 avg_var * diag_floor_rel。
    - 收缩: 当 cond(Σ) > 1e4 或 T < 2N 时提升 Ledoit-Wolf/OAS 解析对角收缩强度 δ,
      保证条件数有界; 良态且样本充足时保持默认 δ=0.05。
    - Ridge: Σ + λI (λ=ridge_frac·avg_var), 兜底严格正定, 等价目标函数 L2 正则。
    """
    c = np.asarray(cov, dtype=float)
    if c.ndim == 1:
        c = np.diag(c)
    c = (c + c.T) / 2.0
    n = c.shape[0]
    if n == 0:
        return c
    diag = np.diag(c).copy()
    avg_var = float(max(diag.mean(), 1e-12))
    floor = max(avg_var * diag_floor_rel, 1e-14)
    diag = np.maximum(diag, floor)
    np.fill_diagonal(c, diag)

    eff_shrink = float(shrink)
    try:
        eigvals = np.linalg.eigvalsh(c)
        lam_min = float(eigvals[0])
        lam_max = float(eigvals[-1])
        cond = (lam_max / lam_min) if lam_min > 1e-15 else float("inf")
    except np.linalg.LinAlgError:
        lam_min, lam_max, cond = 0.0, avg_var, float("inf")

    need_lw = (cond > 1e4) or (n_obs is not None and n_obs < 2 * n)
    if need_lw and n >= 2:
        if n_obs is not None and n_obs >= 2 and n_obs < 2 * n:
            # Chen-Wiesel-Eldar-Hero Oracle Approximating Shrinkage (OAS) towards scaled I
            tr_s = float(np.trace(c))
            tr_s2 = float(np.sum(c * c))
            denom = (n_obs + 1.0 - 2.0 / n) * max(tr_s2 - (tr_s * tr_s) / n, 1e-18)
            numer = (1.0 - 2.0 / n) * tr_s2 + tr_s * tr_s
            eff_shrink = float(np.clip(numer / denom, eff_shrink, 0.95))
        if cond > 1e4:
            # 确保收缩后条件数 <= 1e4 (若当前病态更严重, 取使 cond <= 1e4 的最小 δ)
            target_cond = 1e4
            denom_cond = (lam_max - avg_var) + target_cond * (avg_var - lam_min)
            if denom_cond > 1e-18 and lam_max > target_cond * max(lam_min, 0.0):
                req_delta = (lam_max - target_cond * lam_min) / denom_cond
                eff_shrink = max(eff_shrink, float(np.clip(req_delta, 0.10, 0.95)))
            else:
                eff_shrink = max(eff_shrink, 0.25)

    c = (1.0 - eff_shrink) * c + eff_shrink * avg_var * np.eye(n)
    c = c + max(ridge_frac * avg_var, 1e-14) * np.eye(n)
    return c


# ---------------------------------------------------------------------
# 均值良态化: James-Stein 式收缩(仅在最大比率类目标中使用)
# ---------------------------------------------------------------------
def _regularize_mean(
    mean: "np.ndarray | pd.Series",
    *,
    rf_daily: float = 0.0,
    shrink: float = 0.5,
):
    """把 156 日样本均值向 rf_daily 收缩, 抑制短窗噪声过拟合与角点解。

    样本均值的标准误 ~ σ/√m; 直接用裸均值最大化 Sharpe 会过度倾斜到 2-3σ 噪声品种,
    样本外回吐、换手升高。shrink=0.5 为 ~150 日窗口的保守默认(样本与先验各半)。
    ERC/风险预算路径无需均值, 不调用本函数。输入为 pd.Series 时保留索引返回。
    """
    m = np.asarray(mean, dtype=float)
    out = (1.0 - shrink) * m + shrink * rf_daily
    if isinstance(mean, pd.Series):
        return pd.Series(out, index=mean.index)
    return out


# ---------------------------------------------------------------------
# 基础度量
# ---------------------------------------------------------------------
def _portfolio_vol(w: np.ndarray, cov: np.ndarray) -> float:
    return float(np.sqrt(max(w @ cov @ w, 1e-18)))


def _downside_std(port: np.ndarray, mar: float) -> float:
    """下行波动(对 MAR 的下偏标准差)。"""
    downside = np.minimum(port - mar, 0.0)
    return float(np.sqrt(np.mean(downside**2)))


def _asset_ratio(returns: pd.DataFrame, ratio: str, rf_daily: float) -> pd.Series:
    """各资产单独的(日)夏普或索提诺比率。"""
    mean = _regularize_mean(returns.mean(), rf_daily=rf_daily)
    if ratio == "sortino":
        dd = returns.apply(lambda col: _downside_std(col.values, rf_daily))
        denom = dd.replace(0.0, np.nan)
    else:
        denom = returns.std().replace(0.0, np.nan)
    sr = (mean - rf_daily) / denom
    return sr.fillna(0.0)


# ---------------------------------------------------------------------
# 约束求解 (SLSQP, 仅最大比率类目标使用)
# ---------------------------------------------------------------------
def weight_cap(n: int, max_weight: Optional[float]) -> float:
    """检查活跃资产能否在不突破单资产上限的情况下满仓。"""
    cap = 1.0 if max_weight is None else float(max_weight)
    if not np.isfinite(cap) or not 0 < cap <= 1 or n * cap < 1 - 1e-12:
        raise ValueError(f"权重上限 max_weight={cap} 与 {n} 个可配置资产不相容")
    return cap


def _bounds(n: int, max_weight: Optional[float]) -> list[tuple[float, float]]:
    hi = weight_cap(n, max_weight)
    return [(0.0, hi)] * n


def _sum1():
    return {"type": "eq", "fun": lambda x: np.sum(x) - 1.0}


def _solve(obj, n: int, max_weight: Optional[float], extra_x0: Optional[list] = None,
           single: bool = False):
    """SLSQP 求解, 取目标最小者。

    single=True 时只用 extra_x0(热启动)做单次求解; 否则等权 + 额外初值多起点。
    """
    if single and extra_x0:
        x0_list = list(extra_x0)
    else:
        x0_list = [np.ones(n) / n]
        if extra_x0:
            x0_list.extend(extra_x0)
    best = None
    bounds = _bounds(n, max_weight)
    maxiter = int(os.getenv("BP_OPT_MAXITER", "200") or "200")
    ftol = float(os.getenv("BP_OPT_FTOL", "1e-8") or "1e-8")
    for x0 in x0_list:
        try:
            res = minimize(
                obj, x0, method="SLSQP",
                bounds=bounds, constraints=[_sum1()],
                options={"maxiter": maxiter, "ftol": ftol},
            )
            if (
                res.success and np.isfinite(res.fun) and np.isfinite(res.x).all()
                and abs(res.x.sum() - 1.0) < 1e-7 and res.x.min() >= -1e-8
                and res.x.max() <= bounds[0][1] + 1e-8 and (best is None or res.fun < best.fun)
            ):
                best = res
        except (ValueError, FloatingPointError, np.linalg.LinAlgError):
            continue
    return best


# ---------------------------------------------------------------------
# 风险预算 / ERC: Spinu 循环坐标下降 (CCD)
# ---------------------------------------------------------------------
def _solve_free_ccd(
    sigma: np.ndarray,
    b: np.ndarray,
    free: list[int],
    capped: list[int],
    cap: float,
    max_iter: int,
    tol: float,
) -> np.ndarray:
    """在固定 capped 集合 w_i = cap 的条件下, 对 free 集合求解精确风险预算 CCD。

    满足对所有 j ∈ free: w_j * (Σw)_j = λ * b_j 且 Σ_{j∈free} w_j = 1 - |capped| * cap。
    """
    n = sigma.shape[0]
    w = np.zeros(n, dtype=float)
    for i in capped:
        w[i] = cap
    w_free_target = 1.0 - len(capped) * cap
    if not free or w_free_target <= 1e-15:
        return _normalize(np.clip(w, 0.0, None))
    if len(free) == 1:
        w[free[0]] = w_free_target
        return w

    diag = np.maximum(np.diag(sigma), 1e-18)
    free_arr = np.asarray(free, dtype=int)
    b_f = b[free_arr]
    diag_f = diag[free_arr]
    sigma_ff = sigma[np.ix_(free_arr, free_arr)]
    c_vec = (
        sigma[np.ix_(free_arr, capped)] @ np.full(len(capped), cap, dtype=float)
        if capped
        else np.zeros(len(free), dtype=float)
    )

    def _run_ccd_for_lambda(lam: float, init: Optional[np.ndarray] = None) -> np.ndarray:
        wf = (
            init.copy()
            if init is not None
            else (1.0 / np.sqrt(diag_f)) * (w_free_target / np.sum(1.0 / np.sqrt(diag_f)))
        )
        for _ in range(max_iter):
            wf_old = wf.copy()
            for u in range(len(free)):
                if b_f[u] <= 0.0:
                    wf[u] = 0.0
                    continue
                a_u = float(sigma_ff[u] @ wf) - diag_f[u] * wf[u] + c_vec[u]
                disc = a_u * a_u + 4.0 * diag_f[u] * lam * b_f[u]
                wf[u] = (-a_u + np.sqrt(max(disc, 0.0))) / (2.0 * diag_f[u])
            if np.max(np.abs(wf - wf_old)) < tol * max(1.0, float(np.max(wf))):
                break
        return wf

    if not capped:
        wf = _run_ccd_for_lambda(1.0)
        wf = _normalize(np.clip(wf, 0.0, None))
        w[free_arr] = wf
        return w

    # capped 非空时, S(λ) = sum(wf(λ)) 严格单调递增: 寻找 λ 使 S(λ) == w_free_target
    # 先估计初始 λ
    lam = max(float(w_free_target * w_free_target * np.mean(diag_f)), 1e-12)
    wf = _run_ccd_for_lambda(lam)
    s_cur = float(wf.sum())
    if abs(s_cur - w_free_target) > tol * w_free_target:
        # 指数步进定界 [lo, hi]
        lo = hi = lam
        if s_cur < w_free_target:
            for _ in range(40):
                hi = hi * 4.0
                wf = _run_ccd_for_lambda(hi, wf)
                if float(wf.sum()) >= w_free_target:
                    break
                lo = hi
        else:
            for _ in range(40):
                lo = lo * 0.25
                wf = _run_ccd_for_lambda(lo, wf)
                if float(wf.sum()) <= w_free_target:
                    break
                hi = lo
        # 二分收敛到精确预算和
        for _ in range(45):
            mid = np.sqrt(lo * hi) if lo > 0 else 0.5 * (lo + hi)
            wf = _run_ccd_for_lambda(mid, wf)
            s_mid = float(wf.sum())
            if abs(s_mid - w_free_target) <= 1e-11 * w_free_target:
                break
            if s_mid < w_free_target:
                lo = mid
            else:
                hi = mid

    w[free_arr] = np.clip(wf, 0.0, None)
    return w


def risk_budget_ccd(
    cov: np.ndarray,
    budgets: np.ndarray,
    max_weight: Optional[float] = None,
    max_iter: int = 500,
    tol: float = 1e-10,
) -> np.ndarray:
    """风险贡献按 budgets 比例分配(长仓, 支持盒约束 w_i <= max_weight 的活动集 CCD)。

    求解 min 0.5 wᵀΣw - Σ b_i ln(w_i), w>0, Σw=1, w_i <= max_weight;
    对未触顶资产精确满足 RC_j / b_j = const（非后验粗暴裁剪）。
    """
    sigma = np.asarray(cov, dtype=float)
    n = sigma.shape[0]
    if sigma.shape != (n, n) or not np.isfinite(sigma).all():
        raise ValueError("风险预算协方差必须是有限的方阵")
    b = np.asarray(budgets, dtype=float)
    if b.shape != (n,) or not np.isfinite(b).all() or (b < 0).any() or not 0 < b.sum() < np.inf:
        raise ValueError("风险预算须与资产一一对应、非负、有限且合计大于零")
    b = b / b.sum()
    free = np.flatnonzero(b > 0).tolist()
    cap = weight_cap(len(free), max_weight)
    if len(free) == 1:
        return b
    if np.any(np.diag(sigma) <= 0):
        sigma = _regularize_cov(sigma)

    capped: list[int] = []
    for _ in range(len(free)):
        w = _solve_free_ccd(sigma, b, free, capped, cap, max_iter, tol)
        violators = [j for j in free if w[j] > cap + 1e-9]
        if not violators:
            break
        # 将超限最严重的资产固定在上限 cap, 剩余自由资产重求精确风险平价
        worst = max(violators, key=lambda j: w[j])
        capped.append(worst)
        free.remove(worst)

    if not np.isfinite(w).all() or abs(w.sum() - 1) > 1e-7 or w.max() > cap + 1e-8:
        raise ValueError("风险预算求解未收敛，未满足权重约束")
    # 触顶资产的风险贡献由约束决定，剩余资产仍须按正预算比例分配风险。
    rc = (w * (sigma @ w))[free]
    if len(free) > 1 and (
        rc.sum() <= 0 or np.max(np.abs(rc / rc.sum() - b[free] / b[free].sum())) > 1e-6
    ):
        raise ValueError("风险预算求解未收敛，风险贡献残差过大")
    return _normalize(w)


def risk_parity_weights(cov: np.ndarray, max_weight: Optional[float] = None) -> np.ndarray:
    """等风险贡献(ERC) = 等预算风险预算。"""
    n = cov.shape[0]
    return risk_budget_ccd(cov, np.ones(n), max_weight)


def risk_budget_weights(
    cov: np.ndarray, budgets: np.ndarray, max_weight: Optional[float] = None
) -> np.ndarray:
    """风险贡献按 budgets 比例分配(向后兼容封装, 内部走 CCD)。"""
    return risk_budget_ccd(cov, budgets, max_weight)


# ---------------------------------------------------------------------
# 最大夏普 / 索提诺 (SLSQP + 可选预算 cov/mean + 热启动 x0)
# ---------------------------------------------------------------------
def max_ratio_weights(
    returns: pd.DataFrame,
    ratio: str,
    rf_daily: float,
    max_weight: Optional[float] = None,
    *,
    cov: Optional[np.ndarray] = None,
    mean: Optional[np.ndarray] = None,
    x0: Optional[np.ndarray] = None,
) -> np.ndarray:
    """最大化组合夏普 / 索提诺比率。

    cov/mean 可由外部(滚动协方差)预算; sortino 仍需窗口日收益矩阵。
    x0 给定时仅做单次热启动求解(逐日回测相邻解几乎不变, 收敛极快)。
    """
    n = returns.shape[1]
    weight_cap(n, max_weight)
    if n == 1:
        return np.array([1.0])
    mean_v = returns.mean().values if mean is None else np.asarray(mean, dtype=float)
    # 仅当内部自算协方差时正则; 被 optimize 传入时已正则, 不重复。
    cov_m = _regularize_cov(returns.cov().values) if cov is None else np.asarray(cov, dtype=float)
    rmat = returns.values

    if ratio == "sortino":
        def obj(w):
            port = rmat @ w
            dd = _downside_std(port, rf_daily)
            if dd < 1e-12:
                return 1e6
            return -float((w @ mean_v - rf_daily) / dd)
    else:
        def obj(w):
            vol = _portfolio_vol(w, cov_m)
            if vol < 1e-12:
                return 1e6
            return -float((w @ mean_v - rf_daily) / vol)

    inv_vol = 1.0 / np.sqrt(np.clip(np.diag(cov_m), 1e-18, None))
    warm = None
    if x0 is not None:
        x0 = np.clip(np.asarray(x0, dtype=float), 0.0, None)
        s = x0.sum()
        if s > 0:
            warm = x0 / s
    if warm is not None:
        res = _solve(obj, n, max_weight, extra_x0=[warm], single=True)
        if res is None:  # 热启动失败 → 回退多起点
            res = _solve(obj, n, max_weight, extra_x0=[inv_vol / inv_vol.sum()])
    else:
        res = _solve(obj, n, max_weight, extra_x0=[inv_vol / inv_vol.sum()])
    if res is None:
        raise ValueError(f"最大 {ratio} 求解未收敛")
    return _normalize(np.clip(res.x, 0, None))


# ---------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------
def _normalize(w: np.ndarray) -> np.ndarray:
    s = w.sum()
    if s <= 0:
        return np.ones_like(w) / len(w)
    return w / s


def _apply_max_weight(w: pd.Series, max_weight: Optional[float]) -> pd.Series:
    """迭代地把超过上限的权重削平并把多余分给未触顶的标的。

    当 n * max_weight < 1 时放宽为 1/n, 保证可行 (动态宇宙下标准处理)。
    """
    if max_weight is None or len(w) == 0:
        return w
    n = len(w)
    eff_cap = max(float(max_weight), 1.0 / n)
    w = w.copy()
    for _ in range(n):
        over = w[w > eff_cap]
        if over.empty:
            break
        excess = (over - eff_cap).sum()
        w[w > eff_cap] = eff_cap
        room = w[w < eff_cap]
        if room.empty:
            break
        if room.sum() > 0:
            w[room.index] += excess * room / room.sum()
        else:
            w[room.index] += excess / len(room)
    return _series_normalize(w)


def _series_normalize(w: pd.Series) -> pd.Series:
    s = w.sum()
    return w / s if s > 0 else pd.Series(1.0 / len(w), index=w.index)


def _reconcile_quadrant_weights(
    w: pd.Series,
    quad_weights: dict[str, float],
    alloc: dict[str, dict[str, float]],
) -> dict[str, float]:
    """把象限法最终（合并、上限约束后）资产权重重新分摊回象限，保证口径一致。

    每项资产按其在所属象限的初始分配比例把最终权重摊回；即使某项初始分配为 0
    （典型：内层角点解后被上限约束再分配），也只在其实际所属象限内归属，不能串到
    无关象限。仅当资产不属于任何象限映射时，才按旧象限权重兜底。
    """
    keys = list(quad_weights)
    if not keys:
        return {}
    totals = {q: 0.0 for q in keys}
    old: dict[str, float] = {}
    for q in keys:
        try:
            val = float(quad_weights.get(q, 0.0))
        except (TypeError, ValueError):
            val = 0.0
        old[q] = val if np.isfinite(val) and val > 0.0 else 0.0
    old_sum = sum(old.values())
    for asset, weight in w.items():
        try:
            weight = float(weight)
        except (TypeError, ValueError):
            continue
        if not np.isfinite(weight) or weight == 0.0:
            continue
        parts: dict[str, float] = {}
        raw_parts = alloc.get(asset) or {}
        for q, v in raw_parts.items():
            if q not in totals:
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                fv = 0.0
            parts[q] = fv if np.isfinite(fv) and fv > 0.0 else 0.0
        part_sum = sum(parts.values())
        if part_sum > 1e-18:
            for q, value in parts.items():
                totals[q] += weight * value / part_sum
        elif parts:
            # 资产属于某些象限但初始贡献为 0：只在所属象限内按旧权重（或均分）归属。
            member_sum = sum(old[q] for q in parts)
            if member_sum > 1e-18:
                for q in parts:
                    totals[q] += weight * old[q] / member_sum
            else:
                share = weight / len(parts)
                for q in parts:
                    totals[q] += share
        elif old_sum > 1e-18:
            for q in keys:
                totals[q] += weight * old[q] / old_sum
        else:
            share = weight / len(keys)
            for q in keys:
                totals[q] += share
    total = sum(totals.values())
    if total > 1e-18:
        totals = {q: value / total for q, value in totals.items()}
    else:
        totals = {
            q: (old[q] / old_sum) if old_sum > 1e-18 else 1.0 / len(keys)
            for q in keys
        }
    if totals:
        kmax = max(totals, key=totals.get)
        totals[kmax] += 1.0 - sum(totals.values())
    return totals


def _x0_subarray(x0, cols: list[str]) -> Optional[np.ndarray]:
    """把全宇宙权重(Series 或 dict)切到 cols 顺序的热启动数组; 无则 None。"""
    if x0 is None:
        return None
    if hasattr(x0, "get"):
        arr = np.array([float(x0.get(c, 0.0)) for c in cols], dtype=float)
        return arr if arr.sum() > 0 else None
    return None


# ---------------------------------------------------------------------
# 顶层入口
# ---------------------------------------------------------------------
def build_quadrant_assets(assets: list[dict]) -> dict[str, list[str]]:
    """从组合成分行构建象限→资产列表; 同一资产可出现在多个象限。"""
    out: dict[str, list[str]] = {q: [] for q in QUADRANTS}
    for a in assets:
        q = a.get("quadrant")
        if q not in out:
            continue
        key = a.get("key") or f"{a['symbol']}@{a['source']}"
        if key not in out[q]:
            out[q].append(key)
    return out


def optimize(
    returns: pd.DataFrame,
    quadrant_assets: Optional[dict[str, list[str]]] = None,
    method: str = "quadrant_inner_sharpe_outer_rp",
    ratio: str = "sharpe",
    max_weight: Optional[float] = None,
    risk_free: float = DEFAULT_RISK_FREE,
    trading_days: int = DEFAULT_TRADING_DAYS,
    *,
    cov: Optional[np.ndarray] = None,
    mean: Optional[np.ndarray] = None,
    x0=None,
) -> tuple[pd.Series, Optional[dict[str, float]]]:
    """返回 (各资产权重 Series, 象限权重 dict 或 None)。

    cov/mean: 可由外部预算(列顺序须与 returns.columns 一致), 缺省则从 returns 计算。
    x0: 上次权重(Series/dict, 按资产 key), 作为最大比率类目标的热启动。
    """
    assets = list(returns.columns)
    if not assets:
        raise ValueError("空收益矩阵, 无法优化")
    if max_weight is not None and 0 < max_weight * len(assets) < 1 - 1e-12:
        # 旧四象限配置允许动态资产池，保留最小可行上限并显式告知调用者。
        warnings.warn("四象限可用资产不足，权重上限按 1/可用资产数计算", RuntimeWarning, stacklevel=2)
        max_weight = 1.0 / len(assets)
    weight_cap(len(assets), max_weight)
    rf_daily = risk_free / trading_days

    if len(assets) == 1:
        return pd.Series([1.0], index=assets), None

    cov_m = _regularize_cov(
        returns.cov().values if cov is None else np.asarray(cov, dtype=float),
        n_obs=len(returns),
    )
    mean_v = _regularize_mean(returns.mean().values if mean is None else np.asarray(mean, dtype=float), rf_daily=rf_daily)
    idx = {a: i for i, a in enumerate(assets)}

    quad_weights: Optional[dict[str, float]] = None
    quad_alloc: Optional[dict[str, dict[str, float]]] = None

    if method == "all_risk_parity":
        w = pd.Series(risk_parity_weights(cov_m, max_weight), index=assets)

    elif method == "all_max_sharpe":
        w = pd.Series(
            max_ratio_weights(
                returns, ratio, rf_daily, max_weight,
                cov=cov_m, mean=mean_v, x0=_x0_subarray(x0, assets),
            ),
            index=assets,
        )

    elif method == "sharpe_sq_risk_budget":
        sr = _asset_ratio(returns, ratio, rf_daily)
        budgets = np.clip(sr.values, 0, None) ** 2
        if budgets.sum() <= 1e-12 or (
            max_weight is not None and np.count_nonzero(budgets) * max_weight < 1 - 1e-12
        ):
            # 这里是自动生成的比率预算，缺少可行的正比率集合时使用 ERC。
            budgets = np.ones(len(assets))
        w = pd.Series(risk_budget_ccd(cov_m, budgets, max_weight), index=assets)

    elif method == "quadrant_inner_sharpe_outer_rp":
        if not quadrant_assets:
            raise ValueError("象限法需要 quadrant_assets")
        # 1) 象限内最大夏普 → 内部权重 v_q
        inner: dict[str, pd.Series] = {}
        quad_ret = {}
        for q in QUADRANTS:
            q_assets = [a for a in quadrant_assets.get(q, []) if a in assets]
            if not q_assets:
                continue
            if len(q_assets) == 1:
                v = pd.Series([1.0], index=q_assets)
            else:
                ii = [idx[a] for a in q_assets]
                sub_cov = cov_m[np.ix_(ii, ii)]
                sub_mean = mean_v[ii]
                sub = returns[q_assets]
                v = pd.Series(
                    max_ratio_weights(
                        sub, ratio, rf_daily, None,
                        cov=sub_cov, mean=sub_mean, x0=_x0_subarray(x0, q_assets),
                    ),
                    index=q_assets,
                )
            inner[q] = v
            quad_ret[q] = (returns[q_assets] * v.values).sum(axis=1)

        active_q = list(quad_ret.keys())
        if len(active_q) == 1:
            u_arr = np.array([1.0])
        else:
            quad_df = pd.DataFrame(quad_ret)
            u_arr = risk_parity_weights(_regularize_cov(quad_df.cov().values))
        u = pd.Series(u_arr, index=active_q)
        quad_weights = {q: float(u[q]) for q in active_q}

        # 2) 合成最终权重 w_i = u_q · v_q,i
        w = pd.Series(0.0, index=assets)
        quad_alloc = {}
        for q in active_q:
            for a, vi in inner[q].items():
                w[a] += u[q] * vi
                quad_alloc.setdefault(a, {})[q] = float(u[q] * vi)

    else:
        raise ValueError(f"未知优化方法: {method}")

    # 清洗 NaN/Inf(退化协方差下个别方法可能产生), 再归一; 不影响正常回测数值。
    w = w.fillna(0.0)
    w = _apply_max_weight(_series_normalize(w.clip(lower=0)), max_weight)
    if quad_weights is not None and quad_alloc is not None:
        quad_weights = _reconcile_quadrant_weights(w, quad_weights, quad_alloc)
    return w, quad_weights
