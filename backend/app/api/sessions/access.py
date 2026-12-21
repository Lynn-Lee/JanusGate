"""The immutable authorization event supplies org and Kubernetes context without trusting the browser."""

from typing import Any

from fastapi import HTTPException
from sqlalchemy import String, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.models.audit import AuditEventModel
from app.models.session import SessionModel
from app.models.user import User
from app.rbac.permissions import (
    SCOPE_TENANT_WIDE_PERMISSION,
    has_permission,
    require_any_permission_or_403,
)

READ = ("audit:read", "sessions:manage")
TERMINATE = ("sessions:revoke", "sessions:manage")
OPEN = ("requested", "authorized", "issued", "connecting", "active", "closing")
ISSUES = ("session.authorized", "session.graphical.issued")


def organization(user: dict[str, Any]) -> str:
    return str(user.get("active_organization_id") or user.get("organization_id") or "")


def scoped_organization(user: dict[str, Any]) -> str:
    if has_permission(user.get("permissions", ()), SCOPE_TENANT_WIDE_PERMISSION):
        return ""
    return organization(user)


def org_condition(
    org: str, tenant: str, subject: ColumnElement[str], session: ColumnElement[Any]
) -> ColumnElement[bool]:
    # Legacy rows predate authorization snapshots. Resolve only within the tenant.
    event = AuditEventModel.__table__.alias("issued")
    people = User.__table__.alias("owner")
    issued = (
        select(event.c.event_metadata["organization_id"].as_string())
        .where(
            event.c.tenant_id == tenant,
            event.c.session_id == session,
            event.c.event_type.in_(ISSUES),
        )
        .order_by(event.c.sequence_number)
        .limit(1)
        .scalar_subquery()
    )
    home = (
        select(people.c.organization_id)
        .where(people.c.tenant_id == tenant, cast(people.c.id, String) == subject)
        .scalar_subquery()
    )
    return func.coalesce(issued, home) == org


def visible(user: dict[str, Any]) -> list[ColumnElement[bool]]:
    tenant = str(user.get("tenant_id") or "default")
    conditions: list[ColumnElement[bool]] = [SessionModel.tenant_id == tenant]
    if org := scoped_organization(user):
        conditions.append(
            org_condition(
                org, tenant, SessionModel.subject_id.expression, SessionModel.id.expression
            )
        )
    return conditions


async def load_session(
    db: AsyncSession, user: dict[str, Any], sid: str, *, lock: bool = False, owner: bool = False
) -> SessionModel:
    stmt = select(SessionModel).where(SessionModel.id == sid, *visible(user))
    model = await db.scalar(stmt.with_for_update() if lock else stmt)
    if not model:
        raise HTTPException(404, "SESSION_NOT_FOUND")
    if model.subject_id != str(user["id"]):
        if owner:
            raise HTTPException(403, "SESSION_OWNER_MISMATCH")
        require_any_permission_or_403(user, *(TERMINATE if lock else READ))
    return model
