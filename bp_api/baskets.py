"""一篮子资产（basket）持久化 API：保存 / 列表 / 详情 / 编辑 / 复制 / 删除 / 服务端重算。

与象限组合（bp_portfolio）平级：/dashboard 同时展示两类组合。

ddl/78 起引入「示例篮子」（bp_basket.is_demo / display_order），鉴权语义与
bp_portfolio 的 demo 组合一致：

- 读列表：匿名只返回示例；登录用户返回 示例 + 自己的；管理员返回全部；
  支持 "?scope=demo|mine" 显式筛选（旧客户端不传 scope，行为见上）。
- 读详情：示例对所有人开放；非示例仅 owner 或管理员。
- 编辑/删除：示例仅管理员（普通用户即使 owner 也不行，应复制后编辑自己的副本）；
  非示例仅 owner 或管理员。
- 复制：必须登录；可复制任何可见篮子（示例 -> 自己的非示例副本）。
- 服务端重算：POST /api/baskets/{id}/recompute；私有篮子 owner/管理员可重算，
  示例篮子仅管理员可重算。客户端提交的 latest_result 永不被信任：
  * POST 创建时忽略；
  * PATCH 遇到 latest_result 时不采用其 metrics/params，必要时由服务端按
    持久化且校验后的定义重新计算；失败则拒绝整次修改，不产生半更新；
  * 定义（method/assets/params）变化时，任何用户（含普通用户）的旧结果都会失效。

历史客户端曾自行写入 latest_result。为不信任这些遗留数据，读接口只返回带
服务端 provenance 且与当前定义匹配的结果；遗留行在 recompute 之前读为 null。
迁移策略：部署后对需要的篮子调用 POST /api/baskets/{id}/recompute（owner/管理员；
示例仅管理员）以回填服务端结果。数据库中的旧 JSON 不主动删除，避免盲删数据。
"""
from __future__ import annotations

import math
from datetime import date
from typing import Any, Optional

from fastapi import Depends, FastAPI, HTTPException
from psycopg.types.json import Jsonb

from . import auth, db, repositories as repo
from .basket import _asset_hash, build_latest_result
from .quant.basket import (
    DEFAULT_FEE_RATE,
    DEFAULT_RISK_FREE,
    DEFAULT_SLIPPAGE_RATE,
    DEFAULT_STAMP_DUTY_RATE,
    METHODS,
)
from .repositories import _json_safe
from .schemas import BasketCopyIn, BasketSaveIn, BasketUpdateIn
from .settings import load_settings

_SCOPES = ("demo", "mine")
_SERVER_GENERATED_BY = "server"
_RESULT_SCHEMA_VERSION = 1
_LIST_NAV_MAX_POINTS = 96
_LIST_TOP_WEIGHTS = 5

_SQL_FETCH_BASKET = (
    "SELECT basket_id, owner_user_id, name, description, method, assets, params,"
    " latest_result, is_demo, display_order, created_at, updated_at"
    " FROM bp_basket WHERE basket_id = %s"
)
_SQL_LIST_DEMO = (
    "SELECT basket_id, owner_user_id, name, description, method, assets, params,"
    " latest_result, is_demo, display_order, created_at, updated_at"
    " FROM bp_basket WHERE is_demo = TRUE"
    " ORDER BY display_order ASC NULLS LAST, basket_id ASC"
)
_SQL_LIST_MINE = (
    "SELECT basket_id, owner_user_id, name, description, method, assets, params,"
    " latest_result, is_demo, display_order, created_at, updated_at"
    " FROM bp_basket WHERE owner_user_id = %s AND is_demo = FALSE"
    " ORDER BY updated_at DESC, basket_id DESC"
)
_SQL_LIST_ALL = (
    "SELECT basket_id, owner_user_id, name, description, method, assets, params,"
    " latest_result, is_demo, display_order, created_at, updated_at"
    " FROM bp_basket"
    " ORDER BY is_demo DESC,"
    " CASE WHEN is_demo THEN display_order END ASC NULLS LAST,"
    " updated_at DESC"
)
_SQL_LIST_USER_VISIBLE = (
    "SELECT basket_id, owner_user_id, name, description, method, assets, params,"
    " latest_result, is_demo, display_order, created_at, updated_at"
    " FROM bp_basket WHERE is_demo = TRUE OR owner_user_id = %s"
    " ORDER BY is_demo DESC,"
    " CASE WHEN is_demo THEN display_order END ASC NULLS LAST,"
    " updated_at DESC"
)


def _basket_row(row, columns) -> dict:
    item = dict(zip(columns, row))
    return _json_safe(item)


