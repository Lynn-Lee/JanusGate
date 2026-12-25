"""Session Gateway 领域模型：状态枚举/迁移表与 pydantic 记录（E-4a 拆分）。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from app.policy.schemas import TerminalMode

EMPTY_ID = ""


class PolicyDeniedError(PermissionError):
    """PermissionError with policy code/obligations for route handlers."""

    def __init__(self, reason_code: str, obligations: dict[str, Any] | None = None) -> None:
        super().__init__(reason_code)
        self.code = reason_code
        self.obligations = obligations or {}


class SessionStatus(StrEnum):
    ISSUED = "issued"
    EXPIRED = "expired"
    REQUESTED = "requested"
    AUTHORIZED = "authorized"
    CONNECTING = "connecting"
    ACTIVE = "active"
    CLOSING = "closing"
    CLOSED = "closed"
    FAILED = "failed"


ALLOWED_TRANSITIONS: dict[SessionStatus, set[SessionStatus]] = {
    SessionStatus.EXPIRED: set(),
    SessionStatus.ISSUED: {SessionStatus.CLOSING, SessionStatus.CLOSED, SessionStatus.FAILED},
    SessionStatus.REQUESTED: {SessionStatus.AUTHORIZED, SessionStatus.FAILED, SessionStatus.CLOSED},
    SessionStatus.AUTHORIZED: {
        SessionStatus.CONNECTING,
        SessionStatus.FAILED,
        SessionStatus.CLOSED,
    },
    SessionStatus.CONNECTING: {SessionStatus.ISSUED, SessionStatus.ACTIVE, SessionStatus.FAILED, SessionStatus.CLOSING},
    SessionStatus.ACTIVE: {SessionStatus.CLOSING, SessionStatus.FAILED},
    SessionStatus.CLOSING: {SessionStatus.CLOSED, SessionStatus.FAILED},
    SessionStatus.CLOSED: set(),
    SessionStatus.FAILED: set(),
}


class ConnectionToken(BaseModel):
    permanent: bool = False
    session_id: str = ""
    organization_id: str = ""
    token_id: str
    subject_id: str
    tenant_id: str = ""
    asset_id: str
    account_id: str
    protocol: str = ""
    action: str = "session.connect"
    jit_grant_id: str = ""
    workflow_request_id: str = ""
    connector_id: str
    expires_at: datetime


class ConnectionTokenIssue(BaseModel):
    connection_token: str
    expires_at: datetime
    subject_id: str
    tenant_id: str
    asset_id: str
    account_id: str
    protocol: str
    action: str
    jit_grant_id: str
    workflow_request_id: str


class SessionRecord(BaseModel):
    terminal_mode: TerminalMode = "raw_pty"
    id: str
    subject_id: str
    tenant_id: str = "default"
    asset_id: str
    account_id: str
    connector_id: str = ""
    protocol: str
    status: SessionStatus = SessionStatus.REQUESTED
    connection_token_id: str
    connector_session_id: str = ""
    connection_url: str = ""
    gateway_context: dict[str, str] | None = None
    client_ip: str = ""
    client_ip_source: str = ""
    workflow_request_id: str = ""
    jit_grant_id: str = ""
    created_at: datetime
    updated_at: datetime
    closed_at: datetime | None = None
    failure_reason: str = ""
    owner_instance_id: str | None = None
    attach_id: str | None = None
    last_heartbeat_at: datetime | None = None
    close_reason: str | None = None
    audit_event_ids: list[str] = Field(default_factory=list)


class ConnectorDispatchRequest(BaseModel):
    """Identity a connector needs to open a real channel for one session.

    Carries identity only (no credentials): the connector resolves the target and
    credential on its own side. This mirrors the process boundary — in production
    ``ConnectorScheduler.dispatch`` is an RPC to a remote connector.
    """

    session_id: str
    connector_id: str
    tenant_id: str
    subject_id: str
    asset_id: str
    account_id: str
    protocol: str
    pod: str = ""
    container: str = ""
    k8s_stream_mode: str = "pty"


class JitGrantSessionBinding(BaseModel):
    asset_login_grant_id: str = ""
    jit_grant_id: str
    workflow_request_id: str
    expires_at: datetime
    constraints: dict[str, Any] = Field(default_factory=dict)
