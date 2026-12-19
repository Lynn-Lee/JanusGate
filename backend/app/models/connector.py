"""Phase 4 persistent connector records."""
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Connector(Base):
    __tablename__ = "connectors"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_connectors_tenant_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    environment: Mapped[str] = mapped_column(String(64), nullable=False)
    public_key_fingerprint: Mapped[str] = mapped_column(String(160), nullable=False)
    previous_public_key_fingerprint: Mapped[str | None] = mapped_column(String(160), nullable=True)
    mtls_certificate_fingerprint: Mapped[str | None] = mapped_column(String(160), nullable=True)
    attestation_nonce: Mapped[str | None] = mapped_column(String(160), nullable=True)
    attestation_digest: Mapped[str | None] = mapped_column(String(160), nullable=True)
    capabilities_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    key_rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ConnectorEnrollmentTokenRecord(Base):
    """C-6：一次性连接器 enrollment token 的持久化记录。

    只存 SHA-256 摘要（``token_digest``），永不存明文 token。注册经条件
    UPDATE（``used_at IS NULL``）原子消费，并发只放行一个；校验/写库失败
    回滚不消耗。``used_by_connector_id`` 为整数引用（不加外键，避免与
    connectors 表的迁移/删除顺序耦合），仅在成功注册后回填。
    """

    __tablename__ = "connector_enrollment_tokens"
    __table_args__ = (
        UniqueConstraint("token_digest", name="uq_connector_enrollment_tokens_digest"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    token_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    used_by_connector_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    connector_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    environment: Mapped[str | None] = mapped_column(String(64), nullable=True)
    public_key_fingerprint: Mapped[str | None] = mapped_column(String(160), nullable=True)
    mtls_certificate_fingerprint: Mapped[str | None] = mapped_column(String(160), nullable=True)
    attestation_nonce: Mapped[str | None] = mapped_column(String(160), nullable=True)
    attestation_digest: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
