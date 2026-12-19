"""结构化日志配置（E-2c，基线 Q-06/§4 第 8 项）。

app 与 worker 启动时配置根日志：`LOG_FORMAT=text`（默认，人类可读）或 `json`
（每行一个 JSON 对象，固定字段）。配置幂等：重复调用只更新既有 handler 的
formatter/level，不重复挂 handler，也不移除 pytest caplog 等既有 handler。
JSON 行只格式化调用方已经写入的日志内容；本模块不采集请求体、查询串、
Authorization/Cookie 等敏感头。存在活跃 OTel span 时带出 trace_id/span_id。
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from opentelemetry import trace

# 标记本模块安装的 handler，重复配置时复用而不是叠加。
_HANDLER_FLAG = "_janusgate_log_handler"

_TEXT_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"

# uvicorn 自带 handler 且 propagate=False，会绕过根日志。接入根日志后
# LOG_FORMAT=json 才能覆盖访问/启动日志（否则含凭据查询串原样落 stdout）。
_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


class _AccessLogQueryStripFilter(logging.Filter):
    """剥离 uvicorn.access 请求行里的查询串。

    uvicorn.access 以 args=(client, method, full_path, http_version, status)
    记录，full_path（args[2]）含查询串；凭据可能经 ?token=/share_token=/ticket=
    传入，必须在格式化前剥离，避免落 stdout/采集链路。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if (
            record.name == "uvicorn.access"
            and isinstance(record.args, tuple)
            and len(record.args) >= 3
        ):
            path = record.args[2]
            if isinstance(path, str) and "?" in path:
                args = list(record.args)
                args[2] = path.split("?", 1)[0]
                record.args = tuple(args)
        return True


class JsonLogFormatter(logging.Formatter):
    """固定字段的 JSON 行 formatter。

    timestamp 为 UTC ISO-8601（毫秒，Z 后缀）；trace_id/span_id 只在当前
    OTel context 存在有效 span 时输出，与导出 span 的十六进制表示一致。
    """

    def __init__(self, *, service: str, environment: str) -> None:
        super().__init__()
        self._service = service
        self._environment = environment

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "service": self._service,
            "environment": self._environment,
        }
        span_context = trace.get_current_span().get_span_context()
        if span_context.is_valid:
            payload["trace_id"] = format(span_context.trace_id, "032x")
            payload["span_id"] = format(span_context.span_id, "016x")
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(
    *,
    log_format: str,
    log_level: str,
    service: str,
    environment: str,
) -> None:
    """配置根日志（幂等）。text 保持人类可读输出；json 输出固定字段 JSON 行。

    只管理带本模块标记的 handler：重复调用更新 formatter 与级别，不重复
    添加；不触碰其它 handler（pytest caplog 等）。uvicorn 三个 logger 接入
    根日志（清自带 handler、propagate=True），访问日志查询串经 filter 剥离。
    """

    root = logging.getLogger()
    handler = next(
        (h for h in root.handlers if getattr(h, _HANDLER_FLAG, False)),
        None,
    )
    if handler is None:
        handler = logging.StreamHandler(sys.stdout)
        setattr(handler, _HANDLER_FLAG, True)
        root.addHandler(handler)
    if log_format == "json":
        handler.setFormatter(JsonLogFormatter(service=service, environment=environment))
    else:
        handler.setFormatter(logging.Formatter(_TEXT_FORMAT))
    level = log_level.upper()
    handler.setLevel(level)
    root.setLevel(level)
    # 访问日志查询串剥离 filter（幂等：先移除同类再加一个）。
    handler.filters = [f for f in handler.filters if not isinstance(f, _AccessLogQueryStripFilter)]
    handler.addFilter(_AccessLogQueryStripFilter())
    # uvicorn 接入根日志：清自带 handler、propagate=True，使访问/启动日志
    # 走本模块 formatter（json 时 JSON 输出）。hasHandlers() 经根 handler 为真，
    # 访问日志保持启用（不丢可运维性），查询串由上面的 filter 剥离。
    for name in _UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
        uvicorn_logger.setLevel(level)
    # httpx 的 INFO 请求日志带完整出站 URL（可能含查询串）。根日志接通前这些
    # INFO 本就不落盘（无 root handler，lastResort 只放行 WARNING+）；压到
    # WARNING 保持既有有效语义，避免出站查询串经第三方日志泄漏。
    logging.getLogger("httpx").setLevel(logging.WARNING)
