"""内部守卫、SQL f-string 消除、403 修复、懒加载搜索与 /api/v1 鉴权闭环测试。"""

from __future__ import annotations

import ast
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from bp_api import (
    assets_unified,
    auth,
    data_health,
    internal_guard,
    market_risk,
    stocks,
    valuation,
)


@contextmanager
def _fake_conn(rows=None):
    cur = MagicMock()
    cur.fetchall.return_value = rows or []
    cur.fetchone.return_value = (0,)
    cur.description = []
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cur
    yield conn


def _make_guarded_app() -> FastAPI:
    app = FastAPI()

    @app.get("/api/health")
    def _health():
        return {"status": "ok"}

    @app.get("/api/protected/ping")
    def _ping():
        return {"pong": True}

    internal_guard.register_internal_guard(app)
    return app


def test_internal_guard_disabled_when_env_unset(monkeypatch):
    monkeypatch.delenv("BP_INTERNAL_SECRET", raising=False)
    client = TestClient(_make_guarded_app())
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/protected/ping").status_code == 200


def test_internal_guard_blocks_missing_or_wrong_secret(monkeypatch):
    monkeypatch.setenv("BP_INTERNAL_SECRET", "super-secret-value-1234567890")
    client = TestClient(_make_guarded_app())

    # /api/health 始终放行用于本地探活
    assert client.get("/api/health").status_code == 200

    # 缺失/错误密钥 -> 403
    r_missing = client.get("/api/protected/ping")
    assert r_missing.status_code == 403

    r_wrong = client.get(
        "/api/protected/ping",
        headers={"X-Internal-Secret": "wrong-secret"},
    )
    assert r_wrong.status_code == 403

    # 正确密钥 -> 200
    r_ok = client.get(
        "/api/protected/ping",
        headers={"X-Internal-Secret": "super-secret-value-1234567890"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json() == {"pong": True}


def test_no_raw_sql_fstrings_in_stocks_and_market_risk():
    root = Path(__file__).resolve().parents[1]
    for rel in ("stocks.py", "market_risk.py"):
        src = (root / rel).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr == "execute":
                    assert node.args, f"{rel}: empty execute()"
                    first = node.args[0]
                    assert not isinstance(first, ast.JoinedStr), (
                        f"{rel}: raw SQL f-string forbidden in cur.execute()"
                    )


def test_valuation_v1_endpoints_require_api_token(monkeypatch):
    def fake_token_dep(scope: str | None = None):
        def dep(authorization: str = Header(default="")) -> dict:
            if not authorization.startswith("Bearer "):
                raise HTTPException(401, "缺少 API Token")
            if authorization == "Bearer valid-val":
                return {"token_id": "t1", "name": "val", "scopes": ["valuation"]}
            raise HTTPException(403, "缺少权限")

        return dep

    monkeypatch.setattr(valuation.auth, "require_api_token", fake_token_dep)
    monkeypatch.setattr(valuation.db, "get_conn", _fake_conn)
    repo = MagicMock()
    repo.get_valuation_latest_list.return_value = []
    repo.get_market_valuation_index_range.return_value = {"latest": None, "history": []}
    repo.get_market_mvi_overlay.return_value = {"series": [], "missing": True}
    repo.get_index_detail.return_value = {"index_code": "000300", "trade_date": date(2026, 12, 1)}
    repo.get_index_history.return_value = []
    monkeypatch.setattr(valuation, "repositories_valuation", repo)

    app = FastAPI()
    valuation.register_routes(app)
    client = TestClient(app)

    for path in (
        "/api/v1/valuation/indices",
        "/api/v1/market/mvi",
        "/api/v1/market/mvi/overlay?index=000300",
        "/api/v1/valuation/000300/history",
    ):
        assert client.get(path).status_code == 401, path
        assert (
            client.get(path, headers={"Authorization": "Bearer valid-val"}).status_code == 200
        ), path


def test_assets_unified_lazy_search_and_limit_guard(monkeypatch):
    monkeypatch.setattr(assets_unified.cache, "get_json", lambda _k: None)
    monkeypatch.setattr(assets_unified.cache, "set_json", lambda _k, _v, ttl_seconds=60: None)
    monkeypatch.setattr(assets_unified.db, "get_conn", _fake_conn)

    app = FastAPI()
    assets_unified.register_routes(app)
    client = TestClient(app)

    # 未过滤的全表导出尝试必须被拒绝
    assert client.get("/api/assets/unified").status_code == 400
    assert client.get("/api/assets/unified?q=a").status_code == 400

    # limit > 30 必须 422
    assert client.get("/api/assets/unified?q=300&limit=31").status_code == 422

    # 带 >=2 字符或显式筛选条件时无需资产编辑权限即可只读查询
    r_q = client.get("/api/assets/unified?q=300&limit=10")
    assert r_q.status_code == 200
    r_t = client.get("/api/assets/unified?type=index&limit=10")
    assert r_t.status_code == 200


def test_data_health_allows_asset_editor_and_public_summary(monkeypatch):
    @contextmanager
    def _health_conn():
        cur = MagicMock()
        cur.fetchone.side_effect = [
            (date(2026, 12, 22),),
            (10, 5),
            (4,),
            (100,),
            (12,),
            (6,),
            (4,),
            (200,),
            (date(2026, 12, 22),),
            (10, 5),
            (4,),
            (100,),
            (12,),
            (6,),
            (4,),
            (200,),
        ]
        cur.fetchall.return_value = []
        cur.description = []
        conn = MagicMock()
        conn.cursor.return_value.__enter__.return_value = cur
        yield conn

    monkeypatch.setattr(data_health.db, "get_conn", _health_conn)
    monkeypatch.setattr(
        data_health.auth,
        "get_user_by_email",
        lambda email: (
            auth.UserContext(2, email, "user", False, can_manage_assets=True)
            if email == "editor@example.com"
            else auth.UserContext(3, email, "user", False, can_manage_assets=False)
        ),
    )
    monkeypatch.setattr(
        data_health.auth,
        "decode_token",
        lambda tok: "editor@example.com" if tok == "editor" else "plain@example.com",
    )

    app = FastAPI()
    data_health.register_routes(app)
    client = TestClient(app)

    # 资产编辑者可读 /api/admin/data-health/overview（不再 403）
    assert (
        client.get(
            "/api/admin/data-health/overview",
            headers={"Authorization": "Bearer editor"},
        ).status_code
        == 200
    )
    # 无资产编辑权的普通用户仍然 403
    assert (
        client.get(
            "/api/admin/data-health/overview",
            headers={"Authorization": "Bearer plain"},
        ).status_code
        == 403
    )
    # 脱敏公开健康摘要 200
    summary = client.get("/api/data-health/summary")
    assert summary.status_code == 200
    assert summary.json()["meta"]["sanitized"] is True


def test_stocks_search_parameterized(monkeypatch):
    monkeypatch.setattr(stocks.db, "get_conn", _fake_conn)
    app = FastAPI()
    stocks.register_routes(app)
    client = TestClient(app)
    resp = client.get("/api/stocks/search", params={"q": "600", "industry": "银行", "limit": 10})
    assert resp.status_code == 200
    assert resp.json()["meta"]["limit"] == 10
