"""Workflow/JIT SQLAlchemy 持久化 store（E-4a 拆分）。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import and_, case, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.workflows.notifications import can_decide, notify_request
from app.api.workflows.presentation import describe
from app.api.workflows.service_models import (
    JitGrantRecord,
    JitGrantStatus,
    TicketStepRecord,
    WorkflowRequestRecord,
    WorkflowRequestStatus,
)
from app.api.workflows.service_store import (
    RECENT_GRANT_WINDOW,
    _approval_input,
    _recent_inactive,
    _validate_grant_for_session,
)
from app.models.account import Account
from app.models.workflow import (
    JitGrantModel,
    TicketStepModel,
    WorkflowRequestModel,
)
from app.models.workflow import (
    JitGrantStatus as SQLAlchemyJitGrantStatus,
)
from app.models.workflow import (
    TicketStepStatus as SQLAlchemyTicketStepStatus,
)
from app.models.workflow import (
    WorkflowRequestStatus as SQLAlchemyWorkflowRequestStatus,
)
from app.policy.decision import PolicyDecisionService
from app.workflows.login_review import ASSET_LOGIN_ALLOW_ACTION, LOGIN_ALLOW_ACTION
from app.workflows.repository import SQLAlchemyWorkflowRepository
from app.workflows.ticket_flows import step_to_dict

_HAS_REMAINING_USES = or_(
    JitGrantModel.max_uses.is_(None), JitGrantModel.used_count < JitGrantModel.max_uses
)


class SQLAlchemyWorkflowStore:
    """WorkflowService store backed by SQLAlchemy persistence models."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def notify(self, event: str, request: WorkflowRequestRecord) -> None:
        await notify_request(self._session, event, request)

    async def session_constraints(self, request: WorkflowRequestRecord) -> tuple[int | None, str]:
        policies = await SQLAlchemyWorkflowRepository(self._session).list_approval_policies(
            tenant_id=request.tenant_id
        )
        if not policies:
            return None, "raw_pty"
        decision = _approval_input(request)
        if request.account_id.isdecimal() and request.asset_id.isdecimal():
            account = await self._session.scalar(select(Account).where(
                Account.tenant_id == request.tenant_id,
                Account.id == int(request.account_id),
                Account.asset_id == int(request.asset_id),
            ))
            if account is not None:
                decision.resource.organization_id = account.organization_id or ""
                decision.resource.team_id = account.team_id or ""
                decision.resource.project_id = account.project_id or ""
                decision.context["username"] = account.username
        return PolicyDecisionService(approval_policies=policies).session_constraints(decision)

    async def save_request(self, request: WorkflowRequestRecord) -> WorkflowRequestRecord:
        model = await self._request_model(request.id)
        if model is None:
            model = WorkflowRequestModel(
                id=request.id,
                tenant_id=request.tenant_id,
                requester_id=request.requester_id,
                requester_username=request.requester_username,
                resource_type="asset",
                asset_id=request.asset_id,
                account_id=request.account_id,
                protocol=request.protocol,
                action=request.action,
                reason=request.reason,
                requested_ttl_seconds=request.requested_ttl_seconds,
                status=SQLAlchemyWorkflowRequestStatus(request.status.value),
                created_at=request.created_at,
                metadata_json=json.dumps(request.metadata, sort_keys=True),
                ticket_flow_id=request.ticket_flow_id,
                current_level=request.current_level,
                total_levels=request.total_levels,
            )
            self._session.add(model)
        self._apply_request_record(model, request)
        await self._sync_steps(request)
        await self._session.flush()
        return await self._request_record(model)

    async def get_request(self, request_id: str) -> WorkflowRequestRecord | None:
        model = await self._request_model(request_id)
        if model is None:
            return None
        return await self._request_record(model)

    async def list_requests(
        self, *, tenant_id: str, requester_id: str | None, include_assigned: bool = False
    ) -> list[WorkflowRequestRecord]:
        stmt = select(WorkflowRequestModel).where(WorkflowRequestModel.tenant_id == tenant_id)
        if requester_id is not None:
            own = WorkflowRequestModel.requester_id == requester_id
            stmt = stmt.where(or_(own, WorkflowRequestModel.status == "pending") if include_assigned else own)
        result = await self._session.execute(stmt)
        records = await self._records(list(result.scalars()))
        if include_assigned and requester_id is not None:
            return [r for r in records if r.requester_id == requester_id or can_decide(r, {"id":requester_id})]
        return records

    async def save_grant(self, grant: JitGrantRecord) -> JitGrantRecord:
        model = await self._grant_model(grant.id)
        if model is None:
            model = JitGrantModel(
                id=grant.id,
                tenant_id=grant.tenant_id,
                workflow_request_id=grant.workflow_request_id,
                subject_id=grant.subject_id,
                asset_id=grant.asset_id,
                account_id=grant.account_id,
                protocol=grant.protocol,
                action=grant.action,
                status=SQLAlchemyJitGrantStatus(grant.status.value),
                issued_at=grant.issued_at,
                expires_at=grant.expires_at,
                max_session_ttl_seconds=grant.max_session_ttl_seconds,
                max_uses=grant.constraints.get("max_uses") or None,
                used_count=grant.constraints.get("used_count", 0),
            )
            self._session.add(model)
        self._apply_grant_record(model, grant)
        await self._session.flush()
        return self._grant_record(model)

    async def get_grant(self, grant_id: str) -> JitGrantRecord | None:
        model = await self._grant_model(grant_id)
        if model is None:
            return None
        return self._grant_record(model)

    async def expire_grant(self, grant_id: str, *, tenant_id: str, now: datetime) -> None:
        await self._session.execute(
            update(JitGrantModel).where(
                JitGrantModel.id == grant_id,
                JitGrantModel.tenant_id == tenant_id,
                JitGrantModel.status == SQLAlchemyJitGrantStatus.active,
                JitGrantModel.expires_at <= now,
            ).values(status=SQLAlchemyJitGrantStatus.expired).execution_options(synchronize_session=False)
        )

    async def list_active_grants(
        self,
        *,
        tenant_id: str,
        now: datetime,
        subject_id: str | None = None,
        recent_subject_id: str | None = None,
    ) -> list[JitGrantRecord]:
        active = and_(
            JitGrantModel.status == SQLAlchemyJitGrantStatus.active,
            JitGrantModel.expires_at > now,
            _HAS_REMAINING_USES,
        )
        visible = active
        if recent_subject_id is not None:
            recent = and_(
                JitGrantModel.subject_id == recent_subject_id,
                JitGrantModel.expires_at >= now - RECENT_GRANT_WINDOW,
                or_(
                    JitGrantModel.status == SQLAlchemyJitGrantStatus.used,
                    and_(
                        JitGrantModel.status.in_([
                            SQLAlchemyJitGrantStatus.active, SQLAlchemyJitGrantStatus.expired,
                        ]),
                        JitGrantModel.expires_at <= now,
                    ),
                ),
            )
            visible = or_(active, recent)
        stmt = select(JitGrantModel, active.label("active")).where(
            JitGrantModel.tenant_id == tenant_id, visible,
        )
        if subject_id is not None:
            stmt = stmt.where(JitGrantModel.subject_id == subject_id)
        result = await self._session.execute(stmt.execution_options(populate_existing=True))
        items = []
        for model, is_active in result:
            grant = self._grant_record(model)
            if is_active:
                items.append(grant)
            elif inactive := _recent_inactive(grant, now):
                items.append(inactive)
        return items

    async def reserve_grant_for_session(
        self,
        *,
        jit_grant_id: str,
        subject_id: str,
        tenant_id: str,
        asset_id: str,
        account_id: str,
        protocol: str,
        action: str,
        now: datetime,
        asset_login_grant_id: str = "",
    ) -> JitGrantRecord:
        result = await self._session.execute(
            select(JitGrantModel).where(
                JitGrantModel.id == jit_grant_id,
                JitGrantModel.tenant_id == tenant_id,
            ).with_for_update().execution_options(populate_existing=True)
        )
        model = result.scalar_one_or_none()
        if model is None:
            raise PermissionError("JIT_GRANT_NOT_FOUND")
        grant = self._grant_record(model)
        _validate_grant_for_session(
            grant,
            subject_id=subject_id,
            asset_id=asset_id,
            account_id=account_id,
            protocol=protocol,
            action=action,
            now=now,
        )
        # SQLite ignores FOR UPDATE. Increment and test the database value in one statement.
        next_count = JitGrantModel.used_count + 1
        updated = await self._session.scalar(
            update(JitGrantModel)
            .where(
                JitGrantModel.id == jit_grant_id,
                JitGrantModel.tenant_id == tenant_id,
                JitGrantModel.subject_id == subject_id,
                JitGrantModel.asset_id == asset_id,
                JitGrantModel.account_id == account_id,
                JitGrantModel.protocol == protocol,
                JitGrantModel.action == action,
                JitGrantModel.status == SQLAlchemyJitGrantStatus.active,
                JitGrantModel.expires_at > now,
                _HAS_REMAINING_USES,
            )
            .values(
                used_count=next_count,
                status=case(
                    (next_count >= JitGrantModel.max_uses, SQLAlchemyJitGrantStatus.used.value),
                    else_=SQLAlchemyJitGrantStatus.active.value,
                ),
            )
            .returning(JitGrantModel)
            .execution_options(synchronize_session=False, populate_existing=True)
        )
        if updated is None:
            await self._session.rollback()
            raise PermissionError("JIT_GRANT_RESERVATION_CONFLICT")
        if updated.status == SQLAlchemyJitGrantStatus.used:
            constraints = _json_dict(updated.constraints_json)
            constraints["used_at"] = now.isoformat()
            updated.constraints_json = json.dumps(constraints, sort_keys=True)
        if asset_login_grant_id:
            # The one-shot ACL review and the JIT use must commit or roll back together.
            review = await self._session.scalar(
                update(JitGrantModel).where(
                    JitGrantModel.id == asset_login_grant_id,
                    JitGrantModel.tenant_id == tenant_id,
                    JitGrantModel.subject_id == subject_id,
                    JitGrantModel.asset_id == asset_id,
                    JitGrantModel.action == ASSET_LOGIN_ALLOW_ACTION,
                    JitGrantModel.status == SQLAlchemyJitGrantStatus.active,
                    JitGrantModel.expires_at > now,
                    _HAS_REMAINING_USES,
                ).values(status=SQLAlchemyJitGrantStatus.used, used_count=JitGrantModel.used_count + 1)
                .returning(JitGrantModel.id).execution_options(synchronize_session=False)
            )
            if review is None:
                await self._session.rollback()
                raise PermissionError("JIT_GRANT_RESERVATION_CONFLICT")
        return self._grant_record(updated)

    async def commit(self) -> None:
        await self._session.commit()

    async def _request_model(self, request_id: str) -> WorkflowRequestModel | None:
        result = await self._session.execute(
            select(WorkflowRequestModel).where(WorkflowRequestModel.id == request_id)
        )
        return result.scalar_one_or_none()

    async def _grant_model(self, grant_id: str) -> JitGrantModel | None:
        result = await self._session.execute(
            select(JitGrantModel).where(JitGrantModel.id == grant_id).execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def _request_record(self, model: WorkflowRequestModel) -> WorkflowRequestRecord:
        return (await self._records([model]))[0]

    async def _records(self, models: list[WorkflowRequestModel]) -> list[WorkflowRequestRecord]:
        if not models:
            return []
        tenant = models[0].tenant_id
        ids = [m.id for m in models]
        grants = dict((await self._session.execute(
            select(JitGrantModel.workflow_request_id, JitGrantModel.id).where(
                JitGrantModel.tenant_id == tenant, JitGrantModel.workflow_request_id.in_(ids)
            ))).tuples().all())
        steps: dict[str, list[TicketStepRecord]] = {}
        for step in await self._session.scalars(select(TicketStepModel).where(
            TicketStepModel.tenant_id == tenant, TicketStepModel.workflow_request_id.in_(ids)
        ).order_by(TicketStepModel.level)):
            steps.setdefault(step.workflow_request_id, []).append(TicketStepRecord(**step_to_dict(step)))
        return [self._record(m, grants.get(m.id,""), steps.get(m.id, [])) for m in models]

    async def describe(self, records: list[WorkflowRequestRecord]) -> None:
        await describe(self._session, records)

    @staticmethod
    def _record(model: WorkflowRequestModel, grant_id: str, steps: list[TicketStepRecord]) -> WorkflowRequestRecord:
        return WorkflowRequestRecord(
            id=model.id,
            tenant_id=model.tenant_id,
            requester_id=model.requester_id,
            requester_username=model.requester_username,
            asset_id=model.asset_id,
            account_id=model.account_id,
            protocol=model.protocol,
            action=model.action,
            reason=model.reason,
            requested_ttl_seconds=model.requested_ttl_seconds,
            status=WorkflowRequestStatus(_enum_value(model.status)),
            created_at=model.created_at,
            submitted_at=model.submitted_at,
            decided_at=model.decided_at,
            expires_at=model.expires_at,
            revoked_at=model.revoked_at,
            decision_reason=model.decision_reason,
            approver_id=model.approver_id,
            approver_username=model.approver_username,
            grant_id=grant_id,
            metadata=_json_dict(model.metadata_json),
            ticket_flow_id=getattr(model, "ticket_flow_id", "") or "",
            current_level=int(getattr(model, "current_level", 0) or 0),
            total_levels=int(getattr(model, "total_levels", 0) or 0),
            steps=steps,
        )

    def _grant_record(self, model: JitGrantModel) -> JitGrantRecord:
        constraints = _json_dict(model.constraints_json)
        constraints["used_count"] = model.used_count
        constraints["max_uses"] = 0 if model.action == LOGIN_ALLOW_ACTION else model.max_uses
        return JitGrantRecord(
            id=model.id,
            tenant_id=model.tenant_id,
            workflow_request_id=model.workflow_request_id,
            subject_id=model.subject_id,
            asset_id=model.asset_id,
            account_id=model.account_id,
            protocol=model.protocol,
            action=model.action,
            status=JitGrantStatus(_enum_value(model.status)),
            issued_at=model.issued_at,
            expires_at=model.expires_at,
            revoked_at=model.revoked_at,
            max_session_ttl_seconds=model.max_session_ttl_seconds,
            constraints=constraints,
        )

    def _apply_request_record(
        self,
        model: WorkflowRequestModel,
        request: WorkflowRequestRecord,
    ) -> None:
        model.tenant_id = request.tenant_id
        model.requester_id = request.requester_id
        model.requester_username = request.requester_username
        model.asset_id = request.asset_id
        model.account_id = request.account_id
        model.protocol = request.protocol
        model.action = request.action
        model.reason = request.reason
        model.requested_ttl_seconds = request.requested_ttl_seconds
        model.status = SQLAlchemyWorkflowRequestStatus(request.status.value)
        model.created_at = request.created_at
        model.submitted_at = request.submitted_at
        model.decided_at = request.decided_at
        model.expires_at = request.expires_at
        model.revoked_at = request.revoked_at
        model.decision_reason = request.decision_reason
        model.approver_id = request.approver_id
        model.approver_username = request.approver_username
        model.metadata_json = json.dumps(request.metadata, sort_keys=True)
        model.ticket_flow_id = request.ticket_flow_id
        model.current_level = request.current_level
        model.total_levels = request.total_levels

    def _apply_grant_record(self, model: JitGrantModel, grant: JitGrantRecord) -> None:
        model.tenant_id = grant.tenant_id
        model.workflow_request_id = grant.workflow_request_id
        model.subject_id = grant.subject_id
        model.asset_id = grant.asset_id
        model.account_id = grant.account_id
        model.protocol = grant.protocol
        model.action = grant.action
        model.status = SQLAlchemyJitGrantStatus(grant.status.value)
        model.issued_at = grant.issued_at
        model.expires_at = grant.expires_at
        model.revoked_at = grant.revoked_at
        model.max_session_ttl_seconds = grant.max_session_ttl_seconds
        constraints = grant.constraints.copy()
        constraints.pop("max_uses", None)
        count = constraints.pop("used_count", 0)
        if grant.action != "session.connect":
            model.used_count = count
        model.constraints_json = json.dumps(constraints, sort_keys=True)

    async def _sync_steps(self, request: WorkflowRequestRecord) -> None:
        if not request.steps and not request.ticket_flow_id:
            return
        existing = await self._session.execute(
            select(TicketStepModel).where(
                TicketStepModel.workflow_request_id == request.id,
                TicketStepModel.tenant_id == request.tenant_id,
            )
        )
        by_level = {int(step.level): step for step in existing.scalars().all()}
        for step in request.steps:
            model = by_level.get(step.level)
            if model is None:
                model = TicketStepModel(
                    id=step.id or f"ts_{uuid.uuid4().hex}",
                    tenant_id=request.tenant_id,
                    workflow_request_id=request.id,
                    ticket_flow_id=request.ticket_flow_id,
                    level=step.level,
                    status=SQLAlchemyTicketStepStatus(step.status),
                    approver_user_ids_json=json.dumps(step.approver_user_ids, sort_keys=True),
                    decided_by_id=step.decided_by_id,
                    decided_by_username=step.decided_by_username,
                    decided_at=step.decided_at,
                    decision_reason=step.decision_reason,
                )
                self._session.add(model)
            else:
                model.status = SQLAlchemyTicketStepStatus(step.status)
                model.approver_user_ids_json = json.dumps(step.approver_user_ids, sort_keys=True)
                model.decided_by_id = step.decided_by_id
                model.decided_by_username = step.decided_by_username
                model.decided_at = step.decided_at
                model.decision_reason = step.decision_reason
                model.ticket_flow_id = request.ticket_flow_id


def _json_dict(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _enum_value(value: Any) -> str:
    return str(getattr(value, "value", value))
