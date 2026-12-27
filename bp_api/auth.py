"""鉴权: bcrypt 密码哈希 + JWT(HS256) token + 管理员依赖。"""

from __future__ import annotations

import datetime as dt
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

import bcrypt
import jwt
import pyotp
from fastapi import Header, HTTPException, Request

from . import cache
from . import db
from .settings import load_settings

settings = load_settings()


@dataclass(frozen=True)
class UserContext:
    user_id: Optional[int]
    email: str
    role: str
    is_admin: bool
    can_manage_assets: bool = False


# ---------------------------------------------------------------------
# 密码哈希
# ---------------------------------------------------------------------
def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------
# JWT
# ---------------------------------------------------------------------
def create_token(email: str) -> str:
    now = dt.datetime.now(dt.timezone.utc)
    user = get_user_by_email(email)
    payload = {
        "sub": email,
        "uid": user.user_id if user else None,
        "role": user.role if user else ("admin" if is_super_admin(email) else "user"),
        "iat": now,
        "exp": now + dt.timedelta(hours=settings.jwt_expire_hours),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def decode_token(token: str) -> Optional[str]:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
        return payload.get("sub")
    except jwt.PyJWTError:
        return None


def decode_token_with_grace(token: str, grace_hours: int = 24) -> Optional[str]:
    """解码 JWT; 过期后在 grace 窗口内仍视为有效(用于滑动续期)。"""
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
        return payload.get("sub")
    except jwt.ExpiredSignatureError:
        try:
            payload = jwt.decode(
                token,
                settings.jwt_secret,
                algorithms=["HS256"],
                options={"verify_exp": False},
            )
            exp = payload.get("exp")
            if exp is None:
                return None
            expired_at = dt.datetime.fromtimestamp(exp, tz=dt.timezone.utc)
            if dt.datetime.now(dt.timezone.utc) - expired_at <= dt.timedelta(hours=grace_hours):
                return payload.get("sub")
        except jwt.PyJWTError:
            return None
    except jwt.PyJWTError:
        return None
    return None


def refresh_token(email: str) -> str:
    return create_token(email)


def is_super_admin(email: str) -> bool:
    return email == settings.admin_email


def _has_bp_user(conn) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.bp_user')")
        return cur.fetchone()[0] is not None


def get_user_by_email(email: str) -> Optional[UserContext]:
    email = email.strip().lower()
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            if _has_bp_user(conn):
                cur.execute(
                    "SELECT user_id, email, role, status FROM bp_user WHERE email=%s",
                    (email,),
                )
                row = cur.fetchone()
                if row and row[3] == "active":
                    role = "admin" if is_super_admin(row[1]) else row[2]
                    can_manage_assets = _user_can_manage_assets(conn, row[0], role)
                    return UserContext(row[0], row[1], role, role == "admin", can_manage_assets)
            cur.execute("SELECT email FROM bp_admin_user WHERE email=%s", (email,))
            row = cur.fetchone()
            if row:
                role = "admin" if is_super_admin(email) else "user"
                return UserContext(None, email, role, role == "admin")
    return None


def _user_can_manage_assets(conn, user_id: int, role: str) -> bool:
    """资产编辑权: 管理员恒有; 普通用户读 bp_user.can_manage_assets(DDL 34 后存在)。"""
    if role == "admin":
        return True
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT can_manage_assets FROM bp_user WHERE user_id=%s", (user_id,)
            )
            row = cur.fetchone()
            return bool(row and row[0])
    except Exception:  # noqa: BLE001 - 列不存在(未跑 DDL)降级为仅管理员
        return False


