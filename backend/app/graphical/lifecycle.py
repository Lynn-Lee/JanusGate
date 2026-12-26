"""#t70 图形会话与 SessionModel、审计 hash chain 的生命周期联调。

不写入 ticket、口令或 gateway 参数。审计失败时调用方应拒绝继续签发。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.api.audits.service import AuditEventRepository, AuditService, SiemDeliveryClient
from app.models.session import SessionModel
from app.services.session_events import notify_session_changed

_CLOSED_STATUSES = frozenset({"closed", "failed", "expired"})


async def sync_graphical_session(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    session_id: str,
    tenant_id: str,
    subject_id: str,
    asset_id: str,
    account_id: str,
    protocol: str,
    status: str,
    jit_grant_id: str = "",
    workflow_request_id: str = "",
    actor_username: str = "",
    organization_id: str = "",
    event_type: str,
    message: str,
) -> None:
    """把图形租约状态写入会话表，并追加一条会话类审计事件。"""

    if not session_id:
        return
    now = datetime.now(UTC)
    async with session_factory() as db:
        model = await db.get(SessionModel, session_id,with_for_update=True)
        if model is None:
            model = SessionModel(
                id=session_id,
                subject_id=subject_id,
                tenant_id=tenant_id,
                asset_id=asset_id,
                account_id=account_id,
                connector_id="graphical-gateway",
                protocol=protocol,
                status=status,
                jit_grant_id=jit_grant_id,
                workflow_request_id=workflow_request_id,
                created_at=now,
                updated_at=now,
            )
            db.add(model)
        elif model.closed_at is not None:
            if model.status != status:
                return
        else:
            model.status = status
            model.updated_at = now
        if status in _CLOSED_STATUSES:
            model.closed_at = now
        await db.commit()
    if status in _CLOSED_STATUSES:
        await notify_session_changed(session_id)
    audit = AuditService(
        AuditEventRepository(),
        SiemDeliveryClient(),
        session_factory=session_factory,
        read_session_factory=session_factory,
    )
    await audit.create_event(
        AuditEventCreate(
            event_type=event_type,
            category=AuditCategory.session,
            action=status,
            resource_type="graphical_session",
            resource_id=session_id,
            session_id=session_id,
            severity=AuditSeverity.medium if status == "failed" else AuditSeverity.low,
            message=message,
            metadata={
                "organization_id": organization_id,
                "jit_grant_id": model.jit_grant_id,
                "workflow_request_id": model.workflow_request_id,
                "protocol": protocol,
                "asset_id": asset_id,
                "account_id": account_id,
            },
        ),
        {
            "id": subject_id,
            "username": actor_username,
            "tenant_id": tenant_id,
            "permissions": [],
        },
    )
