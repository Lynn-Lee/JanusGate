"""Phase 4 session recording metadata and command events."""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class SessionRecording(Base):
    __tablename__ = "session_recordings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    subject_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    asset_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    protocol: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="recording")
    recording_format: Mapped[str] = mapped_column(String(24), server_default="legacy", default="legacy")
    commands_sha256: Mapped[str] = mapped_column(String(64), server_default="", default="")
    storage_uri: Mapped[str] = mapped_column(String(512), nullable=False)
    content_sha256: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default=""
    )
    byte_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    failure_reason: Mapped[str] = mapped_column(
        String(120), nullable=False, default="", server_default=""
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    commands: Mapped[list["SessionCommandEvent"]] = relationship(
        back_populates="recording", cascade="all, delete-orphan"
    )


class SessionCommandEvent(Base):
    __tablename__ = "session_command_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    recording_id: Mapped[int] = mapped_column(
        ForeignKey("session_recordings.id"), nullable=False, index=True
    )
    session_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    command: Mapped[str] = mapped_column(Text, nullable=False)
    exit_code: Mapped[int | None] = mapped_column(Integer)
    output_excerpt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    recording: Mapped[SessionRecording] = relationship(back_populates="commands")

    __table_args__ = (
        Index(
            "ix_session_command_events_tenant_occurred_id",
            "tenant_id",
            "occurred_at",
            "id",
        ),
        # 用 `||` 拼接（IMMUTABLE）而非 func.concat（STABLE）：PostgreSQL 要求索引
        # 表达式中的函数必须 IMMUTABLE，concat 会被拒绝（InvalidObjectDefinition）。
        Index(
            "ix_session_command_events_search_vector",
            func.to_tsvector("simple", command + " " + output_excerpt),
            postgresql_using="gin",
        ).ddl_if(dialect="postgresql"),
    )
