"""租户级 RADIUS 认证源。共享密钥只保存密文。"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class RadiusProvider(Base):
    """每个租户至多一条 RADIUS 配置，用于已有本地用户的口令回退。"""

    __tablename__ = "radius_providers"
    __table_args__ = (UniqueConstraint("tenant_id", name="uq_radius_providers_tenant_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    host: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    port: Mapped[int] = mapped_column(Integer, nullable=False, default=1812)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    nas_identifier: Mapped[str] = mapped_column(String(64), nullable=False, default="janusgate")
    secret_encrypted: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
