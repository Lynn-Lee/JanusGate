"""Authorize a connector channel for a leased logical session, independent of transport."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from anyio import CancelScope
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.schemas import AuditCategory, AuditEventCreate
from app.api.audits.service import audit_service
from app.api.sessions.service import ConnectorDispatchRequest
from app.api.workflows.service_store_sql import SQLAlchemyWorkflowStore
from app.connectors.k8s_exec import K8sChannelError
from app.connectors.k8s_interactive import K8sStreamingSession
from app.connectors.session_runtime import ConnectorRuntimeScheduler
from app.connectors.ssh_channel import SshChannelError
from app.connectors.ssh_interactive import SshInteractiveSession
from app.models.session import SessionModel as Session
from app.services.gateway_coordination import AttachmentConflictError
from app.services.session_events import notify_session_changed
from app.services.session_lease import LeaseToken
from app.workflows.audit import record_grant_use_after_commit


async def activate_session(db: AsyncSession, session: Session, lease: LeaseToken) -> None:
    now = datetime.now(UTC)
    first = session.status == "issued"
    sid = session.id
    claimed = await db.scalar(
        update(Session)
        .where(
            Session.id == sid,
            Session.tenant_id == session.tenant_id,
            Session.status == session.status,
            Session.closed_at.is_(None),
            Session.attach_id == lease.attach_id,
        )
        .values(status="active", updated_at=now)
        .returning(Session.id)
    )
    if not claimed:
        raise AttachmentConflictError
    grant = None
    if first and session.jit_grant_id:
        grant = await SQLAlchemyWorkflowStore(db).reserve_grant_for_session(
            jit_grant_id=session.jit_grant_id,
            tenant_id=session.tenant_id,
            subject_id=session.subject_id,
            asset_id=session.asset_id,
            account_id=session.account_id,
            protocol=session.protocol,
            action="session.connect",
            now=now,
            asset_login_grant_id=(session.gateway_context or {}).get("asset_login_grant_id", ""),
        )
    event = await audit_service.stage_event(
        db,
        AuditEventCreate(
            event_type="session.active" if first else "session.reattached",
            category=AuditCategory.session,
            action="attach",
            resource_type="session",
            resource_id=sid,
            session_id=sid,
            metadata={
                "owner_instance_id": lease.owner_instance_id,
                "jit_grant_id": session.jit_grant_id,
            },
        ),
        {"id": session.subject_id, "tenant_id": session.tenant_id},
    )
    await db.refresh(session, attribute_names=["audit_event_ids"])
    session.audit_event_ids = [*session.audit_event_ids, event.id]
    await db.commit()
    if grant is not None:
        await record_grant_use_after_commit(grant, sid)


async def close_owned_terminal(
    db: AsyncSession,
    sid: str,
    lease: LeaseToken,
    reason: str,
) -> None:
    """A late EOF or connect failure must not close a replacement stream."""
    now = datetime.now(UTC)
    row = await db.scalar(
        update(Session)
        .where(
            Session.id == sid,
            Session.attach_id == lease.attach_id,
            Session.closed_at.is_(None),
        )
        .values(status="closed", closed_at=now, updated_at=now, close_reason=reason)
        .returning(Session)
    )
    if row:
        event = await audit_service.stage_event(
            db,
            AuditEventCreate(
                event_type="session.closed",
                category=AuditCategory.session,
                action="close",
                resource_type="session",
                resource_id=sid,
                session_id=sid,
                metadata={"reason": reason, "owner_instance_id": lease.owner_instance_id},
            ),
            {"id": row.subject_id, "tenant_id": row.tenant_id},
        )
        await db.refresh(row, attribute_names=["audit_event_ids"])
        row.audit_event_ids = [*row.audit_event_ids, event.id]
    await db.commit()
    if row:
        await notify_session_changed(sid)


@asynccontextmanager
async def open_terminal(
    db: AsyncSession, session: Session, lease: LeaseToken, scheduler: ConnectorRuntimeScheduler
) -> AsyncIterator[SshInteractiveSession | K8sStreamingSession]:
    context = session.gateway_context or {}
    request = ConnectorDispatchRequest(
        session_id=session.id,
        connector_id=session.connector_id,
        tenant_id=session.tenant_id,
        subject_id=session.subject_id,
        asset_id=session.asset_id,
        account_id=session.account_id,
        protocol=session.protocol,
        pod=context.get("pod", ""),
        container=context.get("container", ""),
        k8s_stream_mode=context.get("k8s_stream_mode", "pty"),
    )
    try:
        result = await scheduler.dispatch(request)
    except (SshChannelError, K8sChannelError, OSError):
        await close_owned_terminal(db, session.id, lease, "CONNECTOR_OPEN_FAILED")
        raise
    identifier = result["connector_session_id"]
    try:
        channel = scheduler.terminal_channel(identifier, session.id)
        if channel is None:
            raise SshChannelError("CONNECTOR_UNSUPPORTED_MODE", "Terminal channel required")
        try:
            await activate_session(db, session, lease)
        except BaseException:
            # Release DB locks before the attachment finalizer opens a separate transaction.
            with CancelScope(shield=True):
                await db.rollback()
            raise
        yield channel
    finally:
        with CancelScope(shield=True):
            await scheduler.release(identifier)
