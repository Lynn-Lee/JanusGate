"""HTTP ``detail`` / ``message`` 和审计 reason 可以原样返回的固定文本。

与白名单完全一致时原样返回，控制台已经在用的句子不变。
密码策略句子只接受已知片段，以及「密码长度不能少于 N 位」（N 为 8–128）。
工作流迁移码只接受六个状态两两拼接。其余文本，包括自定义 ``__str__``，只留异常类名。

不修改 ``persisted_error_code.PERSISTED_ERROR_CODES``。作业错误码仍由
:func:`app.services.safe_exception.public_exception_code` 只读那份名单。
"""

from __future__ import annotations

import logging
import re

from app.models.workflow import WorkflowRequestStatus
from app.services.auth import DIRECTORY_MANAGED_MESSAGE
from app.services.auth_public_error import AUTH_PUBLIC_ERROR_CODES
from app.services.leak_passwords import LEAK_LIST_REJECT_MESSAGE
from app.services.password_history import REUSE_REJECT_MESSAGE
from app.services.persisted_error_code import ERROR_CODE_MAX_LENGTH
from app.services.safe_exception import log_redacted_exception, public_exception_code
from app.services.session_public_error import JIT_GRANT_INACTIVE_CODES, SESSION_PUBLIC_ERROR_CODES

_LENGTH = re.compile(r"^密码长度不能少于 ([1-9][0-9]{0,2}) 位$")
_POLICY_FRAGMENTS = frozenset(
    {
        "必须包含至少 1 个大写字母",
        "必须包含至少 1 个小写字母",
        "必须包含至少 1 个数字",
        "必须包含至少 1 个特殊字符",
    }
)

# 2FA 与改密现在就返回给控制台的句子。长度句由 _password_policy_message 单独收。
ACCOUNT_PUBLIC_ERROR_CODES: frozenset[str] = frozenset(
    {
        DIRECTORY_MANAGED_MESSAGE,
        LEAK_LIST_REJECT_MESSAGE,
        REUSE_REJECT_MESSAGE,
        "TOTP 验证码错误",
        "当前密码错误",
        "当前账号未设置本地密码",
        "用户不存在",
        *_POLICY_FRAGMENTS,
    }
)

WORKFLOW_PUBLIC_ERROR_CODES: frozenset[str] = frozenset(
    {
        "APPROVAL_LEVEL_REQUIRES_USERS",
        "APPROVAL_LEVEL_TOO_MANY_USERS",
        "Approval policy not found",
        "COMMAND_REVIEW_ADMIN_REQUIRED",
        "COMMAND_REVIEW_APPROVER_MISMATCH",
        "DECISION_REASON_REQUIRED",
        "INVALID_GRANT_TTL",
        "JIT grant not found",
        "JIT_GRANT_ACCOUNT_MISMATCH",
        "JIT_GRANT_ACTION_MISMATCH",
        "JIT_GRANT_ASSET_MISMATCH",
        "JIT_GRANT_EXPIRED",
        "JIT_GRANT_NOT_FOUND",
        "JIT_GRANT_PROTOCOL_MISMATCH",
        "JIT_GRANT_RESERVATION_CONFLICT",
        "JIT_GRANT_SUBJECT_MISMATCH",
        "JIT_GRANT_USAGE_EXHAUSTED",
        "LOGIN_REVIEW_ADMIN_REQUIRED",
        "LOGIN_REVIEW_APPROVER_MISMATCH",
        "Only active JIT grants can be marked used",
        "Only active or used JIT grants can transition",
        "Only draft workflow requests can be submitted",
        "Only pending workflow requests can be approved",
        "SELF_APPROVAL_NOT_ALLOWED",
        "TICKET_FLOW_IN_PROGRESS",
        "TICKET_FLOW_LEVELS_INVALID",
        "TICKET_FLOW_NOT_FOUND",
        "TICKET_FLOW_TYPE_INVALID",
        "TICKET_STEP_APPROVER_MISMATCH",
        "TICKET_STEP_NOT_PENDING",
        "WORKFLOW_APPROVE_NOT_ALLOWED",
        "WORKFLOW_REQUESTER_MISMATCH",
        "WORKFLOW_REQUEST_NOT_FOUND",
        "WORKFLOW_REVOKE_NOT_ALLOWED",
        "Workflow request not found",
    }
)

