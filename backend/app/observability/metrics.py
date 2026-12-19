"""Minimal Prometheus metrics registry for the FastAPI app."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import perf_counter

from fastapi import Request, Response

RequestHandler = Callable[[Request], Awaitable[Response]]

PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
REQUEST_DURATION_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)
# E-2a 保留清理的固定低基数 table 标签（仅这三张表，无租户/业务维度）。
RETENTION_CLEANUP_TABLES = (
    "connector_enrollment_tokens",
    "graphical_session_leases",
    "automation_job_runs",
)


@dataclass
class HttpMetricSample:
    count: int = 0
    duration_sum: float = 0.0
    buckets: dict[float, int] = field(
        default_factory=lambda: dict.fromkeys(REQUEST_DURATION_BUCKETS, 0)
    )


class PrometheusMetricsRegistry:
    def __init__(self) -> None:
        self._samples: defaultdict[tuple[str, str, str], HttpMetricSample] = defaultdict(
            HttpMetricSample
        )
        self._audit_write_failures = 0
        self._automation_dead_letters = 0
        self._automation_audit_key_release_failures = 0
        self._automation_claim_renewal_cancellations = 0
        self._automation_missing_run_refusals = 0
        self._automation_job_timeouts = 0
        self._automation_abandoned_handler_exits = 0
        self._automation_dead_letter_stream_length = 0
        self._automation_scheduler_lock_lost = 0
        self._automation_audit_key_cleanup_failures = 0
        self._login_rate_limited = 0
        self._retention_cleanup_deleted: dict[str, int] = dict.fromkeys(RETENTION_CLEANUP_TABLES, 0)
        self._retention_cleanup_failures: dict[str, int] = dict.fromkeys(RETENTION_CLEANUP_TABLES, 0)

    def record_audit_write_failure(self) -> None:
        """业务已经提交、审计写入失败时加一。指标不带租户或资源标签。"""

        self._audit_write_failures += 1

    def record_automation_dead_letter(self) -> None:
        """一条消息已经写入死信流时加一。不带租户、消息 ID 或错误原文。"""

        self._automation_dead_letters += 1

    def record_automation_audit_key_release_failure(self) -> None:
        """删除 ``automation_job_audit_keys`` 去重键失败时加一。不带审计正文。"""

        self._automation_audit_key_release_failures += 1

    def record_automation_claim_renewal_cancellation(self) -> None:
        """续约失败后取消在途作业、且不 ack 时加一。不带消息 ID。"""

        self._automation_claim_renewal_cancellations += 1

    def record_automation_missing_run_refusal(self) -> None:
        """消息对应的已提交 run 不存在、因而 ack 且不执行时加一。"""

        self._automation_missing_run_refusals += 1

    def record_automation_job_timeout(self) -> None:
        """作业过了截止时间、按超时落库时加一。不带消息 ID 或作业类型。"""

        self._automation_job_timeouts += 1

    def record_automation_abandoned_handler_exit(self) -> None:
        """宽限后 handler 仍在跑、进程因此以非 0 退出时加一。不带消息 ID。"""

        self._automation_abandoned_handler_exits += 1

    def set_automation_dead_letter_stream_length(self, length: int) -> None:
        """死信流当前长度。近似 MAXLEN 裁剪没有精确删除条数，用这个 gauge 代替。"""

        self._automation_dead_letter_stream_length = max(0, int(length))

    def record_automation_scheduler_lock_lost(self) -> None:
        """调度锁续期失败/丢失、停止到期调度时加一。不带副本或锁键名。"""

        self._automation_scheduler_lock_lost += 1

    def record_automation_audit_key_cleanup_failure(self) -> None:
        """按保留窗口清理 ``automation_job_audit_keys`` 失败时加一。不带审计正文。"""

        self._automation_audit_key_cleanup_failures += 1

    def record_login_rate_limited(self) -> None:
        """一次登录尝试因限流被拒绝时加一。不带用户名、IP 或维度。"""

        self._login_rate_limited += 1

    def record_retention_cleanup_deleted(self, table: str, count: int) -> None:
        """E-2a：某表保留清理本轮精确删除条数累加。table 仅限固定三表，无租户/业务标签。"""

        if count > 0:
            self._retention_cleanup_deleted[table] = (
                self._retention_cleanup_deleted.get(table, 0) + count
            )

    def record_retention_cleanup_failure(self, table: str) -> None:
        """E-2a：某表保留清理单轮失败时加一。只计次数，不带异常原文或租户。"""

        self._retention_cleanup_failures[table] = self._retention_cleanup_failures.get(table, 0) + 1

    def record_http_request(
        self,
        *,
        method: str,
        path: str,
        status_code: int,
        duration_seconds: float,
    ) -> None:
        sample = self._samples[(method.upper(), path, str(status_code))]
        sample.count += 1
        sample.duration_sum += duration_seconds
        for bucket in REQUEST_DURATION_BUCKETS:
            if duration_seconds <= bucket:
                sample.buckets[bucket] += 1

    def render(self) -> str:
        lines = [
            "# HELP janusgate_http_requests_total Total HTTP requests handled by JanusGate.",
            "# TYPE janusgate_http_requests_total counter",
        ]
        for (method, path, status_code), sample in sorted(self._samples.items()):
            labels = _labels(method=method, path=path, status_code=status_code)
            lines.append(f"janusgate_http_requests_total{{{labels}}} {sample.count}")

        lines.extend(
            [
                "# HELP janusgate_http_request_duration_seconds HTTP request duration in seconds.",
                "# TYPE janusgate_http_request_duration_seconds histogram",
            ]
        )
        for (method, path, status_code), sample in sorted(self._samples.items()):
            cumulative = 0
            for bucket in REQUEST_DURATION_BUCKETS:
                cumulative = sample.buckets[bucket]
                labels = _labels(
                    method=method,
                    path=path,
                    status_code=status_code,
                    le=_format_bucket(bucket),
                )
                lines.append(
                    f"janusgate_http_request_duration_seconds_bucket{{{labels}}} {cumulative}"
                )
            labels = _labels(method=method, path=path, status_code=status_code, le="+Inf")
            lines.append(f"janusgate_http_request_duration_seconds_bucket{{{labels}}} {sample.count}")
            base_labels = _labels(method=method, path=path, status_code=status_code)
            lines.append(
                f"janusgate_http_request_duration_seconds_sum{{{base_labels}}} "
                f"{sample.duration_sum:.6f}"
            )
            lines.append(
                f"janusgate_http_request_duration_seconds_count{{{base_labels}}} {sample.count}"
            )
        lines.extend(
            [
                "# HELP janusgate_audit_write_failures_total Audit writes that failed after the business commit.",
                "# TYPE janusgate_audit_write_failures_total counter",
                f"janusgate_audit_write_failures_total {self._audit_write_failures}",
                "# HELP janusgate_automation_dead_letters_total Automation messages written to the dead-letter stream.",
                "# TYPE janusgate_automation_dead_letters_total counter",
                f"janusgate_automation_dead_letters_total {self._automation_dead_letters}",
                "# HELP janusgate_automation_audit_key_release_failures_total Failed deletes of automation job audit dedup keys.",
                "# TYPE janusgate_automation_audit_key_release_failures_total counter",
                "janusgate_automation_audit_key_release_failures_total "
                f"{self._automation_audit_key_release_failures}",
                "# HELP janusgate_automation_claim_renewal_cancellations_total In-flight jobs cancelled after claim renewal failed, without ack.",
                "# TYPE janusgate_automation_claim_renewal_cancellations_total counter",
                "janusgate_automation_claim_renewal_cancellations_total "
                f"{self._automation_claim_renewal_cancellations}",
                "# HELP janusgate_automation_missing_run_refusals_total Messages acked without running because the committed run row was missing.",
                "# TYPE janusgate_automation_missing_run_refusals_total counter",
                "janusgate_automation_missing_run_refusals_total "
                f"{self._automation_missing_run_refusals}",
                "# HELP janusgate_automation_job_timeouts_total Jobs settled as timed out after the deadline passed.",
                "# TYPE janusgate_automation_job_timeouts_total counter",
                f"janusgate_automation_job_timeouts_total {self._automation_job_timeouts}",
                "# HELP janusgate_automation_abandoned_handler_exits_total Process exits after a handler stayed pending past the shutdown grace.",
                "# TYPE janusgate_automation_abandoned_handler_exits_total counter",
                "janusgate_automation_abandoned_handler_exits_total "
                f"{self._automation_abandoned_handler_exits}",
                "# HELP janusgate_automation_dead_letter_stream_length Current length of the automation dead-letter stream.",
                "# TYPE janusgate_automation_dead_letter_stream_length gauge",
                "janusgate_automation_dead_letter_stream_length "
                f"{self._automation_dead_letter_stream_length}",
                "# HELP janusgate_automation_scheduler_lock_lost_total Scheduler lock renewals lost, stopping due scheduling.",
                "# TYPE janusgate_automation_scheduler_lock_lost_total counter",
                "janusgate_automation_scheduler_lock_lost_total "
                f"{self._automation_scheduler_lock_lost}",
                "# HELP janusgate_automation_audit_key_cleanup_failures_total Failed retention cleanups of automation job audit dedup keys.",
                "# TYPE janusgate_automation_audit_key_cleanup_failures_total counter",
                "janusgate_automation_audit_key_cleanup_failures_total "
                f"{self._automation_audit_key_cleanup_failures}",
                "# HELP janusgate_login_rate_limited_total Login attempts rejected by the login rate limit.",
                "# TYPE janusgate_login_rate_limited_total counter",
                f"janusgate_login_rate_limited_total {self._login_rate_limited}",
            ]
        )
        lines.extend(
            [
                "# HELP janusgate_retention_cleanup_deleted_total Rows deleted by E-2a retention cleanup, per table.",
                "# TYPE janusgate_retention_cleanup_deleted_total counter",
            ]
        )
        for table in RETENTION_CLEANUP_TABLES:
            labels = _labels(table=table)
            lines.append(
                f"janusgate_retention_cleanup_deleted_total{{{labels}}} "
                f"{self._retention_cleanup_deleted.get(table, 0)}"
            )
        lines.extend(
            [
                "# HELP janusgate_retention_cleanup_failures_total Failed E-2a retention cleanup rounds, per table.",
                "# TYPE janusgate_retention_cleanup_failures_total counter",
            ]
        )
        for table in RETENTION_CLEANUP_TABLES:
            labels = _labels(table=table)
            lines.append(
                f"janusgate_retention_cleanup_failures_total{{{labels}}} "
                f"{self._retention_cleanup_failures.get(table, 0)}"
            )
        return "\n".join(lines) + "\n"

    def reset(self) -> None:
        self._samples.clear()
        self._audit_write_failures = 0
        self._automation_dead_letters = 0
        self._automation_audit_key_release_failures = 0
        self._automation_claim_renewal_cancellations = 0
        self._automation_missing_run_refusals = 0
        self._automation_job_timeouts = 0
        self._automation_abandoned_handler_exits = 0
        self._automation_dead_letter_stream_length = 0
        self._automation_scheduler_lock_lost = 0
        self._automation_audit_key_cleanup_failures = 0
        self._login_rate_limited = 0
        self._retention_cleanup_deleted = dict.fromkeys(RETENTION_CLEANUP_TABLES, 0)
        self._retention_cleanup_failures = dict.fromkeys(RETENTION_CLEANUP_TABLES, 0)


metrics_registry = PrometheusMetricsRegistry()


async def prometheus_metrics_middleware(
    request: Request,
    call_next: RequestHandler,
) -> Response:
    started_at = perf_counter()
    response = await call_next(request)
    if request.url.path != "/metrics":
        route = request.scope.get("route")
        route_path = getattr(route, "path", request.url.path)
        metrics_registry.record_http_request(
            method=request.method,
            path=route_path,
            status_code=response.status_code,
            duration_seconds=perf_counter() - started_at,
        )
    return response


def metrics_response() -> Response:
    return Response(metrics_registry.render(), media_type=PROMETHEUS_CONTENT_TYPE)


def _labels(**labels: str) -> str:
    return ",".join(f'{name}="{_escape_label_value(value)}"' for name, value in labels.items())


def _escape_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _format_bucket(bucket: float) -> str:
    return f"{bucket:g}"