def _fetch_basket(cur, basket_id: int) -> Optional[dict]:
    cur.execute(_SQL_FETCH_BASKET, (basket_id,))
    row = cur.fetchone()
    if row is None:
        return None
    return _basket_row(row, [d.name for d in cur.description])


def _can_view(basket: dict, user: auth.UserContext | None) -> bool:
    """示例对所有人开放；非示例仅 owner / 管理员。"""
    if basket.get("is_demo"):
        return True
    if user is None or user.user_id is None:
        return False
    if user.is_admin:
        return True
    return basket.get("owner_user_id") == user.user_id


def _can_edit(basket: dict, user: auth.UserContext | None) -> bool:
    """示例仅管理员；非示例 owner 或管理员。"""
    if user is None or user.user_id is None:
        return False
    if user.is_admin:
        return True
    if basket.get("is_demo"):
        return False
    return basket.get("owner_user_id") == user.user_id


def _validate_scope(scope: Optional[str]) -> Optional[str]:
    if scope is None or scope == "":
        return None
    value = str(scope).strip().lower()
    if value not in _SCOPES:
        raise HTTPException(400, f"未知 scope={scope!r}（可选: demo / mine）")
    return value


def _parse_iso_date(value: Any) -> Optional[date]:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise HTTPException(400, f"非法日期: {value!r}") from exc


def _finite_float(value: Any) -> Optional[float]:
    try:
        fv = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(fv):
        return None
    return fv


def _normalized_default_risk_free(value: Any) -> float:
    fv = _finite_float(value)
    if fv is None or fv < 0:
        return float(DEFAULT_RISK_FREE)
    return float(fv)


def _clamp_rate(value: Any, default: float, lo: float, hi: float) -> float:
    """费用/滑点/印花税参数解析：非法值回退默认，越界裁剪（不抛 400，保证重算可用）。"""
    fv = _finite_float(value)
    if fv is None:
        return float(default)
    return min(float(hi), max(float(lo), fv))


def _recompute_params(
    raw: Any, *, default_risk_free: Optional[float] = DEFAULT_RISK_FREE
) -> dict:
    """从 bp_basket.params 解析回测参数（与 /api/basket/backtest 同口径）。"""
    data = raw if isinstance(raw, dict) else {}
    default_rf = _normalized_default_risk_free(default_risk_free)

    try:
        lookback = int(_finite_float(data.get("lookback_days")))
    except (TypeError, ValueError):
        lookback = 156
    lookback = min(5000, max(2, lookback))

    band_f = _finite_float(data.get("rebalance_band"))
    band = 0.05 if band_f is None else min(1.0, max(0.0, band_f))

    raw_rf = data.get("risk_free")
    if raw_rf is None:
        risk_free = default_rf
    else:
        rf_f = _finite_float(raw_rf)
        risk_free = default_rf if rf_f is None else rf_f

    raw_cap = data.get("max_weight")
    max_weight: Optional[float] = None
    if raw_cap is not None:
        candidate = _finite_float(raw_cap)
        if candidate is not None and 0 < candidate <= 1:
            max_weight = candidate

    budget = data.get("risk_budget")
    risk_budget = (
        {str(k): v for k, v in budget.items()}
        if isinstance(budget, dict) and budget
        else None
    )

    start = _parse_iso_date(data.get("start"))
    end = _parse_iso_date(data.get("end"))
    if start is not None and end is not None and start > end:
        raise HTTPException(400, "start 不能晚于 end")
    return {
        "lookback_days": lookback,
        "rebalance_band": band,
        "risk_free": risk_free,
        "max_weight": max_weight,
        "risk_budget": risk_budget,
        "start": start,
        "end": end,
        "fee_rate": _clamp_rate(data.get("fee_rate"), DEFAULT_FEE_RATE, 0.0, 0.1),
        "slippage_rate": _clamp_rate(
            data.get("slippage_rate"), DEFAULT_SLIPPAGE_RATE, 0.0, 0.1
        ),
        "stamp_duty_rate": _clamp_rate(
            data.get("stamp_duty_rate"), DEFAULT_STAMP_DUTY_RATE, 0.0, 0.01
        ),
    }


# ---------------------------------------------------------------------------
# 定义校验 / 服务端结果 provenance / 列表压缩
# ---------------------------------------------------------------------------
def _stored_asset_pairs(assets: Any) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    if not isinstance(assets, list):
        return pairs
    for item in assets:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").strip()
        source = str(item.get("source") or "").strip()
        if symbol and source:
            pairs.append((symbol, source))
    return pairs


def _asset_keys(pairs: list[tuple[str, str]]) -> list[str]:
    return [f"{symbol}@{source}" for symbol, source in pairs]


def _compute_asset_hash(pairs: list[tuple[str, str]]) -> str:
    return _asset_hash(_asset_keys(pairs))


