"""篮子 latest_result 信任边界、压缩列表、定义失效与 recompute 权限测试。"""
from __future__ import annotations

import inspect
import re
from contextlib import contextmanager
from datetime import date, datetime, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from fastapi import FastAPI, HTTPException

from bp_api import auth, baskets

USER1 = auth.UserContext(user_id=1, email="u1@example.com", role="user", is_admin=False)
USER2 = auth.UserContext(user_id=2, email="u2@example.com", role="user", is_admin=False)
ADMIN = auth.UserContext(user_id=9, email="admin@example.com", role="admin", is_admin=True)
NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)

_COLUMNS = (
    "basket_id",
    "owner_user_id",
    "name",
    "description",
    "method",
    "assets",
    "params",
    "latest_result",
    "is_demo",
    "display_order",
    "created_at",
    "updated_at",
)


def _unwrap(value):
    return getattr(value, "obj", value)


def _assets3() -> list[dict]:
    return [
        {"symbol": "600519", "source": "etl_a_stock"},
        {"symbol": "300750", "source": "etl_a_stock"},
        {"symbol": "600036", "source": "etl_a_stock"},
    ]


def _row(
    basket_id: int,
    *,
    owner: int | None = USER1.user_id,
    is_demo: bool = False,
    latest_result: dict | None = None,
    method: str = "risk_parity",
    assets: list[dict] | None = None,
    params: dict | None = None,
    name: str | None = None,
    display_order: int | None = None,
) -> dict:
    return {
        "basket_id": basket_id,
        "owner_user_id": owner,
        "name": name or f"篮子{basket_id}",
        "description": None,
        "method": method,
        "assets": _assets3() if assets is None else assets,
        "params": {"lookback_days": 60} if params is None else params,
        "latest_result": latest_result,
        "is_demo": is_demo,
        "display_order": display_order,
        "created_at": NOW,
        "updated_at": NOW,
    }


def _trusted_result(
    basket_row: dict,
    *,
    nav: list[dict] | None = None,
    weights: list[dict] | None = None,
    metrics: dict | None = None,
) -> dict:
    parsed = baskets._recompute_params(
        basket_row.get("params"), default_risk_free=0.015
    )
    pairs = baskets._stored_asset_pairs(basket_row.get("assets"))
    params_out = {
        "method": basket_row["method"],
        "lookback_days": parsed["lookback_days"],
        "rebalance_band": parsed["rebalance_band"],
        "risk_free": parsed["risk_free"],
        "max_weight": parsed["max_weight"],
        "start": parsed["start"].isoformat()[:10] if parsed["start"] else None,
        "end": parsed["end"].isoformat()[:10] if parsed["end"] else None,
        "asset_hash": baskets._compute_asset_hash(pairs),
        "fee_rate": parsed["fee_rate"],
        "slippage_rate": parsed["slippage_rate"],
        "stamp_duty_rate": parsed["stamp_duty_rate"],
        "risk_budget": parsed["risk_budget"],
    }
    base_nav = (
        nav
        if nav is not None
        else [{"trade_date": "2026-11-26", "nav": 1.0, "ret": 0.0}]
    )
    base_weights = (
        weights
        if weights is not None
        else [
            {"symbol": s, "source": src, "weight": 1.0 / len(pairs)}
            for s, src in pairs
        ]
    )
    return {
        "generated_by": baskets._SERVER_GENERATED_BY,
        "schema_version": baskets._RESULT_SCHEMA_VERSION,
        "method": basket_row["method"],
        "params": params_out,
        "as_of": base_nav[-1]["trade_date"] if base_nav else None,
        "computed_at": "2026-11-27T00:00:00+00:00",
        "annualized_return": 0.1,
        "annualized_vol": 0.2,
        "max_drawdown": -0.15,
        "sharpe": 1.2,
        "sortino": 1.5,
        "calmar": 0.7,
        "n_obs": len(base_nav),
        "metrics": metrics
        if metrics is not None
        else {"annualized_return": 0.1, "max_drawdown": -0.15, "sharpe": 1.2},
        "nav": base_nav,
        "weights": base_weights,
    }