# ---------------------------------------------------------------------
# 账号操作
# ---------------------------------------------------------------------
def ensure_admin() -> None:
    """启动时确保超级管理员账号存在；仅首次创建时使用独立初始密码。"""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT password_hash FROM bp_admin_user WHERE email = %s",
                (settings.admin_email,),
            )
            legacy_row = cur.fetchone()

            has_bp_user = _has_bp_user(conn)
            user_row = None
            if has_bp_user:
                cur.execute(
                    "SELECT password_hash FROM bp_user WHERE email=%s",
                    (settings.admin_email,),
                )
                user_row = cur.fetchone()

            password_hash = (
                legacy_row[0] if legacy_row else user_row[0] if user_row else None
            )
            if password_hash is None:
                if not settings.admin_initial_password:
                    raise RuntimeError(
                        "管理员账号尚未创建，必须设置 BP_ADMIN_INITIAL_PASSWORD"
                    )
                if len(settings.admin_initial_password) < 12:
                    raise RuntimeError(
                        "BP_ADMIN_INITIAL_PASSWORD 至少需要 12 个字符"
                    )
                password_hash = hash_password(settings.admin_initial_password)

            if legacy_row is None:
                cur.execute(
                    "INSERT INTO bp_admin_user (email, password_hash) VALUES (%s, %s)",
                    (settings.admin_email, password_hash),
                )
            if has_bp_user:
                if user_row is None:
                    cur.execute(
                        """INSERT INTO bp_user (email, password_hash, role, status)
                           VALUES (%s,%s,'admin','active')""",
                        (settings.admin_email, password_hash),
                    )
                else:
                    cur.execute(
                        "UPDATE bp_user SET role='admin', status='active' WHERE email=%s",
                        (settings.admin_email,),
                    )
        conn.commit()


# Redis 不可用时的进程内失败计数兜底（key -> (count, expire_ts)）；防止限流 fail-open。
_LOGIN_FAIL_FALLBACK: dict[str, tuple[int, float]] = {}
_LOGIN_FAIL_LOCK = threading.Lock()


def _bump_login_fail(key: str, ttl_seconds: int = 900) -> int:
    count = cache.incr_with_ttl(key, ttl_seconds)
    if count > 0:
        return count
    now = time.time()
    with _LOGIN_FAIL_LOCK:
        for stale in [k for k, (_, exp) in _LOGIN_FAIL_FALLBACK.items() if exp <= now]:
            _LOGIN_FAIL_FALLBACK.pop(stale, None)
        current, exp = _LOGIN_FAIL_FALLBACK.get(key, (0, now + ttl_seconds))
        current += 1
        _LOGIN_FAIL_FALLBACK[key] = (current, exp)
        return current


def _peek_login_fail(key: str) -> int:
    """读取失败计数（不递增）；用于在执行 bcrypt/TOTP 校验之前拦截已超限的尝试。"""
    count = cache.get_count(key)
    if count > 0:
        return count
    now = time.time()
    with _LOGIN_FAIL_LOCK:
        current, exp = _LOGIN_FAIL_FALLBACK.get(key, (0, 0.0))
        return current if exp > now else 0


def _login_fail_limited(email_key: str, ip_key: str, otp_key: Optional[str] = None) -> bool:
    if _peek_login_fail(ip_key) > 20 or _peek_login_fail(email_key) > 10:
        return True
    if otp_key is not None and _peek_login_fail(otp_key) > 10:
        return True
    return False


def _clear_login_fail(key: str) -> None:
    """登录成功后清除该账号的失败计数（保留 IP 计数防止跨账号探测）。"""
    try:
        cache.delete(key)
    except Exception:  # noqa: BLE001 - 清理失败不影响登录
        pass
    with _LOGIN_FAIL_LOCK:
        _LOGIN_FAIL_FALLBACK.pop(key, None)


def user_exists(email: str) -> bool:
    return get_user_by_email(email) is not None


def authenticate(email: str, password: str) -> bool:
    email = email.strip().lower()
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            if _has_bp_user(conn):
                cur.execute(
                    "SELECT password_hash, status FROM bp_user WHERE email = %s",
                    (email,),
                )
                row = cur.fetchone()
                if row:
                    return row[1] == "active" and verify_password(password, row[0])
            cur.execute("SELECT password_hash FROM bp_admin_user WHERE email = %s", (email,))
            row = cur.fetchone()
    return bool(row) and verify_password(password, row[0])


