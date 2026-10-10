"""会话 ``failure_reason`` 和连接失败响应可以对外保存的精确错误码。

``JIT_GRANT_NOT_ACTIVE:<status>`` 只接受授权状态枚举的四个值，不是前缀匹配。
``JIT_GRANT_NOT_ACTIVE:SUP3RS3CRET`` 不会原样留下。
"""

from __future__ import annotations

from app.services.persisted_error_code import ERROR_CODE_MAX_LENGTH
from app.services.safe_exception import public_exception_code

_JIT_INACTIVE_PREFIX = "JIT_GRANT_NOT_ACTIVE:"
_JIT_INACTIVE_STATUSES = frozenset({"active", "used", "expired", "revoked"})

# 来源：sessions/service.py、workflows/service.py 的授权校验，以及 policy/decision.py
# 的拒绝码。连接器稳定码若已在作业白名单里，由 persisted_error_code 承接，不必抄进这里。
SESSION_PUBLIC_ERROR_CODES: frozenset[str] = frozenset(
    {
        "APPROVAL_CONSTRAINT_MISMATCH",
        "APPROVAL_EXPIRED",
        "APPROVAL_GRANT_REQUIRED",
        "APPROVAL_REQUIRED",
        "ASSET_PERMISSION_DENIED",
        "CONNECT_METHOD_ACL_REJECTED",
        "CONNECTION_TOKEN_ACCOUNT_MISMATCH",
        "CONNECTION_TOKEN_ACTION_MISMATCH",
        "CONNECTION_TOKEN_ASSET_MISMATCH",
        "CONNECTION_TOKEN_COLLISION",
        "CONNECTION_TOKEN_CONNECTOR_MISSING",
        "CONNECTION_TOKEN_EXPIRED",
        "CONNECTION_TOKEN_JIT_GRANT_MISMATCH",
        "CONNECTION_TOKEN_NOT_FOUND",
        "CONNECTION_TOKEN_PROTOCOL_MISMATCH",
        "CONNECTION_TOKEN_STORE_NOT_CONFIGURED",
        "CONNECTION_TOKEN_SUBJECT_MISMATCH",
        "CONNECTION_TOKEN_TENANT_MISMATCH",
        "CONNECTOR_NOT_TRUSTED",
        "CONNECTOR_PROTOCOL_UNSUPPORTED",
        "CONNECTOR_TARGET_UNRESOLVED",
        "ENDPOINT_ROUTE_UNAVAILABLE",
        "HOST_KEY_CHANGED",
        "HOST_KEY_REJECTED",
        "HOST_KEY_UNAPPROVED",
        "JIT_GRANT_ACCOUNT_MISMATCH",
        "JIT_GRANT_ACTION_MISMATCH",
        "JIT_GRANT_ASSET_MISMATCH",
        "JIT_GRANT_CLIENT_NOT_CONFIGURED",
        "JIT_GRANT_EXPIRED",
        "JIT_GRANT_NOT_FOUND",
        "JIT_GRANT_PROTOCOL_MISMATCH",
        "JIT_GRANT_RESERVATION_CONFLICT",
        "JIT_GRANT_SUBJECT_MISMATCH",
        "JIT_GRANT_USAGE_EXHAUSTED",
        "K8S_COMMAND_DENIED",
        "K8S_CONNECT_FAILED",
        "K8S_CONNECT_TIMEOUT",
        "K8S_CONTAINER_FORBIDDEN",
        "K8S_CREDENTIAL_MISSING",
        "K8S_EXEC_REJECTED",
        "K8S_HTTPS_CA_REQUIRED",
        "K8S_INSECURE_TRANSPORT",
        "K8S_NAMESPACE_FORBIDDEN",
        "K8S_NAMESPACE_MISSING",
        "K8S_NAMESPACE_OVERREACH",
        "K8S_POD_REQUIRED",
        "K8S_TARGET_INCOMPLETE",
        "K8S_TLS_CA_INVALID",
        "K8S_TLS_CA_MISSING",
        "K8S_TLS_HANDSHAKE_FAILED",
        "K8S_TOKEN_REQUEST_FAILED",
        "LOGIN_ACL_REJECTED",
        "LOGIN_ACL_REVIEW_REQUIRED",
        "LOGIN_ASSET_ACL_REJECTED",
        "LOGIN_ASSET_ACL_REVIEW_REQUIRED",
        "MFA_REQUIRED",
        "MISSING_ACTION",
        "NO_MATCHING_POLICY",
        "POLICY_CLIENT_NOT_CONFIGURED",
        "POLICY_DENY",
        "POLICY_EVALUATE_FAILED",
        "SESSION_NOT_CLOSABLE",
        "SESSION_NOT_FOUND",
        "SESSION_OWNER_MISMATCH",
        "SSH_HOST_KEY_REJECTED",
        "SSH_TRUSTED_HOST_KEY_MISSING",
        "TENANT_MISMATCH",
        "UNKNOWN_RESOURCE",
        "UNKNOWN_SUBJECT",
        "ZONE_GATEWAY_UNAVAILABLE",
    }
)

JIT_GRANT_INACTIVE_CODES: frozenset[str] = frozenset(
    f"{_JIT_INACTIVE_PREFIX}{status}" for status in _JIT_INACTIVE_STATUSES
)

# 日志里的 public_code 与落库值一致，含四个 JIT 状态。
SESSION_LOG_ALLOWLIST: frozenset[str] = SESSION_PUBLIC_ERROR_CODES | JIT_GRANT_INACTIVE_CODES


def session_public_error(exc: BaseException) -> str:
    """把会话失败收成可落库、可返回的错误码。

    白名单或作业错误码命中时返回该项。``JIT_GRANT_NOT_ACTIVE`` 只拼接四个授权状态。
    其它文本，包括全大写伪造码和自定义 ``__str__``，只留异常类名。读取失败时同样回落到类名。
    """

    named = public_exception_code(exc, SESSION_PUBLIC_ERROR_CODES)
    if named != type(exc).__name__[:ERROR_CODE_MAX_LENGTH]:
        return named
    jit = _exact_jit_inactive(_read_message(exc))
    if jit is not None:
        return jit
    return named


def _exact_jit_inactive(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith(_JIT_INACTIVE_PREFIX):
        return None
    status = text[len(_JIT_INACTIVE_PREFIX) :]
    if status in _JIT_INACTIVE_STATUSES:
        return text
    return None


def _read_message(exc: BaseException) -> object:
    try:
        if exc.args and isinstance(exc.args[0], str):
            return exc.args[0]
        return str(exc)
    except Exception:
        return None
