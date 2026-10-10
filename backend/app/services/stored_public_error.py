"""落库和 API 错误字段共用的收口。

原文只经过 :func:`app.services.safe_exception.log_redacted_exception` 进入日志。
返回值只可能是白名单中的精确错误码，或截断到 120 的异常类名。
"""

from __future__ import annotations

import logging

from app.services.safe_exception import log_redacted_exception, public_exception_code


def stored_public_error(
    exc: BaseException,
    *,
    allowlist: frozenset[str],
    logger: logging.Logger,
    message: str,
) -> str:
    """把异常收成可落库或可返回的错误码，并写一条脱敏日志。

    读不到 ``code`` 或 ``str(exc)`` 时跳过该候选，仍回落到类名。脱敏失败时
    日志摘要为 ``-``，不把原文写进日志，也不把原文返回给调用方。
    """

    log_redacted_exception(logger, message, exc, allowlist=allowlist)
    return public_exception_code(exc, allowlist)