class _State:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.next_id = max((row["basket_id"] for row in rows), default=0) + 1
        self.queries: list[tuple[str, object]] = []
        self.commits = 0


class _FakeCursor:
    def __init__(self, conn: "_FakeConn") -> None:
        self.conn = conn
        self._rows: list = []
        self.description: list = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def _select(self, sql: str, params) -> None:
        state = self.conn.state
        match = re.search(r"SELECT (.+?) FROM bp_basket", sql, re.S)
        select = match.group(1) if match else ", ".join(_COLUMNS)
        raw_columns = [c.strip() for c in select.split(",")]
        columns = [c.rsplit(" AS ", 1)[-1].strip() for c in raw_columns]
        self.description = [SimpleNamespace(name=col) for col in columns]
        if "WHERE basket_id = %s" in sql:
            target = next((row for row in state.rows if row["basket_id"] == params[0]), None)
            selected = [target] if target else []
        elif "WHERE owner_user_id = %s AND is_demo = FALSE" in sql:
            selected = [r for r in state.rows if r["owner_user_id"] == params[0] and not r["is_demo"]]
        elif "WHERE is_demo = TRUE OR owner_user_id = %s" in sql:
            selected = [r for r in state.rows if r["is_demo"] or r["owner_user_id"] == params[0]]
        elif "WHERE is_demo = TRUE" in sql:
            selected = [r for r in state.rows if r["is_demo"]]
        else:
            selected = list(state.rows)
        if "ORDER BY is_demo DESC" in sql:
            selected = sorted(
                selected,
                key=lambda r: (
                    not r["is_demo"],
                    r["display_order"] if r["display_order"] is not None else 10**9,
                    -r["updated_at"].timestamp(),
                ),
            )
        elif "ORDER BY display_order ASC NULLS LAST" in sql:
            selected = sorted(
                selected,
                key=lambda r: (
                    r["display_order"] if r["display_order"] is not None else 10**9,
                    r["basket_id"],
                ),
            )
        elif "ORDER BY updated_at DESC" in sql:
            selected = sorted(selected, key=lambda r: (-r["updated_at"].timestamp(), -r["basket_id"]))
        self._rows = [tuple(row.get(col) for col in columns) for row in selected]

    def execute(self, sql: str, params=None) -> None:
        text = " ".join(str(sql).split())
        self.conn.state.queries.append((text, params))
        state = self.conn.state
        self._rows = []
        self.description = []
        self.rowcount = 0
        if text.startswith("SELECT") and "FROM bp_basket" in text:
            self._select(text, params or ())
        elif text.startswith("INSERT INTO bp_basket"):
            payload = [_unwrap(value) for value in params]
            new_row = _row(state.next_id, owner=payload[0])
            new_row.update(
                {
                    "name": payload[1],
                    "description": payload[2],
                    "method": payload[3],
                    "assets": payload[4],
                    "params": payload[5],
                    "latest_result": payload[6],
                    "is_demo": False,
                    "display_order": None,
                }
            )
            state.rows.append(new_row)
            state.next_id += 1
            if "created_at" in text:
                self._rows = [(new_row["basket_id"], new_row["created_at"], new_row["updated_at"])]
            else:
                self._rows = [(new_row["basket_id"],)]
        elif text.startswith("UPDATE bp_basket"):
            self._update(text, params or ())
        elif text.startswith("DELETE FROM bp_basket"):
            before = len(state.rows)
            state.rows = [r for r in state.rows if r["basket_id"] != params[0]]
            self.rowcount = before - len(state.rows)
        else:
            self._rows = []

    def _update(self, text: str, params) -> None:
        state = self.conn.state
        body = text.split(" SET ", 1)[1].split(" WHERE ", 1)[0]
        fragments = [f.strip() for f in body.split(",")]
        basket_id = params[-1]
        target = next((row for row in state.rows if row["basket_id"] == basket_id), None)
        if target is None:
            self._rows = []
            return
        values = list(params[:-1])
        vi = 0
        for fragment in fragments:
            if "now()" in fragment:
                target["updated_at"] = datetime.now(timezone.utc)
                continue
            column = fragment.split(" = ")[0].strip()
            target[column] = _unwrap(values[vi])
            vi += 1
        if "RETURNING updated_at" in text:
            self._rows = [(target["updated_at"],)]

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list:
        return self._rows


