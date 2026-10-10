"""连接器对外 detail 只保留异常类名。

``SshChannelError`` / ``K8sChannelError`` 的字符串是 ``code: detail``。
detail 如果直接用 ``str(exc)``，一旦上层把异常字符串放进响应或审计，原文就出去了。
这里先把原文送进脱敏日志，detail 只留下类名。固定提示语不走这个函数。
"""

from __future__ import annotations

import logging

from app.services.persisted_error_code import ERROR_CODE_MAX_LENGTH
from app.services.safe_exception import log_redacted_exception


def connector_failure_detail(logger: logging.Logger, message: str, exc: BaseException) -> str:
    """记录脱敏后的底层异常，并返回可放进通道 detail 的类名。"""

    log_redacted_exception(logger, message, exc)
    return type(exc).__name__[:ERROR_CODE_MAX_LENGTH]
