"""Balanced Portfolio - FastAPI 应用。

启动: uvicorn bp_api.main:app --reload --port 8000
"""

from __future__ import annotations

import logging
import os
import random
import time
from contextlib import asynccontextmanager
from datetime import date, timedelta
from uuid import UUID

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware

from . import (
    api_tokens,
    auth,
    basket,
    baskets,
    cache,
    crypto_futures as crypto_futures_api,
    db,
    internal_guard,
    repositories as repo,
    tasking,
    tasks,
)
from .schemas import (
    ApiTokenCreateIn,
    ApiTokenOut,
    AssetAdminIn,
    AssetProbeIn,
    AssetSelectableIn,
    ChangePasswordIn,
    CopyPortfolioIn,
    CoveragePreviewIn,
    CreatePortfolioIn,
    CreateUserIn,
    DisableTotpIn,
    LoginIn,
    ReorderPortfoliosIn,
    SetDemoIn,
    SetupTotpIn,
    UpdateUserIn,
    UpdatePortfolioIn,
    VerifyTotpIn,
)
from .settings import load_settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
logger = logging.getLogger("bp_api")

settings = load_settings()


def _validate_portfolio_payload(payload: CreatePortfolioIn | UpdatePortfolioIn) -> None:
    if payload.lookback_days < 2:
        raise HTTPException(400, "回溯窗口不得小于 2 个交易日")
    if not payload.assets:
        raise HTTPException(400, "至少选择一个资产")
    quadrants = {a.quadrant for a in payload.assets}
    if not quadrants:
        raise HTTPException(400, "资产需指定象限")
    seen: set[tuple[str, str, str]] = set()
    for a in payload.assets:
        key = (a.symbol, a.source, a.quadrant)
        if key in seen:
            raise HTTPException(400, f"重复配置: {a.symbol}@{a.source} 在象限 {a.quadrant}")
        seen.add(key)
    n_unique = repo.count_unique_assets(payload.assets)
    if n_unique * payload.max_weight < 0.999:
        raise HTTPException(
            400,
            f"单资产最大权重 {payload.max_weight:.2%} 与 {n_unique} 个独立品种不兼容"
            f"(需满足 品种数×上限≥100%)",
        )


def _enqueue_backtest(
    conn,
    portfolio_id: int,
    owner_user_id: int | None,
    task_type: str = "backtest",
) -> str:
    active = tasking.find_active_portfolio_task(conn, portfolio_id)
    if active:
        return active
    task_id = tasking.create_task(
        conn,
        task_type,
        portfolio_id=portfolio_id,
        owner_user_id=owner_user_id,
        progress_total=6,
        message="回测已排队",
    )
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE bp_portfolio SET status='running', error=NULL WHERE portfolio_id=%s",
            (portfolio_id,),
        )
    return task_id


def _dispatch_backtest(task_id: str, portfolio_id: int, background_tasks: BackgroundTasks) -> None:
    """事务提交后再派发任务，避免 worker 看不到未提交的 bp_task。"""
    celery_id = tasking.enqueue_backtest(task_id, portfolio_id)
    if celery_id:
        with db.get_conn() as conn:
            tasking.set_celery_id(conn, task_id, celery_id)
            conn.commit()
    else:
        background_tasks.add_task(tasks.run_backtest_background, portfolio_id, settings, task_id)


def _dispatch_asset_ingest(task_id: str, symbol: str, source: str, background_tasks: BackgroundTasks) -> None:
    """事务提交后再派发单资产补拉任务(与 _dispatch_backtest 同一模式)。

    走 Celery `bp_api.asset_ingest`; 无 Redis/worker 时降级为 FastAPI BackgroundTasks,
    故本地 inline 模式同样能跑通「保存 → 后台补拉 → builder 可选」这条链。
    """
    celery_id = tasking.enqueue_task(
        "bp_api.asset_ingest", {"task_id": task_id, "symbol": symbol, "source": source}
    )
    if celery_id:
        with db.get_conn() as conn:
            tasking.set_celery_id(conn, task_id, celery_id)
            conn.commit()
    else:
        background_tasks.add_task(tasks.run_asset_ingest_background, symbol, source, task_id)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_pool(settings)
    logger.info("DB 连接池已初始化: %s", settings.db.safe_repr())
    try:
        from bp_ingest.http_session import install_hardened_session
        install_hardened_session()
    except Exception as exc:  # noqa: BLE001
        logger.warning("requests 会话硬化失败(忽略): %s", exc)
    try:
        auth.ensure_admin()
        logger.info("管理员账号已就绪: %s", settings.admin_email)
    except Exception as exc:  # noqa: BLE001
        logger.warning("ensure_admin 失败(稍后可重试): %s", exc)
    yield
    db.close_pool()