def authenticate_login(
    email: str,
    password: str,
    ip: str = "",
    otp_code: Optional[str] = None,
) -> dict:
    """带基础限流与 TOTP 二次验证的登录。

    人机验证已改为 TOTP 两步验证(China-friendly, 无境外依赖); 暴力破解由 Redis 限流防护。
    已开启 TOTP 的用户需提供 otp_code; 管理员若尚未绑定, 登录后由前端强制引导绑定。
    失败计数在校验（bcrypt/TOTP）之前先检查：超限后不再执行任何凭据校验，直接 429。
    """
    email = email.strip().lower()
    ip_key = f"login:fail:ip:{ip or 'unknown'}"
    email_key = f"login:fail:email:{email}"
    otp_key = f"login:fail:otp:{email}"

    if _login_fail_limited(email_key, ip_key):
        raise HTTPException(429, "登录尝试过于频繁, 请稍后再试")

    if not authenticate(email, password):
        ip_fail = _bump_login_fail(ip_key)
        email_fail = _bump_login_fail(email_key)
        if ip_fail > 20 or email_fail > 10:
            raise HTTPException(429, "登录尝试过于频繁, 请稍后再试")
        raise HTTPException(401, "邮箱或密码不正确")

    with db.get_conn() as conn:
        with conn.cursor() as cur:
            if _has_bp_user(conn):
                cur.execute(
                    "SELECT totp_enabled, totp_secret FROM bp_user WHERE email=%s",
                    (email,),
                )
                row = cur.fetchone()
                if row and row[0]:
                    if not otp_code:
                        return {"requires_2fa": True, "email": email}
                    if _login_fail_limited(email_key, ip_key, otp_key):
                        raise HTTPException(429, "登录尝试过于频繁, 请稍后再试")
                    if not row[1] or not pyotp.TOTP(row[1]).verify(otp_code, valid_window=1):
                        # 错误 TOTP 同样计入失败次数（否则已知密码即可无限暴力 6 位动态码）。
                        otp_fail = _bump_login_fail(otp_key)
                        ip_fail = _bump_login_fail(ip_key)
                        if otp_fail > 10 or ip_fail > 20:
                            raise HTTPException(429, "登录尝试过于频繁, 请稍后再试")
                        raise HTTPException(401, "二次验证码不正确")

    _clear_login_fail(email_key)
    _clear_login_fail(otp_key)
    return {"token": create_token(email), "email": email}


def totp_enabled(email: str) -> bool:
    """该用户是否已启用 TOTP 两步验证。"""
    email = email.strip().lower()
    with db.get_conn() as conn:
        if not _has_bp_user(conn):
            return False
        with conn.cursor() as cur:
            cur.execute("SELECT totp_enabled FROM bp_user WHERE email=%s", (email,))
            row = cur.fetchone()
    return bool(row and row[0])


def change_password(email: str, old_password: str, new_password: str) -> None:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT password_hash FROM bp_admin_user WHERE email = %s", (email,))
            row = cur.fetchone()
            if not row or not verify_password(old_password, row[0]):
                raise HTTPException(400, "原密码不正确")
            cur.execute(
                "UPDATE bp_admin_user SET password_hash = %s WHERE email = %s",
                (hash_password(new_password), email),
            )
        conn.commit()


