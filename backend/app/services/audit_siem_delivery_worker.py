"""C-5 SIEM 投递 outbox worker：短事务 claim → 事务外投递 → 短事务更新。

``AuditService.create_event`` 只在写事务内落库 ``pending`` 事件（无外部调用）；
本 worker 在独立循环里分三段处理到期事件：

1. **claim（短事务）**：``FOR UPDATE SKIP LOCKED`` 领取到期行，递增
   ``siem_delivery_attempts`` 并写入可见性窗口（``siem_next_retry_at`` 推后到
   本批最坏耗时之后），commit 后立即释放行锁。窗口内其它 tick/副本不会重复领取。
2. **投递（事务外）**：逐条调用投递客户端，期间不持有任何数据库行/表锁，
   同租户新审计事件追加（``latest_for_update``）不会被慢外呼阻塞。
3. **更新（短事务）**：只写 ``siem_delivery_*`` 列（绝不改写 hash 链字段）。
   成功 ``delivered``；失败落稳定码（白名单）或异常类名，限次重试，达到最大
   尝试次数进 ``dead_letter``。

未配置（``is_configured=False``）时本轮空操作，``not_configured`` 事件永不被领取。
投递是 at-least-once：claim 已提交尝试次数，投递后、更新提交前进程退出时事件保持
pending/failed，可见性窗口到期后重投（接收方按事件 id 去重）；系统性崩溃也会推进
尝试次数，预算耗尽的行在 claim 阶段直接进 ``dead_letter``，不再外呼。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.audits.schemas import AuditEvent, SiemDeliveryStatus
from app.api.audits.service import (
    SIEM_DELIVERY_ERROR_CODES,
    SiemDeliveryClient,
    _to_audit_event,
)
from app.models.audit import AuditEventModel
from app.services.stored_public_error import stored_public_error

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AuditSiemDeliveryWorkerResult:
    """一轮投递的计数结果。"""

    processed: int = 0
    delivered: int = 0
    failed: int = 0
    dead_lettered: int = 0


class AuditSiemDeliveryWorker:
    """领取到期审计事件并异步投递；只写投递状态列，不改链字段。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        siem_client: SiemDeliveryClient,
        max_attempts: int = 3,
        retry_delay: timedelta = timedelta(minutes=5),
        batch_size: int = 20,
        timeout_seconds: float = 5.0,
    ) -> None:
        self._session_factory = session_factory
        self._siem_client = siem_client
        self._max_attempts = max_attempts
        self._retry_delay = retry_delay
        self._batch_size = batch_size
        self._timeout_seconds = timeout_seconds
        # 可见性窗口覆盖整批最坏耗时（batch × timeout）加余量：claim 提交后到
        # 更新提交前，其它 tick 不会把在途行当作到期行重复领取。
        self._claim_visibility = timedelta(
            seconds=self._timeout_seconds * self._batch_size + 60.0
        )

    async def run_due_once(
        self, *, now: datetime | None = None
    ) -> AuditSiemDeliveryWorkerResult:
        """投递一批到期事件。未配置客户端时返回全 0；单条失败不中断整批。

        失败落稳定码（白名单）或异常类名；达到最大尝试次数进 ``dead_letter``
        且不再写重试时间。投递超时按失败处理（异常类名 ``TimeoutError``）。
        外部投递发生在事务之外：claim 与更新各自是独立短事务。
        """
        if not getattr(self._siem_client, "is_configured", True):
            return AuditSiemDeliveryWorkerResult()
        effective_now = now or datetime.now(UTC)
        processed = delivered = failed = dead_lettered = 0

        # ── 1. claim（短事务）：递增尝试次数、写可见性窗口，commit 释放行锁。──
        claimed: list[tuple[str, AuditEvent, int]] = []
        async with self._session_factory() as session:
            result = await session.execute(
                select(AuditEventModel)
                .where(
                    AuditEventModel.siem_delivery_status.in_(
                        (SiemDeliveryStatus.pending.value, SiemDeliveryStatus.failed.value)
                    ),
                    or_(
                        AuditEventModel.siem_next_retry_at.is_(None),
                        AuditEventModel.siem_next_retry_at <= effective_now,
                    ),
                )
                .order_by(AuditEventModel.created_at, AuditEventModel.sequence_number)
                .limit(self._batch_size)
                .with_for_update(skip_locked=True)
            )
            models = result.scalars().all()
            for model in models:
                processed += 1
                if model.siem_delivery_attempts >= self._max_attempts:
                    # 崩溃残留：尝试预算已耗尽（上次 claim 后未及写回），
                    # 直接死信，不再外呼。
                    model.siem_delivery_status = SiemDeliveryStatus.dead_letter.value
                    model.siem_next_retry_at = None
                    dead_lettered += 1
                    continue
                model.siem_delivery_attempts += 1
                model.siem_next_retry_at = effective_now + self._claim_visibility
                claimed.append(
                    (model.id, _to_audit_event(model), model.siem_delivery_attempts)
                )
            await session.commit()

        # ── 2. 投递（事务外）：不持有数据库行/表锁，慢外呼不阻塞审计追加。──
        outcomes: list[tuple[str, int, str | None]] = []
        for event_id, event, attempts in claimed:
            try:
                await asyncio.wait_for(
                    self._siem_client.deliver(event),
                    timeout=self._timeout_seconds,
                )
            except Exception as exc:
                error = stored_public_error(
                    exc,
                    allowlist=SIEM_DELIVERY_ERROR_CODES,
                    logger=logger,
                    message="siem delivery failed",
                )
                outcomes.append((event_id, attempts, error))
            else:
                outcomes.append((event_id, attempts, None))

        # ── 3. 更新（短事务）：只写 siem_delivery_* 列，不改链字段。──
        if outcomes:
            async with self._session_factory() as session:
                for event_id, attempts, delivery_error in outcomes:
                    target = await session.get(AuditEventModel, event_id)
                    if target is None:
                        continue
                    if delivery_error is None:
                        target.siem_delivery_status = SiemDeliveryStatus.delivered.value
                        target.siem_delivery_error = None
                        target.siem_next_retry_at = None
                        delivered += 1
                    else:
                        target.siem_delivery_error = delivery_error
                        if attempts >= self._max_attempts:
                            target.siem_delivery_status = SiemDeliveryStatus.dead_letter.value
                            target.siem_next_retry_at = None
                            dead_lettered += 1
                        else:
                            target.siem_delivery_status = SiemDeliveryStatus.failed.value
                            target.siem_next_retry_at = effective_now + self._retry_delay
                            failed += 1
                await session.commit()
        return AuditSiemDeliveryWorkerResult(
            processed=processed,
            delivered=delivered,
            failed=failed,
            dead_lettered=dead_lettered,
        )