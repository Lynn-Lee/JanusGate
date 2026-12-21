"""异常对外文本与脱敏日志。

落库、审计 metadata 和 HTTP ``detail`` 只使用白名单错误码或异常类名。
原文只经过 :func:`log_redacted_exception` 进入服务端日志，并先去掉口令、PEM、
token、SAML/OIDC 断言、URL userinfo 和 DBAPI ``[parameters: ...]``。

失败时：读不到 ``code`` 或 ``str(exc)`` 就跳过该候选；脱敏失败则摘要记为 ``-``，
不把原文写进日志。
"""

from __future__ import annotations

import logging
import re

from app.services.persisted_error_code import ERROR_CODE_MAX_LENGTH, persisted_error_code

_PEM = re.compile(
    r"-----BEGIN [A-Z0-9 ]{1,48}-----.*?-----END [A-Z0-9 ]{1,48}-----",
    re.DOTALL,
)
_PEM_REST = re.compile(r"-----BEGIN [A-Z0-9 ]{1,48}-----.*", re.DOTALL)
_ASSERTION = re.compile(
    r"<(?:[\w.-]+:)?(?:Assertion|Response|AuthnRequest|EncryptedAssertion)\b[^>]*>"
    r".*?</(?:[\w.-]+:)?(?:Assertion|Response|AuthnRequest|EncryptedAssertion)>",
    re.DOTALL | re.IGNORECASE,
)
_PARAMETERS = re.compile(r"\[parameters:.*", re.DOTALL | re.IGNORECASE)
_BEARER = re.compile(r"(?i)\bBearer\s+\S+")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_ASSIGNMENT = re.compile(
    r"(?i)\b(password|passwd|secret|token|client_secret|private_key|assertion|"
    r"samlresponse|id_token|refresh_token|access_token|authorization)\b\s*[=:]\s*\S+"
)
_QUERY_SECRET = re.compile(
    r"(?i)([?&](?:code|access_token|id_token|refresh_token|client_secret|samlresponse|ticket)=)[^&\s]+"
)
# https://user:secret@host/path 里的 userinfo。只改写「用户:口令@」，普通 URL 保持不变。
_URL_USERINFO = re.compile(r"(?i)([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@")
_FORGED_CODE = re.compile(r"\b[A-Z][A-Z0-9_]{7,}\b")
_SUMMARY_LIMIT = 180


def redact_sensitive_text(text: str) -> str:
    """去掉日志里不能出现的口令、PEM、token、断言、URL userinfo 和数据库参数。

    没有敏感片段时原文保持不变，调用方用这个差别决定要不要写入摘要。
    """

    cleaned = _PEM.sub("[redacted-pem]", text)
    cleaned = _PEM_REST.sub("[redacted-pem]", cleaned)
    cleaned = _ASSERTION.sub("[redacted-assertion]", cleaned)
    cleaned = _PARAMETERS.sub("[redacted-parameters]", cleaned)
    cleaned = _BEARER.sub("Bearer [redacted]", cleaned)
    cleaned = _JWT.sub("[redacted-token]", cleaned)
    cleaned = _ASSIGNMENT.sub(r"\1=[redacted]", cleaned)
    # Avoid retrying the scheme pattern at every character of a long unbroken job log.
    if "://" in cleaned and "@" in cleaned:
        cleaned = _URL_USERINFO.sub(r"\1[redacted-userinfo]@", cleaned)
    return _QUERY_SECRET.sub(r"\1[redacted]", cleaned)


def public_exception_code(exc: BaseException, allowlist: frozenset[str]) -> str:
    """返回白名单里的精确错误码，否则只返回异常类名。

    依次查看 ``code``、作业错误码白名单（不修改那份名单）、``args[0]`` 和
    ``str(exc)``。去首尾空白后必须与某一项完全相同。全大写伪造码、带前缀的伪造码
    和自定义 ``__str__`` 都变成类名，并截断到 120。读取候选失败时跳过，仍回落到类名。
    """

    named = _allowlisted(_read_attr(exc, "code"), allowlist)
    if named is not None:
        return named
    if isinstance(exc, Exception):
        persisted = persisted_error_code(exc)
        if persisted != type(exc).__name__[:ERROR_CODE_MAX_LENGTH]:
            return persisted
    for candidate in (_first_arg(exc), _safe_str(exc)):
        named = _allowlisted(candidate, allowlist)
        if named is not None:
            return named
    return type(exc).__name__[:ERROR_CODE_MAX_LENGTH]


def log_redacted_exception(
    logger: logging.Logger,
    message: str,
    exc: BaseException,
    *,
    allowlist: frozenset[str] | None = None,
) -> None:
    """记录异常类名、对外错误码和已脱敏摘要。

    不用 ``logger.exception``，也不附 traceback，因此 DBAPIError 的
    ``[parameters: ...]`` 不会整段打出。摘要只在脱敏确实改写了原文时保留；
    没被改写、又不是白名单码的自由文本（例如自定义 ``__str__`` 里的裸口令）不写日志。
    混在已脱敏文本里的全大写伪造码，不在白名单中时改成 ``[redacted-code]``。
    脱敏失败时摘要为 ``-``，不回退到原文。
    """

    codes = allowlist or frozenset()
    public = public_exception_code(exc, codes)
    logger.error(
        "%s exception=%s public_code=%s summary=%s",
        message,
        type(exc).__name__,
        public,
        _summary(exc, codes),
    )


def _summary(exc: BaseException, allowlist: frozenset[str]) -> str:
    raw = _safe_str(exc)
    if not raw:
        return "-"
    try:
        cleaned = redact_sensitive_text(raw)
        cleaned = _FORGED_CODE.sub(
            lambda match: _keep_or_redact(match.group(0), allowlist), cleaned
        )
    except Exception:
        return "-"
    if cleaned == raw:
        return "-"
    return cleaned[:_SUMMARY_LIMIT]


def _keep_or_redact(token: str, allowlist: frozenset[str]) -> str:
    if token in allowlist:
        return token
    return "[redacted-code]"


def _allowlisted(value: object, allowlist: frozenset[str]) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text in allowlist:
        return text
    return None


def _read_attr(exc: BaseException, name: str) -> object:
    try:
        return getattr(exc, name, None)
    except Exception:
        return None


def _first_arg(exc: BaseException) -> object:
    try:
        if exc.args:
            return exc.args[0]
    except Exception:
        return None
    return None


def _safe_str(exc: BaseException) -> str | None:
    try:
        text = str(exc)
    except Exception:
        return None
    if not isinstance(text, str):
        return None
    return text