def list_users() -> list[dict]:
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            if _has_bp_user(conn):
                cur.execute(
                    """SELECT u.email, u.created_at, u.role, u.status, u.portfolio_limit,
                              COUNT(p.portfolio_id) FILTER (WHERE p.is_demo = FALSE) AS portfolio_count,
                              u.can_manage_assets
                       FROM bp_user u
                       LEFT JOIN bp_portfolio p ON p.owner_user_id = u.user_id
                       GROUP BY u.user_id, u.email, u.created_at, u.role, u.status, u.portfolio_limit, u.can_manage_assets
                       ORDER BY u.created_at ASC""",
                )
                rows = cur.fetchall()
                return [
                    {
                        "email": r[0],
                        "created_at": r[1].isoformat() if r[1] else None,
                        "role": "admin" if is_super_admin(r[0]) else r[2],
                        "status": r[3],
                        "portfolio_limit": None if (is_super_admin(r[0]) or r[2] == "admin") else r[4],
                        "portfolio_count": int(r[5] or 0),
                        "is_super_admin": is_super_admin(r[0]) or r[2] == "admin",
                        "can_manage_assets": bool(r[6]) or is_super_admin(r[0]) or r[2] == "admin",
                    }
                    for r in rows
                ]
            cur.execute("SELECT email, created_at FROM bp_admin_user ORDER BY created_at ASC")
            rows = cur.fetchall()
    return [
        {
            "email": r[0],
            "created_at": r[1].isoformat() if r[1] else None,
            "is_super_admin": is_super_admin(r[0]),
        }
        for r in rows
    ]


def create_user(
    email: str,
    password: str,
    portfolio_limit: Optional[int] = 3,
    can_manage_assets: bool = False,
) -> None:
    email = email.strip().lower()
    if not email or not password:
        raise HTTPException(400, "邮箱与密码不能为空")
    if user_exists(email):
        raise HTTPException(409, "该邮箱已存在")
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            if _has_bp_user(conn):
                cur.execute(
                    """INSERT INTO bp_user (email, password_hash, role, status, portfolio_limit, can_manage_assets)
                       VALUES (%s,%s,'user','active',%s,%s)""",
                    (email, hash_password(password), portfolio_limit, can_manage_assets),
                )
            cur.execute(
                "INSERT INTO bp_admin_user (email, password_hash) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (email, hash_password(password)),
            )
        conn.commit()


# 哨兵: update_user 参数未传(不改)与显式 None(写入 NULL)的区分
_UNSET = object()


def update_user(
    email: str,
    portfolio_limit: Optional[int] | object = _UNSET,
    status: Optional[str] = None,
    can_manage_assets: Optional[bool] = None,
) -> dict:
    email = email.strip().lower()
    if is_super_admin(email):
        raise HTTPException(400, "不能修改超级管理员限制")
    if (
        portfolio_limit is _UNSET
        and status is None
        and can_manage_assets is None
    ):
        raise HTTPException(400, "未提供可更新字段")
    with db.get_conn() as conn:
        if not _has_bp_user(conn):
            raise HTTPException(400, "请先执行平台升级 DDL")
        with conn.cursor() as cur:
            cur.execute("SELECT portfolio_limit FROM bp_user WHERE email=%s", (email,))
            row = cur.fetchone()
            if row is None:
                raise HTTPException(404, "用户不存在")
            current_limit = None if row[0] is None else int(row[0])
            if portfolio_limit is not _UNSET:
                # 显式 None = 无限(NULL); 数值 = 上限
                if portfolio_limit is not None and portfolio_limit < 0:
                    raise HTTPException(400, "组合上限不能为负数")
                cur.execute(
                    """UPDATE bp_user SET portfolio_limit=%s WHERE email=%s
                       RETURNING portfolio_limit""",
                    (portfolio_limit, email),
                )
                new_limit = cur.fetchone()[0]
                current_limit = None if new_limit is None else int(new_limit)
            if status is not None:
                if status not in ("active", "disabled"):
                    raise HTTPException(400, "用户状态非法")
                cur.execute("UPDATE bp_user SET status=%s WHERE email=%s", (status, email))
            if can_manage_assets is not None:
                cur.execute(
                    "UPDATE bp_user SET can_manage_assets=%s WHERE email=%s",
                    (can_manage_assets, email),
                )
        conn.commit()
    return {
        "email": email,
        "portfolio_limit": current_limit,
        # 未传时保持库中现值语义: None=无限
        "can_manage_assets": can_manage_assets,
    }