def _validate_risk_budget_for_assets(
    risk_budget: Any, keys: list[str]
) -> None:
    if not isinstance(risk_budget, dict) or not risk_budget:
        raise HTTPException(400, "risk_budget 不能为空")
    unknown = sorted(set(risk_budget) - set(keys))
    if unknown:
        raise HTTPException(400, f"risk_budget 含未知资产: {', '.join(unknown)}")
    total = 0.0
    for key, value in risk_budget.items():
        fv = _finite_float(value)
        if fv is None:
            raise HTTPException(400, f"risk_budget[{key}] 必须是有限数值")
        if fv < 0:
            raise HTTPException(400, f"risk_budget[{key}] 必须是非负有限数")
        total += fv
    if abs(total - 1.0) > 1e-6:
        raise HTTPException(400, f"risk_budget 合计必须为 1（当前 {total:.6f}）")


def _validate_definition_for_recompute(
    basket: dict, *, default_risk_free: float
) -> tuple[str, list[tuple[str, str]], dict]:
    method = str(basket.get("method") or "").strip()
    if method not in METHODS:
        raise HTTPException(400, f"未知优化方法 method={method!r}")
    pairs = _stored_asset_pairs(basket.get("assets"))
    if not pairs:
        raise HTTPException(400, "篮子没有有效资产")
    if len(pairs) > 64:
        raise HTTPException(400, "篮子资产数量超过上限 64")
    seen: set[tuple[str, str]] = set()
    for pair in pairs:
        if pair in seen:
            raise HTTPException(400, f"重复资产: {pair[0]}@{pair[1]}")
        seen.add(pair)
    params = _recompute_params(
        basket.get("params"), default_risk_free=default_risk_free
    )
    if method == "risk_budget" and params.get("risk_budget") is not None:
        _validate_risk_budget_for_assets(
            params["risk_budget"], _asset_keys(pairs)
        )
    return method, pairs, params


def _load_panel_for_recompute(
    conn, pairs: list[tuple[str, str]], *, allow_clean: bool = True
):
    try:
        panel = (
            repo.load_price_panel(conn, pairs)
            if allow_clean
            else repo.load_price_panel(conn, pairs, allow_clean=False)
        )
    except ValueError as exc:
        message = str(exc)
        status = 404 if "无清洗行情数据" in message else 400
        raise HTTPException(status, message) from exc
    if panel is None or panel.empty:
        raise HTTPException(400, "所选区间无清洗行情数据")
    return panel


def _admin_default_risk_free(conn) -> float:
    try:
        value = repo.get_default_risk_free_rate(conn)
    except (KeyError, TypeError, ValueError):
        return float(DEFAULT_RISK_FREE)
    return _normalized_default_risk_free(value)


def _canonical_budget(value: Any) -> Optional[dict[str, Any]]:
    if not isinstance(value, dict) or not value:
        return None
    out: dict[str, Any] = {}
    for key, raw in value.items():
        fv = _finite_float(raw)
        out[str(key)] = round(fv, 12) if fv is not None else str(raw)
    return dict(sorted(out.items()))


def _close_numbers(a: Any, b: Any, *, tol: float = 1e-9) -> bool:
    if a is None or b is None:
        return a is None and b is None
    fa = _finite_float(a)
    fb = _finite_float(b)
    if fa is None or fb is None:
        return False
    return abs(fa - fb) <= tol


def _result_matches_definition(result: dict, basket: dict) -> bool:
    params = result.get("params")
    if not isinstance(params, dict):
        return False
    method = str(basket.get("method") or "").strip()
    if not method:
        return False
    if str(params.get("method") or "") != method:
        return False
    top_method = result.get("method")
    if top_method is not None and str(top_method) != method:
        return False
    pairs = _stored_asset_pairs(basket.get("assets"))
    if not pairs:
        return False
    if params.get("asset_hash") != _compute_asset_hash(pairs):
        return False

    raw_params = basket.get("params")
    try:
        parsed = _recompute_params(raw_params, default_risk_free=DEFAULT_RISK_FREE)
    except HTTPException:
        return False

    if "lookback_days" in params:
        lookback = _finite_float(params.get("lookback_days"))
        if lookback is None or int(lookback) != int(parsed["lookback_days"]):
            return False
    if "rebalance_band" in params and not _close_numbers(
        params.get("rebalance_band"), parsed["rebalance_band"]
    ):
        return False
    if "max_weight" in params:
        raw_cap = params.get("max_weight")
        parsed_cap = parsed["max_weight"]
        if (raw_cap is None) != (parsed_cap is None):
            return False
        if raw_cap is not None and not _close_numbers(raw_cap, parsed_cap):
            return False

    raw_has_rf = (
        isinstance(raw_params, dict) and raw_params.get("risk_free") is not None
    )
    if raw_has_rf and "risk_free" in params:
        if not _close_numbers(params.get("risk_free"), parsed["risk_free"]):
            return False

    for key in ("start", "end"):
        if key not in params:
            continue
        parsed_date = parsed.get(key)
        expected = (
            parsed_date.isoformat()[:10] if parsed_date is not None else None
        )
        got = params.get(key)
        got_norm = str(got)[:10] if got not in (None, "") else None
        if got_norm != expected:
            return False

    for key in ("fee_rate", "slippage_rate", "stamp_duty_rate"):
        if key in params and not _close_numbers(params.get(key), parsed[key]):
            return False

    if _canonical_budget(params.get("risk_budget")) != _canonical_budget(
        parsed.get("risk_budget")
    ):
        return False
    return True


