"""Gateway process liveness, fenced attachment and audited orphan reclamation."""

import asyncio
import logging
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from anyio import CancelScope
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.api.audits.service import audit_service
from app.core.config import Settings
from app.core.database import AsyncSessionLocal
from app.core.redis import create_redis_client
from app.models.graphical import GraphicalSessionLease
from app.models.session import SessionModel as Session
from app.models.session_recording import SessionRecording
from app.services.session_events import notify_session_changed
from app.services.session_lease import (
    GatewayInstanceRegistry,
    LeaseToken,
    MemorySessionAttachLock,
    RedisSessionAttachLock,
    SessionAttachLock,
)

logger = logging.getLogger(__name__)


class AttachmentConflictError(Exception):
    pass


class ZombieSessionReaper:
    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        registry: GatewayInstanceRegistry,
        locks: SessionAttachLock,
        grace: int,
    ) -> None:
        self.factory = factory
        self.registry = registry
        self.locks = locks
        self.grace = grace

    async def sweep(self) -> int:
        cutoff = datetime.now(UTC) - timedelta(seconds=self.grace)
        cursor = ""
        count = 0
        while True:
            async with self.factory() as db:
                rows = (
                    await db.scalars(
                        select(Session)
                        .where(
                            Session.id > cursor,
                            Session.owner_instance_id.is_not(None),
                            Session.status.in_(("issued", "active")),
                            Session.closed_at.is_(None),
                            func.coalesce(Session.last_heartbeat_at, Session.updated_at) <= cutoff,
                        )
                        .order_by(Session.id)
                        .limit(100)
                    )
                ).all()
            if not rows:
                return count
            for row in rows:
                cursor = row.id
                if (
                    row.owner_instance_id
                    and not await self.registry.is_alive(row.owner_instance_id)
                    and not await self.locks.is_attached(row.id)
                ):
                    count += await self._reclaim(row)

    async def _reclaim(self, row: Session) -> bool:
        now = datetime.now(UTC)
        reason = "gateway_instance_lost"
        async with self.factory.begin() as db:
            # CAS protects both a fresh attach since the scan and another reaper's commit.
            winner = await db.scalar(
                update(Session)
                .where(
                    Session.id == row.id,
                    Session.tenant_id == row.tenant_id,
                    Session.status == row.status,
                    Session.closed_at.is_(None),
                    Session.owner_instance_id == row.owner_instance_id,
                    Session.attach_id == row.attach_id,
                    Session.last_heartbeat_at == row.last_heartbeat_at,
                )
                .values(
                    status="closed",
                    closed_at=now,
                    updated_at=now,
                    close_reason=reason,
                    owner_instance_id=None,
                    attach_id=None,
                )
                .returning(Session)
            )
            if winner is None:
                return False
            await db.execute(
                update(GraphicalSessionLease)
                .where(
                    GraphicalSessionLease.tenant_id == row.tenant_id,
                    GraphicalSessionLease.session_id == row.id,
                    GraphicalSessionLease.closed_at.is_(None),
                )
                .values(status="closed", closed_at=now, failure_reason=reason)
            )
            await db.execute(
                update(SessionRecording)
                .where(
                    SessionRecording.tenant_id == row.tenant_id,
                    SessionRecording.session_id == row.id,
                    SessionRecording.status == "recording",
                )
                .values(status="failed", ended_at=now, failure_reason=reason)
            )
            event = await audit_service.stage_event(
                db,
                AuditEventCreate(
                    event_type="session.zombie_reclaimed",
                    category=AuditCategory.session,
                    action="close",
                    resource_type="session",
                    resource_id=row.id,
                    session_id=row.id,
                    severity=AuditSeverity.high,
                    metadata={"reason": reason, "owner_instance_id": row.owner_instance_id},
                ),
                {"id": "gateway-reaper", "tenant_id": row.tenant_id},
            )
            winner.audit_event_ids = [*winner.audit_event_ids, event.id]
        await notify_session_changed(row.id)
        return True


async def _periodic(interval: int, operation: Callable[[], Awaitable[object]]) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            await operation()
        except Exception as exc:
            # DB and Redis exception messages may include statement parameters or addresses.
            frames = traceback.extract_tb(exc.__traceback__)
            logger.error("gateway %s failed: %s at %s", operation.__qualname__,
                         type(exc).__name__, [(f.name, f.lineno) for f in frames])