_WORKFLOW_STATUSES = tuple(status.value for status in WorkflowRequestStatus)
WORKFLOW_TRANSITION_CODES: frozenset[str] = frozenset(
    f"INVALID_WORKFLOW_TRANSITION:{left}->{right}"
    for left in _WORKFLOW_STATUSES
    for right in _WORKFLOW_STATUSES
)

RBAC_PUBLIC_ERROR_CODES: frozenset[str] = frozenset(
    {
        "ORGANIZATION_ID_NOT_ALLOWED",
        "ORGANIZATION_ID_REQUIRED",
        "SCOPE_TYPE_INVALID",
    }
)

GOVERNANCE_PUBLIC_ERROR_CODES: frozenset[str] = frozenset(
    {
        "LEAK_PASSWORD_HASH_INVALID",
        "PREFERENCE_KEY_NOT_ALLOWED",
        "SETTING_KEY_NOT_ALLOWED",
        "SETTING_VALUE_INVALID",
        "SETTING_VALUE_OUT_OF_RANGE",
    }
)

ASSET_PUBLIC_ERROR_CODES: frozenset[str] = frozenset(
    {
        "ASSET_TYPE_INVALID",
        "PLATFORM_ASSET_TYPE_MISMATCH",
        "PLATFORM_DISABLED",
        "PLATFORM_NOT_FOUND",
        "PLATFORM_PROTOCOL_NOT_ALLOWED",
        "PROTOCOL_ASSET_TYPE_MISMATCH",
    }
)

RADIUS_PUBLIC_ERROR_CODES: frozenset[str] = frozenset(
    {
        "RADIUS_HOST_INVALID",
        "RADIUS_NAS_INVALID",
    }
)

PASSKEY_PUBLIC_ERROR_CODES: frozenset[str] = frozenset(
    {
        "PASSKEY_AUTHENTICATOR_DATA_INVALID",
        "PASSKEY_CHALLENGE_INVALID",
        "PASSKEY_CREDENTIAL_UNKNOWN",
        "PASSKEY_KEY_UNSUPPORTED",
        "PASSKEY_ORIGIN_INVALID",
        "PASSKEY_ORIGIN_UNCONFIGURED",
        "PASSKEY_PAYLOAD_INVALID",
        "PASSKEY_RP_ID_INVALID",
        "PASSKEY_SIGN_COUNT_REGRESSED",
        "PASSKEY_SIGNATURE_INVALID",
        "PASSKEY_STEP_UP_INVALID",
        "PASSKEY_TYPE_INVALID",
        "PASSKEY_USER_PRESENCE_REQUIRED",
    }
)

SSH_CERTIFICATE_PUBLIC_ERROR_CODES: frozenset[str] = frozenset(
    {
        "ACCOUNT_NOT_FOUND",
        "ASSET_NOT_FOUND",
        "ASSET_SSH_CA_NOT_TRUSTED",
        "SSH_CA_NOT_FOUND",
        "SSH_CA_PRIVATE_KEY_UNAVAILABLE",
        "SSH_CA_PRIVATE_KEY_UNSUPPORTED",
        "SSH_PUBLIC_KEY_INVALID",
        "SSH_PUBLIC_KEY_UNSUPPORTED",
    }
)

COMMAND_SEARCH_PUBLIC_ERROR_CODES: frozenset[str] = frozenset(
    {
        "COMMAND_SEARCH_BACKEND_INVALID_RESPONSE",
        "COMMAND_SEARCH_BACKEND_UNAVAILABLE",
        "COMMAND_SEARCH_INVALID_QUERY",
        "COMMAND_SEARCH_SCOPE_MISMATCH",
    }
)

