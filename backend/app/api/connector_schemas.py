"""Schemas for persistent connector management API."""
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class ConnectorCapability(StrEnum):
    SSH = "ssh"
    RDP = "rdp"
    DATABASE = "database"
    KUBERNETES = "kubernetes"


class ConnectorStatus(StrEnum):
    ACTIVE = "active"
    INACTIVE = "inactive"
    REVOKED = "revoked"


class ConnectorKeyRotationRequest(BaseModel):
    public_key_fingerprint: str = Field(min_length=8, max_length=160)


class ConnectorResponse(BaseModel):
    id: int
    tenant_id: str
    name: str
    environment: str
    public_key_fingerprint: str
    previous_public_key_fingerprint: str | None
    capabilities: list[ConnectorCapability]
    status: ConnectorStatus
    mtls_bound: bool
    attestation_bound: bool
    registered_at: datetime | None
    last_heartbeat_at: datetime | None
    key_rotated_at: datetime | None


class ConnectorListResponse(BaseModel):
    items: list[ConnectorResponse]
    total: int


class ConnectorEnrollmentTokenCreate(BaseModel):
    """C-6：签发一次性 enrollment token 的请求（可选绑定 + TTL）。"""

    ttl_seconds: int = Field(default=900, ge=60, le=86400)
    connector_name: str | None = Field(default=None, min_length=1, max_length=120)
    environment: str | None = Field(default=None, min_length=1, max_length=64)
    public_key_fingerprint: str | None = Field(default=None, min_length=8, max_length=160)
    mtls_certificate_fingerprint: str | None = Field(default=None, max_length=160)
    attestation_nonce: str | None = Field(default=None, max_length=160)
    attestation_digest: str | None = Field(default=None, max_length=160)


class ConnectorEnrollmentTokenResponse(BaseModel):
    """签发响应：明文 enrollment token 仅此一次返回，后续管理接口不再返回。"""

    id: int
    enrollment_token: str
    expires_at: datetime
    created_at: datetime
    ttl_seconds: int
    connector_name: str | None
    environment: str | None
    public_key_bound: bool
    mtls_bound: bool
    attestation_bound: bool


class ConnectorEnrollRequest(BaseModel):
    """C-6：连接器凭 enrollment token 注册（不需要管理 JWT，租户来自 token）。"""

    enrollment_token: str = Field(min_length=8, max_length=256)
    name: str = Field(min_length=1, max_length=120)
    environment: str = Field(min_length=1, max_length=64)
    public_key_fingerprint: str = Field(min_length=8, max_length=160)
    mtls_certificate_fingerprint: str | None = Field(default=None, max_length=160)
    attestation_nonce: str | None = Field(default=None, max_length=160)
    attestation_digest: str | None = Field(default=None, max_length=160)
    capabilities: list[ConnectorCapability]
