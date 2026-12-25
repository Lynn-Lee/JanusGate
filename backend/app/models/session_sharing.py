"""#t78 会话共享与监控联机控制面模型。

只保存短期分享 token 的 SHA-256 摘要；共享者通过 join 记录获得观察资格，
不会继承原会话的连接 URL、connection token 或目标凭据。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class SessionShare(Base):
    """一个绑定同租户目标用户的短期会话分享邀请。"""

    __tablename__ = "session_shares"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    owner_subject_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    participant_subject_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    token_digest: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    permission: Mapped[str] = mapped_column(
        String(16), nullable=False, default="readonly", server_default="readonly"
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active", index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SessionJoinRecord(Base):
    """一次观察者加入/离开记录，不包含任何连接材料。"""

    __tablename__ = "session_join_records"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    share_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("session_shares.id", ondelete="CASCADE"), nullable=False, index=True
    )
    session_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    participant_subject_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active", index=True)
    client_ip: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index(
            "ix_session_join_records_share_participant_status",
            "share_id",
            "participant_subject_id",
            "status",
        ),
    )
