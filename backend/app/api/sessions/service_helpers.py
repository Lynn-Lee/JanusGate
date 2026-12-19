"""Session Gateway 共享辅助：脱敏失败码、时间比较与令牌 TTL（E-4a 拆分）。"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from app.services.safe_exception import log_redacted_exception
from app.services.session_public_error import SESSION_LOG_ALLOWLIST, session_public_error

# E-2c 结构化日志的 logger 字段必须保持拆分前的模块名，不能随文件搬迁漂移。
logger = logging.getLogger("app.api.sessions.service")


def _public_session_failure(exc: BaseException, message: str) -> str:
    """落库和审计只用白名单码或类名，原文进脱敏日志。

    调用方仍然把原始异常抛回去，测试和上层分流继续看原来的 ``str(exc)``。
    读不到异常文本时回落到类名，不把读取失败再抛出去。
    """

    log_redacted_exception(logger, message, exc, allowlist=SESSION_LOG_ALLOWLIST)
    return session_public_error(exc)


def _connection_token_ttl() -> timedelta:
    return timedelta(minutes=5)


def _comparable_datetime(value: datetime, reference: datetime) -> datetime:
    if value.tzinfo is None and reference.tzinfo is not None:
        return value.replace(tzinfo=reference.tzinfo)
    return value


def _enum_value(value: Any) -> str:
    return str(getattr(value, "value", value))