def _is_trusted_result(result: Any, basket: Optional[dict] = None) -> bool:
    """只接受当前服务端生成、结构完整且对应当前定义的结果。"""
    if not isinstance(result, dict):
        return False
    if result.get("generated_by") != _SERVER_GENERATED_BY:
        return False
    if result.get("schema_version") != _RESULT_SCHEMA_VERSION:
        return False
    params = result.get("params")
    metrics = result.get("metrics")
    nav = result.get("nav")
    weights = result.get("weights")
    if not isinstance(params, dict) or not isinstance(metrics, dict):
        return False
    if not isinstance(params.get("asset_hash"), str) or not params.get("asset_hash"):
        return False
    if not isinstance(params.get("method"), str) or not params.get("method"):
        return False
    if not isinstance(nav, list) or not nav:
        return False
    nav_ok = any(
        isinstance(row, dict)
        and row.get("trade_date") not in (None, "")
        and _finite_float(row.get("nav")) is not None
        for row in nav
    )
    if not nav_ok:
        return False
    if not isinstance(weights, list) or not weights:
        return False
    if not any(
        isinstance(row, dict) and _finite_float(row.get("weight")) is not None
        for row in weights
    ):
        return False
    for key in ("annualized_return", "max_drawdown", "sharpe"):
        if key in result and _finite_float(result.get(key)) is None:
            return False
    if basket is not None and not _result_matches_definition(result, basket):
        return False
    return True


def _build_server_summary(
    panel,
    *,
    method: str,
    params: dict,
    trading_days: int,
    min_window: int,
) -> dict:
    summary = build_latest_result(
        panel,
        method=method,
        lookback_days=params["lookback_days"],
        rebalance_band=params["rebalance_band"],
        risk_free=params["risk_free"],
        max_weight=params["max_weight"],
        risk_budget=params["risk_budget"],
        start=params["start"],
        end=params["end"],
        trading_days=int(trading_days),
        min_window=int(min_window),
        fee_rate=params["fee_rate"],
        slippage_rate=params["slippage_rate"],
        stamp_duty_rate=params["stamp_duty_rate"],
    )
    out = dict(summary)
    out["generated_by"] = _SERVER_GENERATED_BY
    out["schema_version"] = _RESULT_SCHEMA_VERSION
    out["risk_budget"] = params.get("risk_budget")
    params_out = dict(out.get("params") or {})
    params_out["fee_rate"] = float(params["fee_rate"])
    params_out["slippage_rate"] = float(params["slippage_rate"])
    params_out["stamp_duty_rate"] = float(params["stamp_duty_rate"])
    params_out["risk_budget"] = params.get("risk_budget")
    out["params"] = params_out
    out["method"] = method
    return _json_safe(out)


