"""Workflow/JIT request API routes."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_body_reason, audit_reason
from app.api.audits.service import audit_service
from app.api.batch import MAX_BATCH_SIZE, BatchReason, BatchResult, run_batch
from app.api.sessions.routes import get_session_revoker
from app.api.workflows.notifications import can_decide
from app.api.workflows.schemas import (
    ApprovalPolicyCreate,
    ApprovalPolicyListResponse,
    ApprovalPolicyResponse,
    JitGrantListResponse,
    JitGrantResponse,
    TicketFlowCreate,
    TicketFlowListResponse,
    TicketFlowResponse,
    TicketFlowUpdate,
    WorkflowDecisionRequest,
    WorkflowRejectRequest,
    WorkflowRequestCreate,
    WorkflowRequestListResponse,
    WorkflowRequestResponse,
    WorkflowRevokeRequest,
)
from app.api.workflows.service import (
    SQLAlchemyWorkflowStore,
    WorkflowRequestRecord,
    WorkflowService,
)
from app.connectors.host_key_trust import HostKeyTrustService
from app.core.database import AsyncSessionLocal, get_db, get_read_db
from app.core.deps import current_login_user, current_user
from app.models.session import SessionModel
from app.policy.decision import PolicyDecisionService
from app.policy.schemas import PolicyDecisionRequest, PolicyDecisionResponse
from app.rbac.permissions import require_permission_or_403
from app.services.http_public_error import CLIENT_PUBLIC_ERROR_CODES, client_public_error
from app.services.safe_exception import log_redacted_exception
from app.services.session_events import notify_sessions_where
from app.workflows.audit import WorkflowAuditSink
from app.workflows.repository import SQLAlchemyWorkflowRepository
from app.workflows.ticket_flows import TicketFlowRepository, TicketFlowSnapshot

router = APIRouter(prefix="/workflows", tags=["Workflow/JIT"])
logger = logging.getLogger(__name__)

_workflow_audit_sink = WorkflowAuditSink(audit_service)
_host_key_trust = HostKeyTrustService(session_factory=AsyncSessionLocal)


def _ticket_flow_loader(
    db: AsyncSession,
) -> Callable[[str, str], Awaitable[TicketFlowSnapshot | None]]:
    repo = TicketFlowRepository(db)

    async def loader(tenant_id: str, flow_type: str = "asset_grant") -> TicketFlowSnapshot | None:
        return await repo.get_enabled_flow(tenant_id=tenant_id, flow_type=flow_type)

    return loader


def get_workflow_service(db: AsyncSession = Depends(get_db)) -> WorkflowService:
    return WorkflowService(
        store=SQLAlchemyWorkflowStore(db),
        audit_sink=_workflow_audit_sink,
        session_revoker=get_session_revoker(),
        ticket_flow_loader=_ticket_flow_loader(db),
    )


def get_read_workflow_service(db: AsyncSession = Depends(get_read_db)) -> WorkflowService:
    return WorkflowService(
        store=SQLAlchemyWorkflowStore(db),
        audit_sink=_workflow_audit_sink,
        session_revoker=get_session_revoker(),
        ticket_flow_loader=_ticket_flow_loader(db),
    )


@router.get("/ticket-flows", response_model=TicketFlowListResponse)
async def list_ticket_flows(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> TicketFlowListResponse:
    _require_workflow_admin_permission(user)
    repo = TicketFlowRepository(db)
    flows = await repo.list_flows(tenant_id=str(user.get("tenant_id", "default")))
    items = [TicketFlowResponse.from_snapshot(flow) for flow in flows]
    return TicketFlowListResponse(items=items, total=len(items))


@router.post(
    "/ticket-flows",
    response_model=TicketFlowResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(audit_reason, scope="function")],
)
async def create_ticket_flow(
    data: TicketFlowCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> TicketFlowResponse:
    _require_workflow_admin_permission(user)
    repo = TicketFlowRepository(db)
    try:
        flow = await repo.create_flow(
            tenant_id=str(user.get("tenant_id", "default")),
            name=data.name,
            enabled=data.enabled,
            levels=[level.approver_user_ids for level in data.levels],
            flow_type=data.flow_type,
        )
    except ValueError as exc:
        raise _ticket_flow_value_error_to_http(exc) from exc
    await db.commit()
    return TicketFlowResponse.from_snapshot(flow)


@router.patch("/ticket-flows/{flow_id}", response_model=TicketFlowResponse, dependencies=[Depends(audit_reason, scope="function")])
async def update_ticket_flow(
    flow_id: str,
    data: TicketFlowUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> TicketFlowResponse:
    _require_workflow_admin_permission(user)
    repo = TicketFlowRepository(db)
    try:
        flow = await repo.update_flow(
            flow_id,
            tenant_id=str(user.get("tenant_id", "default")),
            name=data.name,
            enabled=data.enabled,
            levels=[level.approver_user_ids for level in data.levels],
        )
    except ValueError as exc:
        raise _ticket_flow_value_error_to_http(exc) from exc
    await db.commit()
    return TicketFlowResponse.from_snapshot(flow)


@router.delete("/ticket-flows/{flow_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(audit_reason, scope="function")])
async def delete_ticket_flow(
    flow_id: str,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> None:
    _require_workflow_admin_permission(user)
    repo = TicketFlowRepository(db)
    try:
        await repo.delete_flow(flow_id, tenant_id=str(user.get("tenant_id", "default")))
    except ValueError as exc:
        raise _ticket_flow_value_error_to_http(exc) from exc
    await db.commit()


def _ticket_flow_value_error_to_http(exc: ValueError) -> HTTPException:
    detail = _public_detail("ticket flow rejected", exc)
    if detail == "TICKET_FLOW_NOT_FOUND":
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)
    if detail == "TICKET_FLOW_IN_PROGRESS":
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="有进行中的工单")
    if detail == "TICKET_FLOW_TYPE_INVALID":
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="不支持的审批流类型")
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


@router.get("/approval-policies", response_model=ApprovalPolicyListResponse)
async def list_approval_policies(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> ApprovalPolicyListResponse:
    _require_workflow_admin_permission(user)
    repo = SQLAlchemyWorkflowRepository(db)
    policies = await repo.list_approval_policies(tenant_id=str(user.get("tenant_id", "default")))
    items = [ApprovalPolicyResponse.from_model(policy) for policy in policies]
    return ApprovalPolicyListResponse(items=items, total=len(items))


@router.post(
    "/approval-policies",
    response_model=ApprovalPolicyResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(audit_reason, scope="function")],
)
async def create_approval_policy(
    data: ApprovalPolicyCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> ApprovalPolicyResponse:
    _require_workflow_admin_permission(user)
    repo = SQLAlchemyWorkflowRepository(db)
    policy = await repo.create_approval_policy(
        tenant_id=str(user.get("tenant_id", "default")),
        resource_selector=data.resource_selector,
        dsl_conditions=data.dsl_conditions,
        action_selector=data.action_selector,
        approver_subject_ids=data.approver_subject_ids,
        approver_mode=data.approver_mode,
        require_mfa_for_requester=data.require_mfa_for_requester,
        require_mfa_for_approver=data.require_mfa_for_approver,
        max_grant_ttl_seconds=data.max_grant_ttl_seconds,
        terminal_mode=data.terminal_mode,
        approval_max_uses=data.approval_max_uses,
        allow_self_approval=data.allow_self_approval,
        risk_level=data.risk_level,
        rollout_percentage=data.rollout_percentage,
    )
    await db.commit()
    await db.refresh(policy)
    return ApprovalPolicyResponse.from_model(policy)


@router.post(
    "/approval-policies/{policy_id}/versions",
    response_model=ApprovalPolicyResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(audit_reason, scope="function")],
)
async def create_approval_policy_version(
    policy_id: str,
    data: ApprovalPolicyCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> ApprovalPolicyResponse:
    _require_workflow_admin_permission(user)
    repo = SQLAlchemyWorkflowRepository(db)
    try:
        policy = await repo.create_approval_policy_version(
            tenant_id=str(user.get("tenant_id", "default")),
            policy_id=policy_id,
            resource_selector=data.resource_selector,
            dsl_conditions=data.dsl_conditions,
            action_selector=data.action_selector,
            approver_subject_ids=data.approver_subject_ids,
            approver_mode=data.approver_mode,
            require_mfa_for_requester=data.require_mfa_for_requester,
            require_mfa_for_approver=data.require_mfa_for_approver,
            max_grant_ttl_seconds=data.max_grant_ttl_seconds,
            terminal_mode=data.terminal_mode,
            approval_max_uses=data.approval_max_uses,
            allow_self_approval=data.allow_self_approval,
            risk_level=data.risk_level,
            rollout_percentage=data.rollout_percentage,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="APPROVAL_POLICY_NOT_FOUND"
        ) from exc
    await db.commit()
    await db.refresh(policy)
    return ApprovalPolicyResponse.from_model(policy)


@router.post(
    "/approval-policies/{policy_id}/rollback",
    response_model=ApprovalPolicyResponse,
    dependencies=[Depends(audit_reason, scope="function")],
)
async def rollback_approval_policy(
    policy_id: str,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> ApprovalPolicyResponse:
    _require_workflow_admin_permission(user)
    repo = SQLAlchemyWorkflowRepository(db)
    try:
        policy = await repo.rollback_approval_policy(
            tenant_id=str(user.get("tenant_id", "default")),
            policy_id=policy_id,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="APPROVAL_POLICY_NOT_FOUND"
        ) from exc
    await db.commit()
    await db.refresh(policy)
    return ApprovalPolicyResponse.from_model(policy)


@router.post("/approval-policies/simulate", response_model=PolicyDecisionResponse)
async def simulate_approval_policy(
    data: PolicyDecisionRequest,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> PolicyDecisionResponse:
    _require_workflow_admin_permission(user)
    tenant_id = str(user.get("tenant_id", "default"))
    repo = SQLAlchemyWorkflowRepository(db)
    policies = await repo.list_approval_policies(tenant_id=tenant_id)
    request = data.model_copy(
        update={
            "subject": data.subject.model_copy(update={"tenant_id": tenant_id}),
            "resource": data.resource.model_copy(update={"tenant_id": tenant_id}),
        },
    )
    return PolicyDecisionService(rules=[], approval_policies=policies).evaluate(request)


async def _response(service: WorkflowService, record: WorkflowRequestRecord, user: dict[str, Any]) -> WorkflowRequestResponse:
    if isinstance(service.store, SQLAlchemyWorkflowStore):
        await service.store.describe([record])
    item = WorkflowRequestResponse.from_record(record)
    item.can_decide = can_decide(record, user)
    return item


@router.post(
    "/requests",
    response_model=WorkflowRequestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_workflow_request(
    data: WorkflowRequestCreate,
    user: dict[str, Any] = Depends(current_user),
    service: WorkflowService = Depends(get_workflow_service),
    db: AsyncSession = Depends(get_db),
) -> WorkflowRequestResponse:
    metadata = await _host_key_trust.overlay_request_metadata(
        tenant_id=str(user.get("tenant_id", "default")),
        asset_id=data.asset_id,
        protocol=data.protocol,
        metadata=dict(data.metadata),
        db=db,
    )
    request = await service.create_request(
        actor=user,
        asset_id=data.asset_id,
        account_id=data.account_id,
        protocol=data.protocol,
        action=data.action,
        reason=data.reason,
        requested_ttl_seconds=data.requested_ttl_seconds,
        metadata=metadata,
    )
    return await _response(service, request, user)


@router.get("/requests", response_model=WorkflowRequestListResponse)
async def list_workflow_requests(
    user: dict[str, Any] = Depends(current_user),
    service: WorkflowService = Depends(get_read_workflow_service),
) -> WorkflowRequestListResponse:
    records = await service.list_requests(actor=user)

    if isinstance(service.store, SQLAlchemyWorkflowStore):
        await service.store.describe(records)
    items = [WorkflowRequestResponse.from_record(record) for record in records]
    for item, row in zip(items, records, strict=True):
        item.can_decide = can_decide(row, user)
    return WorkflowRequestListResponse(items=items, total=len(items), pending_mine_count=sum(bool(item.can_decide) for item in items))


@router.get("/requests/{request_id}", response_model=WorkflowRequestResponse)
async def get_workflow_request(
    request_id: str,
    user: dict[str, Any] = Depends(current_user),
    service: WorkflowService = Depends(get_read_workflow_service),
) -> WorkflowRequestResponse:
    record = await service.get_request_for_actor(
        request_id,
        actor=user,
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="WORKFLOW_REQUEST_NOT_FOUND"
        )
    return await _response(service, record, user)


@router.post("/requests/{request_id}/submit", response_model=WorkflowRequestResponse)
async def submit_workflow_request(
    request_id: str,
    user: dict[str, Any] = Depends(current_user),
    service: WorkflowService = Depends(get_workflow_service),
) -> WorkflowRequestResponse:
    try:
        record = await service.submit_request(
            request_id,
            actor_id=str(user["id"]),
            tenant_id=str(user.get("tenant_id", "default")),
            actor=user,
        )
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_public_detail("workflow permission rejected", exc),
        ) from exc
    except ValueError as exc:
        raise _value_error_to_http(exc) from exc
    return await _response(service, record, user)


async def _approve(
    service: WorkflowService, db: AsyncSession, user: dict[str, Any], request_id: str,
    data: WorkflowDecisionRequest,
) -> WorkflowRequestRecord:
    try:
        record = await service.approve_request(
            request_id,
            actor=user,
            decision_reason=data.decision_reason,
            grant_ttl_seconds=data.grant_ttl_seconds,
        )
        if record.status.value == "approved":
            await _host_key_trust.apply_workflow_decision(
                tenant_id=record.tenant_id,
                asset_id=record.asset_id,
                approved=True,
                metadata=record.metadata,
                workflow_request_id=record.id,
                db=db,
            )
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_public_detail("workflow permission rejected", exc),
        ) from exc
    except ValueError as exc:
        raise _value_error_to_http(exc) from exc
    return record


async def _reject(
    service: WorkflowService, db: AsyncSession, user: dict[str, Any], request_id: str,
    decision_reason: str,
) -> WorkflowRequestRecord:
    try:
        record = await service.reject_request(
            request_id,
            actor=user,
            decision_reason=decision_reason,
        )
        await _host_key_trust.apply_workflow_decision(
            tenant_id=record.tenant_id,
            asset_id=record.asset_id,
            approved=False,
            metadata=record.metadata,
            workflow_request_id=record.id,
            db=db,
        )
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_public_detail("workflow permission rejected", exc),
        ) from exc
    except ValueError as exc:
        raise _value_error_to_http(exc) from exc
    return record


class WorkflowBatchDecision(BatchReason):
    ids: list[str] = Field(min_length=1, max_length=MAX_BATCH_SIZE)
    decision: Literal["approve", "reject"]
    grant_ttl_seconds: int = Field(default=1800, gt=0, le=86_400)


@router.post("/requests/batch-decision", dependencies=[Depends(audit_body_reason, scope="function")])
async def batch_decide_workflow_requests(
    data: WorkflowBatchDecision,
    user: dict[str, Any] = Depends(current_login_user),
    service: WorkflowService = Depends(get_workflow_service),
    db: AsyncSession = Depends(get_db),
) -> BatchResult[str]:
    async def decide(request_id: str) -> str:
        if data.decision == "approve":
            decision = WorkflowDecisionRequest(
                decision_reason=data.reason, grant_ttl_seconds=data.grant_ttl_seconds
            )
            record = await _approve(service, db, user, request_id, decision)
        else:
            record = await _reject(service, db, user, request_id, data.reason)
        return record.status.value

    return await run_batch(
        db, user, data.ids, decide,
        action=f"workflow.batch_{data.decision}", resource_type="workflow_request",
        reason=data.reason,
    )


@router.post("/requests/{request_id}/approve", response_model=WorkflowRequestResponse, dependencies=[Depends(audit_body_reason, scope="function")])
async def approve_workflow_request(
    request_id: str,
    data: WorkflowDecisionRequest,
    user: dict[str, Any] = Depends(current_login_user),
    service: WorkflowService = Depends(get_workflow_service),
    db: AsyncSession = Depends(get_db),
) -> WorkflowRequestResponse:
    record = await _approve(service, db, user, request_id, data)
    return await _response(service, record, user)


@router.post("/requests/{request_id}/reject", response_model=WorkflowRequestResponse, dependencies=[Depends(audit_body_reason, scope="function")])
async def reject_workflow_request(
    request_id: str,
    data: WorkflowRejectRequest,
    user: dict[str, Any] = Depends(current_login_user),
    service: WorkflowService = Depends(get_workflow_service),
    db: AsyncSession = Depends(get_db),
) -> WorkflowRequestResponse:
    record = await _reject(service, db, user, request_id, data.decision_reason)
    return await _response(service, record, user)


@router.post("/requests/{request_id}/revoke", response_model=WorkflowRequestResponse, dependencies=[Depends(audit_body_reason, scope="function")])
async def revoke_workflow_request(
    request_id: str,
    data: WorkflowRevokeRequest,
    user: dict[str, Any] = Depends(current_login_user),
    service: WorkflowService = Depends(get_workflow_service),
    db: AsyncSession = Depends(get_db),
) -> WorkflowRequestResponse:
    try:
        record = await service.revoke_request(request_id, actor=user, reason=data.reason)
        if record.grant_id:
            await notify_sessions_where(
                db,
                SessionModel.tenant_id == record.tenant_id,
                SessionModel.jit_grant_id == record.grant_id,
            )
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_public_detail("workflow permission rejected", exc),
        ) from exc
    except ValueError as exc:
        raise _value_error_to_http(exc) from exc
    return await _response(service, record, user)


@router.get("/grants/active", response_model=JitGrantListResponse)
async def list_active_jit_grants(
    include_recent_inactive: bool = False,
    user: dict[str, Any] = Depends(current_user),
    service: WorkflowService = Depends(get_read_workflow_service),
) -> JitGrantListResponse:
    records = await service.list_active_grants(actor=user, include_recent_inactive=include_recent_inactive)
    items = [JitGrantResponse.from_record(record) for record in records]
    return JitGrantListResponse(items=items, total=len(items))


def _value_error_to_http(exc: ValueError) -> HTTPException:
    detail = _public_detail("workflow request rejected", exc)
    status_code = (
        status.HTTP_404_NOT_FOUND
        if detail in {"WORKFLOW_REQUEST_NOT_FOUND"}
        else status.HTTP_400_BAD_REQUEST
    )
    return HTTPException(status_code=status_code, detail=detail)


def _public_detail(message: str, exc: BaseException) -> str:
    log_redacted_exception(logger, message, exc, allowlist=CLIENT_PUBLIC_ERROR_CODES)
    return client_public_error(exc)


def _require_workflow_admin_permission(user: dict[str, Any]) -> None:
    require_permission_or_403(user, "workflow:admin")


@router.post(
    "/asset-login-reviews",
    response_model=WorkflowRequestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_asset_login_review(
    data: WorkflowRequestCreate,
    user: dict[str, Any] = Depends(current_user),
    service: WorkflowService = Depends(get_workflow_service),
) -> WorkflowRequestResponse:
    """资产连接拦截后的主动申请：开/复用 asset_login_review 工单。"""

    from app.core.database import get_db as _get_db  # noqa: F401 — db via service store
    from app.policy.repository import build_tenant_policy_service
    from app.policy.schemas import (
        PolicyDecision,
        PolicyDecisionRequest,
        ResourceRef,
        SubjectRef,
    )
    from app.tenancy.scope import actor_scope_from_user

    actor = {
        "id": str(user["id"]),
        "username": str(user.get("username") or ""),
        "tenant_id": str(user.get("tenant_id", "default")),
        "permissions": list(user.get("permissions") or []),
    }
    # Resolve reviewers from current LoginAssetAcl review hit when possible.
    reviewers: list[str] = []
    matched_acl_id = ""
    try:
        from sqlalchemy.ext.asyncio import AsyncSession

        db = service.store._session  # type: ignore[attr-defined]
        if isinstance(db, AsyncSession):
            policy = await build_tenant_policy_service(db, actor_scope_from_user(user))
            decision = policy.evaluate(
                PolicyDecisionRequest(
                    subject=SubjectRef(
                        id=str(actor["id"]),
                        tenant_id=str(actor["tenant_id"]),
                    ),
                    action="session.connect",
                    resource=ResourceRef(
                        id=data.asset_id,
                        type="asset",
                        tenant_id=str(actor["tenant_id"]),
                    ),
                    context={
                        "account_id": data.account_id,
                        "protocol": data.protocol,
                    },
                    connector_trusted=True,
                )
            )
            if (
                decision.decision == PolicyDecision.DENY
                and decision.reason_code == "LOGIN_ASSET_ACL_REVIEW_REQUIRED"
            ):
                obligations = decision.obligations or {}
                raw = obligations.get("reviewer_subject_ids") or []
                if isinstance(raw, list):
                    reviewers = [str(item) for item in raw]
                matched_acl_id = str(obligations.get("matched_acl_id") or "")
    except Exception:
        reviewers = []
        matched_acl_id = ""

    request = await service.ensure_asset_login_review_ticket(
        actor=actor,
        asset_id=data.asset_id,
        account_id=data.account_id,
        protocol=data.protocol,
        reviewer_subject_ids=reviewers,
        matched_acl_id=matched_acl_id,
    )
    return await _response(service, request, user)