from . import cffex as _cffex
from . import crypto as _crypto
from . import otc_api as _otc
from . import public_api as _public_api
from . import stocks as _stocks
from . import valuation
from . import assets_unified
from . import data_health
from . import market_extra
from . import market_last
from . import market_risk
from . import freshness

app = FastAPI(title="Balanced Portfolio API", version="1.0.0", lifespan=lifespan)
_cffex.register_routes(app)
freshness.register_routes(app)
_crypto.register_routes(app)
_otc.register_routes(app)
valuation.register_routes(app)
assets_unified.register_routes(app)
_public_api.register_routes(app)
market_last.register_routes(app)
market_extra.register_routes(app)
market_risk.register_routes(app)
data_health.register_routes(app)
_stocks.register_routes(app)
basket.register_routes(app)
baskets.register_routes(app)
crypto_futures_api.register_routes(app)

def _sanitize_cors_origins(origins: list[str]) -> list[str]:
    """过滤通配符与非法来源：`*` 与 credentials 不可组合
    （Starlette 在 allow_all_origins=True 且 allow_credentials=True 时会回显任意 Origin 并携带凭证）。"""
    clean: list[str] = []
    for raw in origins:
        origin = (raw or "").strip()
        if not origin or "*" in origin:
            continue
        if not (origin.startswith("http://") or origin.startswith("https://")):
            continue
        clean.append(origin)
    return clean


# 生产只经 Next 同源网关访问 FastAPI（回环端口），不依赖 CORS；默认仅本地开发
# localhost:3000/127.0.0.1:3000。仅当 BP_CORS_ORIGINS 显式配置合法来源时才允许并开启凭证；
# 配置中的 "*" 会被丢弃，杜绝 "*" + credentials 的不安全组合。
_CORS_ORIGINS = _sanitize_cors_origins(settings.cors_origins)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_credentials=bool(_CORS_ORIGINS),
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Internal-Secret"],
)
# 大数据量只读端点（/api/v1/valuation/indices 等）启用 gzip，降低 510KB 传输至 ~1/5
app.add_middleware(GZipMiddleware, minimum_size=1024)


@app.middleware("http")
async def log_public_api_requests(request: Request, call_next):
    """对外 API 请求审计：/api/v1/* 落 bp_api_request_log（失败不影响业务）。

    关闭方式：BP_API_LOG_REQUESTS=0。
    """
    import time as _time

    started = _time.perf_counter()
    response = await call_next(request)
    if request.url.path.startswith("/api/v1/") and os.environ.get("BP_API_LOG_REQUESTS", "1") != "0":
        token = getattr(request.state, "api_token", None)
        try:
            with db.get_conn() as conn, conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO bp_api_request_log (token_id, path, status, latency_ms)"
                    " VALUES (%s, %s, %s, %s)",
                    (
                        token["token_id"] if isinstance(token, dict) else None,
                        request.url.path,
                        response.status_code,
                        int((_time.perf_counter() - started) * 1000),
                    ),
                )
                conn.commit()
        except Exception:  # noqa: BLE001 - 审计失败绝不阻断响应
            pass
    return response


internal_guard.register_internal_guard(app)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


# ---------------------------------------------------------------------
# 鉴权
# ---------------------------------------------------------------------
@app.post("/api/auth/login")
def login(payload: LoginIn, request: Request) -> dict:
    email = payload.email.strip().lower()
    ip = request.client.host if request.client else ""
    return auth.authenticate_login(email, payload.password, ip, payload.otp_code)


@app.get("/api/auth/me")
def me(user: auth.UserContext = Depends(auth.require_user)) -> dict:
    return auth.auth_profile(user)


@app.post("/api/auth/refresh")
def refresh_session(request: Request) -> dict:
    """滑动续期: 有效或 grace 窗口内的 token 可换取新 JWT。"""
    auth_header = request.headers.get("authorization", "")
    if not auth_header.lower().startswith("bearer "):
        raise HTTPException(401, "需要登录")
    token = auth_header.split(" ", 1)[1].strip()
    email = auth.decode_token_with_grace(token)
    if not email:
        raise HTTPException(401, "登录已失效或无权限")
    user = auth.get_user_by_email(email)
    if not user:
        raise HTTPException(401, "登录已失效或无权限")
    return {"token": auth.refresh_token(email), "email": email}


@app.post("/api/auth/2fa/setup")
def setup_2fa(payload: SetupTotpIn, user: auth.UserContext = Depends(auth.require_user)) -> dict:
    return auth.setup_totp(user.email, payload.current_code)


@app.post("/api/auth/2fa/verify")
def verify_2fa(payload: VerifyTotpIn, user: auth.UserContext = Depends(auth.require_user)) -> dict:
    auth.enable_totp(user.email, payload.code)
    return {"ok": True}


@app.post("/api/auth/2fa/disable")
def disable_2fa(payload: DisableTotpIn, user: auth.UserContext = Depends(auth.require_user)) -> dict:
    auth.disable_totp(user.email, payload.code)
    return {"ok": True}