def _compute_basket_summary(
    conn,
    basket: dict,
    *,
    trading_days: int,
    min_window: int,
    default_risk_free: Optional[float] = None,
    allow_clean: bool = True,
) -> dict:
    default_rf = (
        _admin_default_risk_free(conn)
        if default_risk_free is None
        else _normalized_default_risk_free(default_risk_free)
    )
    method, pairs, params = _validate_definition_for_recompute(
        basket, default_risk_free=default_rf
    )
    panel = _load_panel_for_recompute(conn, pairs, allow_clean=allow_clean)
    try:
        return _build_server_summary(
            panel,
            method=method,
            params=params,
            trading_days=trading_days,
            min_window=min_window,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _normalized_nav_entries(
    raw_rows: Any,
) -> list[tuple[date, float, dict]]:
    if not isinstance(raw_rows, list):
        return []
    entries: list[tuple[date, float, dict]] = []
    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        trade = row.get("trade_date")
        if trade in (None, ""):
            continue
        try:
            trade_date = date.fromisoformat(str(trade)[:10])
        except ValueError:
            continue
        nav = _finite_float(row.get("nav"))
        if nav is None:
            continue
        entries.append((trade_date, nav, dict(row)))

    entries.sort(key=lambda item: item[0])
    dedup: list[tuple[date, float, dict]] = []
    for entry in entries:
        if dedup and dedup[-1][0] == entry[0]:
            dedup[-1] = entry
        else:
            dedup.append(entry)
    return dedup


def _downsample_nav_entries(
    entries: list[tuple[date, float, dict]], max_points: int = _LIST_NAV_MAX_POINTS
) -> list[dict]:
    """LTTB 下采样：保留首尾与形状极值，最多 max_points 个点。"""
    n = len(entries)
    if n == 0 or max_points <= 0:
        return []
    if n <= max_points:
        return [dict(row) for _, _, row in entries]
    if max_points == 1:
        return [dict(entries[0][2])]
    if max_points == 2:
        return [dict(entries[0][2]), dict(entries[-1][2])]

    ys = [nav for _, nav, _ in entries]
    sampled_indices = [0]
    every = (n - 2) / (max_points - 2)
    anchor = 0
    for i in range(max_points - 2):
        avg_start = int((i + 1) * every) + 1
        avg_end = min(n, int((i + 2) * every) + 1)
        if avg_start >= avg_end:
            avg_start = max(1, min(avg_start, n - 1))
            avg_end = min(n, avg_start + 1)
        avg_x = 0.0
        avg_y = 0.0
        count = avg_end - avg_start
        for j in range(avg_start, avg_end):
            avg_x += j
            avg_y += ys[j]
        if count <= 0:
            avg_x = float(max(1, min(n - 1, anchor + 1)))
            avg_y = ys[int(avg_x)]
        else:
            avg_x /= count
            avg_y /= count

        range_start = max(1, min(int(i * every) + 1, n - 1))
        range_end = max(range_start + 1, min(int((i + 1) * every) + 1, n))
        point_ax = anchor
        point_ay = ys[anchor]
        max_area = -1.0
        chosen = range_start
        for j in range(range_start, range_end):
            area = abs(
                (point_ax - avg_x) * (ys[j] - point_ay)
                - (point_ax - j) * (avg_y - point_ay)
            )
            if area > max_area:
                max_area = area
                chosen = j
        sampled_indices.append(chosen)
        anchor = chosen

    sampled_indices.append(n - 1)
    out: list[dict] = []
    seen: set[int] = set()
    for idx in sampled_indices:
        if idx in seen:
            continue
        seen.add(idx)
        out.append(dict(entries[idx][2]))
    return out[:max_points]


def _compute_period_returns(
    entries: list[tuple[date, float, dict]],
) -> tuple[Optional[float], Optional[float]]:
    """从完整净值序列计算 1Y / YTD，使用真实上年末/去年同期收盘。"""
    if not entries:
        return None, None
    last_date, last_nav, _ = entries[-1]
    if not math.isfinite(last_nav) or last_nav <= 0:
        return None, None

    year_start = date(last_date.year, 1, 1)
    prior_year_close: Optional[float] = None
    for trade_date, nav, _ in entries:
        if trade_date < year_start:
            prior_year_close = nav
        else:
            break

    ytd: Optional[float] = None
    if prior_year_close is not None and prior_year_close > 0:
        ytd = float(last_nav / prior_year_close - 1.0)

    try:
        anniversary = date(last_date.year - 1, last_date.month, last_date.day)
    except ValueError:
        anniversary = date(last_date.year - 1, 2, 28)
    one_year_base: Optional[float] = None
    for trade_date, nav, _ in entries:
        if trade_date <= anniversary:
            one_year_base = nav
        else:
            break
    one_year: Optional[float] = None
    if one_year_base is not None and one_year_base > 0:
        one_year = float(last_nav / one_year_base - 1.0)
    return one_year, ytd


def _sorted_weights(weights: Any) -> list[dict]:
    """按权重降序（并列保持原顺序）排列全部有效权重行；非正权重仅在全部非正时保留。"""
    rows: list[tuple[float, int, dict]] = []
    if isinstance(weights, list):
        for index, item in enumerate(weights):
            if not isinstance(item, dict):
                continue
            weight = _finite_float(item.get("weight"))
            if weight is None:
                continue
            rows.append((weight, index, dict(item)))
    positive = [item for item in rows if item[0] > 0]
    chosen = positive if positive else rows
    chosen.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in chosen]


def _top_weights(weights: Any) -> list[dict]:
    return _sorted_weights(weights)[:_LIST_TOP_WEIGHTS]


_WEIGHT_NAME_SQL = (
    "SELECT symbol, source, name FROM bp_index_config"
    " WHERE (symbol || '@' || source) = ANY(%s)"
)


