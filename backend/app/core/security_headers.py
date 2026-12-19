"""统一安全响应头中间件（C-7，基线 S-08 第二部分）。

覆盖 API、health、错误响应与 CORS 预检：nosniff、DENY 帧、Referrer-Policy、
保守 CSP（API 不渲染 HTML，default-src 'none'）。开发态 Swagger UI
（/docs、/redoc、/openapi.json）豁免 CSP，生产这些路由本就关闭。HSTS 只在
生产（APP_ENV=production，HTTPS 由网关/Ingress 终止）下发；auth 响应加
Cache-Control: no-store。全部用 setdefault，不覆盖已有头。

未处理异常兜底：Starlette 的 ServerErrorMiddleware 在 user_middleware 之外，
它生成的 500 看不到这里的头。本中间件在响应开始前捕获未处理异常，自行发出
统一 ErrorResponse 形状的 500（不回显异常原文/堆栈），使其带上安全头，并让
外层的 AuthCookieHygieneMiddleware 能看到该 500 以清理 refresh cookie。
响应已开始后抛出的异常无法再补头，原样上抛。
"""

from __future__ import annotations

import logging

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import settings
from app.core.exceptions import _error_payload, _request_id

logger = logging.getLogger(__name__)

API_CONTENT_SECURITY_POLICY = (
    "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)
HSTS_VALUE = "max-age=31536000; includeSubDomains"
_DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})
_AUTH_PATH_PREFIX = "/api/v1/auth"


class SecurityHeadersMiddleware:
    """纯 ASGI 中间件：在 http.response.start 上补齐安全头。

    放在中间件栈外层（auth cookie 清理之外、CORS 之内），正常响应、已处理
    异常（401/403/404/422/503）、CORS 预检与未处理异常兜底 500 都会经过；
    不改动响应体，也不与 GZip/CORS 冲突。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        docs_exempt = settings.APP_ENV == "development" and path in _DOCS_PATHS
        production = settings.APP_ENV == "production"
        auth_path = path.startswith(_AUTH_PATH_PREFIX)
        response_started = False

        def apply_headers(message: Message) -> None:
            headers = MutableHeaders(scope=message)
            headers.setdefault("X-Content-Type-Options", "nosniff")
            headers.setdefault("X-Frame-Options", "DENY")
            headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
            if not docs_exempt:
                headers.setdefault("Content-Security-Policy", API_CONTENT_SECURITY_POLICY)
            if production:
                headers.setdefault("Strict-Transport-Security", HSTS_VALUE)
            if auth_path:
                headers.setdefault("Cache-Control", "no-store")

        async def send_with_headers(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                apply_headers(message)
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception as exc:
            if response_started:
                raise
            # 服务端日志保留完整 traceback 便于定位（基线无 OTel/Loki）；
            # 响应体仍只回统一错误形状，不含异常原文/堆栈。
            logger.error(
                "unhandled request failure path=%s exc=%s",
                path,
                type(exc).__name__,
                exc_info=True,
            )
            response = JSONResponse(
                status_code=500,
                content=_error_payload(
                    code="INTERNAL_ERROR",
                    message="服务器内部错误",
                    detail=None,
                    request_id=_request_id(Request(scope)),
                ),
            )
            await response(scope, receive, send_with_headers)