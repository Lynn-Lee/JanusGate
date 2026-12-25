"""Session Gateway request/response schemas."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.api.sessions.service import ConnectionTokenIssue, SessionRecord, SessionStatus
from app.policy.schemas import TerminalMode


class SessionCreateRequest(BaseModel):
    asset_id: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    protocol: str = Field(min_length=1, max_length=32)
    connection_token: str = Field(min_length=1)
    jit_grant_id: str | None = Field(default=None, max_length=64)
    pod: str = Field(default="", max_length=253)
    container: str = Field(default="", max_length=253)
    k8s_stream_mode: str = Field(default="pty", max_length=32)


class SessionConnectionTokenRequest(BaseModel):
    jit_grant_id: str | None = Field(default=None, min_length=1, max_length=64)
    asset_id: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    protocol: str = Field(min_length=1, max_length=32)
    action: str = Field(default="session.connect", min_length=1, max_length=64)


class GraphicalSessionTokenRequest(BaseModel):
    jit_grant_id: str | None = Field(default=None, min_length=1, max_length=64)
    asset_id: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    protocol: str = Field(min_length=1, max_length=8)


class GraphicalSessionTokenResponse(BaseModel):
    lease_id: str
    session_id: str
    ws_ticket: str
    graphical_ticket: str
    expires_at: str
    workflow_request_id: str
    asset_id: str
    account_id: str
    protocol: str


class SessionConnectionTokenResponse(BaseModel):
    connection_token: str
    expires_at: str
    jit_grant_id: str
    workflow_request_id: str
    asset_id: str
    account_id: str
    protocol: str
    action: str

    @classmethod
    def from_issue(cls, issue: ConnectionTokenIssue) -> SessionConnectionTokenResponse:
        return cls(
            connection_token=issue.connection_token,
            expires_at=issue.expires_at.isoformat(),
            jit_grant_id=issue.jit_grant_id,
            workflow_request_id=issue.workflow_request_id,
            asset_id=issue.asset_id,
            account_id=issue.account_id,
            protocol=issue.protocol,
            action=issue.action,
        )


class SessionCloseRequest(BaseModel):
    reason: str = Field(default="user_requested", min_length=1, max_length=200)


class SessionResponse(BaseModel):
    grant_expires_at: str | None = None
    idle_timeout_seconds: int | None = None
    terminal_mode: TerminalMode = "raw_pty"
    id: str
    asset_id: str
    account_id: str
    connector_id: str
    protocol: str
    status: SessionStatus
    connection_url: str
    workflow_request_id: str
    jit_grant_id: str
    created_at: str
    updated_at: str
    closed_at: str | None = None
    audit_event_ids: list[str]
    recording_ids: list[int]=Field(default_factory=list)

    @classmethod
    def from_record(cls, session: SessionRecord) -> SessionResponse:
        return cls(
            id=session.id,
            terminal_mode=session.terminal_mode,
            asset_id=session.asset_id,
            account_id=session.account_id,
            connector_id=session.connector_id,
            protocol=session.protocol,
            status=session.status,
            connection_url=session.connection_url,
            workflow_request_id=session.workflow_request_id,
            jit_grant_id=session.jit_grant_id,
            created_at=session.created_at.isoformat(),
            updated_at=session.updated_at.isoformat(),
            closed_at=session.closed_at.isoformat() if session.closed_at else None,
            audit_event_ids=session.audit_event_ids,
        )


class SessionListResponse(BaseModel):
    items: list[SessionResponse]
    total: int

    @classmethod
    def from_records(cls, sessions: list[SessionRecord]) -> SessionListResponse:
        items = [SessionResponse.from_record(session) for session in sessions]
        return cls(items=items, total=len(items))