class GatewayRuntime:
    def __init__(
        self, config: Settings, factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal
    ) -> None:
        self.config = config
        self.redis = (
            create_redis_client(settings=config)
            if config.SESSION_ATTACH_LOCK_STORE == "redis"
            else None
        )
        self.locks: SessionAttachLock
        instances: SessionAttachLock
        if self.redis is None:
            self.locks = MemorySessionAttachLock()
            instances = MemorySessionAttachLock()
        else:
            self.locks = RedisSessionAttachLock(self.redis)
            instances = RedisSessionAttachLock(self.redis, "jg:gateway:instance:")
        self.registry = GatewayInstanceRegistry(
            instances, config.INSTANCE_ID, config.INSTANCE_HEARTBEAT_TTL_SECONDS
        )
        self.reaper = ZombieSessionReaper(
            factory, self.registry, self.locks, config.ZOMBIE_SESSION_GRACE_SECONDS
        )

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        tasks = []
        try:
            if self.config.SERVICE_ROLE != "control_plane":
                await self.registry.heartbeat()
                tasks.append(
                    asyncio.create_task(
                        _periodic(
                            self.config.INSTANCE_HEARTBEAT_INTERVAL_SECONDS, self.registry.heartbeat
                        )
                    )
                )
                await self.reaper.sweep()
                tasks.append(
                    asyncio.create_task(
                        _periodic(self.config.ZOMBIE_REAPER_INTERVAL_SECONDS, self.reaper.sweep)
                    )
                )
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                await self.registry.deregister()
            finally:
                if self.redis is not None:
                    await self.redis.aclose()

    async def _renew(
        self, sid: str, token: LeaseToken, factory: async_sessionmaker[AsyncSession]
    ) -> None:
        while True:
            await asyncio.sleep(self.config.SESSION_ATTACH_RENEW_INTERVAL_SECONDS)
            try:
                async with asyncio.timeout(
                    self.config.SESSION_ATTACH_LEASE_TTL_SECONDS
                    - self.config.SESSION_ATTACH_RENEW_INTERVAL_SECONDS
                ):
                    if not await self.locks.renew(
                        sid, token, self.config.SESSION_ATTACH_LEASE_TTL_SECONDS
                    ):
                        return
                    async with factory.begin() as db:
                        if not await db.scalar(
                            update(Session)
                            .where(
                                Session.id == sid,
                                Session.attach_id == token.attach_id,
                                Session.closed_at.is_(None),
                            )
                            .values(last_heartbeat_at=datetime.now(UTC))
                            .returning(Session.id)
                        ):
                            return
            except Exception as exc:
                logger.error("gateway renewal failed: %s instance=%s session=%s",
                             type(exc).__name__, self.config.INSTANCE_ID, sid)
                return

    @asynccontextmanager
    async def attach(
        self, sid: str, factory: async_sessionmaker[AsyncSession]
    ) -> AsyncIterator[tuple[LeaseToken, asyncio.Task[None]]]:
        token = await self.locks.acquire(
            sid, self.config.INSTANCE_ID, self.config.SESSION_ATTACH_LEASE_TTL_SECONDS
        )
        if token is None:
            raise AttachmentConflictError
        renewal = None
        try:
            async with factory.begin() as db:
                claimed = await db.scalar(
                    update(Session)
                    .where(
                        Session.id == sid,
                        Session.status.in_(("issued", "active")),
                        Session.closed_at.is_(None),
                    )
                    .values(
                        owner_instance_id=token.owner_instance_id,
                        attach_id=token.attach_id,
                        last_heartbeat_at=datetime.now(UTC),
                    )
                    .returning(Session.id)
                )
                if not claimed or not await self.locks.renew(
                    sid, token, self.config.SESSION_ATTACH_LEASE_TTL_SECONDS
                ):
                    raise AttachmentConflictError
            renewal = asyncio.create_task(self._renew(sid, token, factory))
            yield token, renewal
        finally:
            with CancelScope(shield=True):
                try:
                    if renewal is not None:
                        renewal.cancel()
                        await asyncio.gather(renewal, return_exceptions=True)
                        async with factory.begin() as db:
                            await db.execute(
                                update(Session)
                                .where(
                                    Session.id == sid,
                                    Session.attach_id == token.attach_id,
                                )
                                .values(owner_instance_id=None, attach_id=None)
                            )
                finally:
                    await self.locks.release(sid, token)
