"""OpenTelemetry 追踪接线（E-2c，基线 Q-06/§4 第 8 项）。

默认关闭：`OTEL_EXPORTER_OTLP_ENDPOINT` 为空时不创建 exporter/provider、
不挂中间件、不外发。启用后经 OTLP HTTP exporter 异步批处理导出；导出失败
只影响遥测本身，不影响业务请求。span 属性只保留低敏字段（路由模板/方法/
状态码等）；查询串、用户输入、请求/响应头与异常事件在 span 结束前
（`_on_ending`，此时 span 仍可写）统一脱敏——请求属性与响应头/异常事件
分别在不同阶段写入，单一结束前钩子才能全覆盖。
"""

from __future__ import annotations

from fastapi import FastAPI
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import (
    Event,
    ReadableSpan,
    Span,
    SpanProcessor,
    TracerProvider,
)
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.sdk.util import BoundedList

from app.core.config import Settings

# 健康探针与指标端点不产生 span（regex search 语义，/health 同时覆盖 /health/ready）。
EXCLUDED_URLS = "/health,/health/ready,/metrics"

# 可能携带查询串的属性：去掉 "?" 及其后内容，只留路径/基础 URL。
_QUERY_BEARING_ATTRIBUTES = ("http.url", "http.target", "url.full")
# 查询串与用户输入类属性：出现即整体脱敏（默认 semconv 不产生 url.query，
# 这里对新旧 semconv 都做防御；User-Agent 可携带用户输入，不采集）。
_REDACTED_ATTRIBUTES = ("url.query", "http.user_agent", "user_agent.original")
# 请求/响应头属性默认不采集；若被外部配置打开，统一脱敏兜底。响应头在响应
# 阶段写入（晚于请求阶段），必须在结束前脱敏，否则 set-cookie 等会原样导出。
_HEADER_ATTRIBUTE_PREFIXES = ("http.request.header.", "http.response.header.")

_REDACTED = "[REDACTED]"


class LowSensitivitySpanProcessor(SpanProcessor):
    """span 结束前（_on_ending，span 仍可写）统一脱敏，只留低敏字段。

    http.route（路由模板）与 http.status_code 本身不含用户输入，不改写。
    异常事件只保留 exception.type（异常类名），丢弃 message/stacktrace，
    与应用「错误只记异常类名」口径一致，避免异常文本里的秘密被导出。
    """

    def _on_ending(self, span: Span) -> None:
        attributes = span.attributes or {}
        for key in list(attributes):
            value = attributes[key]
            if key in _QUERY_BEARING_ATTRIBUTES:
                if isinstance(value, str) and "?" in value:
                    span.set_attribute(key, value.split("?", 1)[0])
            elif key in _REDACTED_ATTRIBUTES or key.startswith(_HEADER_ATTRIBUTE_PREFIXES):
                span.set_attribute(key, _REDACTED)
        self._redact_exception_events(span)

    @staticmethod
    def _redact_exception_events(span: Span) -> None:
        # SDK 无公开事件改写 API；_on_ending 阶段 span 仍可写，重建事件列表。
        events = span._events
        redacted: list[Event] = []
        changed = False
        for event in events:
            if event.name == "exception":
                exc_type = (event.attributes or {}).get("exception.type")
                keep = {"exception.type": exc_type} if exc_type is not None else {}
                redacted.append(Event("exception", keep, event.timestamp))
                changed = True
            else:
                redacted.append(event)
        if changed:
            span._events = BoundedList.from_seq(span._limits.max_events, redacted)

    def on_start(self, span: Span, parent_context: object | None = None) -> None:
        return None

    def on_end(self, span: ReadableSpan) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


def build_tracer_provider(
    *,
    service_name: str,
    environment: str,
    sampler_ratio: float,
    span_exporter: SpanExporter,
) -> TracerProvider:
    """构造 provider（可注入 exporter，测试用 InMemorySpanExporter）。

    不注册为全局 tracer provider：context 传播与日志 trace 关联不依赖全局
    注册，避免污染同进程其它组件。BatchSpanProcessor 异步批处理导出。
    """

    resource = Resource.create(
        {"service.name": service_name, "deployment.environment": environment}
    )
    provider = TracerProvider(
        resource=resource,
        sampler=ParentBased(TraceIdRatioBased(sampler_ratio)),
    )
    provider.add_span_processor(LowSensitivitySpanProcessor())
    provider.add_span_processor(BatchSpanProcessor(span_exporter))
    return provider


def instrument_app(app: FastAPI, provider: TracerProvider) -> None:
    """给 FastAPI 应用挂 OTel ASGI 中间件（必须在应用启动前调用）。

    排除健康探针与 /metrics；不产生 receive/send 内部 span；不采集任何
    请求/响应头（capture 列表保持默认关闭）；属性经结束前处理器脱敏。
    """

    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=provider,
        excluded_urls=EXCLUDED_URLS,
        exclude_spans=["receive", "send"],
    )


def configure_tracing(app: FastAPI, settings: Settings) -> TracerProvider | None:
    """按配置启用追踪；endpoint 为空时返回 None，不创建任何 exporter/provider。

    endpoint 是 collector 基地址（如 http://otel-collector:4318），导出路径
    固定追加 /v1/traces。返回的 provider 由调用方在停机时 shutdown（flush）。
    """

    endpoint = settings.OTEL_EXPORTER_OTLP_ENDPOINT.strip()
    if not endpoint:
        return None
    exporter = OTLPSpanExporter(
        endpoint=endpoint.rstrip("/") + "/v1/traces",
        timeout=settings.OTEL_TRACES_EXPORT_TIMEOUT_SECONDS,
    )
    provider = build_tracer_provider(
        service_name=settings.OTEL_SERVICE_NAME,
        environment=settings.APP_ENV,
        sampler_ratio=settings.OTEL_TRACES_SAMPLER_RATIO,
        span_exporter=exporter,
    )
    instrument_app(app, provider)
    return provider
