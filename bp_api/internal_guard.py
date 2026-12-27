"""FastAPI 内部调用守卫：仅当配置 BP_INTERNAL_SECRET 时校验 X-Internal-Secret。

设计要点：
- 生产环境 Next.js BFF -> Python 后端（127.0.0.1:8000）必须携带 `X-Internal-Secret`，
  阻止任何绕过 Next.js 的直连探测；
- 本地单元测试（pytest `TestClient(app)`）未设置 `BP_INTERNAL_SECRET` 时自动放行，
  保证既有后端测试套件无需额外配置即可通过；
- `/api/health` 放行，便于本地进程/容器健康检查探活。
"""

from __future__ import annotations

import hmac
import os
from typing import Iterable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

INTERNAL_HEADER = "x-internal-secret"
EXEMPT_PATHS: frozenset[str] = frozenset({"/api/health"})


def get_internal_secret() -> str:
    return os.environ.get("BP_INTERNAL_SECRET", "").strip()


def is_guard_enabled() -> bool:
    return bool(get_internal_secret())


def verify_internal_secret(header_value: str | None) -> bool:
    expected = get_internal_secret()
    if not expected:
        return True
    if not header_value:
        return False
    return hmac.compare_digest(header_value.strip(), expected)


# FastAPI 自带的文档/OpenAPI 端点不在 /api/ 前缀下，但在配置了内部密钥时同样要求携带
# X-Internal-Secret（纵深防御：防止回环端口被探测时泄漏完整路由与 Schema）。
_DOC_PATHS = ("/docs", "/redoc", "/openapi.json")


def should_enforce(path: str, exempt_paths: Iterable[str] = EXEMPT_PATHS) -> bool:
    if path in _DOC_PATHS or path.startswith("/docs/"):
        return True
    if not path.startswith("/api/"):
        return False
    return path not in exempt_paths


def register_internal_guard(app: FastAPI) -> None:
    """挂载为最外层 HTTP 中间件：所有 /api/*（除 /api/health）均校验内部密钥。"""

    @app.middleware("http")
    async def internal_secret_middleware(request: Request, call_next):
        if should_enforce(request.url.path) and is_guard_enabled():
            provided = request.headers.get(INTERNAL_HEADER)
            if not verify_internal_secret(provided):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "禁止直接访问内部计算服务"},
                )
        return await call_next(request)