class _FakeConn:
    def __init__(self, state: _State) -> None:
        self.state = state

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self)

    def commit(self) -> None:
        self.state.commits += 1


@pytest.fixture
def routes() -> dict[tuple[str, str], object]:
    app = FastAPI()
    baskets.register_routes(app)
    return {
        (getattr(route, "path", None), method.upper()): route.endpoint
        for route in app.routes
        for method in getattr(route, "methods", set())
    }


@pytest.fixture
def panel() -> pd.DataFrame:
    dates = [d.date() for d in pd.bdate_range("2022-01-03", periods=400)]
    rng = np.random.default_rng(11)
    return pd.DataFrame(
        {
            "600519@etl_a_stock": 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.012, 400))),
            "300750@etl_a_stock": 100 * np.exp(np.cumsum(rng.normal(0.0005, 0.016, 400))),
            "600036@etl_a_stock": 100 * np.exp(np.cumsum(rng.normal(0.0002, 0.009, 400))),
        },
        index=dates,
    )


def _bind(
    monkeypatch,
    state: _State,
    panel: pd.DataFrame | None = None,
    *,
    default_rf=0.015,
) -> _FakeConn:
    conn = _FakeConn(state)

    @contextmanager
    def fake_get_conn():
        yield conn

    monkeypatch.setattr(baskets.db, "get_conn", fake_get_conn)
    monkeypatch.setattr(
        baskets.repo, "get_default_risk_free_rate", lambda _conn: default_rf
    )
    if panel is not None:

        def fake_load(conn, pairs):
            keys = [f"{symbol}@{source}" for symbol, source in pairs]
            missing = [key for key in keys if key not in panel.columns]
            if missing or not keys:
                raise ValueError(f"{missing[0] if missing else '资产'} 无清洗行情数据")
            return panel[keys].copy()

        monkeypatch.setattr(baskets.repo, "load_price_panel", fake_load)
    return conn


# ---------------------------------------------------------------------------
# 1. 遗留客户端数据与伪造结果不可见
# ---------------------------------------------------------------------------
def test_legacy_latest_result_not_served_or_copied(routes, monkeypatch):
    legacy = {
        "annualized_return": 9.9,
        "params": {"asset_hash": "forged"},
        "metrics": {"sharpe": 99.0},
        "nav": [{"trade_date": "2026-11-26", "nav": 5.0, "ret": 0.1}],
        "weights": [{"symbol": "600519", "source": "etl_a_stock", "weight": 1.0}],
    }
    state = _State([_row(1, owner=None, is_demo=True, latest_result=dict(legacy))])
    _bind(monkeypatch, state)

    listed = routes[("/api/baskets", "GET")](None, None)["data"][0]
    assert listed["latest_result"] is None
    detail = routes[("/api/baskets/{basket_id}", "GET")](1, None)["data"]
    assert detail["latest_result"] is None

    copied = routes[("/api/baskets/{basket_id}/copy", "POST")](1, None, USER1)["data"][
        "basket_id"
    ]
    created = next(row for row in state.rows if row["basket_id"] == copied)
    assert created["latest_result"] is None
    # 源行旧 JSON 保留，不盲删；等 recompute 覆盖
    assert state.rows[0]["latest_result"] == legacy