def _attach_weight_names(cur, rows: list[dict]) -> None:
    """给列表结果的权重行附上资产显示名（bp_index_config.name）。

    只在 name 非空且不同于 symbol 时写入 name 字段；缺失时前端回退显示代码。
    单条 SQL 解析全部篮子用到的 (symbol@source)，不在序列化里逐行查询。
    """
    keys: set[str] = set()
    for row in rows:
        latest = row.get("latest_result")
        if not isinstance(latest, dict):
            continue
        for item in latest.get("weights") or []:
            if isinstance(item, dict) and item.get("symbol") and item.get("source"):
                keys.add(f"{item['symbol']}@{item['source']}")
    if not keys:
        return
    cur.execute(_WEIGHT_NAME_SQL, (sorted(keys),))
    names = {
        f"{symbol}@{source}": name
        for symbol, source, name in cur.fetchall()
        if isinstance(name, str) and name.strip()
    }
    for row in rows:
        latest = row.get("latest_result")
        if not isinstance(latest, dict):
            continue
        for item in latest.get("weights") or []:
            if not isinstance(item, dict):
                continue
            name = names.get(f"{item.get('symbol')}@{item.get('source')}")
            if name and name != item.get("symbol"):
                item["name"] = name


def _compact_latest_result(basket: dict) -> Optional[dict]:
    raw = basket.get("latest_result")
    if not _is_trusted_result(raw, basket):
        return None
    result = dict(raw)
    metrics = dict(raw.get("metrics") or {})
    for key in (
        "annualized_return",
        "annualized_vol",
        "max_drawdown",
        "sharpe",
        "sortino",
        "calmar",
    ):
        if key not in metrics and raw.get(key) is not None:
            metrics[key] = raw.get(key)

    entries = _normalized_nav_entries(raw.get("nav"))
    one_year, ytd = _compute_period_returns(entries)
    if one_year is not None:
        metrics["return_1y"] = one_year
        result["return_1y"] = one_year
    elif "return_1y" in metrics and _finite_float(metrics["return_1y"]) is not None:
        result.setdefault("return_1y", metrics["return_1y"])
    if ytd is not None:
        metrics["ytd_return"] = ytd
        result["ytd_return"] = ytd
    elif "ytd_return" in metrics and _finite_float(metrics["ytd_return"]) is not None:
        result.setdefault("ytd_return", metrics["ytd_return"])

    result["metrics"] = metrics
    ordered = _sorted_weights(raw.get("weights"))
    # 列表只带前 5 大权重；其余权重的合计（other_weight）、总项数与总权重一并给出，
    # 前端据此绘制「前 5 大 + 其他」环形图（不能从截断后的 5 行自行推「其他」）。
    rest = ordered[_LIST_TOP_WEIGHTS:]
    result["weights"] = ordered[:_LIST_TOP_WEIGHTS]
    result["other_weight"] = round(
        sum(_finite_float(item.get("weight")) or 0.0 for item in rest), 10
    )
    result["weight_count"] = len(ordered)
    result["weight_total"] = round(
        sum(_finite_float(item.get("weight")) or 0.0 for item in ordered), 10
    )
    result["nav"] = _downsample_nav_entries(entries, _LIST_NAV_MAX_POINTS)
    for nav_key in ("buy_hold_nav", "equal_weight_nav"):
        if isinstance(result.get(nav_key), list):
            child_entries = _normalized_nav_entries(result.get(nav_key))
            result[nav_key] = _downsample_nav_entries(
                child_entries, _LIST_NAV_MAX_POINTS
            )
    return _json_safe(result)


def _validated_full_result(basket: dict) -> Optional[dict]:
    raw = basket.get("latest_result")
    return raw if _is_trusted_result(raw, basket) else None


def _definition_changed(basket: dict, payload: BasketUpdateIn) -> bool:
    if payload.method is not None and payload.method != basket.get("method"):
        return True
    if payload.assets is not None:
        payload_pairs = [(a.symbol, a.source) for a in payload.assets]
        if payload_pairs != _stored_asset_pairs(basket.get("assets")):
            return True
    if payload.params is not None:
        existing_params = (
            basket.get("params") if isinstance(basket.get("params"), dict) else {}
        )
        if payload.params != existing_params:
            return True
    return False


