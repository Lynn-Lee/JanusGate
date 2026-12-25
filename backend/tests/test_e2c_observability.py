"""E-2c（基线 Q-06/§4 第 8 项）：结构化日志 + OpenTelemetry 追踪回归。

覆盖：默认关闭（endpoint 空不建 exporter/不外发）、JSON 日志固定字段与
trace 关联、text 兼容、配置启动校验（不回显敏感值）、span 属性脱敏、
健康/指标排除、导出失败不影响请求、优雅关闭 flush、worker 日志接线。
全部确定性，不依赖真实 collector/DB/Redis。
"""

from __future__ import annotations

import io
import json
import logging
import sys
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import ValidationError

from app.core.config import Settings
from app.observability.logging import JsonLogFormatter, configure_logging
from app.observability.tracing import (
    build_tracer_provider,
    configure_tracing,
    instrument_app,
)

_PROD_COMPLIANCE: dict[str, Any] = {
    "COMPLIANCE_REPORT_SIGNER_PROVIDER": "aws-kms",
    "COMPLIANCE_REPORT_AWS_KMS_KEY_ID": "alias/janusgate-compliance-mac",
    "COMPLIANCE_REPORT_AWS_KMS_REGION": "ap-southeast-1",
    "COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER": "external-http",
    "COMPLIANCE_REPORT_WORM_ARCHIVE_URL": "https://worm.example.internal/archive",
    "COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN": "prod-worm-archive-token-do-not-echo",
}


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "SECRET_KEY": "s" * 48,
        "VAULT_LOCAL_KMS_MASTER_KEY": "a" * 43 + "=",
        "AUDIT_CHAIN_HMAC_SECRET": "a" * 48,
        "FIELD_ENCRYPTION_KEYS": "alpha=" + "0123456789abcdef" * 4,
        "_env_file": None,
    }
    base.update(overrides)
    return Settings(**base)


def _production(**overrides: Any) -> Settings:
    return _settings(APP_ENV="production", **{**_PROD_COMPLIANCE, **overrides})


def _record(message: str = "hello", level: int = logging.INFO) -> logging.LogRecord:
    return logging.LogRecord("e2c.test", level, __file__, 1, message, None, None)


@pytest.fixture(autouse=True)
def _restore_root_logging() -> Any:
    root = logging.getLogger()
    handlers = list(root.handlers)
    level = root.level
    httpx_level = logging.getLogger("httpx").level
    uvicorn_state = {
        name: (
            list(logging.getLogger(name).handlers),
            logging.getLogger(name).propagate,
            logging.getLogger(name).level,
        )
        for name in ("uvicorn", "uvicorn.error", "uvicorn.access")
    }
    yield
    root.handlers[:] = handlers
    root.setLevel(level)
    logging.getLogger("httpx").setLevel(httpx_level)
    for name, (h, p, lv) in uvicorn_state.items():
        lg = logging.getLogger(name)
        lg.handlers[:] = h
        lg.propagate = p
        lg.setLevel(lv)


def _instrumented_app(exporter: InMemorySpanExporter) -> FastAPI:
    provider = build_tracer_provider(
        service_name="janusgate",
        environment="development",
        sampler_ratio=1.0,
        span_exporter=exporter,
    )
    app = FastAPI()

    @app.get("/items/{item_id}")
    def read_item(item_id: int) -> dict[str, int]:
        return {"item_id": item_id}

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    def health_ready() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/metrics")
    def metrics() -> dict[str, str]:
        return {"status": "ok"}

    instrument_app(app, provider)
    app.state.tracer_provider = provider
    return app


# ── JSON 日志 ──


def test_json_formatter_fixed_fields() -> None:
    formatter = JsonLogFormatter(service="janusgate-backend", environment="development")
    payload = json.loads(formatter.format(_record("固定字段")))
    assert payload["level"] == "INFO"
    assert payload["logger"] == "e2c.test"
    assert payload["message"] == "固定字段"
    assert payload["service"] == "janusgate-backend"
    assert payload["environment"] == "development"
    assert payload["timestamp"].endswith("Z")
    assert "T" in payload["timestamp"]
    assert "trace_id" not in payload and "span_id" not in payload


