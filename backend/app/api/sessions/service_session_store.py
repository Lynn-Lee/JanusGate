"""会话记录 store：内存与 SQLAlchemy 持久化实现（E-4a 拆分）。"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.sessions.service_models import SessionRecord, SessionStatus
from app.api.workflows.service_models import JitGrantRecord
from app.api.workflows.service_store_sql import SQLAlchemyWorkflowStore
from app.core.database import AsyncSessionLocal, ReadAsyncSessionLocal
from app.models.session import SessionModel
from app.services.session_events import notify_session_changed


class InMemorySessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, SessionRecord] = {}

    async def save(self, session: SessionRecord) -> SessionRecord:
        self._sessions[session.id] = session
        return session

    async def get(self, session_id: str) -> SessionRecord | None:
        return self._sessions.get(session_id)

    async def list_by_jit_grant(self, jit_grant_id: str) -> list[SessionRecord]:
        return [
            session for session in self._sessions.values() if session.jit_grant_id == jit_grant_id
        ]

    async def list_by_subject(self, *, subject_id: str, tenant_id: str) -> list[SessionRecord]:
        sessions = [
            session
            for session in self._sessions.values()
            if session.subject_id == subject_id and session.tenant_id == tenant_id
        ]
        return sorted(sessions, key=lambda session: session.created_at, reverse=True)


class SqlAlchemySessionStore:
    """数据库支撑的会话存储（#t62），使会话可持久化并跨副本共享。

    与 #t61 审计一致，自管读写会话（写走主库、只读列表走只读副本），与调用方解耦——
    会话既被有请求 db 的路由使用，也被无请求 db 的 JIT 撤销路径（`session_revoker`
    单例）使用。参与写流程的读（关闭前 `get`、撤销前按 grant 列举）走主库以避免只读
    副本延迟漏掉刚变更的会话；仅面向用户的列表 `list_by_subject` 走只读副本。
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
        read_session_factory: async_sessionmaker[AsyncSession] = ReadAsyncSessionLocal,
    ) -> None:
        self._session_factory = session_factory
        self._read_session_factory = read_session_factory

    async def save(self, session: SessionRecord) -> SessionRecord:
        async with self._session_factory() as db:
            # SQLite ignores FOR UPDATE. Acquire its writer lock before reading the JSON list.
            if db.get_bind().dialect.name == "sqlite":
                await db.execute(text("BEGIN IMMEDIATE"))
            row = await db.get(SessionModel, session.id, with_for_update=True)
            if row is None:
                row = _session_to_model(session)
                db.add(row)
            else:
                # The gateway owns attachment, heartbeat and close reason. Both sides append events.
                if row.closed_at is None and (
                    session.closed_at or session.updated_at >= _session_utc(row.updated_at)
                ):
                    row.status = session.status.value
                    row.updated_at = session.updated_at
                    row.closed_at = session.closed_at
                    row.failure_reason = session.failure_reason
                row.audit_event_ids = list(dict.fromkeys([
                    *(row.audit_event_ids or []), *session.audit_event_ids,
                ]))
            await db.flush()
            saved = _session_to_record(row)
            await db.commit()
        if saved.closed_at:
            await notify_session_changed(saved.id)
        return saved

    async def save_active_with_grant(
        self, session: SessionRecord, asset_login_grant_id: str
    ) -> JitGrantRecord:
        # A losing reservation must roll back the active session in the same transaction.
        async with self._session_factory.begin() as db:
            db.add(_session_to_model(session))
            await db.flush()
            return await SQLAlchemyWorkflowStore(db).reserve_grant_for_session(
                jit_grant_id=session.jit_grant_id, subject_id=session.subject_id,
                tenant_id=session.tenant_id, asset_id=session.asset_id,
                account_id=session.account_id, protocol=session.protocol,
                action="session.connect", now=session.updated_at,
                asset_login_grant_id=asset_login_grant_id,
            )

    async def get(self, session_id: str) -> SessionRecord | None:
        async with self._session_factory() as db:
            model = await db.get(SessionModel, session_id)
            return _session_to_record(model) if model is not None else None

    async def list_by_jit_grant(self, jit_grant_id: str) -> list[SessionRecord]:
        async with self._session_factory() as db:
            result = await db.execute(
                select(SessionModel).where(SessionModel.jit_grant_id == jit_grant_id)
            )
            return [_session_to_record(model) for model in result.scalars().all()]

    async def list_by_subject(self, *, subject_id: str, tenant_id: str) -> list[SessionRecord]:
        async with self._read_session_factory() as db:
            result = await db.execute(
                select(SessionModel)
                .where(SessionModel.subject_id == subject_id)
                .where(SessionModel.tenant_id == tenant_id)
                .order_by(SessionModel.created_at.desc())
            )
            return [_session_to_record(model) for model in result.scalars().all()]


def _session_to_model(record: SessionRecord) -> SessionModel:
    return SessionModel(
        id=record.id,
        subject_id=record.subject_id,
        tenant_id=record.tenant_id,
        asset_id=record.asset_id,
        account_id=record.account_id,
        connector_id=record.connector_id,
        protocol=record.protocol,
        terminal_mode=record.terminal_mode,
        status=record.status.value,
        connection_token_id=record.connection_token_id,
        connector_session_id=record.connector_session_id,
        connection_url=record.connection_url,
        gateway_context=record.gateway_context,
        client_ip=record.client_ip,
        client_ip_source=record.client_ip_source,
        workflow_request_id=record.workflow_request_id,
        jit_grant_id=record.jit_grant_id,
        created_at=record.created_at,
        updated_at=record.updated_at,
        closed_at=record.closed_at,
        failure_reason=record.failure_reason,
        owner_instance_id=record.owner_instance_id,
        attach_id=record.attach_id,
        last_heartbeat_at=record.last_heartbeat_at,
        close_reason=record.close_reason,
        audit_event_ids=list(record.audit_event_ids),
    )


def _session_to_record(model: SessionModel) -> SessionRecord:
    return SessionRecord(
        id=model.id,
        subject_id=model.subject_id,
        tenant_id=model.tenant_id,
        asset_id=model.asset_id,
        account_id=model.account_id,
        connector_id=model.connector_id,
        protocol=model.protocol,
        terminal_mode=model.terminal_mode,
        status=SessionStatus(model.status),
        connection_token_id=model.connection_token_id,
        connector_session_id=model.connector_session_id,
        connection_url=model.connection_url,
        gateway_context=model.gateway_context,
        client_ip=model.client_ip,
        client_ip_source=model.client_ip_source,
        workflow_request_id=model.workflow_request_id,
        jit_grant_id=model.jit_grant_id,
        created_at=_session_utc(model.created_at),
        updated_at=_session_utc(model.updated_at),
        closed_at=_session_as_utc(model.closed_at),
        failure_reason=model.failure_reason,
        owner_instance_id=model.owner_instance_id,
        attach_id=model.attach_id,
        last_heartbeat_at=_session_as_utc(model.last_heartbeat_at),
        close_reason=model.close_reason,
        audit_event_ids=list(model.audit_event_ids or []),
    )


def _session_utc(value: datetime) -> datetime:
    """DB 读回的 naive datetime（sqlite 丢时区）补成 UTC（必填时间字段）。"""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _session_as_utc(value: datetime | None) -> datetime | None:
    """`_session_utc` 的可空版本，用于 `closed_at` 等可选时间字段。"""
    return None if value is None else _session_utc(value)