def register_routes(app: FastAPI) -> None:
    settings = load_settings()
    trading_days = settings.trading_days
    default_min_window = settings.min_window

    @app.get("/api/baskets")
    def list_baskets(
        scope: Optional[str] = None,
        user: auth.UserContext | None = Depends(auth.optional_user),
    ) -> dict:
        scope = _validate_scope(scope)
        with db.get_conn() as conn, conn.cursor() as cur:
            if user is None or user.user_id is None:
                # 匿名：仅示例；scope=mine 视为空（读操作不 401，前端可并行拉取后合并）
                if scope == "mine":
                    rows: list[dict] = []
                else:
                    cur.execute(_SQL_LIST_DEMO)
                    rows = [
                        _basket_row(r, [d.name for d in cur.description])
                        for r in cur.fetchall()
                    ]
            elif scope == "demo":
                cur.execute(_SQL_LIST_DEMO)
                rows = [
                    _basket_row(r, [d.name for d in cur.description])
                    for r in cur.fetchall()
                ]
            elif scope == "mine":
                cur.execute(_SQL_LIST_MINE, (user.user_id,))
                rows = [
                    _basket_row(r, [d.name for d in cur.description])
                    for r in cur.fetchall()
                ]
            elif user.is_admin:
                cur.execute(_SQL_LIST_ALL)
                rows = [
                    _basket_row(r, [d.name for d in cur.description])
                    for r in cur.fetchall()
                ]
            else:
                cur.execute(_SQL_LIST_USER_VISIBLE, (user.user_id,))
                rows = [
                    _basket_row(r, [d.name for d in cur.description])
                    for r in cur.fetchall()
                ]
            for row in rows:
                row["latest_result"] = _compact_latest_result(row)
            _attach_weight_names(cur, rows)
        return {"data": rows, "meta": {"rows": len(rows), "scope": scope}}

    @app.get("/api/baskets/{basket_id}")
    def get_basket(
        basket_id: int,
        user: auth.UserContext | None = Depends(auth.optional_user),
    ) -> dict:
        with db.get_conn() as conn, conn.cursor() as cur:
            basket = _fetch_basket(cur, basket_id)
        if basket is None:
            raise HTTPException(404, "篮子不存在")
        if not _can_view(basket, user):
            raise HTTPException(403, "无权查看该篮子")
        safe = dict(basket)
        safe["latest_result"] = _validated_full_result(basket)
        return {"data": safe}

    @app.post("/api/baskets")
    def create_basket(
        payload: BasketSaveIn,
        user: auth.UserContext = Depends(auth.require_user),
    ) -> dict:
        if user is None or user.user_id is None:
            raise HTTPException(401, "需要登录")
        assets = [{"symbol": a.symbol, "source": a.source} for a in payload.assets]
        with db.get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO bp_basket (owner_user_id, name, description, method, assets, params, latest_result)"
                " VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb)"
                " RETURNING basket_id, created_at, updated_at",
                (
                    user.user_id,
                    payload.name,
                    payload.description,
                    payload.method,
                    Jsonb(_json_safe(assets)),
                    Jsonb(_json_safe(payload.params or {})),
                    # 创建时忽略客户端 latest_result（防伪造）：新篮子的结果只能由
                    # 服务端重算生成。
                    None,
                ),
            )
            row = cur.fetchone()
            conn.commit()
        return {"data": {"basket_id": row[0], "created_at": row[1], "updated_at": row[2]}}

    @app.patch("/api/baskets/{basket_id}")
    def update_basket(
        basket_id: int,
        payload: BasketUpdateIn,
        user: auth.UserContext = Depends(auth.require_user),
    ) -> dict:
        with db.get_conn() as conn, conn.cursor() as cur:
            basket = _fetch_basket(cur, basket_id)
            if basket is None:
                raise HTTPException(404, "篮子不存在")
            if not _can_edit(basket, user):
                raise HTTPException(403, "无权编辑该篮子")

            definition_changed = _definition_changed(basket, payload)
            candidate = dict(basket)
            if payload.method is not None:
                candidate["method"] = payload.method
            if payload.assets is not None:
                candidate["assets"] = [
                    {"symbol": a.symbol, "source": a.source}
                    for a in payload.assets
                ]
            if payload.params is not None:
                candidate["params"] = dict(payload.params)

            # 客户端若携带 latest_result，一律不使用其 metrics/params。定义未变
            # 且已有可信结果时直接保留；否则由服务端按（即将持久化的）定义重算。
            summary: Optional[dict] = None
            if payload.latest_result is not None:
                existing_valid = (
                    not definition_changed
                    and _is_trusted_result(basket.get("latest_result"), candidate)
                )
                if not existing_valid:
                    try:
                        summary = _compute_basket_summary(
                            conn,
                            candidate,
                            trading_days=trading_days,
                            min_window=default_min_window,
                        )
                    except HTTPException as exc:
                        raise HTTPException(
                            400,
                            "客户端 latest_result 不可信，必须由服务端重算"
                            f"（POST /api/baskets/{basket_id}/recompute）：{exc.detail}",
                        ) from exc

            sets: list[str] = []
            values: list[Any] = []
            if payload.name is not None:
                sets.append("name = %s")
                values.append(payload.name)
            if payload.description is not None:
                sets.append("description = %s")
                values.append(payload.description)
            if payload.method is not None:
                sets.append("method = %s")
                values.append(payload.method)
            if payload.assets is not None:
                sets.append("assets = %s::jsonb")
                values.append(
                    Jsonb(
                        _json_safe(
                            [
                                {"symbol": a.symbol, "source": a.source}
                                for a in payload.assets
                            ]
                        )
                    )
                )
            if payload.params is not None:
                sets.append("params = %s::jsonb")
                values.append(Jsonb(_json_safe(payload.params)))
            if summary is not None:
                sets.append("latest_result = %s::jsonb")
                values.append(Jsonb(_json_safe(summary)))
            elif definition_changed:
                # 定义变更后旧结果对任何用户都失效（不再只针对示例篮子）。
                sets.append("latest_result = %s::jsonb")
                values.append(None)
            if not sets:
                safe = dict(basket)
                safe["latest_result"] = _validated_full_result(basket)
                return {"data": safe}
            sets.append("updated_at = now()")
            cur.execute(
                "UPDATE bp_basket SET " + ", ".join(sets) + " WHERE basket_id = %s RETURNING updated_at",
                (*values, basket_id),
            )
            row = cur.fetchone()
            conn.commit()
        data: dict[str, Any] = {"basket_id": basket_id, "updated_at": row[0]}
        if summary is not None:
            data["latest_result"] = summary
        return {"data": data}

    @app.post("/api/baskets/{basket_id}/copy")
    def copy_basket(
        basket_id: int,
        payload: BasketCopyIn | None = None,
        user: auth.UserContext = Depends(auth.require_user),
    ) -> dict:
        if user is None or user.user_id is None:
            raise HTTPException(401, "需要登录")
        with db.get_conn() as conn, conn.cursor() as cur:
            basket = _fetch_basket(cur, basket_id)
            if basket is None:
                raise HTTPException(404, "篮子不存在")
            if not _can_view(basket, user):
                raise HTTPException(403, "无权复制该篮子")
            new_name = (payload.name if payload else None) or (basket["name"] + " 副本")
            copied_result = _validated_full_result(basket)
            cur.execute(
                "INSERT INTO bp_basket (owner_user_id, name, description, method, assets, params, latest_result)"
                " VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb) RETURNING basket_id",
                (
                    user.user_id,
                    new_name,
                    basket.get("description"),
                    basket.get("method"),
                    Jsonb(_json_safe(basket.get("assets"))),
                    Jsonb(_json_safe(basket.get("params"))),
                    Jsonb(_json_safe(copied_result))
                    if copied_result is not None
                    else None,
                ),
            )
            new_id = cur.fetchone()[0]
            conn.commit()
        return {"data": {"basket_id": new_id}}

    @app.delete("/api/baskets/{basket_id}")
    def delete_basket(
        basket_id: int,
        user: auth.UserContext = Depends(auth.require_user),
    ) -> dict:
        with db.get_conn() as conn, conn.cursor() as cur:
            basket = _fetch_basket(cur, basket_id)
            if basket is None:
                raise HTTPException(404, "篮子不存在")
            if not _can_edit(basket, user):
                raise HTTPException(403, "无权删除该篮子")
            cur.execute("DELETE FROM bp_basket WHERE basket_id = %s", (basket_id,))
            conn.commit()
        return {"data": {"basket_id": basket_id, "deleted": True}}

    @app.post("/api/baskets/{basket_id}/recompute")
    def recompute_basket(
        basket_id: int,
        user: auth.UserContext = Depends(auth.require_user),
    ) -> dict:
        """服务端重算 latest_result（同步；不落任务队列）。

        权限：私有篮子 owner / 管理员；示例篮子仅管理员。数据只读
        bp_quote_clean（经 repositories.load_price_panel），定义取持久化的
        method / assets / params，失败不写库、不伪造结果。
        """
        if user is None or user.user_id is None:
            raise HTTPException(401, "需要登录")
        with db.get_conn() as conn, conn.cursor() as cur:
            basket = _fetch_basket(cur, basket_id)
            if basket is None:
                raise HTTPException(404, "篮子不存在")
            if not _can_edit(basket, user):
                raise HTTPException(403, "无权重算该篮子")
            summary = _compute_basket_summary(
                conn,
                basket,
                trading_days=trading_days,
                min_window=default_min_window,
            )
            cur.execute(
                "UPDATE bp_basket SET latest_result = %s::jsonb, updated_at = now()"
                " WHERE basket_id = %s",
                (Jsonb(_json_safe(summary)), basket_id),
            )
            conn.commit()
        return {"data": {"basket_id": basket_id, "latest_result": summary}}