def test_json_formatter_trace_correlation() -> None:
    exporter = InMemorySpanExporter()
    provider = build_tracer_provider(
        service_name="janusgate",
        environment="development",
        sampler_ratio=1.0,
        span_exporter=exporter,
    )
    tracer = provider.get_tracer("e2c")
    formatter = JsonLogFormatter(service="janusgate-backend", environment="development")
    with tracer.start_as_current_span("unit"):
        payload = json.loads(formatter.format(_record()))
        context = trace.get_current_span().get_span_context()
        assert payload["trace_id"] == format(context.trace_id, "032x")
        assert payload["span_id"] == format(context.span_id, "016x")
    provider.shutdown()
    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    assert payload["trace_id"] == format(spans[0].context.trace_id, "032x")


def test_json_formatter_exception_field() -> None:
    formatter = JsonLogFormatter(service="janusgate-worker", environment="production")
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        record = logging.LogRecord(
            "e2c.test", logging.ERROR, __file__, 1, "failed", None, sys.exc_info()
        )
    payload = json.loads(formatter.format(record))
    assert "RuntimeError: boom" in payload["exception"]
    assert payload["service"] == "janusgate-worker"


def _janusgate_handlers() -> list[logging.Handler]:
    from app.observability.logging import _HANDLER_FLAG

    return [h for h in logging.getLogger().handlers if getattr(h, _HANDLER_FLAG, False)]


def test_configure_logging_idempotent_single_handler() -> None:
    # 顺序无关：全量中先前用例（TestClient lifespan）可能已挂过 janusgate handler。
    # 断言幂等——恰好一个标记 handler，且重复调用不再新增 handler。
    configure_logging(
        log_format="json", log_level="INFO", service="janusgate-backend", environment="development"
    )
    after_first = len(logging.getLogger().handlers)
    configure_logging(
        log_format="json", log_level="INFO", service="janusgate-backend", environment="development"
    )
    assert len(_janusgate_handlers()) == 1
    assert len(logging.getLogger().handlers) == after_first


def test_configure_logging_switches_format_and_level() -> None:
    configure_logging(
        log_format="json",
        log_level="WARNING",
        service="janusgate-backend",
        environment="development",
    )
    handler = _janusgate_handlers()[0]
    assert isinstance(handler.formatter, JsonLogFormatter)
    assert logging.getLogger().level == logging.WARNING
    configure_logging(
        log_format="text", log_level="DEBUG", service="janusgate-worker", environment="development"
    )
    assert len(_janusgate_handlers()) == 1
    handler = _janusgate_handlers()[0]
    assert not isinstance(handler.formatter, JsonLogFormatter)
    assert logging.getLogger().level == logging.DEBUG


def test_text_mode_output_is_not_json() -> None:
    configure_logging(
        log_format="text", log_level="INFO", service="janusgate-backend", environment="development"
    )
    handler = _janusgate_handlers()[0]
    line = handler.format(_record("text 兼容"))
    assert not line.startswith("{")
    assert "text 兼容" in line and "INFO" in line


def test_configure_logging_preserves_caplog(caplog: pytest.LogCaptureFixture) -> None:
    configure_logging(
        log_format="json", log_level="INFO", service="janusgate-backend", environment="development"
    )
    with caplog.at_level(logging.INFO, logger="e2c.caplog"):
        logging.getLogger("e2c.caplog").info("caplog 仍可用")
    assert "caplog 仍可用" in caplog.text
    # 既有 handler（含 pytest 捕获）未被移除。
    assert caplog.handler in logging.getLogger().handlers


def test_httpx_info_request_logs_suppressed() -> None:
    # httpx INFO 请求日志带完整出站 URL（可能含查询串）；接通根日志后仍只放行
    # WARNING+，保持接通前的有效语义，避免出站查询串经第三方日志泄漏。
    configure_logging(
        log_format="json", log_level="DEBUG", service="janusgate-backend", environment="development"
    )
    assert logging.getLogger("httpx").level == logging.WARNING
    records: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    capture = Capture()
    httpx_logger = logging.getLogger("httpx")
    httpx_logger.addHandler(capture)
    try:
        httpx_logger.info("HTTP Request: GET https://example.internal/path?token=secret")
        httpx_logger.warning("httpx warning 仍放行")
    finally:
        httpx_logger.removeHandler(capture)
    assert [r.getMessage() for r in records] == ["httpx warning 仍放行"]


# ── 配置启动校验 ──


