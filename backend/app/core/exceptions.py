"""FastAPI 统一异常处理。"""

from __future__ import annotations

import logging
import re
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class ErrorResponse(BaseModel):
    """前端可稳定解析的统一错误响应。"""

    code: str = Field(description="稳定错误码，优先使用业务错误码。")
    message: str = Field(description="可展示或可记录的错误摘要。")
    detail: Any | None = Field(default=None, description="兼容 FastAPI detail 的错误详情。")
    request_id: str = Field(description="请求追踪 ID；未接入网关时为空字符串。")


API_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    status.HTTP_400_BAD_REQUEST: {
        "model": ErrorResponse,
        "description": "请求参数或业务状态不合法",
    },
    status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse, "description": "未认证或认证失效"},
    status.HTTP_403_FORBIDDEN: {"model": ErrorResponse, "description": "无权限访问"},
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse, "description": "资源不存在"},
    422: {"model": ErrorResponse, "description": "请求体验证失败"},
}


class LoginRateLimitedResponse(BaseModel):
    """JSON 登录入口超限时的正文。各入口逐字节一致。"""

    code: Literal["LOGIN_RATE_LIMITED"]
    message: Literal["尝试过于频繁，请稍后再试"]
    detail: Literal["尝试过于频繁，请稍后再试"]
    request_id: str


LOGIN_RATE_LIMITED_RESPONSES: dict[int | str, dict[str, Any]] = {
    status.HTTP_429_TOO_MANY_REQUESTS: {
        "model": LoginRateLimitedResponse,
        "description": "登录被限流。code 为 LOGIN_RATE_LIMITED。Retry-After 固定为窗口长度 60 秒。",
        "headers": {
            "Retry-After": {
                "description": "固定窗口长度，秒。值为 60，不是剩余秒数。",
                "schema": {"type": "string", "const": "60"},
            }
        },
    }
}

_STATUS_CODE_TO_ERROR_CODE = {
    status.HTTP_400_BAD_REQUEST: "BAD_REQUEST",
    status.HTTP_401_UNAUTHORIZED: "UNAUTHORIZED",
    status.HTTP_403_FORBIDDEN: "FORBIDDEN",
    status.HTTP_404_NOT_FOUND: "NOT_FOUND",
    422: "VALIDATION_ERROR",
    status.HTTP_429_TOO_MANY_REQUESTS: "LOGIN_RATE_LIMITED",
}
_BUSINESS_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_:.\\-]*$")


class AppError(Exception):
    def __init__(self, message: str, code: str = "INTERNAL_ERROR", status_code: int = 500):
        self.message = message
        self.code = code
        self.status_code = status_code


class NotFoundError(AppError):
    def __init__(self, message: str = "资源不存在"):
        super().__init__(message, "NOT_FOUND", 404)


class ForbiddenError(AppError):
    def __init__(self, message: str = "无权限访问"):
        super().__init__(message, "FORBIDDEN", 403)


class UnauthorizedError(AppError):
    def __init__(self, message: str = "未认证"):
        super().__init__(message, "UNAUTHORIZED", 401)


def register_exception_handlers(app: FastAPI) -> None:
    from app.services.automation_worker import AutomationQueueUnavailableError

    @app.exception_handler(AutomationQueueUnavailableError)
    async def automation_queue_unavailable_handler(
        request: Request, _exc: AutomationQueueUnavailableError
    ) -> JSONResponse:
        """入队没有写入。固定文案，不回显 Redis 异常。"""

        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=_error_payload(
                code="AUTOMATION_QUEUE_UNAVAILABLE",
                message="自动化队列暂不可用",
                detail="AUTOMATION_QUEUE_UNAVAILABLE",
                request_id=_request_id(request),
            ),
        )

    @app.exception_handler(AppError)
    async def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_payload(
                code=exc.code,
                message=exc.message,
                detail=exc.message,
                request_id=_request_id(_request),
            ),
        )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        code = _error_code(exc.status_code, exc.detail)
        message = _error_message(exc.status_code, exc.detail)
        endpoint = request.scope.get("endpoint")
        if (
            request.method in {"POST", "PATCH", "DELETE"}
            and getattr(endpoint, "__module__", "") in {"app.api.admin_users", "app.api.assets"}
            and exc.status_code in {400, 403, 409}
        ):
            # Keep rejections separate from committed operations. Never log request bodies or detail.
            logger.warning(
                "Management write rejected: %s %s %s",
                getattr(endpoint, "__name__", ""), exc.status_code, code,
            )
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_payload(
                code=code,
                message=message,
                detail=exc.detail,
                request_id=_request_id(request),
            ),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def request_validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = exc.errors()
        if request.url.path.startswith(("/api/v1/admin/users/", "/api/v1/accounts/")):
            # Validation errors may carry the entire submitted password or user payload.
            errors = [{"loc": err["loc"], "type": err["type"], "msg": err["msg"]} for err in errors]
        return JSONResponse(
            status_code=422,
            content=_error_payload(
                code="VALIDATION_ERROR",
                message="请求参数校验失败",
                detail=errors,
                request_id=_request_id(request),
            ),
        )

    @app.exception_handler(ValueError)
    async def value_error_handler(_request: Request, exc: ValueError) -> JSONResponse:
        from app.services.http_public_error import CLIENT_PUBLIC_ERROR_CODES, client_public_error
        from app.services.safe_exception import log_redacted_exception

        log_redacted_exception(
            logger, "unhandled value error", exc, allowlist=CLIENT_PUBLIC_ERROR_CODES
        )
        public = client_public_error(exc)
        return JSONResponse(
            status_code=400,
            content=_error_payload(
                code="VALIDATION_ERROR",
                message=public,
                detail=public,
                request_id=_request_id(_request),
            ),
        )


def _error_payload(*, code: str, message: str, detail: Any, request_id: str) -> dict[str, Any]:
    return {
        "code": code,
        "message": message,
        "detail": detail,
        "request_id": request_id,
    }


def _request_id(request: Request) -> str:
    return request.headers.get("x-request-id", "")


def _error_code(status_code: int, detail: Any) -> str:
    if isinstance(detail, dict):
        raw = detail.get("code")
        if isinstance(raw, str) and _BUSINESS_CODE_PATTERN.match(raw):
            return raw
    if isinstance(detail, str) and _BUSINESS_CODE_PATTERN.match(detail):
        return detail
    return _STATUS_CODE_TO_ERROR_CODE.get(status_code, "INTERNAL_ERROR")


def _error_message(status_code: int, detail: Any) -> str:
    if isinstance(detail, dict):
        raw = detail.get("message")
        if isinstance(raw, str) and raw:
            return raw
    if isinstance(detail, str):
        return detail
    return _STATUS_CODE_TO_ERROR_CODE.get(status_code, "INTERNAL_ERROR")
