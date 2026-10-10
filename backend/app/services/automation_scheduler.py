"""Worker 循环里的到期调度。

只在持有 Redis 单例锁的副本上运行。锁用 ``SET NX PX``，因为消费本身就依赖 Redis：
Redis 不可用时入队也会失败，这时继续调度没有意义。锁丢失（过期或被别的副本拿走）
后，这一轮不再调用 tick 或轮换。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.automation_worker import AutomationJobQueue
from app.services.credential_rotation import CredentialRotationWorker, CredentialRotator
from app.services.job_center import tick_due_jobs_all_tenants


class AutomationDueScheduler:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        queue: AutomationJobQueue,
        rotator: CredentialRotator,
        requested_by: str = "automation-worker",
    ) -> None:
        self._session_factory = session_factory
        self._queue = queue
        self._rotator = rotator
        self._requested_by = requested_by

    async def run_due(self) -> None:
        async with self._session_factory() as session:
            await tick_due_jobs_all_tenants(
                session=session,
                queue=self._queue,
                requested_by=self._requested_by,
            )
            processed = await CredentialRotationWorker(
                session=session,
                rotator=self._rotator,
            ).run_due_rotations()
            if processed == 0:
                await session.commit()
