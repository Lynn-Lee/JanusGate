"""租户级 SAML2 IdP 配置。只保存 IdP 公钥证书。"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class SamlProvider(Base):
    """每个租户至多一条 SAML2 IdP。登录只绑定已有本地用户名。"""

    __tablename__ = "saml_providers"
    __table_args__ = (UniqueConstraint("tenant_id", name="uq_saml_providers_tenant_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    sso_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    idp_entity_id: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    certificate_pem: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
