"""租户级通用 OAuth2 provider 配置。"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class OAuth2Provider(Base):
    """OAuth2 authorization-code provider；client secret 只保存密文。"""

    __tablename__ = "oauth2_providers"
    __table_args__ = (UniqueConstraint("tenant_id", name="uq_oauth2_providers_tenant_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    authorization_endpoint: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    token_endpoint: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    userinfo_endpoint: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    client_id: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    client_secret_encrypted: Mapped[str] = mapped_column(Text, nullable=False, default="")
    scopes: Mapped[str] = mapped_column(String(255), nullable=False, default="openid profile email")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
