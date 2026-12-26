"""#t70 图形会话租约状态机与一次性 ticket 服务。"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.graphical.failure_reason import coerce_graphical_failure_reason
from app.models.graphical import GraphicalSessionLease
from app.models.session import SessionModel
from app.services.session_events import notify_session_changed
from app.workflows.audit import record_grant_use_after_commit

GRAPHICAL_PROTOCOLS = frozenset({"rdp", "vnc"})


class GraphicalLeaseStatus(StrEnum):
    """图形租约服务端状态。"""

    ISSUED = "issued"
    CONNECTING = "connecting"
    ACTIVE = "active"
    CLOSED = "closed"
    FAILED = "failed"
    EXPIRED = "expired"


class GraphicalLeaseError(ValueError):
    """可安全返回给控制面的图形租约错误。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class GraphicalLeaseIssue:
    """租约签发结果；ticket 仅在此结果中以明文出现。"""

    lease_id: str
    ticket: str
    expires_at: datetime


class GraphicalSessionLeaseService:
    """持久化图形租约并执行一次性 ticket 状态迁移。"""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] | None = None,
        token_factory: Callable[[], str] | None = None,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock or (lambda: datetime.now(UTC))
        self._token_factory = token_factory or (lambda: secrets.token_urlsafe(32))
        self._id_factory = id_factory or (lambda: f"glease_{uuid4().hex}")

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        """供图形会话与审计账本使用同一数据库。"""

        return self._session_factory

    async def issue(
        self,
        *,
        tenant_id: str,
        subject_id: str,
        session_id: str = "",
        asset_id: str,
        account_id: str,
        protocol: str,
        asset_login_grant_id: str = "",
        ttl_seconds: int = 300,
    ) -> GraphicalLeaseIssue:
        """签发绑定资源的短期图形 ticket，只持久化摘要。"""

        self._validate_protocol(protocol)
        if ttl_seconds <= 0 or ttl_seconds > 86_400:
            raise GraphicalLeaseError("GRAPHICAL_TTL_INVALID")

        now = self._now()
        ticket = self._token_factory()
        expires_at = now + timedelta(seconds=ttl_seconds)
        lease_id = self._id_factory()
        lease = GraphicalSessionLease(
            id=lease_id,
            tenant_id=tenant_id,
            subject_id=subject_id,
            session_id=session_id or f"graphical-{lease_id}",
            asset_login_grant_id=asset_login_grant_id or None,
            asset_id=asset_id,
            account_id=account_id,
            protocol=protocol,
            ticket_digest=self._digest(ticket),
            status=GraphicalLeaseStatus.ISSUED.value,
            expires_at=expires_at,
        )
        async with self._session_factory.begin() as session:
            session.add(lease)
        return GraphicalLeaseIssue(lease_id=lease.id, ticket=ticket, expires_at=expires_at)

    async def get(self, lease_id: str, *, tenant_id: str) -> GraphicalSessionLease:
        """读取同租户租约；跨租户统一隐藏为 scope mismatch。"""

        async with self._session_factory() as session:
            lease = await session.get(GraphicalSessionLease, lease_id)
            if lease is None:
                raise GraphicalLeaseError("GRAPHICAL_LEASE_NOT_FOUND")
            self._require_tenant(lease, tenant_id)
            return lease

    async def claim(
        self,
        ticket: str,
        *,
        tenant_id: str,
        subject_id: str,
        asset_id: str,
        account_id: str,
        protocol: str,
    ) -> GraphicalSessionLease:
        """原子消费 ticket 并将租约从 issued 转为 connecting。"""

        self._validate_protocol(protocol)
        expired = False
        async with self._session_factory.begin() as session:
            lease = await self._find_by_digest(session, self._digest(ticket), lock=True)
            if lease is None:
                raise GraphicalLeaseError("GRAPHICAL_TICKET_INVALID")
            self._require_scope(
                lease,
                tenant_id=tenant_id,
                subject_id=subject_id,
                asset_id=asset_id,
                account_id=account_id,
                protocol=protocol,
            )
            if lease.status != GraphicalLeaseStatus.ISSUED.value:
                raise GraphicalLeaseError("GRAPHICAL_TICKET_ALREADY_CONSUMED")
            if self._as_utc(lease.expires_at) <= self._now():
                lease.status = GraphicalLeaseStatus.EXPIRED.value
                lease.closed_at = self._now()
                expired = True
            else:
                lease.status = GraphicalLeaseStatus.CONNECTING.value
        if expired:
            raise GraphicalLeaseError("GRAPHICAL_TICKET_EXPIRED")
        return lease

    async def claim_gateway_ticket(
        self, lease_id: str, ticket: str
    ) -> GraphicalSessionLease:
        """按 lease_id + bearer ticket 原子 claim，供 WebSocket gateway 使用。"""

        expired = False
        async with self._session_factory.begin() as session:
            lease = await session.get(GraphicalSessionLease, lease_id, with_for_update=True)
            if lease is None or lease.ticket_digest != self._digest(ticket):
                raise GraphicalLeaseError("GRAPHICAL_TICKET_INVALID")
            if lease.status != GraphicalLeaseStatus.ISSUED.value:
                raise GraphicalLeaseError("GRAPHICAL_TICKET_ALREADY_CONSUMED")
            if self._as_utc(lease.expires_at) <= self._now():
                lease.status = GraphicalLeaseStatus.EXPIRED.value
                lease.closed_at = self._now()
                expired = True
            else:
                # SQLite ignores FOR UPDATE. Compare-and-set the same digest as well as the state.
                claimed=await session.scalar(update(GraphicalSessionLease).where(
                    GraphicalSessionLease.id==lease_id,
                    GraphicalSessionLease.ticket_digest==self._digest(ticket),
                    GraphicalSessionLease.status==GraphicalLeaseStatus.ISSUED.value,
                ).values(status=GraphicalLeaseStatus.CONNECTING.value).returning(GraphicalSessionLease.id))
                if claimed is None:
                    raise GraphicalLeaseError("GRAPHICAL_TICKET_ALREADY_CONSUMED")
        if expired:
            raise GraphicalLeaseError("GRAPHICAL_TICKET_EXPIRED")
        return lease

    async def activate(
        self, lease_id: str, *, tenant_id: str, gateway_session_id: str
    ) -> GraphicalSessionLease:
        """记录 gateway 会话并将 connecting 租约转为 active。"""

        from app.api.workflows.service_store_sql import SQLAlchemyWorkflowStore

        if not gateway_session_id:
            raise GraphicalLeaseError("GRAPHICAL_GATEWAY_SESSION_REQUIRED")
        async with self._session_factory.begin() as session:
            lease = await self._load_scoped(session, lease_id, tenant_id, lock=True)
            if lease.status != GraphicalLeaseStatus.CONNECTING.value:
                raise GraphicalLeaseError("GRAPHICAL_LEASE_STATE_INVALID")
            grant_id = await session.scalar(
                select(SessionModel.jit_grant_id).where(
                    SessionModel.id == lease.session_id,
                    SessionModel.tenant_id == tenant_id,
                    SessionModel.subject_id == lease.subject_id,
                    SessionModel.asset_id == lease.asset_id,
                    SessionModel.account_id == lease.account_id,
                    SessionModel.protocol == lease.protocol,
                    SessionModel.status == "issued",
                    SessionModel.closed_at.is_(None),
                ).with_for_update()
            )
            if grant_id is None:
                raise GraphicalLeaseError("GRAPHICAL_LEASE_STATE_INVALID")
            try:
                grant = None if not grant_id else await SQLAlchemyWorkflowStore(session).reserve_grant_for_session(
                    jit_grant_id=grant_id, subject_id=lease.subject_id, tenant_id=tenant_id,
                    asset_id=lease.asset_id, account_id=lease.account_id, protocol=lease.protocol,
                    action="session.connect", now=self._now(),
                    asset_login_grant_id=lease.asset_login_grant_id or "",
                )
            except PermissionError as exc:
                raise GraphicalLeaseError("GRAPHICAL_LEASE_STATE_INVALID") from exc
            lease.gateway_session_id = gateway_session_id
            lease.status = GraphicalLeaseStatus.ACTIVE.value
        if grant is not None:
            await record_grant_use_after_commit(grant, lease.session_id)
        return lease

    async def close(self, lease_id: str, *, tenant_id: str) -> GraphicalSessionLease:
        """关闭租约；对已终态租约保持幂等。"""

        async with self._session_factory.begin() as session:
            lease = await self._load_scoped(session, lease_id, tenant_id, lock=True)
            if lease.status in {
                GraphicalLeaseStatus.CLOSED.value,
                GraphicalLeaseStatus.FAILED.value,
                GraphicalLeaseStatus.EXPIRED.value,
            }:
                return lease
            if lease.status not in {
                GraphicalLeaseStatus.ISSUED.value,
                GraphicalLeaseStatus.CONNECTING.value,
                GraphicalLeaseStatus.ACTIVE.value,
            }:
                raise GraphicalLeaseError("GRAPHICAL_LEASE_STATE_INVALID")
            lease.status = GraphicalLeaseStatus.CLOSED.value
            lease.closed_at = self._now()
            row = await session.get(SessionModel, lease.session_id, with_for_update=True)
            if row and row.tenant_id == tenant_id and row.closed_at is None:
                row.status = "closed"
                row.closed_at = row.updated_at = lease.closed_at
        await notify_session_changed(lease.session_id)
        return lease

    async def fail(
        self, lease_id: str, *, tenant_id: str, reason_code: str
    ) -> GraphicalSessionLease:
        """将非终态租约置为 failed，并只保存白名单码或异常类名。

        空串、超长文本和异常原文会改成 ``GRAPHICAL_GATEWAY_FAILED``，不把原文写入
        ``failure_reason``，也不因原因非法而留下未失败的租约。
        """

        stored = coerce_graphical_failure_reason(reason_code)
        async with self._session_factory.begin() as session:
            lease = await self._load_scoped(session, lease_id, tenant_id, lock=True)
            if lease.status in {
                GraphicalLeaseStatus.CLOSED.value,
                GraphicalLeaseStatus.FAILED.value,
                GraphicalLeaseStatus.EXPIRED.value,
            }:
                return lease
            lease.status = GraphicalLeaseStatus.FAILED.value
            lease.failure_reason = stored
            lease.closed_at = self._now()
        await notify_session_changed(lease.session_id)
        return lease

    async def attach_recording(
        self, lease_id: str, *, tenant_id: str, recording_id: int
    ) -> GraphicalSessionLease:
        """关联已创建的录像元数据，不创建或完成录像本身。"""

        if recording_id <= 0:
            raise GraphicalLeaseError("GRAPHICAL_RECORDING_ID_INVALID")
        async with self._session_factory.begin() as session:
            lease = await self._load_scoped(session, lease_id, tenant_id, lock=True)
            if lease.status not in {
                GraphicalLeaseStatus.CONNECTING.value,
                GraphicalLeaseStatus.ACTIVE.value,
            }:
                raise GraphicalLeaseError("GRAPHICAL_LEASE_STATE_INVALID")
            lease.recording_id = recording_id
        return lease

    async def _load_scoped(
        self,
        session: AsyncSession,
        lease_id: str,
        tenant_id: str,
        *,
        lock: bool,
    ) -> GraphicalSessionLease:
        lease = await session.get(GraphicalSessionLease, lease_id, with_for_update=lock)
        if lease is None:
            raise GraphicalLeaseError("GRAPHICAL_LEASE_NOT_FOUND")
        self._require_tenant(lease, tenant_id)
        return lease

    @staticmethod
    async def _find_by_digest(
        session: AsyncSession, digest: str, *, lock: bool
    ) -> GraphicalSessionLease | None:
        statement = select(GraphicalSessionLease).where(
            GraphicalSessionLease.ticket_digest == digest
        )
        if lock:
            statement = statement.with_for_update()
        result = await session.execute(statement)
        return result.scalar_one_or_none()

    @staticmethod
    def _require_tenant(lease: GraphicalSessionLease, tenant_id: str) -> None:
        if lease.tenant_id != tenant_id:
            raise GraphicalLeaseError("GRAPHICAL_LEASE_SCOPE_MISMATCH")

    @staticmethod
    def _require_scope(
        lease: GraphicalSessionLease,
        *,
        tenant_id: str,
        subject_id: str,
        asset_id: str,
        account_id: str,
        protocol: str,
    ) -> None:
        if (
            lease.tenant_id != tenant_id
            or lease.subject_id != subject_id
            or lease.asset_id != asset_id
            or lease.account_id != account_id
            or lease.protocol != protocol
        ):
            raise GraphicalLeaseError("GRAPHICAL_TICKET_SCOPE_MISMATCH")

    @staticmethod
    def _validate_protocol(protocol: str) -> None:
        if protocol not in GRAPHICAL_PROTOCOLS:
            raise GraphicalLeaseError("GRAPHICAL_PROTOCOL_UNSUPPORTED")

    def _now(self) -> datetime:
        value = self._clock()
        return self._as_utc(value)

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)

    @staticmethod
    def _digest(ticket: str) -> str:
        return hashlib.sha256(ticket.encode("utf-8")).hexdigest()
