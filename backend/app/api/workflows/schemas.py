"""Workflow/JIT API schemas."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.api.workflows.service import (
    JitGrantRecord,
    TicketStepRecord,
    WorkflowRequestRecord,
    WorkflowRequestStatus,
)
from app.models.workflow import ApprovalPolicyModel, ApproverMode
from app.policy.schemas import TerminalMode
from app.workflows.ticket_flows import TicketFlowSnapshot


class ApprovalPolicyCreate(BaseModel):
    resource_selector: dict[str, Any] = Field(default_factory=dict)
    dsl_conditions: dict[str, Any] = Field(default_factory=dict)
    action_selector: str = Field(min_length=1, max_length=120)
    approver_subject_ids: list[str] = Field(min_length=1)
    approver_mode: ApproverMode = ApproverMode.named_user
    require_mfa_for_requester: bool = False
    require_mfa_for_approver: bool = True
    max_grant_ttl_seconds: int = Field(default=1800, gt=0, le=86_400)
    terminal_mode: TerminalMode = "raw_pty"
    approval_max_uses: int | None = Field(default=None, gt=0, strict=True)
    allow_self_approval: bool = False
    risk_level: str = Field(default="medium", min_length=1, max_length=20)
    rollout_percentage: int = Field(default=100, ge=0, le=100)


class ApprovalPolicyResponse(BaseModel):
    id: str
    tenant_id: str
    policy_family_id: str
    version: int
    is_active: bool
    rollout_percentage: int
    resource_selector: dict[str, Any]
    action_selector: str
    approver_subject_ids: list[str]
    approver_mode: ApproverMode
    require_mfa_for_requester: bool
    require_mfa_for_approver: bool
    max_grant_ttl_seconds: int
    terminal_mode: TerminalMode
    approval_max_uses: int | None
    allow_self_approval: bool
    risk_level: str
    created_at: datetime | None
    updated_at: datetime | None

    @classmethod
    def from_model(cls, policy: ApprovalPolicyModel) -> ApprovalPolicyResponse:
        return cls(
            id=policy.id,
            tenant_id=policy.tenant_id,
            policy_family_id=policy.policy_family_id,
            version=policy.version,
            is_active=policy.is_active,
            rollout_percentage=policy.rollout_percentage,
            resource_selector=json.loads(policy.resource_selector_json),
            action_selector=policy.action_selector,
            approver_subject_ids=json.loads(policy.approver_subject_ids_json),
            approver_mode=policy.approver_mode,
            require_mfa_for_requester=policy.require_mfa_for_requester,
            require_mfa_for_approver=policy.require_mfa_for_approver,
            max_grant_ttl_seconds=policy.max_grant_ttl_seconds,
            terminal_mode=policy.terminal_mode or "raw_pty",
            approval_max_uses=policy.approval_max_uses,
            allow_self_approval=policy.allow_self_approval,
            risk_level=policy.risk_level,
            created_at=policy.created_at,
            updated_at=policy.updated_at,
        )


class ApprovalPolicyListResponse(BaseModel):
    items: list[ApprovalPolicyResponse]
    total: int


class WorkflowRequestCreate(BaseModel):
    asset_id: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    protocol: str = Field(min_length=1, max_length=32)
    action: str = Field(default="session.connect", min_length=1, max_length=120)
    reason: str = Field(min_length=1, max_length=500)
    requested_ttl_seconds: int = Field(gt=0, le=86_400)
    metadata: dict[str, Any] = Field(default_factory=dict)


class WorkflowDecisionRequest(BaseModel):
    decision_reason: str = Field(min_length=1, max_length=500, pattern=r"\S")
    grant_ttl_seconds: int = Field(default=1800, gt=0, le=86_400)


class WorkflowRejectRequest(BaseModel):
    decision_reason: str = Field(min_length=1, max_length=500, pattern=r"\S")


class WorkflowRevokeRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")


class TicketStepResponse(BaseModel):
    approver_usernames: list[str] = Field(default_factory=list)
    id: str = ""
    level: int
    status: str
    approver_user_ids: list[str]
    decided_by_id: str = ""
    decided_by_username: str = ""
    decided_at: datetime | None = None
    decision_reason: str = ""

    @classmethod
    def from_record(cls, record: TicketStepRecord) -> TicketStepResponse:
        return cls(**record.model_dump())


class WorkflowRequestResponse(BaseModel):
    can_decide: bool | None = None
    asset_name: str = ""
    asset_address: str = ""
    requester_name: str = ""
    target_account_name: str = ""
    approver_name: str = ""
    approver_names: list[str] = Field(default_factory=list)
    id: str
    tenant_id: str
    requester_id: str
    requester_username: str
    asset_id: str
    account_id: str
    protocol: str
    action: str
    reason: str
    requested_ttl_seconds: int
    status: WorkflowRequestStatus
    created_at: datetime
    submitted_at: datetime | None
    decided_at: datetime | None
    expires_at: datetime | None
    revoked_at: datetime | None
    decision_reason: str
    approver_id: str
    approver_username: str
    grant_id: str
    metadata: dict[str, Any]
    ticket_flow_id: str = ""
    current_level: int = 0
    total_levels: int = 0
    steps: list[TicketStepResponse] = []

    @classmethod
    def from_record(cls, record: WorkflowRequestRecord) -> WorkflowRequestResponse:
        data = record.model_dump()
        data["steps"] = [TicketStepResponse.from_record(step) for step in record.steps]
        return cls(**data)


class TicketFlowLevelInput(BaseModel):
    approver_user_ids: list[str] = Field(min_length=1, max_length=3)


class TicketFlowCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    flow_type: str = Field(default="asset_grant", min_length=1, max_length=40)
    enabled: bool = False
    levels: list[TicketFlowLevelInput] = Field(min_length=1, max_length=3)


class TicketFlowUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    enabled: bool = False
    levels: list[TicketFlowLevelInput] = Field(min_length=1, max_length=3)


class TicketFlowLevelResponse(BaseModel):
    level: int
    approver_user_ids: list[str]


class TicketFlowResponse(BaseModel):
    id: str
    name: str
    flow_type: str
    enabled: bool
    level_count: int
    levels: list[TicketFlowLevelResponse]

    @classmethod
    def from_snapshot(cls, flow: TicketFlowSnapshot) -> TicketFlowResponse:
        return cls(
            id=flow.id,
            name=flow.name,
            flow_type=flow.flow_type,
            enabled=flow.enabled,
            level_count=flow.level_count,
            levels=[
                TicketFlowLevelResponse(level=item.level, approver_user_ids=item.approver_user_ids)
                for item in flow.levels
            ],
        )


class TicketFlowListResponse(BaseModel):
    items: list[TicketFlowResponse]
    total: int


class WorkflowRequestListResponse(BaseModel):
    pending_mine_count: int = 0
    items: list[WorkflowRequestResponse]
    total: int


class JitGrantResponse(BaseModel):
    id: str
    tenant_id: str
    workflow_request_id: str
    subject_id: str
    asset_id: str
    account_id: str
    protocol: str
    action: str
    status: str
    issued_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    max_session_ttl_seconds: int
    constraints: dict[str, Any]
    max_uses: int | None = None
    used_count: int = 0
    remaining_uses: int | None = None

    @classmethod
    def from_record(cls, record: JitGrantRecord) -> JitGrantResponse:
        limit = record.constraints.get("max_uses")
        used = record.constraints.get("used_count", 0)
        return cls(
            **record.model_dump(), max_uses=limit, used_count=used,
            remaining_uses=max(0, limit - used) if limit else None,
        )


class JitGrantListResponse(BaseModel):
    items: list[JitGrantResponse]
    total: int