def test_patch_forged_latest_result_recomputed_server_side_when_possible(
    routes, monkeypatch, panel
):
    state = _State([_row(2, owner=USER1.user_id, latest_result=None)])
    _bind(monkeypatch, state, panel)
    forged = {
        "annualized_return": 99.9,
        "metrics": {"sharpe": 99.0},
        "params": {"asset_hash": "bad"},
        "nav": [{"trade_date": "2026-01-01", "nav": 5.0}],
        "weights": [],
    }
    body = routes[("/api/baskets/{basket_id}", "PATCH")](
        2, baskets.BasketUpdateIn(latest_result=forged), USER1
    )
    stored = state.rows[0]["latest_result"]
    assert stored is not None
    assert stored["generated_by"] == baskets._SERVER_GENERATED_BY
    assert stored["schema_version"] == baskets._RESULT_SCHEMA_VERSION
    assert stored["annualized_return"] != pytest.approx(99.9)
    assert stored["metrics"].get("sharpe") != pytest.approx(99.0)
    assert stored["params"]["asset_hash"] == baskets._compute_asset_hash(
        baskets._stored_asset_pairs(state.rows[0]["assets"])
    )
    assert body["data"]["latest_result"]["generated_by"] == baskets._SERVER_GENERATED_BY


def test_patch_forged_latest_result_failure_no_partial_update(routes, monkeypatch):
    old_params = {"lookback_days": 60}
    original = _trusted_result(_row(2, owner=USER1.user_id, params=old_params))
    state = _State(
        [_row(2, owner=USER1.user_id, params=dict(old_params), latest_result=original)]
    )
    _bind(monkeypatch, state)

    def fail(conn, pairs):
        raise ValueError("600519@etl_a_stock 无清洗行情数据")

    monkeypatch.setattr(baskets.repo, "load_price_panel", fail)
    payload = baskets.BasketUpdateIn(
        params={"lookback_days": 90},
        latest_result={"annualized_return": 88.0},
    )
    with pytest.raises(HTTPException) as exc:
        routes[("/api/baskets/{basket_id}", "PATCH")](2, payload, USER1)
    assert exc.value.status_code == 400
    assert "recompute" in str(exc.value.detail)
    assert state.rows[0]["params"] == old_params
    assert state.rows[0]["latest_result"] == original


def test_patch_name_only_with_forged_result_preserves_valid_server_result(
    routes, monkeypatch
):
    row = _row(2, owner=USER1.user_id)
    valid = _trusted_result(row)
    row["latest_result"] = valid
    state = _State([row])
    # 不提供 panel：若错误地触发重算会失败；这里应直接忽略伪造结果
    _bind(monkeypatch, state)

    body = routes[("/api/baskets/{basket_id}", "PATCH")](
        2,
        baskets.BasketUpdateIn(name="改名", latest_result={"annualized_return": 77.0}),
        USER1,
    )
    assert body["data"]["basket_id"] == 2
    assert state.rows[0]["name"] == "改名"
    assert state.rows[0]["latest_result"] == valid


# ---------------------------------------------------------------------------
# 2. 定义变更：普通用户也失效；定义不匹配的服务端结果不返回
# ---------------------------------------------------------------------------
def test_definition_change_invalidates_ordinary_basket_result(routes, monkeypatch):
    row = _row(2, owner=USER1.user_id)
    row["latest_result"] = _trusted_result(row)
    state = _State([row])
    _bind(monkeypatch, state)

    routes[("/api/baskets/{basket_id}", "PATCH")](
        2, baskets.BasketUpdateIn(params={"lookback_days": 90}), USER1
    )
    assert state.rows[0]["latest_result"] is None
    assert routes[("/api/baskets/{basket_id}", "GET")](2, USER1)["data"]["latest_result"] is None
    listed = routes[("/api/baskets", "GET")]("mine", USER1)["data"][0]
    assert listed["latest_result"] is None


