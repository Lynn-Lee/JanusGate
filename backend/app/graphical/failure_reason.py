"""图形租约和录像 ``failure_reason`` 可以保存的精确错误码。

调用方传入 ``exc.code`` 时，必须与这里的图形码、会话码或作业码完全一致。
不一致时只保存异常类名。类名不像 Python 异常类（含小写字母、无下划线）时，
改成 ``GRAPHICAL_GATEWAY_FAILED``，避免口令、PEM、URL 和伪造码落库。
"""

from __future__ import annotations

import re

from app.services.persisted_error_code import PERSISTED_ERROR_CODES
from app.services.safe_exception import public_exception_code
from app.services.session_public_error import (
    JIT_GRANT_INACTIVE_CODES,
    SESSION_PUBLIC_ERROR_CODES,
)

# 来源：graphical/gateway.py、proxy.py、lease.py、recording.py、security.py、
# object_storage.py，以及 sessions/routes.py 写入的固定码。
GRAPHICAL_FAILURE_REASON_CODES: frozenset[str] = frozenset(
    {
        "GRAPHICAL_CLIENT_DISCONNECTED",
        "GRAPHICAL_GATEWAY_DISABLED",
        "GRAPHICAL_GATEWAY_FAILED",
        "GRAPHICAL_GATEWAY_NOT_READY",
        "GRAPHICAL_GATEWAY_PROTOCOL_ERROR",
        "GRAPHICAL_GATEWAY_REJECTED",
        "GRAPHICAL_GATEWAY_SESSION_REQUIRED",
        "GRAPHICAL_GATEWAY_TIMEOUT",
        "GRAPHICAL_GATEWAY_UNAVAILABLE",
        "GRAPHICAL_LEASE_NOT_FOUND",
        "GRAPHICAL_LEASE_SCOPE_MISMATCH",
        "GRAPHICAL_LEASE_STATE_INVALID",
        "GRAPHICAL_OBJECT_STORAGE_GET_AUTH_FAILED",
        "GRAPHICAL_OBJECT_STORAGE_GET_FAILED",
        "GRAPHICAL_OBJECT_STORAGE_GET_UNREACHABLE",
        "GRAPHICAL_OBJECT_STORAGE_PUT_AUTH_FAILED",
        "GRAPHICAL_OBJECT_STORAGE_PUT_FAILED",
        "GRAPHICAL_OBJECT_STORAGE_PUT_UNREACHABLE",
        "GRAPHICAL_PROTOCOL_ERROR",
        "GRAPHICAL_PROTOCOL_MISMATCH",
        "GRAPHICAL_PROTOCOL_UNSUPPORTED",
        "GRAPHICAL_RDP_INSECURE_SECURITY",
        "GRAPHICAL_RDP_INSECURE_TLS",
        "GRAPHICAL_RECORDING_DATA_INVALID",
        "GRAPHICAL_RECORDING_EXISTS",
        "GRAPHICAL_RECORDING_FINALIZED",
        "GRAPHICAL_RECORDING_ID_INVALID",
        "GRAPHICAL_RECORDING_IN_PROGRESS",
        "GRAPHICAL_RECORDING_INTEGRITY_ERROR",
        "GRAPHICAL_RECORDING_MANIFEST_INVALID",
        "GRAPHICAL_RECORDING_NOT_FOUND",
        "GRAPHICAL_RECORDING_NOT_READY",
        "GRAPHICAL_RECORDING_SCOPE_MISMATCH",
        "GRAPHICAL_RECORDING_STATE_INVALID",
        "GRAPHICAL_RECORDING_STORAGE_URI_MISMATCH",
        "GRAPHICAL_TENANT_INVALID",
        "GRAPHICAL_TICKET_ALREADY_CONSUMED",
        "GRAPHICAL_TICKET_EXPIRED",
        "GRAPHICAL_TICKET_INVALID",
        "GRAPHICAL_TICKET_SCOPE_MISMATCH",
        "GRAPHICAL_TTL_INVALID",
    }
)

STORED_GRAPHICAL_FAILURE_CODES: frozenset[str] = (
    GRAPHICAL_FAILURE_REASON_CODES
    | SESSION_PUBLIC_ERROR_CODES
    | JIT_GRANT_INACTIVE_CODES
    | PERSISTED_ERROR_CODES
)

GRAPHICAL_LOG_ALLOWLIST: frozenset[str] = STORED_GRAPHICAL_FAILURE_CODES

_CLASS_NAME = re.compile(r"[A-Z][A-Za-z0-9]{0,119}")
_FALLBACK = "GRAPHICAL_GATEWAY_FAILED"


def graphical_failure_reason(exc: BaseException) -> str:
    """把图形失败收成可写入 ``failure_reason`` 的码或类名。

    依次接受图形码、会话码和作业白名单。全大写口令、带前缀的伪造码、PEM、
    URL userinfo、DBAPI 参数和自定义 ``__str__`` 都不会原样返回。读取候选
    失败时回落到类名；类名不像异常类时返回 ``GRAPHICAL_GATEWAY_FAILED``。
    """

    return coerce_graphical_failure_reason(
        public_exception_code(exc, STORED_GRAPHICAL_FAILURE_CODES)
    )


def coerce_graphical_failure_reason(reason: object) -> str:
    """只保留白名单码或异常类名。其它文本改成 ``GRAPHICAL_GATEWAY_FAILED``。

    调用方已经拿不到异常对象时用这个函数。空串、超长文本和带符号的原文
    都不会写入 ``failure_reason``。
    """

    if isinstance(reason, str):
        text = reason.strip()
        if text in STORED_GRAPHICAL_FAILURE_CODES:
            return text
        if _CLASS_NAME.fullmatch(text) and any(character.islower() for character in text):
            return text
    return _FALLBACK


def is_allowlisted_failure_reason(reason: str) -> bool:
    """判断已经收口的值是不是白名单码，用来决定是否展示固定的「无法连接」。"""

    return reason in STORED_GRAPHICAL_FAILURE_CODES
