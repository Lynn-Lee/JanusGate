"""#t70 RDP/VNC 图形会话租约持久化模型。"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class GraphicalSessionLease(Base):
    """绑定图形会话身份、一次性 ticket 和 gateway 生命周期的租约记录。"""

    __tablename__ = "graphical_session_leases"
    __table_args__ = (
        UniqueConstraint("ticket_digest", name="uq_graphical_leases_ticket_digest"),
        Index(
            "ix_graphical_leases_tenant_status_expiry",
            "tenant_id",
            "status",
            "expires_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    subject_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    asset_login_grant_id: Mapped[str | None] = mapped_column(String(64))
    asset_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    protocol: Mapped[str] = mapped_column(String(8), nullable=False)
    ticket_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="issued")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    gateway_session_id: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    recording_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("session_recordings.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    failure_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