def delete_user(email: str, actor_email: str) -> None:
    email = email.strip().lower()
    if email == actor_email:
        raise HTTPException(400, "不能删除当前登录账号")
    if is_super_admin(email):
        raise HTTPException(400, "不能删除超级管理员账号")
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            if _has_bp_user(conn):
                cur.execute("UPDATE bp_user SET status='disabled' WHERE email=%s", (email,))
            cur.execute("DELETE FROM bp_admin_user WHERE email = %s", (email,))
            if cur.rowcount == 0:
                if not _has_bp_user(conn):
                    raise HTTPException(404, "用户不存在")
        conn.commit()


# ---------------------------------------------------------------------
# FastAPI 依赖
# ---------------------------------------------------------------------
def _email_from_auth_header(authorization: str) -> str:
    if not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "需要登录")
    token = authorization.split(" ", 1)[1].strip()
    email = decode_token(token)
    if not email:
        raise HTTPException(401, "登录已失效或无权限")
    return email


def optional_user(authorization: str = Header(default="")) -> Optional[UserContext]:
    if not authorization:
        return None
    email = _email_from_auth_header(authorization).strip().lower()
    return get_user_by_email(email)


def require_user(authorization: str = Header(default="")) -> UserContext:
    """校验 Bearer token; 白名单用户均可通过。失败抛 401。"""
    email = _email_from_auth_header(authorization).strip().lower()
    user = get_user_by_email(email)
    if not user:
        raise HTTPException(401, "登录已失效或无权限")
    return user


def require_admin(authorization: str = Header(default="")) -> UserContext:
    return require_user(authorization)


def require_super_admin(authorization: str = Header(default="")) -> UserContext:
    """超级管理员专用依赖。"""
    user = require_user(authorization)
    if not user.is_admin:
        raise HTTPException(403, "需要超级管理员权限")
    return user


def require_asset_editor(authorization: str = Header(default="")) -> UserContext:
    """资产编辑者依赖: 超级管理员或已授权的资产编辑用户均可。"""
    user = require_user(authorization)
    if not (user.is_admin or user.can_manage_assets):
        raise HTTPException(403, "需要资产编辑权限")
    return user