def test_stale_server_result_with_mismatched_definition_not_served(routes, monkeypatch):
    old_row = _row(2, owner=USER1.user_id, params={"lookback_days": 60})
    stale = _trusted_result(old_row)
    row = _row(2, owner=USER1.user_id, params={"lookback_days": 90}, latest_result=stale)
    state = _State([row])
    _bind(monkeypatch, state)

    assert routes[("/api/baskets/{basket_id}", "GET")](2, USER1)["data"]["latest_result"] is None
    listed = routes[("/api/baskets", "GET")]("mine", USER1)["data"][0]
    assert listed["latest_result"] is None


# ---------------------------------------------------------------------------
# 3. recompute 权限：owner/admin 私有；admin 示例
# ---------------------------------------------------------------------------
def test_recompute_permissions_and_dependency(routes, monkeypatch, panel):
    signature = inspect.signature(routes[("/api/baskets/{basket_id}/recompute", "POST")])
    assert getattr(signature.parameters["user"].default, "dependency", None) is auth.require_user

    state = _State(
        [
            _row(1, owner=USER1.user_id),
            _row(2, owner=USER2.user_id),
            _row(3, owner=USER1.user_id, is_demo=True),
        ]
    )
    _bind(monkeypatch, state, panel)
    recompute = routes[("/api/baskets/{basket_id}/recompute", "POST")]

    with pytest.raises(HTTPException) as exc:
        recompute(1, USER2)
    assert exc.value.status_code == 403

    body = recompute(1, USER1)
    assert body["data"]["latest_result"]["generated_by"] == baskets._SERVER_GENERATED_BY
    assert state.rows[0]["latest_result"]["generated_by"] == baskets._SERVER_GENERATED_BY

    assert recompute(2, ADMIN)["data"]["basket_id"] == 2

    with pytest.raises(HTTPException) as exc_demo:
        recompute(3, USER1)
    assert exc_demo.value.status_code == 403
    assert recompute(3, ADMIN)["data"]["basket_id"] == 3

    with pytest.raises(HTTPException) as exc_anon:
        recompute(1, None)
    assert exc_anon.value.status_code == 401


def test_legacy_result_migrates_via_recompute(routes, monkeypatch, panel):
    row = _row(2, owner=USER1.user_id, latest_result={"annualized_return": 9.9})
    state = _State([row])
    _bind(monkeypatch, state, panel)

    assert routes[("/api/baskets/{basket_id}", "GET")](2, USER1)["data"]["latest_result"] is None
    body = routes[("/api/baskets/{basket_id}/recompute", "POST")](2, USER1)
    assert body["data"]["latest_result"]["generated_by"] == baskets._SERVER_GENERATED_BY
    detail = routes[("/api/baskets/{basket_id}", "GET")](2, USER1)["data"]
    assert detail["latest_result"]["generated_by"] == baskets._SERVER_GENERATED_BY
    assert len(detail["latest_result"]["nav"]) > 96
    listed = routes[("/api/baskets", "GET")]("mine", USER1)["data"][0]
    assert listed["latest_result"] is not None
    assert len(listed["latest_result"]["nav"]) <= baskets._LIST_NAV_MAX_POINTS


# ---------------------------------------------------------------------------
# 4. 风险利率 / band / risk_budget
# ---------------------------------------------------------------------------
def test_recompute_params_defaults_explicit_zero_and_risk_budget():
    defaults = baskets._recompute_params({})
    assert defaults["risk_free"] == pytest.approx(0.015)
    assert defaults["rebalance_band"] == pytest.approx(0.05)

    missing_default = baskets._recompute_params({}, default_risk_free=None)
    assert missing_default["risk_free"] == pytest.approx(0.015)

    zero = baskets._recompute_params({"risk_free": 0, "rebalance_band": 0})
    assert zero["risk_free"] == 0.0
    assert zero["rebalance_band"] == 0.0

    bad = baskets._recompute_params(
        {"risk_free": float("nan"), "rebalance_band": float("nan")}
    )
    assert bad["risk_free"] == pytest.approx(0.015)
    assert bad["rebalance_band"] == pytest.approx(0.05)

    budget = {
        "600519@etl_a_stock": 0.6,
        "300750@etl_a_stock": 0.4,
    }
    parsed = baskets._recompute_params({"risk_budget": budget})
    assert parsed["risk_budget"] == budget