@app.get("/api/admin/users")
def list_admin_users(_: auth.UserContext = Depends(auth.require_super_admin)) -> dict:
    return {"users": auth.list_users()}


@app.post("/api/admin/users")
def create_admin_user(payload: CreateUserIn, _: str = Depends(auth.require_super_admin)) -> dict:
    auth.create_user(
        payload.email,
        payload.password,
        portfolio_limit=payload.portfolio_limit,
        can_manage_assets=payload.can_manage_assets,
    )
    return {"ok": True}


@app.delete("/api/admin/users/{email}")
def delete_admin_user(email: str, actor: auth.UserContext = Depends(auth.require_super_admin)) -> dict:
    auth.delete_user(email, actor.email)
    return {"ok": True}


@app.patch("/api/admin/users/{email}")
def update_admin_user(email: str, payload: UpdateUserIn, _: auth.UserContext = Depends(auth.require_super_admin)) -> dict:
    # model_fields_set 区分「未传」(不改)与「显式 null」(清为 NULL=无限)
    kwargs: dict = {}
    if "portfolio_limit" in payload.model_fields_set:
        kwargs["portfolio_limit"] = payload.portfolio_limit
    if "status" in payload.model_fields_set:
        kwargs["status"] = payload.status
    if "can_manage_assets" in payload.model_fields_set:
        kwargs["can_manage_assets"] = payload.can_manage_assets
    updated = auth.update_user(email, **kwargs)
    return {"ok": True, **updated}