def test_observability_defaults() -> None:
    settings = _settings()
    assert settings.LOG_FORMAT == "text"
    assert settings.OTEL_EXPORTER_OTLP_ENDPOINT == ""
    assert settings.OTEL_SERVICE_NAME == "janusgate"
    assert settings.OTEL_TRACES_SAMPLER_RATIO == 1.0
    assert settings.OTEL_TRACES_EXPORT_TIMEOUT_SECONDS == 10.0


@pytest.mark.parametrize("level", ["VERBOSE", "42", ""])
def test_invalid_log_level_rejected_without_echo(level: str) -> None:
    with pytest.raises(ValidationError) as exc:
        _settings(LOG_LEVEL=level)
    assert "LOG_LEVEL" in str(exc.value)
    if level:
        assert level not in str(exc.value)


def test_invalid_log_format_rejected_without_echo() -> None:
    with pytest.raises(ValidationError) as exc:
        _settings(LOG_FORMAT="yaml")
    assert "LOG_FORMAT" in str(exc.value)
    assert "yaml" not in str(exc.value)


@pytest.mark.parametrize("name", ["", "   "])
def test_otel_service_name_empty_rejected(name: str) -> None:
    with pytest.raises(ValidationError, match="OTEL_SERVICE_NAME"):
        _settings(OTEL_SERVICE_NAME=name)


@pytest.mark.parametrize("ratio", [-0.1, 1.1])
def test_sampler_ratio_out_of_range_rejected(ratio: float) -> None:
    with pytest.raises(ValidationError, match="OTEL_TRACES_SAMPLER_RATIO"):
        _settings(OTEL_TRACES_SAMPLER_RATIO=ratio)


@pytest.mark.parametrize("timeout", [0, -1.0])
def test_export_timeout_non_positive_rejected(timeout: float) -> None:
    with pytest.raises(ValidationError, match="OTEL_TRACES_EXPORT_TIMEOUT_SECONDS"):
        _settings(OTEL_TRACES_EXPORT_TIMEOUT_SECONDS=timeout)


def test_endpoint_scheme_validated_without_echo() -> None:
    with pytest.raises(ValidationError) as exc:
        _settings(OTEL_EXPORTER_OTLP_ENDPOINT="ftp://user:supersecret@collector:4318")
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" in str(exc.value)
    assert "supersecret" not in str(exc.value)


def test_production_endpoint_requires_https() -> None:
    with pytest.raises(ValidationError, match="OTEL_EXPORTER_OTLP_ENDPOINT"):
        _production(OTEL_EXPORTER_OTLP_ENDPOINT="http://collector:4318")


def test_production_https_endpoint_accepted() -> None:
    settings = _production(OTEL_EXPORTER_OTLP_ENDPOINT="https://collector:4318")
    assert settings.OTEL_EXPORTER_OTLP_ENDPOINT == "https://collector:4318"


def test_development_http_endpoint_accepted() -> None:
    settings = _settings(OTEL_EXPORTER_OTLP_ENDPOINT="http://collector:4318")
    assert settings.OTEL_EXPORTER_OTLP_ENDPOINT == "http://collector:4318"


# ── 追踪 ──


def test_default_off_creates_no_provider_or_middleware() -> None:
    app = FastAPI()
    provider = configure_tracing(app, _settings(OTEL_EXPORTER_OTLP_ENDPOINT=""))
    assert provider is None
    # instrument_app 会置 _is_instrumented_by_opentelemetry 并替换
    # build_middleware_stack（不改 user_middleware）；默认关闭两者都不得发生。
    assert not getattr(app, "_is_instrumented_by_opentelemetry", False)
    assert not hasattr(app, "_original_build_middleware_stack")


def test_enabled_app_is_marked_instrumented() -> None:
    exporter = InMemorySpanExporter()
    app = _instrumented_app(exporter)
    assert getattr(app, "_is_instrumented_by_opentelemetry", False) is True
    assert hasattr(app, "_original_build_middleware_stack")
    app.state.tracer_provider.shutdown()


