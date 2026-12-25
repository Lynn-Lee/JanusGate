"""Workflow/JIT 领域模型：状态枚举、状态迁移表与 pydantic 记录（E-4a 拆分）。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

MAX_GRANT_TTL_SECONDS = 86_400


class WorkflowRequestStatus(StrEnum):
    DRAFT = "draft"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    REVOKED = "revoked"


class JitGrantStatus(StrEnum):
    ACTIVE = "active"
    USED = "used"
    EXPIRED = "expired"
    REVOKED = "revoked"


WORKFLOW_TRANSITIONS: dict[WorkflowRequestStatus, set[WorkflowRequestStatus]] = {
    WorkflowRequestStatus.DRAFT: {WorkflowRequestStatus.PENDING},
    WorkflowRequestStatus.PENDING: {
        WorkflowRequestStatus.APPROVED,
        WorkflowRequestStatus.REJECTED,
        WorkflowRequestStatus.EXPIRED,
        WorkflowRequestStatus.REVOKED,
    },
    WorkflowRequestStatus.APPROVED: {
        WorkflowRequestStatus.EXPIRED,
        WorkflowRequestStatus.REVOKED,
    },
    WorkflowRequestStatus.REJECTED: set(),
    WorkflowRequestStatus.EXPIRED: set(),
    WorkflowRequestStatus.REVOKED: set(),
}


class TicketStepRecord(BaseModel):
    approver_usernames: list[str] = Field(default_factory=list)
    id: str = ""
    level: int
    status: str = "not_started"
    approver_user_ids: list[str] = Field(default_factory=list)
    decided_by_id: str = ""
    decided_by_username: str = ""
    decided_at: datetime | None = None
    decision_reason: str = ""


class WorkflowRequestRecord(BaseModel):
    asset_name: str = ""
    asset_address: str = ""
    requester_name: str = ""
    target_account_name: str = ""
    approver_name: str = ""
    approver_names: list[str] = Field(default_factory=list)
    id: str
    tenant_id: str
    requester_id: str
    requester_username: str = ""
    asset_id: str
    account_id: str
    protocol: str
    action: str
    reason: str
    requested_ttl_seconds: int
    status: WorkflowRequestStatus = WorkflowRequestStatus.DRAFT
    created_at: datetime
    submitted_at: datetime | None = None
    decided_at: datetime | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    decision_reason: str = ""
    approver_id: str = ""
    approver_username: str = ""
    grant_id: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    ticket_flow_id: str = ""
    current_level: int = 0
    total_levels: int = 0
    steps: list[TicketStepRecord] = Field(default_factory=list)


class JitGrantRecord(BaseModel):
    id: str
    tenant_id: str
    workflow_request_id: str
    subject_id: str
    asset_id: str
    account_id: str
    protocol: str
    action: str
    status: JitGrantStatus = JitGrantStatus.ACTIVE
    issued_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None
    max_session_ttl_seconds: int
    constraints: dict[str, Any] = Field(
        default_factory=lambda: {"usage": "time-window", "max_uses": None, "used_count": 0}
    )
