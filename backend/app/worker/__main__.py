"""``python -m app.worker``。

根文件系统只读时，存活心跳、就绪文件和 Ansible runtime 都必须落在 ``/tmp`` 下。
路径不合格时以退出码 1 结束，不创建其它目录。
容器里的 ``/tmp`` 是唯一可写的 emptyDir。
同一进程还运行通知投递定时循环（``NOTIFICATION_DELIVERY_ENABLED``，默认开），
见 ``app.worker.notifications``；SIEM 投递 outbox 循环
（``AUDIT_SIEM_DELIVERY_ENABLED``，默认开，C-3），见 ``app.worker.audit_siem``；
以及三表数据保留清理循环（E-2a，每表保留窗口 0=禁用），见 ``app.worker.retention_cleanup``。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from pathlib import Path

from app.core.config import settings
from app.core.redis import create_redis_client
from app.observability.logging import configure_logging
from app.services.automation_scheduler import AutomationDueScheduler
from app.services.automation_worker import (
    CONTAINER_WRITABLE_ROOT,
    DEFAULT_HEARTBEAT_FILE,
    DEFAULT_READY_FILE,
    AutomationJobQueue,
    AutomationWorker,
    claim_min_idle_ms,
    default_consumer_name,
)
from app.services.credential_rotation import VaultBoundCredentialRotator
from app.worker.assembly import build_automation_handlers
from app.worker.audit_key_cleanup import AuditKeyCleanupLoop
from app.worker.audit_siem import AuditSiemDeliveryLoop
from app.worker.metrics_server import WorkerMetricsServer
from app.worker.notifications import NotificationDeliveryLoop
from app.worker.redis_stream import RedisStreamAdapter
from app.worker.retention_cleanup import RetentionCleanupLoop
from app.worker.sessions import create_worker_database

logger = logging.getLogger(__name__)


def ensure_worker_write_roots(
    *,
    heartbeat_file: Path,
    ready_file: Path,
    ansible_runtime_root: Path,
) -> None:
    """拒绝把存活心跳、就绪文件或 Ansible runtime 放到 ``/tmp`` 以外。

    失败时抛出 ValueError，消息只说明哪一个配置不合格，不含密钥或连接串。
    ``/tmp`` 是容器里唯一可写的 emptyDir。
    """

    for label, path in (
        ("WORKER_HEARTBEAT_FILE", heartbeat_file),
        ("WORKER_READY_FILE", ready_file),
        ("ANSIBLE_RUNTIME_ROOT", ansible_runtime_root),
    ):
        if not _is_under_tmp(path):
            raise ValueError(f"{label} must stay under /tmp")


def _is_under_tmp(path: Path) -> bool:
    tmp = Path(CONTAINER_WRITABLE_ROOT).resolve()
    resolved = path.resolve()
    return resolved == tmp or resolved.is_relative_to(tmp)


async def _run(heartbeat: Path, ready: Path) -> None:
    redis = create_redis_client()
    database = create_worker_database(
        settings=settings,
        statement_timeout_ms=settings.WORKER_STATEMENT_TIMEOUT_MS,
        lock_timeout_ms=settings.WORKER_LOCK_TIMEOUT_MS,
    )
    stream = RedisStreamAdapter(redis)
    try:
        worker = AutomationWorker(
            redis=stream,
            handlers=build_automation_handlers(session_factory=database.session_factory),
            consumer_name=default_consumer_name(),
            heartbeat_path=heartbeat,
            ready_path=ready,
            session_factory=database.session_factory,
            claim_min_idle_ms=claim_min_idle_ms(settings.ANSIBLE_PLAYBOOK_TIMEOUT_SECONDS),
            renew_safety_seconds=settings.AUTOMATION_RENEW_SAFETY_SECONDS,
            shutdown_grace_seconds=settings.AUTOMATION_SHUTDOWN_GRACE_SECONDS,
            job_timeouts=settings.automation_job_timeouts(),
            resource_closers=(redis.aclose, database.close),
            scheduler_lock_ttl_ms=settings.AUTOMATION_SCHEDULER_LOCK_TTL_MS,
            consumer_idle_cleanup_ms=settings.AUTOMATION_CONSUMER_IDLE_CLEANUP_MS,
            scheduler=AutomationDueScheduler(
                session_factory=database.session_factory,
                queue=AutomationJobQueue(redis=stream),
                rotator=VaultBoundCredentialRotator(provider=settings.VAULT_PROVIDER),
            ),
        )
    except ValueError as exc:
        logger.error("%s", type(exc).__name__)
        await redis.aclose()
        await database.close()
        raise SystemExit(1) from exc
    # 通知投递与消费循环并行：独立单例锁、独立间隔，不占用消费循环的心跳 slice。
    # NOTIFICATION_DELIVERY_ENABLED=false 时不创建任务，投递队列保持 pending。
    notification_stop = asyncio.Event()
    notification_task: asyncio.Task[None] | None = None
    if settings.NOTIFICATION_DELIVERY_ENABLED:
        notification_loop = NotificationDeliveryLoop(
            redis=stream,
            session_factory=database.session_factory,
            consumer_name=default_consumer_name(),
            interval_seconds=settings.NOTIFICATION_DELIVERY_INTERVAL_SECONDS,
            lock_ttl_ms=settings.NOTIFICATION_DELIVERY_LOCK_TTL_MS,
            max_attempts=settings.NOTIFICATION_DELIVERY_MAX_ATTEMPTS,
            retry_delay_seconds=settings.NOTIFICATION_DELIVERY_RETRY_DELAY_SECONDS,
            batch_size=settings.NOTIFICATION_DELIVERY_BATCH_SIZE,
            timeout_seconds=settings.NOTIFICATION_DELIVERY_TIMEOUT_SECONDS,
        )
        notification_task = asyncio.create_task(notification_loop.run(notification_stop))
    # C-3：SIEM 投递 outbox 循环，同样独立单例锁/间隔；审计写事务内不做外部投递。
    # AUDIT_SIEM_DELIVERY_ENABLED=false 时不创建任务，pending 事件保持待投递。
    audit_siem_stop = asyncio.Event()
    audit_siem_task: asyncio.Task[None] | None = None
    if settings.AUDIT_SIEM_DELIVERY_ENABLED:
        audit_siem_loop = AuditSiemDeliveryLoop(
            redis=stream,
            session_factory=database.session_factory,
            consumer_name=default_consumer_name(),
            interval_seconds=settings.AUDIT_SIEM_DELIVERY_INTERVAL_SECONDS,
            lock_ttl_ms=settings.AUDIT_SIEM_DELIVERY_LOCK_TTL_MS,
            max_attempts=settings.AUDIT_SIEM_DELIVERY_MAX_ATTEMPTS,
            retry_delay_seconds=settings.AUDIT_SIEM_DELIVERY_RETRY_DELAY_SECONDS,
            batch_size=settings.AUDIT_SIEM_DELIVERY_BATCH_SIZE,
            timeout_seconds=settings.AUDIT_SIEM_DELIVERY_TIMEOUT_SECONDS,
        )
        audit_siem_task = asyncio.create_task(audit_siem_loop.run(audit_siem_stop))
    # C-8 第 22 条：automation_job_audit_keys 保留窗口清理循环（不在启动时扫表）。
    audit_key_cleanup_stop = asyncio.Event()
    audit_key_cleanup_loop = AuditKeyCleanupLoop(
        session_factory=database.session_factory,
        interval_seconds=settings.AUTOMATION_JOB_AUDIT_KEY_CLEANUP_INTERVAL_SECONDS,
        retention_seconds=settings.AUTOMATION_JOB_AUDIT_KEY_RETENTION_SECONDS,
        batch_size=settings.AUTOMATION_JOB_AUDIT_KEY_CLEANUP_BATCH_SIZE,
    )
    audit_key_cleanup_task = asyncio.create_task(
        audit_key_cleanup_loop.run(audit_key_cleanup_stop)
    )
    # E-2a（基线 Q-07）：三表数据保留清理循环（不在启动时扫表，多副本幂等无单例锁）。
    # 每表保留窗口 0=禁用该表；audit_events/audit_chain_anchors 不自动删，见 runbooks。
    retention_cleanup_stop = asyncio.Event()
    retention_cleanup_loop = RetentionCleanupLoop(
        session_factory=database.session_factory,
        interval_seconds=settings.RETENTION_CLEANUP_INTERVAL_SECONDS,
        batch_size=settings.RETENTION_CLEANUP_BATCH_SIZE,
        connector_enrollment_token_retention_seconds=(
            settings.CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS
        ),
        graphical_session_lease_retention_seconds=settings.GRAPHICAL_SESSION_LEASE_RETENTION_SECONDS,
        automation_job_run_retention_seconds=settings.AUTOMATION_JOB_RUN_RETENTION_SECONDS,
    )
    retention_cleanup_task = asyncio.create_task(
        retention_cleanup_loop.run(retention_cleanup_stop)
    )
    # C-8（S-12/Q-06）：可配置 worker /metrics 端点，默认关闭。绑定失败显式退出。
    metrics_server: WorkerMetricsServer | None = None
    if settings.WORKER_METRICS_PORT > 0:
        metrics_server = WorkerMetricsServer(
            host=settings.WORKER_METRICS_HOST,
            port=settings.WORKER_METRICS_PORT,
        )
        try:
            await metrics_server.start()
        except OSError as exc:
            logger.error("worker metrics bind failed (%s)", type(exc).__name__)
            audit_key_cleanup_stop.set()
            audit_key_cleanup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await audit_key_cleanup_task
            retention_cleanup_stop.set()
            retention_cleanup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await retention_cleanup_task
            await redis.aclose()
            await database.close()
            raise SystemExit(1) from exc
    try:
        await worker.serve()
    finally:
        notification_stop.set()
        if notification_task is not None:
            # 取消时未提交的投递保持 pending，重启后重投（at-least-once）。
            notification_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await notification_task
        audit_siem_stop.set()
        if audit_siem_task is not None:
            # 取消时未提交的投递保持 pending/failed，重启后重投（at-least-once）。
            audit_siem_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await audit_siem_task
        audit_key_cleanup_stop.set()
        audit_key_cleanup_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await audit_key_cleanup_task
        retention_cleanup_stop.set()
        retention_cleanup_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await retention_cleanup_task
        if metrics_server is not None:
            await metrics_server.stop()
        await redis.aclose()
        await database.close()


def main() -> None:
    """启动消费循环。写路径不在 /tmp 时退出码为 1。"""

    # E-2c：worker 与 API 同一套结构化日志配置（text 默认 / json 可配）。
    # worker 本期不接 OTel span（覆盖边界见 docs/site/observability.md）。
    configure_logging(
        log_format=settings.LOG_FORMAT,
        log_level=settings.LOG_LEVEL,
        service="janusgate-worker",
        environment=settings.APP_ENV,
    )
    heartbeat = Path(os.environ.get("WORKER_HEARTBEAT_FILE", DEFAULT_HEARTBEAT_FILE))
    ready = Path(os.environ.get("WORKER_READY_FILE", DEFAULT_READY_FILE))
    try:
        ensure_worker_write_roots(
            heartbeat_file=heartbeat,
            ready_file=ready,
            ansible_runtime_root=Path(settings.ANSIBLE_RUNTIME_ROOT),
        )
    except ValueError as exc:
        logger.error("%s", type(exc).__name__)
        raise SystemExit(1) from exc
    asyncio.run(_run(heartbeat, ready))


if __name__ == "__main__":
    main()