def test_recompute_uses_admin_default_when_missing_and_keeps_explicit_zero(
    routes, monkeypatch, panel
):
    state = _State([_row(1, owner=None, is_demo=True, params={"lookback_days": 60})])
    _bind(monkeypatch, state, panel, default_rf=None)
    summary = routes[("/api/baskets/{basket_id}/recompute", "POST")](1, ADMIN)["data"][
        "latest_result"
    ]
    assert summary["risk_free"] == pytest.approx(0.015)
    assert summary["rebalance_band"] == pytest.approx(0.05)
    assert summary["params"]["risk_free"] == pytest.approx(0.015)

    state_zero = _State(
        [
            _row(
                2,
                owner=USER1.user_id,
                params={"lookback_days": 60, "risk_free": 0, "rebalance_band": 0},
            )
        ]
    )
    _bind(monkeypatch, state_zero, panel, default_rf=0.03)
    summary_zero = routes[("/api/baskets/{basket_id}/recompute", "POST")](2, USER1)[
        "data"
    ]["latest_result"]
    assert summary_zero["risk_free"] == 0.0
    assert summary_zero["rebalance_band"] == 0.0


def test_recompute_restores_risk_budget(routes, monkeypatch, panel):
    budget = {
        "600519@etl_a_stock": 0.6,
        "300750@etl_a_stock": 0.4,
    }
    state = _State(
        [
            _row(
                1,
                owner=None,
                is_demo=True,
                method="risk_budget",
                params={"lookback_days": 60, "risk_budget": budget},
            )
        ]
    )
    _bind(monkeypatch, state, panel)
    summary = routes[("/api/baskets/{basket_id}/recompute", "POST")](1, ADMIN)["data"][
        "latest_result"
    ]
    assert summary["params"]["risk_budget"] == budget
    assert summary["risk_budget"] == budget
    weights = {
        f"{row['symbol']}@{row['source']}": row["weight"]
        for row in summary["weights"]
    }
    assert weights["600036@etl_a_stock"] == pytest.approx(0.0, abs=1e-9)
    assert weights["600519@etl_a_stock"] + weights["300750@etl_a_stock"] == pytest.approx(
        1.0, abs=1e-9
    )


