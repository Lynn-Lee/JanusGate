"""Phase 4 automation job execution models."""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AutomationJobRun(Base):
    __tablename__ = "automation_job_runs"

    message_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    job_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    requested_by: Mapped[str] = mapped_column(String(64), nullable=False)
    playbook_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    check_mode: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    target_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(240), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class AutomationJobAuditKey(Base):
    """作业终态审计的旁路去重键。

    同一 ``message_id`` 可以有不同 status（例如 failed 之后又 completed），
    但同一个 status 只能占一行。playbook / adhoc 失败后重抛、消息被取回重跑时，
    靠这张表挡住第二条 job 日志。
    """

    __tablename__ = "automation_job_audit_keys"
    __table_args__ = (
        UniqueConstraint(
            "message_id",
            "status",
            name="uq_automation_job_audit_keys_message_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    job_type: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
