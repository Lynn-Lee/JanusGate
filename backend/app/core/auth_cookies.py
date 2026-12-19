"""Refresh Cookie 写入/清除与失败路径清理中间件（C-7，基线 S-08）。

浏览器前端的 refresh token 只经 HttpOnly Cookie 传递，不落 localStorage。
Cookie 属性：HttpOnly、SameSite=Strict、Path=/api/v1/auth（覆盖 refresh 与
logout 的最小路径）、生产（APP_ENV=production）加 Secure；Max-Age 与 refresh
有效期一致。写入只发生在真正交付令牌对的响应上；2FA 中间挑战不写。
"""

from __future__ import annotations

from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import settings

REFRESH_COOKIE_NAME = "janusgate_refresh"
REFRESH_COOKIE_PATH = "/api/v1/auth"
REFRESH_ENDPOINT_PATH = "/api/v1/auth/token/refresh"
LOGOUT_ENDPOINT_PATH = "/api/v1/auth/logout"


def refresh_cookie_max_age_seconds() -> int:
    """Cookie 生命周期与 refresh token 有效期一致。"""

    return settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60


def set_refresh_cookie(response: Response, refresh_token: str) -> None:
    """在交付令牌对的响应上写 refresh cookie。失败不落任何半截状态。"""

    response.set_cookie(
        REFRESH_COOKIE_NAME,
        refresh_token,
        max_age=refresh_cookie_max_age_seconds(),
        httponly=True,
        samesite="strict",
        secure=settings.APP_ENV == "production",
        path=REFRESH_COOKIE_PATH,
    )


def clear_refresh_cookie(response: Response) -> None:
    """以相同属性清除 refresh cookie（Max-Age=0），避免残留可续期凭据。"""

    response.delete_cookie(
        REFRESH_COOKIE_NAME,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        samesite="strict",
        secure=settings.APP_ENV == "production",
    )


class AuthCookieHygieneMiddleware:
    """refresh 失败与 logout 的响应统一清除 refresh cookie。

    只处理实际 POST 请求：refresh 端点任何 >=400 的响应（含依赖层 401、
    body 校验 422 与未处理异常兜底 500）都清 cookie；POST logout 无论成功
    还是异常都清。OPTIONS 预检与 GET 的 405 不清。端点内 raise 的
    HTTPException 会丢失注入 Response 上的 cookie，所以清理放在响应出口
    统一做。本中间件须在 SecurityHeadersMiddleware 之外，才能看到其兜底
    发出的 500。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if (
            scope.get("method") != "POST"
            or path not in (REFRESH_ENDPOINT_PATH, LOGOUT_ENDPOINT_PATH)
        ):
            await self.app(scope, receive, send)
            return

        async def send_with_cleanup(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                if path == LOGOUT_ENDPOINT_PATH or status_code >= 400:
                    carrier = Response()
                    clear_refresh_cookie(carrier)
                    headers = list(message.get("headers", []))
                    headers.append(
                        (b"set-cookie", carrier.headers["set-cookie"].encode("latin-1"))
                    )
                    message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_cleanup)