# ---------------------------------------------------------------------------
# 5. 列表紧凑结果：all metrics / 1Y / YTD true prior-year close / top5 / nav<=96
# ---------------------------------------------------------------------------
def test_compact_list_metrics_1y_ytd_top5_weights_and_nav96(routes, monkeypatch):
    symbols = ["600519", "300750", "600036", "601318", "000858", "000333", "600900"]
    assets = [{"symbol": s, "source": "etl_a_stock"} for s in symbols]
    row = _row(1, owner=None, is_demo=True, assets=assets)

    dates = pd.bdate_range("2023-06-01", "2025-02-14")
    special = {
        date(2024, 2, 14): 80.0,    # 1Y 去年同期收盘
        date(2024, 6, 3): 50.0,     # 极端回撤点
        date(2024, 12, 31): 100.0,  # 真实上年末收盘（YTD 基准）
        date(2025, 2, 14): 110.0,   # 最新净值
    }
    nav = []
    for ts in dates:
        day = ts.date()
        nav.append(
            {
                "trade_date": day.isoformat(),
                "nav": special.get(day, 100.0),
                "ret": 0.0,
            }
        )

    weights = [
        {"symbol": s, "source": "etl_a_stock", "weight": w}
        for s, w in zip(symbols, [0.30, 0.25, 0.15, 0.10, 0.08, 0.07, 0.05])
    ]
    metrics = {
        "annualized_return": 0.12,
        "annualized_vol": 0.20,
        "max_drawdown": -0.23,
        "sharpe": 1.8,
        "sortino": 2.1,
        "calmar": 0.9,
        "extra_metric": 42.0,
    }
    row["latest_result"] = _trusted_result(row, nav=nav, weights=weights, metrics=metrics)
    state = _State([row])
    _bind(monkeypatch, state)

    listed = routes[("/api/baskets", "GET")](None, None)["data"][0]["latest_result"]
    assert len(listed["nav"]) <= 96
    assert listed["nav"][0]["trade_date"] == nav[0]["trade_date"]
    assert listed["nav"][-1]["trade_date"] == nav[-1]["trade_date"]
    assert listed["nav"][-1]["nav"] == pytest.approx(110.0)
    # LTTB 保留显著极值点
    assert any(point["nav"] == pytest.approx(50.0) for point in listed["nav"])

    listed_metrics = listed["metrics"]
    for key, value in metrics.items():
        assert listed_metrics[key] == pytest.approx(value)
    assert listed_metrics["return_1y"] == pytest.approx(110.0 / 80.0 - 1.0)
    assert listed_metrics["ytd_return"] == pytest.approx(110.0 / 100.0 - 1.0)
    assert listed["return_1y"] == pytest.approx(110.0 / 80.0 - 1.0)
    assert listed["ytd_return"] == pytest.approx(110.0 / 100.0 - 1.0)

    assert len(listed["weights"]) == 5
    assert [item["weight"] for item in listed["weights"]] == pytest.approx(
        [0.30, 0.25, 0.15, 0.10, 0.08]
    )
    assert [item["symbol"] for item in listed["weights"]] == symbols[:5]
    # 列表只带前 5 大；其余权重合计 / 总项数 / 总权重必须一并给出，供「前 5 大 + 其他」环图。
    assert listed["other_weight"] == pytest.approx(0.12)
    assert listed["weight_count"] == 7
    assert listed["weight_total"] == pytest.approx(1.0)

    detail = routes[("/api/baskets/{basket_id}", "GET")](1, None)["data"]
    assert len(detail["latest_result"]["nav"]) == len(nav)
    assert len(detail["latest_result"]["weights"]) == 7


def test_create_never_persists_client_latest_result_for_any_user(routes, monkeypatch):
    state = _State([])
    _bind(monkeypatch, state)
    payload = baskets.BasketSaveIn(
        name="私货",
        assets=_assets3(),
        latest_result={"annualized_return": 123.0, "metrics": {"sharpe": 9.0}},
    )
    body = routes[("/api/baskets", "POST")](payload, ADMIN)
    created = next(row for row in state.rows if row["basket_id"] == body["data"]["basket_id"])
    assert created["latest_result"] is None


class _NameCursor:
    def __init__(self, mapping: dict[str, str | None]) -> None:
        self.mapping = mapping
        self._rows: list[tuple] = []

    def execute(self, sql: str, params) -> None:
        rows = []
        for key in params[0]:
            symbol, _, source = key.partition("@")
            rows.append((symbol, source, self.mapping.get(key)))
        self._rows = rows

    def fetchall(self):
        return self._rows


def test_attach_weight_names_only_when_name_differs_from_symbol():
    rows = [
        {
            "latest_result": {
                "weights": [
                    {"symbol": "600519", "source": "etl_a_stock", "weight": 0.5},
                    {"symbol": "002594", "source": "stock_sina", "weight": 0.5},
                ]
            }
        },
        {"latest_result": None},
    ]
    baskets._attach_weight_names(
        _NameCursor({"600519@etl_a_stock": "贵州茅台", "002594@stock_sina": "002594"}),
        rows,
    )
    weights = rows[0]["latest_result"]["weights"]
    assert weights[0]["name"] == "贵州茅台"
    assert "name" not in weights[1]