# 作业中心创建、变量和入队把这些码当作未捕获 ValueError 交给全局处理器。
# 它们本来就是 HTTP detail，列入白名单后正文保持原码。不写入 persisted 名单。
JOB_CENTER_PUBLIC_ERROR_CODES: frozenset[str] = frozenset(
    {
        "ADHOC_ARGS_NOT_ALLOWED",
        "ADHOC_ARGS_REQUIRED",
        "ADHOC_ARGS_TOO_LONG",
        "ADHOC_MODULE_NOT_ALLOWED",
        "ANSIBLE_PLAYBOOK_NOT_ALLOWED",
        "AUTOMATION_JOB_PAYLOAD_CONTAINS_SECRET",
        "JOB_INTERVAL_INVALID",
        "JOB_KIND_INVALID",
        "JOB_PLAYBOOK_CONTENT_TOO_LARGE",
        "JOB_PLAYBOOK_NOT_FOUND",
        "JOB_PLAYBOOK_REQUIRED",
        "JOB_TARGETS_INVALID",
        "JOB_TARGETS_REQUIRED",
        "JOB_VARIABLE_INVALID",
        "JOB_VARIABLE_NAME_INVALID",
        "JOB_VARIABLE_NOT_FOUND",
        "RUNAS_ACCOUNT_NOT_FOUND",
        "UNSUPPORTED_AUTOMATION_JOB_TYPE",
    }
)

CLIENT_PUBLIC_ERROR_CODES: frozenset[str] = (
    AUTH_PUBLIC_ERROR_CODES
    | ACCOUNT_PUBLIC_ERROR_CODES
    | WORKFLOW_PUBLIC_ERROR_CODES
    | WORKFLOW_TRANSITION_CODES
    | JIT_GRANT_INACTIVE_CODES
    | RBAC_PUBLIC_ERROR_CODES
    | GOVERNANCE_PUBLIC_ERROR_CODES
    | ASSET_PUBLIC_ERROR_CODES
    | RADIUS_PUBLIC_ERROR_CODES
    | PASSKEY_PUBLIC_ERROR_CODES
    | SSH_CERTIFICATE_PUBLIC_ERROR_CODES
    | COMMAND_SEARCH_PUBLIC_ERROR_CODES
    | JOB_CENTER_PUBLIC_ERROR_CODES
    | SESSION_PUBLIC_ERROR_CODES
)


def logged_client_error(logger: logging.Logger, message: str, exc: BaseException) -> str:
    """先写脱敏日志，再返回可以放进响应或审计 reason 的文本。"""

    log_redacted_exception(logger, message, exc, allowlist=CLIENT_PUBLIC_ERROR_CODES)
    return client_public_error(exc)


def client_public_error(exc: BaseException) -> str:
    """把会进入响应或审计 reason 的异常收成固定文本或类名。"""

    named = public_exception_code(exc, CLIENT_PUBLIC_ERROR_CODES)
    if named != type(exc).__name__[:ERROR_CODE_MAX_LENGTH]:
        return named
    composed = _password_policy_message(_read_message(exc))
    if composed is not None:
        return composed
    return named


def _password_policy_message(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    parts = text.split("; ")
    if not parts or any(part == "" for part in parts):
        return None
    for part in parts:
        if part in _POLICY_FRAGMENTS or part in ACCOUNT_PUBLIC_ERROR_CODES:
            continue
        match = _LENGTH.fullmatch(part)
        if match is None:
            return None
        length = int(match.group(1))
        if length < 8 or length > 128:
            return None
    return text


def _read_message(exc: BaseException) -> object:
    try:
        if exc.args and isinstance(exc.args[0], str):
            return exc.args[0]
        return str(exc)
    except Exception:
        return None