# ---------------------------------------------------------------------
# 对外 API token 管理（超管）
# ---------------------------------------------------------------------
@app.post("/api/admin/api-tokens")
def create_api_token(
    payload: ApiTokenCreateIn,
    user: auth.UserContext = Depends(auth.require_super_admin),
) -> dict:
    """签发对外 API token；明文只在本响应中出现一次，服务端仅存 hash。"""
    with db.get_conn() as conn:
        try:
            token_id, plain = api_tokens.create_token(
                conn,
                payload.name,
                payload.scopes,
                payload.expires_at,
                user.user_id,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        conn.commit()
    return {
        "token_id": token_id,
        "plain_text": plain,
        "name": payload.name,
        "scopes": payload.scopes,
        "expires_at": payload.expires_at,
        "warning": "请立即保存明文；服务端只存 hash，无法再次查看",
    }


@app.get("/api/admin/api-tokens")
def list_api_tokens(_: auth.UserContext = Depends(auth.require_super_admin)) -> dict:
    """列出 token 元数据（不含明文/hash）。"""
    with db.get_conn() as conn:
        rows = api_tokens.list_tokens(conn)
    return {"tokens": [ApiTokenOut.model_validate(r).model_dump() for r in rows]}


@app.delete("/api/admin/api-tokens/{token_id}")
def revoke_api_token(
    token_id: UUID,
    _: auth.UserContext = Depends(auth.require_super_admin),
) -> dict:
    """撤销 token（幂等）；未知 token 返回 404。"""
    with db.get_conn() as conn:
        revoked = api_tokens.revoke_token(conn, token_id)
        conn.commit()
    if not revoked:
        raise HTTPException(404, "API token 不存在")
    return {"ok": True, "token_id": token_id}


@app.post("/api/auth/change-password")
def change_password(payload: ChangePasswordIn, user: auth.UserContext = Depends(auth.require_admin)) -> dict:
    auth.change_password(user.email, payload.old_password, payload.new_password)
    return {"ok": True}


@app.get("/api/assets")
def get_assets() -> dict:
    with db.get_conn() as conn:
        assets = repo.list_assets(conn)
    return {"assets": assets}


@app.post("/api/coverage/preview")
def preview_coverage(
    payload: CoveragePreviewIn,
    user: auth.UserContext = Depends(auth.require_user),
) -> dict:
    """「保存并重算」前的行情覆盖预览(只读, 不落库)。

    判定口径与回测落库路径、/dashboard 完全同源(`repositories.preview_coverage`
    → `quant.coverage.compute_coverage`), 因为「未覆盖」的判据是引擎的准入条件
    (窗口内攒够 min_window 个真实收盘日), 不是「有没有数据」—— 前端若自行用
    日期大小近似就会漏报。

    尚无清洗行情的资产(新加标的的典型状态)不报错, 以 first_date=None 返回。
    """
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for a in payload.assets:
        t = (a.symbol, a.source)
        if t not in seen:
            seen.add(t)
            pairs.append(t)
    with db.get_conn() as conn:
        rows = repo.preview_coverage(
            conn, pairs, payload.start_date, payload.lookback_days, settings
        )
    return {"assets": rows, "start_date": payload.start_date, "lookback_days": payload.lookback_days}


@app.get("/api/portfolios")
def list_portfolios(user: auth.UserContext | None = Depends(auth.optional_user)) -> dict:
    with db.get_conn() as conn:
        return {"portfolios": repo.list_portfolios(conn, user.user_id if user else None, user.is_admin if user else False)}


@app.patch("/api/portfolios/order")
def reorder_portfolios(
    payload: ReorderPortfoliosIn,
    user: auth.UserContext = Depends(auth.require_user),
) -> dict:
    """保存组合顺序。

    权限: 示例组合(demo)的展示顺序是**全局**的(对匿名访客与所有用户生效),
    因此只有超级管理员能调整; 普通用户只能排自己创建的非 demo 组合。
    前端在非管理员视图里不展示 demo, 这里是服务端的第二道防线 —— 带上 demo id
    直接 403, 避免「拖了没生效还提示成功」这种静默失败。
    """
    if user.user_id is None:
        raise HTTPException(401, "需要登录")
    with db.get_conn() as conn:
        if not user.is_admin:
            demo_ids = repo.filter_demo_ids(conn, payload.ordered_ids)
            if demo_ids:
                raise HTTPException(403, "示例组合的顺序仅管理员可调整")
        result = repo.reorder_portfolios(conn, user.user_id, payload.ordered_ids, user.is_admin)
        conn.commit()
    return {"ok": True, **result}


@app.post("/api/portfolios")
def create_portfolio(
    payload: CreatePortfolioIn,
    background_tasks: BackgroundTasks,
    user: auth.UserContext = Depends(auth.require_user),
) -> dict:
    _validate_portfolio_payload(payload)
    with db.get_conn() as conn:
        if not user.is_admin and user.user_id is not None:
            limit = repo.get_user_portfolio_limit(conn, user.user_id)
            if limit is not None and repo.count_user_portfolios(conn, user.user_id) >= limit:
                raise HTTPException(403, f"每个用户最多创建 {limit} 个投资组合")
        pid = repo.create_portfolio(conn, payload, user.user_id)
        task_id = _enqueue_backtest(conn, pid, user.user_id)
        conn.commit()
    _dispatch_backtest(task_id, pid, background_tasks)
    return {"portfolio_id": pid, "status": "running", "task_id": task_id}


@app.put("/api/portfolios/{portfolio_id}")
def update_portfolio(
    portfolio_id: int,
    payload: UpdatePortfolioIn,
    background_tasks: BackgroundTasks,
    user: auth.UserContext = Depends(auth.require_user),
) -> dict:
    _validate_portfolio_payload(payload)
    with db.get_conn() as conn:
        try:
            st = repo.get_portfolio_status(conn, portfolio_id)
        except KeyError:
            raise HTTPException(404, "组合不存在")
        if not repo.can_edit_portfolio(conn, portfolio_id, user.user_id, user.is_admin):
            raise HTTPException(403, "无权编辑该组合")
        if st["status"] == "running":
            raise HTTPException(409, "回测进行中, 请稍后再编辑")
        try:
            repo.update_portfolio(conn, portfolio_id, payload, user.user_id)
            task_id = _enqueue_backtest(conn, portfolio_id, user.user_id)
        except KeyError:
            raise HTTPException(404, "组合不存在")
        conn.commit()
    _dispatch_backtest(task_id, portfolio_id, background_tasks)
    return {"portfolio_id": portfolio_id, "status": "running", "task_id": task_id}


@app.patch("/api/portfolios/{portfolio_id}/meta")
def update_portfolio_meta(
    portfolio_id: int,
    payload: UpdatePortfolioIn,
    user: auth.UserContext = Depends(auth.require_user),
) -> dict:
    """免重算保存: 全字段接受, 仅落定义不触发回测。

    - name/description 任何状态可改;
    - 其余字段有变化时更新定义与资产, 不改 status、不派发回测;
    - 组合 running 且有回测字段变化 → 409。
    """
    _validate_portfolio_payload(payload)
    with db.get_conn() as conn:
        try:
            st = repo.get_portfolio_status(conn, portfolio_id)
        except KeyError:
            raise HTTPException(404, "组合不存在")
        if not repo.can_edit_portfolio(conn, portfolio_id, user.user_id, user.is_admin):
            raise HTTPException(403, "无权编辑该组合")
        pdef = repo.read_def(conn, portfolio_id)
        changed = repo.diff_payload(pdef, payload)
        non_meta = changed - repo.META_ONLY_FIELDS
        if st["status"] == "running" and non_meta:
            raise HTTPException(409, "回测进行中, 请稍后再编辑")
        if not payload.name or not str(payload.name).strip():
            raise HTTPException(400, "组合名称不能为空")
        if changed:
            repo.update_portfolio_def_only(conn, portfolio_id, payload, user.user_id)
        conn.commit()
        stale = repo.is_portfolio_stale(conn, portfolio_id)
    cache.delete_pattern(f"portfolio_result:{portfolio_id}:*")
    return {"portfolio_id": portfolio_id, "params_stale": stale}


@app.get("/api/portfolios/demo")
def get_demo(
    portfolio_id: int | None = None,
    method: str | None = None,
    benchmark: str | None = None,
) -> dict:
    with db.get_conn() as conn:
        pid = repo.get_demo_id(conn, portfolio_id)
        if pid is None:
            if portfolio_id is not None:
                raise HTTPException(404, "该组合不是示例组合或不存在")
            raise HTTPException(404, "未配置 demo 组合, 请先执行 schema.sql 的 demo seed")
        info = repo.get_portfolio_dict(conn, pid)
        if info["status"] == "running":
            raise HTTPException(409, "回测进行中, 请稍后再试")
        if info["status"] == "error":
            raise HTTPException(422, info.get("error") or "回测失败")
        if info["status"] != "done":
            raise HTTPException(409, "示例组合尚未完成回测")
        return repo.get_result(conn, pid, method, benchmark)


@app.patch("/api/portfolios/{portfolio_id}/demo")
def set_portfolio_demo(
    portfolio_id: int,
    payload: SetDemoIn,
    user: auth.UserContext = Depends(auth.require_super_admin),
) -> dict:
    with db.get_conn() as conn:
        try:
            repo.set_portfolio_demo(conn, portfolio_id, payload.is_demo)
            conn.commit()
        except KeyError:
            raise HTTPException(404, "组合不存在")
    return {"portfolio_id": portfolio_id, "is_demo": payload.is_demo}


@app.get("/api/portfolios/{portfolio_id}")
def get_portfolio(
    portfolio_id: int,
    user: auth.UserContext | None = Depends(auth.optional_user),
) -> dict:
    with db.get_conn() as conn:
        try:
            if not repo.can_view_portfolio(conn, portfolio_id, user.user_id if user else None, user.is_admin if user else False):
                raise HTTPException(403, "无权查看该组合")
            return repo.get_portfolio_dict(conn, portfolio_id)
        except KeyError:
            raise HTTPException(404, "组合不存在")


@app.get("/api/portfolios/{portfolio_id}/status")
def get_portfolio_status(portfolio_id: int) -> dict:
    with db.get_conn() as conn:
        try:
            st = repo.get_portfolio_status(conn, portfolio_id)
            st["active_task"] = tasking.get_active_portfolio_task(conn, portfolio_id)
            return st
        except KeyError:
            raise HTTPException(404, "组合不存在")


@app.get("/api/portfolios/{portfolio_id}/result")
def get_result(
    portfolio_id: int,
    response: Response,
    method: str | None = None,
    benchmark: str | None = None,
    user: auth.UserContext | None = Depends(auth.optional_user),
) -> dict:
    with db.get_conn() as conn:
        try:
            st = repo.get_portfolio_status(conn, portfolio_id)
        except KeyError:
            raise HTTPException(404, "组合不存在")
        if not repo.can_view_portfolio(conn, portfolio_id, user.user_id if user else None, user.is_admin if user else False):
            raise HTTPException(403, "无权查看该组合")
        if st["status"] == "running":
            raise HTTPException(409, "回测进行中, 请稍后再试")
        if st["status"] == "error":
            raise HTTPException(422, st.get("error") or "回测失败")
        version = repo.get_result_version(conn, portfolio_id)
        key = f"portfolio_result:{portfolio_id}:{method or 'default'}:{benchmark or 'default'}:{version}"
        cached = cache.get_json(key)
        response.headers["ETag"] = f"portfolio-{portfolio_id}-{method or 'default'}-{benchmark or 'default'}-{version}"
        response.headers["Cache-Control"] = "public, max-age=300" if user is None else "private, max-age=60"
        if cached:
            return cached
        result = repo.get_result(conn, portfolio_id, method, benchmark)
        cache.set_json(key, result, 300)
        return result


@app.post("/api/portfolios/{portfolio_id}/recompute")
def recompute(
    portfolio_id: int,
    background_tasks: BackgroundTasks,
    user: auth.UserContext = Depends(auth.require_user),
) -> dict:
    with db.get_conn() as conn:
        try:
            st = repo.get_portfolio_status(conn, portfolio_id)
        except KeyError:
            raise HTTPException(404, "组合不存在")
        if not repo.can_edit_portfolio(conn, portfolio_id, user.user_id, user.is_admin):
            raise HTTPException(403, "无权重算该组合")
        if st["status"] == "running":
            active = tasking.find_active_portfolio_task(conn, portfolio_id)
            if active:
                return {"portfolio_id": portfolio_id, "status": "running", "task_id": active}
            raise HTTPException(409, "回测进行中")
        task_id = _enqueue_backtest(conn, portfolio_id, user.user_id)
        conn.commit()
    _dispatch_backtest(task_id, portfolio_id, background_tasks)
    return {"portfolio_id": portfolio_id, "status": "running", "task_id": task_id}


@app.post("/api/portfolios/{portfolio_id}/copy")
def copy_portfolio(
    portfolio_id: int,
    background_tasks: BackgroundTasks,
    payload: CopyPortfolioIn | None = None,
    user: auth.UserContext = Depends(auth.require_user),
) -> dict:
    if user.user_id is None:
        raise HTTPException(401, "需要登录")
    new_name = payload.name if payload else None
    with db.get_conn() as conn:
        if not repo.can_view_portfolio(conn, portfolio_id, user.user_id, user.is_admin):
            raise HTTPException(403, "无权复制该组合")
        if not user.is_admin:
            limit = repo.get_user_portfolio_limit(conn, user.user_id)
            if limit is not None and repo.count_user_portfolios(conn, user.user_id) >= limit:
                raise HTTPException(403, f"每个用户最多创建 {limit} 个投资组合")
        new_id = repo.copy_portfolio(conn, portfolio_id, user.user_id, new_name)
        task_id = _enqueue_backtest(conn, new_id, user.user_id)
        conn.commit()
    _dispatch_backtest(task_id, new_id, background_tasks)
    return {"portfolio_id": new_id, "status": "running", "task_id": task_id}


@app.get("/api/tasks/{task_id}")
def get_task(task_id: str, user: auth.UserContext = Depends(auth.require_user)) -> dict:
    with db.get_conn() as conn:
        try:
            task = tasking.get_task(conn, task_id)
        except KeyError:
            raise HTTPException(404, "任务不存在")
        if not user.is_admin and task.get("owner_user_id") not in (None, user.user_id):
            raise HTTPException(403, "无权查看该任务")
        return task


@app.get("/api/admin/data-sources")
def list_admin_data_sources(_: auth.UserContext = Depends(auth.require_asset_editor)) -> dict:
    with db.get_conn() as conn:
        return {"data_sources": repo.list_data_sources(conn)}


@app.get("/api/admin/assets")
def list_admin_assets(_: auth.UserContext = Depends(auth.require_asset_editor)) -> dict:
    with db.get_conn() as conn:
        return {"assets": repo.list_admin_assets(conn)}


@app.get("/api/admin/assets/portfolio-refs")
def list_asset_portfolio_refs(_: auth.UserContext = Depends(auth.require_asset_editor)) -> dict:
    """按资产反查引用它的组合: 管理端删除/停用前如实提示「会波及哪些组合」。

    删除为软删除(历史回测结果仍保留), 但组合下次重算会因该资产缺失而变化, 故必须可见。
    """
    with db.get_conn() as conn:
        return {"refs": repo.list_asset_portfolios(conn)}


@app.post("/api/admin/assets/refresh-status")
def refresh_admin_asset_status(_: auth.UserContext = Depends(auth.require_super_admin)) -> dict:
    """管理端「刷新状态」按钮: with_count=True 重算行数(全表扫一次, 后台操作可接受)。"""
    from .daily_update import refresh_all_asset_status

    with db.get_conn() as conn:
        refresh_all_asset_status(conn, with_count=True)
        conn.commit()
    return {"ok": True}


def _run_ingest_all_background(task_id: str) -> None:
    """无 Redis/Celery 时的降级路径: 同步执行全量拉取(镜像 Celery 任务逻辑)。"""
    from bp_ingest.config import load_config as load_ingest_config
    from bp_ingest import ingest as bp_ingest_run
    from bp_ingest.http_session import install_hardened_session
    from bp_ingest.sources import prewarm_em_code_maps

    try:
        install_hardened_session()
        prewarm_em_code_maps()
        with db.get_conn() as conn:
            tasking.mark_running(conn, task_id, "步骤 1/3：拉取全量增量行情")
            conn.commit()
        app_cfg = load_ingest_config()
        bp_ingest_run.run(app_cfg, symbols=None, refresh_clean=True)
        with db.get_conn() as conn:
            tasking.update_progress(conn, task_id, 3, 3, "全量拉取完成")
            tasking.mark_success(conn, task_id, {})
            conn.commit()
        logger.info("后台全量拉取完成 task_id=%s", task_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("后台全量拉取失败 task_id=%s", task_id)
        try:
            with db.get_conn() as conn:
                tasking.mark_failed(conn, task_id, str(exc))
                conn.commit()
        except Exception:  # noqa: BLE001
            pass


@app.post("/api/admin/assets/sync-all")
def sync_all_admin_assets(
    background_tasks: BackgroundTasks,
    _: auth.UserContext = Depends(auth.require_super_admin),
) -> dict:
    """全量增量拉取所有投资品 + 清洗 + 组合自动排队更新(异步)。"""
    with db.get_conn() as conn:
        task_id = tasking.create_task(
            conn,
            "ingest_all",
            progress_total=3,
            message="已排队全量拉取",
        )
        conn.commit()
    celery_id = tasking.enqueue_task("bp_api.ingest_all", {"task_id": task_id})
    if celery_id:
        with db.get_conn() as conn:
            tasking.set_celery_id(conn, task_id, celery_id)
            conn.commit()
    else:
        background_tasks.add_task(_run_ingest_all_background, task_id)
    return {"task_id": task_id, "status": "running"}


@app.post("/api/admin/portfolios/enqueue-ready")
def enqueue_ready_portfolios_endpoint(
    _: auth.UserContext = Depends(auth.require_super_admin),
) -> dict:
    """手动触发: 刷新资产状态 + 排队所有就绪组合的 T-1 更新。排障兜底。"""
    from .daily_update import enqueue_ready_portfolios, refresh_all_asset_status

    with db.get_conn() as conn:
        refresh_all_asset_status(conn)
        queued = enqueue_ready_portfolios(conn)
        conn.commit()
    return {"queued": len(queued), "portfolios": queued}


@app.post("/api/admin/portfolios/recompute-all")
def recompute_all_portfolios(
    background_tasks: BackgroundTasks,
    user: auth.UserContext = Depends(auth.require_super_admin),
) -> dict:
    """强制重算全部组合(含 demo)。逐个走单组合 recompute 的标准回测任务管线。

    跳过 running 与无资产的组合; task_type 沿用 'backtest'
    (bp_task.ck_bp_task_type 约束不含 'recompute_all', 且派发目标就是 bp_api.backtest)。
    单个组合入队失败记日志跳过, 不阻断其余组合。
    """
    pending: list[tuple[int, str]] = []
    with db.get_conn() as conn:
        pids = repo.list_recomputable_portfolio_ids(conn)
        for pid in pids:
            try:
                # 与单组合 recompute 端点相同的入队方式: 幂等(已有活动任务则复用), 置 running
                task_id = _enqueue_backtest(conn, pid, user.user_id)
                conn.commit()
            except Exception:  # noqa: BLE001
                logger.exception("recompute-all 入队失败 portfolio_id=%s", pid)
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
                continue
            pending.append((pid, task_id))
    for pid, task_id in pending:
        _dispatch_backtest(task_id, pid, background_tasks)
    return {"enqueued": len(pending)}


@app.post("/api/admin/assets")
def upsert_admin_asset(
    payload: AssetAdminIn,
    background_tasks: BackgroundTasks,
    _: auth.UserContext = Depends(auth.require_asset_editor),
) -> dict:
    task_id = None
    with db.get_conn() as conn:
        if not repo.asset_probe_ok(conn, payload.symbol, payload.source):
            raise HTTPException(400, "请先测试该投资品读取成功后再保存")
        repo.upsert_asset_config(conn, payload)
        repo.refresh_asset_status(conn, payload.symbol, payload.source)
        # 「先测试成功再保存」的门禁允许 unreachable(接口可达但本次被反爬/限频挡住)通过,
        # 那种情况下库里还没有任何行情 —— 保存成功后必须主动补拉, 否则用户以为加成功了,
        # 实际上该标的在 builder 里永远是空数据。已有数据的资产(改名/换分类)不重复拉。
        if repo.asset_has_no_clean_data(conn, payload.symbol, payload.source):
            task_id = tasking.create_task(
                conn,
                "asset_ingest",
                progress_total=1,
                message=f"已排队拉取 {payload.name}（{payload.symbol}）历史行情",
            )
        conn.commit()
    if task_id:
        _dispatch_asset_ingest(task_id, payload.symbol, payload.source, background_tasks)
    return {"ok": True, "task_id": task_id, "ingest_queued": task_id is not None}


@app.patch("/api/admin/assets/{source}/{symbol}")
def update_admin_asset(
    source: str,
    symbol: str,
    payload: AssetAdminIn,
    background_tasks: BackgroundTasks,
    _: auth.UserContext = Depends(auth.require_asset_editor),
) -> dict:
    payload.source = source
    payload.symbol = symbol
    task_id = None
    with db.get_conn() as conn:
        if not repo.asset_probe_ok(conn, symbol, source):
            raise HTTPException(400, "请先测试该投资品读取成功后再保存")
        repo.upsert_asset_config(conn, payload)
        repo.refresh_asset_status(conn, symbol, source)
        if repo.asset_has_no_clean_data(conn, symbol, source):
            task_id = tasking.create_task(
                conn,
                "asset_ingest",
                progress_total=1,
                message=f"已排队拉取 {payload.name}（{symbol}）历史行情",
            )
        conn.commit()
    if task_id:
        _dispatch_asset_ingest(task_id, symbol, source, background_tasks)
    return {"ok": True, "task_id": task_id, "ingest_queued": task_id is not None}


@app.delete("/api/admin/assets/{source}/{symbol}")
def delete_admin_asset(source: str, symbol: str, _: auth.UserContext = Depends(auth.require_super_admin)) -> dict:
    with db.get_conn() as conn:
        repo.soft_delete_asset(conn, source, symbol)
        conn.commit()
    return {"ok": True}


@app.patch("/api/admin/assets/{source}/{symbol}/selectable")
def set_admin_asset_selectable(
    source: str, symbol: str, payload: AssetSelectableIn,
    _: auth.UserContext = Depends(auth.require_super_admin),
) -> dict:
    """停用/启用该投资品(仅影响 builder 可选性; ingest 仍定时更新)。"""
    with db.get_conn() as conn:
        try:
            repo.set_asset_selectable(conn, source, symbol, payload.selectable)
        except KeyError:
            raise HTTPException(404, "投资品不存在")
        conn.commit()
    return {"ok": True, "selectable": payload.selectable}


@app.post("/api/admin/assets/{source}/{symbol}/probe")
def probe_admin_asset(
    source: str, symbol: str, payload: AssetProbeIn | None = None,
    _: auth.UserContext = Depends(auth.require_asset_editor),
) -> dict:
    """测试该投资品近 1 年读取; body 可选 {"extra_params": {...}} 透传给数据源适配器
    (如 ETF 的 adjust / 债券的 indicator), 缺省 extra={} —— 与保存落库的 extra_params 同口径。"""
    started = time.perf_counter()
    today = date.today()
    start = today - timedelta(days=365)
    extra = dict(payload.extra_params) if payload else {}
    error = None
    probe_kind = None
    rows = 0
    first_date = None
    last_date = None
    try:
        from bp_ingest.sources import fetch_with_fallback

        # 2 次尝试(随机抖动), 抗东财偶发反爬断连; em 被掐断时 fetch_with_fallback 自动降级到 sina/tx
        df = None
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                df = fetch_with_fallback(source, symbol, start, today, extra)
                last_exc = None
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt == 0:
                    time.sleep(random.uniform(1.0, 2.5))
        if last_exc is not None:
            raise last_exc
        rows = int(len(df))
        if rows == 0:
            # 无降级链的源在「代码不存在」时会返回空表而不抛错 —— 这不是「可达」,
            # 归为 invalid, 否则放行后会落库一个永远没有数据的死标的。
            raise ValueError(f"该代码在源 {source} 下没有任何行情数据")
        probe_kind = "ok"
        first_date = str(df["trade_date"].min())
        last_date = str(df["trade_date"].max())
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
        # 关键分类: unreachable(反爬/限频/超时 → 允许保存, 后台补拉) vs invalid(真实错误 → 拦截)
        from bp_ingest.sources import classify_probe_error

        probe_kind = classify_probe_error(exc)
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    with db.get_conn() as conn:
        repo.refresh_asset_status(
            conn, symbol, source, error=error, probe_ms=elapsed_ms, probe_kind=probe_kind
        )
        conn.commit()
    if error:
        # 422 供前端原样展示(数据源/代码/限频原因); 前端据 kind 判断能否「仍要保存」
        raise HTTPException(
            422,
            detail={"message": error, "probe_kind": probe_kind, "can_save_anyway": probe_kind == "unreachable"},
        )
    return {
        "ok": True,
        "symbol": symbol,
        "source": source,
        "rows": rows,
        "first_date": first_date,
        "last_date": last_date,
        "elapsed_ms": elapsed_ms,
        "probe_kind": probe_kind,
    }


@app.post("/api/admin/assets/{source}/{symbol}/sync")
def sync_admin_asset(source: str, symbol: str, _: auth.UserContext = Depends(auth.require_asset_editor)) -> dict:
    """立即拉取该投资品增量数据并入库+清洗(复用 bp_ingest.run 单标的路径)。"""
    from bp_ingest.config import load_config as load_ingest_config
    from bp_ingest import ingest as bp_ingest_run

    app_cfg = load_ingest_config()
    try:
        results = bp_ingest_run.run(app_cfg, symbols=[symbol], refresh_clean=True)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"增量拉取失败: {type(exc).__name__}: {exc}")
    res = next((r for r in results if r.symbol == symbol and r.source == source), None)
    if res is None:
        res = next((r for r in results if r.symbol == symbol), None)
    if res is None:
        raise HTTPException(404, "未找到该投资品配置(请确认已保存)")
    if res.status == "error":
        raise HTTPException(422, res.detail or "增量拉取失败")
    return {
        "ok": True,
        "symbol": symbol,
        "source": source,
        "status": res.status,
        "rows": res.rows,
        "detail": res.detail,
    }


@app.delete("/api/portfolios/{portfolio_id}")
def delete_portfolio(portfolio_id: int, user: auth.UserContext = Depends(auth.require_user)) -> dict:
    with db.get_conn() as conn:
        if not repo.can_edit_portfolio(conn, portfolio_id, user.user_id, user.is_admin):
            raise HTTPException(403, "无权删除该组合")
        repo.delete_portfolio(conn, portfolio_id)
    return {"ok": True}
