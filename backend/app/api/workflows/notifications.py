"""Workflow inbox and subscription outbox share the request transaction."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.workflows.service_models import WorkflowRequestRecord
from app.models.rbac import RoleBindingModel, RoleModel
from app.models.user import User
from app.models.user_group import UserGroupMembershipModel
from app.models.webhook import InAppMessage
from app.models.workflow import JitGrantModel
from app.rbac.permissions import expand_legacy_admin_permissions, has_any_permission
from app.rbac.repository import role_permissions
from app.services.notification_fanout import enqueue_notification_event
from app.workflows.command_review import is_command_review_request
from app.workflows.login_review import is_asset_login_review_request, is_login_request

EXPIRING = "workflow.grant.expiring"


def assignment(request: WorkflowRequestRecord) -> tuple[set[str] | None, tuple[str, ...]]:
    if request.total_levels and request.ticket_flow_id:
        step = next(
            (
                s
                for s in request.steps
                if s.level == request.current_level and s.status == "pending"
            ),
            None,
        )
        return (set(step.approver_user_ids) if step else set()), ()
    if (
        is_command_review_request(request)
        or is_login_request(request)
        or is_asset_login_review_request(request)
    ):
        ids = request.metadata.get("reviewer_subject_ids")
        if isinstance(ids, list) and ids:
            return set(map(str, ids)), ()
        return None, ("workflow:admin",)
    return None, ("workflow:admin", "workflow:approve")


def can_decide(request: WorkflowRequestRecord, user: dict[str, Any]) -> bool:
    uid = str(user["id"])
    if request.status != "pending" or request.requester_id == uid:
        return False
    ids, required = assignment(request)
    return (
        uid in ids
        if ids is not None
        else has_any_permission(user.get("permissions", ()), *required)
    )


async def recipients(db: AsyncSession, request: WorkflowRequestRecord) -> set[str]:
    assigned, required = assignment(request)
    if assigned is not None:
        return assigned - {request.requester_id}
    tenant = request.tenant_id
    bindings = await db.execute(
        select(RoleBindingModel, RoleModel)
        .join(RoleModel, RoleModel.id == RoleBindingModel.role_id)
        .where(RoleModel.tenant_id == tenant, RoleBindingModel.tenant_id == tenant)
    )
    users = await db.scalars(select(User).where(User.tenant_id == tenant, User.is_active.is_(True)))
    people = {str(u.id): u for u in users}
    result = {uid for uid, u in people.items() if u.is_superuser}
    groups: dict[str, set[str]] = {}
    for member in await db.scalars(
        select(UserGroupMembershipModel).where(UserGroupMembershipModel.tenant_id == tenant)
    ):
        groups.setdefault(member.group_id, set()).add(str(member.user_id))
    for binding, role in bindings:
        if not has_any_permission(
            expand_legacy_admin_permissions(role_permissions(role)), *required
        ):
            continue
        ids = (
            groups.get(binding.subject_id, set())
            if binding.subject_type == "user_group"
            else {binding.subject_id}
        )
        for uid in ids & people.keys():
            person = people[uid]
            org = person.active_organization_id or person.organization_id
            if binding.scope_type == "system" or (org and binding.organization_id in (None, org)):
                result.add(uid)
    return result - {request.requester_id}


async def deliver(
    db: AsyncSession, tenant: str, event: str, key: str, ids: set[str], *, review: bool
) -> None:
    route = "/console/approvals" if review else "/workspace/requests"
    payload = {
        "resource_type": "workflow_request",
        "resource_id": key,
        "deep_link": route + "?" + urlencode({"requestId": key}),
    }
    for uid in ids:
        db.add(
            InAppMessage(
                tenant_id=tenant,
                recipient_user_id=uid,
                event_type=event,
                title=event,
                body_json=json.dumps(payload),
            )
        )
    await enqueue_notification_event(
        db=db, tenant_id=tenant, event_type=event, payload=payload, commit=False
    )


async def notify_request(db: AsyncSession, event: str, request: WorkflowRequestRecord) -> None:
    review = event in {"workflow.request.submitted", "workflow.request.step_approved"}
    if review or event in {"workflow.request.approved", "workflow.request.rejected"}:
        ids = await recipients(db, request) if review else {request.requester_id}
        await deliver(db, request.tenant_id, event, request.id, ids, review=review)


async def notify_expiring(db: AsyncSession) -> None:
    now = datetime.now(UTC)
    grant = JitGrantModel
    sent = (
        select(InAppMessage.id)
        .where(
            InAppMessage.tenant_id == grant.tenant_id,
            InAppMessage.event_type == EXPIRING,
            InAppMessage.recipient_user_id == grant.subject_id,
            InAppMessage.body_json.contains(grant.workflow_request_id),
        )
        .exists()
    )
    rows = await db.scalars(
        select(grant)
        .where(
            grant.status.in_(["active", "used"]),
            grant.action == "session.connect",
            grant.expires_at > now,
            grant.expires_at <= now + timedelta(minutes=5),
            ~sent,
        )
        .with_for_update(skip_locked=True)
        .limit(100)
    )
    for row in rows:
        await deliver(
            db, row.tenant_id, EXPIRING, row.workflow_request_id, {row.subject_id}, review=False
        )
