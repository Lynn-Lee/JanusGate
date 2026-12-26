"""Session recording request and response schemas."""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from app.services.command_risk import RiskLevel


class SessionRecordingCreate(BaseModel):
    asset_id: str = Field(min_length=1, max_length=120)
    account_id: str = Field(min_length=1, max_length=120)
    protocol: str = Field(min_length=1, max_length=32)
    storage_uri: str = Field(min_length=1, max_length=512)


class SessionRecordingResponse(BaseModel):
    id: int
    tenant_id: str
    session_id: str
    subject_id: str
    asset_id: str
    account_id: str
    protocol: str
    status: str
    storage_uri: str
    content_sha256: str = ""
    byte_count: int = 0
    failure_reason: str = ""
    started_at: datetime | None
    ended_at: datetime | None


class GraphicalRecordingManifestResponse(BaseModel):
    recording_id: int
    tenant_id: str
    status: str
    storage_uri: str
    byte_count: int
    content_sha256: str
    started_at: datetime
    ended_at: datetime


class SessionCommandEventCreate(BaseModel):
    sequence: int = Field(ge=0)
    command: str = Field(min_length=1, max_length=4096)
    exit_code: int | None = None
    output_excerpt: str = Field(default="", max_length=4096)


class SessionCommandEventResponse(BaseModel):
    id: int
    tenant_id: str
    recording_id: int
    session_id: str
    sequence: int
    command: str
    exit_code: int | None
    output_excerpt: str
    occurred_at: datetime | None
    risk_level: RiskLevel = "low"
    blocked: bool = False


class SessionCommandEventListResponse(BaseModel):
    items: list[SessionCommandEventResponse]
    total: int


class GraphicalAuditMark(BaseModel):
    offset_ms: int = Field(ge=0)
    label: str = ""
    kind: str = "command"
    severity: RiskLevel = "low"
    summary: str = ""


class GraphicalPlaybackSessionResponse(BaseModel):
    """控制台内重放页顶栏 + 播放契约；跨租户调用方应收到 404。"""

    recording_id: int
    tenant_id: str
    status: str
    storage_uri: str
    byte_count: int
    content_sha256: str
    started_at: datetime
    ended_at: datetime
    session_id: str
    subject_id: str
    asset_id: str
    account_id: str
    protocol: str
    audit_marks: list[GraphicalAuditMark] = Field(default_factory=list)


class GraphicalReplayableMapResponse(BaseModel):
    """session_id → recording_id，仅含同租户可重放录像。"""

    items: dict[str, int]