def test_enabled_span_attributes_are_low_sensitivity() -> None:
    exporter = InMemorySpanExporter()
    app = _instrumented_app(exporter)
    client = TestClient(app)
    response = client.get(
        "/items/42?token=secretvalue&password=hunter2",
        headers={"Authorization": "Bearer topsecret", "Cookie": "session=abc"},
    )
    assert response.status_code == 200
    app.state.tracer_provider.force_flush()
    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    attributes = dict(spans[0].attributes or {})
    assert attributes["http.route"] == "/items/{item_id}"
    assert attributes["http.method"] == "GET"
    assert attributes["http.status_code"] == 200
    assert "?" not in attributes["http.url"]
    assert "?" not in attributes["http.target"]
    assert attributes["http.user_agent"] == "[REDACTED]"
    assert not any(
        k.startswith(("http.request.header.", "http.response.header.")) for k in attributes
    )
    dumped = json.dumps(attributes)
    for secret in ("secretvalue", "hunter2", "topsecret", "session=abc"):
        assert secret not in dumped
    app.state.tracer_provider.shutdown()


def test_response_headers_and_exception_events_redacted() -> None:
    # P3-1/P3-3：响应头在响应阶段写入、异常事件含 message/stacktrace，
    # 都在 span 结束前（_on_ending）统一脱敏。
    exporter = InMemorySpanExporter()
    provider = build_tracer_provider(
        service_name="janusgate",
        environment="development",
        sampler_ratio=1.0,
        span_exporter=exporter,
    )
    tracer = provider.get_tracer("e2c")
    with tracer.start_as_current_span("op") as span:
        span.set_attribute("http.response.header.set_cookie", "refresh=supersecretcookie")
        span.set_attribute("http.request.header.authorization", "Bearer topsecret")
        try:
            raise RuntimeError("db password=hunter2 host=10.0.0.5 user=alice")
        except RuntimeError as exc:
            span.record_exception(exc)
    provider.force_flush()
    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    attributes = dict(spans[0].attributes or {})
    assert attributes["http.response.header.set_cookie"] == "[REDACTED]"
    assert attributes["http.request.header.authorization"] == "[REDACTED]"
    exc_events = [e for e in spans[0].events if e.name == "exception"]
    assert len(exc_events) == 1
    event_attrs = dict(exc_events[0].attributes or {})
    assert event_attrs.get("exception.type") == "RuntimeError"
    assert "exception.message" not in event_attrs
    assert "exception.stacktrace" not in event_attrs
    dumped = json.dumps(attributes) + json.dumps(
        [dict(e.attributes or {}) for e in spans[0].events]
    )
    for secret in ("supersecretcookie", "topsecret", "hunter2", "10.0.0.5", "alice"):
        assert secret not in dumped
    provider.shutdown()


def test_uvicorn_loggers_wired_to_root() -> None:
    # P2-2：uvicorn 三个 logger 清自带 handler、propagate=True，接入根日志。
    configure_logging(
        log_format="json", log_level="INFO", service="janusgate-backend", environment="development"
    )
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        assert lg.propagate is True
        assert lg.handlers == []
    assert len(_janusgate_handlers()) == 1


def test_access_log_query_string_stripped_through_handler() -> None:
    # P2-2：访问日志 full_path 含 ?token=/share_token=/ticket= 凭据，经根
    # handler 的 filter 剥离后 JSON 输出不含查询串。
    configure_logging(
        log_format="json", log_level="INFO", service="janusgate-backend", environment="development"
    )
    handler = _janusgate_handlers()[0]
    buf = io.StringIO()
    original = handler.stream
    handler.setStream(buf)
    try:
        logging.getLogger("uvicorn.access").info(
            '%s - "%s %s HTTP/%s" %d',
            "127.0.0.1:1",
            "GET",
            "/api/v1/sessions?token=supersecretquery&ticket=abc&share_token=xyz",
            "1.1",
            200,
        )
    finally:
        handler.setStream(original)
    line = buf.getvalue().strip()
    payload = json.loads(line)
    assert payload["logger"] == "uvicorn.access"
    assert "/api/v1/sessions" in payload["message"]
    assert "?" not in payload["message"]
    for secret in ("supersecretquery", "ticket=abc", "share_token=xyz"):
        assert secret not in line


def test_access_log_filter_keeps_non_access_records() -> None:
    from app.observability.logging import _AccessLogQueryStripFilter

    record = logging.LogRecord(
        "app.other", logging.INFO, __file__, 1, "path ?token=keepme", None, None
    )
    assert _AccessLogQueryStripFilter().filter(record) is True
    assert record.getMessage() == "path ?token=keepme"


