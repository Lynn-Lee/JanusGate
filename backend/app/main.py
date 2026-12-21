"""
JanusGate — FastAPI 应用入口。
策略驱动的 PAM / 零信任访问网关。
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api import (
    account_templates,
    accounts,
    acl,
    admin_assets,
    admin_users,
    asset_tree,
    assets,
    auth,
    automation,
    cas,
    connectors,
    endpoints,
    file_transfers,
    governance,
    job_center,
    notification_deliveries,
    notification_rules,
    notification_subscriptions,
    notification_templates,
    oauth2,
    oidc,
    passkeys,
    personal,
    protocols,
    radius,
    rbac,
    saml,
    security_keys,
    session_recordings,
    session_sharing,
    sessions,
    ssh_certificate_authorities,
    ssh_certificates,
    user_groups,
    webhook_endpoints,
    zones,
)
from app.api.audits.routes import router as audits_router
from app.api.sessions.management import router as management_router
from app.api.sessions.terminal import router as terminal_router
from app.api.tenancy.routes import router as tenancy_router
from app.api.workflows.routes import router as workflows_router
from app.core.auth_cookies import AuthCookieHygieneMiddleware
from app.core.config import settings
from app.core.database import engine
from app.core.exceptions import API_ERROR_RESPONSES, register_exception_handlers
from app.core.redis import create_redis_client
from app.core.security_headers import SecurityHeadersMiddleware
from app.observability.logging import configure_logging
from app.observability.metrics import metrics_response, prometheus_metrics_middleware
from app.observability.tracing import configure_tracing


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    configure_logging(
        log_format=settings.LOG_FORMAT,
        log_level=settings.LOG_LEVEL,
        service="janusgate-backend",
        environment=settings.APP_ENV,
    )
    yield
    # E-2c：优雅关闭 tracer provider（flush 剩余 span）；导出失败不抛出。
    tracer_provider = getattr(app.state, "tracer_provider", None)
    if tracer_provider is not None:
        tracer_provider.shutdown()
    await engine.dispose()


app = FastAPI(
    title="JanusGate",
    description="策略驱动的 PAM / 零信任访问网关",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if settings.APP_ENV == "development" else None,
    redoc_url="/redoc" if settings.APP_ENV == "development" else None,
    responses=API_ERROR_RESPONSES,
)

app.add_middleware(GZipMiddleware, minimum_size=1000)
app.middleware("http")(prometheus_metrics_middleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
# C-7（基线 S-08）：安全头与 refresh cookie 清理放在最外层，覆盖正常响应、
# 已处理异常、CORS 预检与未处理异常兜底 500；不覆盖已有头，不与 GZip/CORS
# 冲突。cookie 清理在安全头之外，才能看到安全头中间件兜底发出的 500。
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(AuthCookieHygieneMiddleware)

# E-2c（基线 Q-06）：OTel 追踪默认关闭（endpoint 空时 no-op）。必须在应用
# 启动前挂中间件，故在导入期接线；provider 存 app.state 供 lifespan 停机 flush。
app.state.tracer_provider = configure_tracing(app, settings)

register_exception_handlers(app)

app.include_router(auth.router, prefix="/api/v1")
app.include_router(auth.users_router, prefix="/api/v1")
app.include_router(oidc.router, prefix="/api/v1")
app.include_router(oauth2.router, prefix="/api/v1")
app.include_router(personal.router, prefix="/api/v1")
app.include_router(passkeys.router, prefix="/api/v1")
app.include_router(security_keys.router, prefix="/api/v1")
app.include_router(security_keys.admin_router, prefix="/api/v1")
app.include_router(admin_users.router, prefix="/api/v1")
app.include_router(admin_assets.router, prefix="/api/v1")
app.include_router(cas.router, prefix="/api/v1")
app.include_router(saml.router, prefix="/api/v1")
app.include_router(radius.router, prefix="/api/v1")
app.include_router(accounts.router, prefix="/api/v1")
app.include_router(account_templates.router, prefix="/api/v1")
app.include_router(acl.router, prefix="/api/v1")
app.include_router(zones.router, prefix="/api/v1")
app.include_router(automation.router, prefix="/api/v1")
app.include_router(assets.router, prefix="/api/v1")
app.include_router(protocols.router, prefix="/api/v1")
app.include_router(asset_tree.router, prefix="/api/v1")
app.include_router(rbac.router, prefix="/api/v1")
app.include_router(user_groups.router, prefix="/api/v1")
app.include_router(connectors.router, prefix="/api/v1")
app.include_router(endpoints.router, prefix="/api/v1")
app.include_router(file_transfers.router, prefix="/api/v1")
app.include_router(governance.router, prefix="/api/v1")
app.include_router(job_center.router, prefix="/api/v1")
app.include_router(notification_deliveries.router, prefix="/api/v1")
app.include_router(notification_rules.router, prefix="/api/v1")
app.include_router(notification_subscriptions.router, prefix="/api/v1")
app.include_router(notification_templates.router, prefix="/api/v1")
app.include_router(session_recordings.router, prefix="/api/v1")
app.include_router(session_sharing.router, prefix="/api/v1")
app.include_router(ssh_certificate_authorities.router, prefix="/api/v1")
app.include_router(ssh_certificates.router, prefix="/api/v1")
app.include_router(webhook_endpoints.router, prefix="/api/v1")
app.include_router(sessions.router, prefix="/api/v1")
app.include_router(management_router, prefix="/api/v1")
app.include_router(terminal_router, prefix="/api/v1")
app.include_router(workflows_router, prefix="/api/v1")
app.include_router(tenancy_router, prefix="/api/v1")
app.include_router(audits_router)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "version": "0.1.0"}


# 单项依赖探测的超时上限。两项并发执行，总耗时不超过该值加调度余量，
# 必须小于 Helm readinessProbe 的 timeoutSeconds（3 秒）。
READINESS_CHECK_TIMEOUT_SECONDS = 2.0


async def _database_ready() -> bool:
    """数据库就绪探测：执行 SELECT 1。连接失败、查询失败或超时返回 False，不抛异常。"""
    try:
        async with asyncio.timeout(READINESS_CHECK_TIMEOUT_SECONDS):
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _redis_ready() -> bool:
    """Redis 就绪探测：执行 PING。客户端创建失败、PING 失败或超时返回 False，不抛异常。"""
    try:
        client = create_redis_client()
    except Exception:
        return False
    try:
        async with asyncio.timeout(READINESS_CHECK_TIMEOUT_SECONDS):
            await client.ping()
        return True
    except Exception:
        return False
    finally:
        await client.aclose()


@app.get("/health/ready")
async def health_ready() -> Response:
    """就绪检查：并发探测数据库（SELECT 1）与 Redis（PING）。

    两项都通过返回 200；任一失败或超时返回 503。响应只含各依赖的 ok/error
    状态，不回显异常原文。/health 保持轻量 liveness，不查外部依赖。
    """
    database_ok, redis_ok = await asyncio.gather(_database_ready(), _redis_ready())
    ready = database_ok and redis_ok
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ok" if ready else "unavailable",
            "checks": {
                "database": "ok" if database_ok else "error",
                "redis": "ok" if redis_ok else "error",
            },
        },
    )


@app.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    return metrics_response()