def _extract_api_token(authorization: str, x_api_key: str) -> str:
    """从 ``Authorization: Bearer bp_live_...`` 或 ``X-API-Key`` 提取明文。"""
    authorization = (authorization or "").strip()
    if authorization:
        scheme, sep, value = authorization.partition(" ")
        if not sep or scheme.lower() != "bearer" or not value.strip():
            raise HTTPException(
                401,
                "API token 格式不正确（应为 Authorization: Bearer bp_live_...）",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return value.strip()
    api_key = (x_api_key or "").strip()
    if api_key:
        return api_key
    raise HTTPException(
        401,
        "缺少 API token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_api_token(scope: str | None = None) -> Callable[..., dict]:
    """对外 API 鉴权依赖工厂（与 ``require_user`` 的 JWT 语义完全隔离）。

    用法::

        @app.get("/api/v1/quotes")
        def quotes(token: dict = Depends(require_api_token("quotes"))): ...

    缺失/非法/过期/撤销的 token 返回 401；token 有效但缺少所需 scope 返回 403。
    返回 ``{token_id, name, scopes}``，不暴露 hash 或明文。
    """

    def dependency(
        request: Request,
        authorization: str = Header(default=""),
        x_api_key: str = Header(default=""),
    ) -> dict:
        from . import api_tokens, rate_limit

        plain = _extract_api_token(authorization, x_api_key)
        with db.get_conn() as conn:
            info = api_tokens.verify_token(conn, plain)
            if info is None:
                raise HTTPException(
                    401,
                    "API token 无效、已过期或已被撤销",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            # verify_token 已刷新 last_used_at；依赖自己掌握事务边界
            conn.commit()
        if scope is not None and scope not in info["scopes"]:
            raise HTTPException(403, f"API token 缺少 {scope} 权限")
        # 令牌级限流：超限直接 429，不进入业务逻辑与数据库查询。
        rate_limit.check(info["token_id"])
        payload = {
            "token_id": info["token_id"],
            "name": info["name"],
            "scopes": info["scopes"],
        }
        # 供请求日志中间件读取（main.py 的 /api/v1 中间件）。
        request.state.api_token = payload
        return payload

    return dependency


def auth_profile(user: UserContext | str) -> dict:
    if isinstance(user, str):
        user = get_user_by_email(user) or UserContext(None, user, "user", False)
    has_2fa = totp_enabled(user.email)
    return {
        "user_id": user.user_id,
        "email": user.email,
        # 任意白名单用户均可创建/编辑自己的组合
        "is_whitelisted": True,
        # 是否真实管理员(可见全部组合、管理用户/资产/示例)
        "is_super_admin": user.is_admin,
        "role": user.role,
        # 资产编辑权(可进 /admin/assets 增/改/测/拉增量, 不可删/停用)
        "can_manage_assets": bool(user.is_admin or user.can_manage_assets),
        "totp_enabled": has_2fa,
        # 管理员尚未绑定 TOTP 时, 前端强制其先绑定
        "must_setup_2fa": user.is_admin and not has_2fa,
    }


def _verify_totp_secret(secret: str, code: str) -> bool:
    return bool(secret and pyotp.TOTP(secret).verify(code, valid_window=1))


def setup_totp(email: str, current_code: Optional[str] = None) -> dict:
    email = email.strip().lower()
    with db.get_conn() as conn:
        if not _has_bp_user(conn):
            raise HTTPException(400, "请先执行平台升级 DDL")
        with conn.cursor() as cur:
            cur.execute(
                "SELECT totp_enabled, totp_secret FROM bp_user WHERE email=%s",
                (email,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "用户不存在")
            enabled, secret = bool(row[0]), row[1]
            if enabled:
                if not current_code:
                    raise HTTPException(409, "已绑定两步验证，请通过管理流程换绑")
                if not _verify_totp_secret(secret, current_code):
                    raise HTTPException(400, "当前验证码不正确")
            secret = pyotp.random_base32()
            cur.execute(
                "UPDATE bp_user SET totp_secret=%s, totp_enabled=FALSE WHERE email=%s",
                (secret, email),
            )
        conn.commit()
    uri = pyotp.totp.TOTP(secret).provisioning_uri(name=email, issuer_name="Balanced Portfolio")
    return {"secret": secret, "otpauth_url": uri}


def enable_totp(email: str, code: str) -> None:
    email = email.strip().lower()
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT totp_secret FROM bp_user WHERE email=%s", (email,))
            row = cur.fetchone()
            if not row or not _verify_totp_secret(row[0], code):
                raise HTTPException(400, "验证码不正确")
            cur.execute("UPDATE bp_user SET totp_enabled=TRUE WHERE email=%s", (email,))
        conn.commit()


def disable_totp(email: str, code: str) -> None:
    email = email.strip().lower()
    user = get_user_by_email(email)
    if not user:
        raise HTTPException(404, "用户不存在")
    if user.is_admin:
        raise HTTPException(403, "管理员须保持两步验证")
    with db.get_conn() as conn:
        if not _has_bp_user(conn):
            raise HTTPException(400, "请先执行平台升级 DDL")
        with conn.cursor() as cur:
            cur.execute(
                "SELECT totp_enabled, totp_secret FROM bp_user WHERE email=%s",
                (email,),
            )
            row = cur.fetchone()
            if not row or not row[0]:
                raise HTTPException(400, "尚未启用两步验证")
            if not _verify_totp_secret(row[1], code):
                raise HTTPException(400, "验证码不正确")
            cur.execute(
                "UPDATE bp_user SET totp_enabled=FALSE, totp_secret=NULL WHERE email=%s",
                (email,),
            )
        conn.commit()