def test_health_and_metrics_are_excluded() -> None:
    exporter = InMemorySpanExporter()
    app = _instrumented_app(exporter)
    client = TestClient(app)
    for path in ("/health", "/health/ready", "/metrics"):
        assert client.get(path).status_code == 200
    app.state.tracer_provider.force_flush()
    assert exporter.get_finished_spans() == ()
    app.state.tracer_provider.shutdown()


def test_zero_sampler_exports_nothing() -> None:
    exporter = InMemorySpanExporter()
    provider = build_tracer_provider(
        service_name="janusgate",
        environment="development",
        sampler_ratio=0.0,
        span_exporter=exporter,
    )
    app = FastAPI()

    @app.get("/ping")
    def ping() -> dict[str, str]:
        return {"status": "ok"}

    instrument_app(app, provider)
    assert TestClient(app).get("/ping").status_code == 200
    provider.force_flush()
    assert exporter.get_finished_spans() == ()
    provider.shutdown()


def test_export_failure_does_not_break_requests() -> None:
    # 不可达 endpoint：连接拒绝只影响遥测，业务请求仍 200，flush/shutdown 不抛。
    settings = _settings(
        OTEL_EXPORTER_OTLP_ENDPOINT="http://127.0.0.1:1",
        OTEL_TRACES_EXPORT_TIMEOUT_SECONDS=0.5,
    )
    app = FastAPI()

    @app.get("/ping")
    def ping() -> dict[str, str]:
        return {"status": "ok"}

    provider = configure_tracing(app, settings)
    assert provider is not None
    client = TestClient(app)
    assert client.get("/ping").status_code == 200
    provider.force_flush()
    assert client.get("/ping").status_code == 200
    provider.shutdown()


def test_shutdown_flushes_pending_spans() -> None:
    exporter = InMemorySpanExporter()
    app = _instrumented_app(exporter)
    assert TestClient(app).get("/items/7").status_code == 200
    # 不显式 force_flush：shutdown 必须把剩余 span flush 到 exporter。
    app.state.tracer_provider.shutdown()
    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    assert dict(spans[0].attributes or {})["http.route"] == "/items/{item_id}"


def test_request_log_trace_correlation() -> None:
    exporter = InMemorySpanExporter()
    provider = build_tracer_provider(
        service_name="janusgate",
        environment="development",
        sampler_ratio=1.0,
        span_exporter=exporter,
    )
    app = FastAPI()
    formatter = JsonLogFormatter(service="janusgate-backend", environment="development")
    lines: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(formatter.format(record))

    logger = logging.getLogger("e2c.request")
    handler = Capture()
    logger.addHandler(handler)

    @app.get("/items/{item_id}")
    def read_item(item_id: int) -> dict[str, int]:
        logger.warning("inside request %s", item_id)
        return {"item_id": item_id}

    instrument_app(app, provider)
    try:
        assert TestClient(app).get("/items/9").status_code == 200
        provider.force_flush()
        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        payload = json.loads(lines[0])
        assert payload["message"] == "inside request 9"
        assert payload["trace_id"] == format(spans[0].context.trace_id, "032x")
        assert payload["span_id"] == format(spans[0].context.span_id, "016x")
    finally:
        logger.removeHandler(handler)
        provider.shutdown()


def test_real_app_tracing_matches_endpoint_setting() -> None:
    from app.core.config import settings
    from app.main import app

    enabled = bool(settings.OTEL_EXPORTER_OTLP_ENDPOINT.strip())
    assert (getattr(app.state, "tracer_provider", None) is not None) == enabled


def test_worker_main_configures_structured_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.worker import __main__ as worker_main

    calls: list[dict[str, Any]] = []

    def fake_configure(**kwargs: Any) -> None:
        calls.append(kwargs)

    monkeypatch.setattr(worker_main, "configure_logging", fake_configure)
    monkeypatch.setattr(worker_main.settings, "ANSIBLE_RUNTIME_ROOT", "/not-under-tmp")
    with pytest.raises(SystemExit) as exc:
        worker_main.main()
    assert exc.value.code == 1
    assert len(calls) == 1
    assert calls[0]["service"] == "janusgate-worker"
    assert calls[0]["log_format"] == worker_main.settings.LOG_FORMAT
