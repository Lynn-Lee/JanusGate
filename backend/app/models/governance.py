"""#t79 平台治理：资源标签、动态配置、用户偏好、泄露密码库与报表定义。"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class ResourceLabel(Base):
    """租户内资源标签。本切片只用于标注资产，不跨租户共享名称。"""

    __tablename__ = "resource_labels"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_resource_labels_tenant_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    color: Mapped[str] = mapped_column(String(7), nullable=False, default="#2563eb")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ResourceLabelBinding(Base):
    """标签与资源的多对多绑定；resource_type 本切片固定为 asset。"""

    __tablename__ = "resource_label_bindings"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "label_id",
            "resource_type",
            "resource_id",
            name="uq_resource_label_bindings_target",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    label_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("resource_labels.id", ondelete="CASCADE"), nullable=False, index=True
    )
    resource_type: Mapped[str] = mapped_column(String(32), nullable=False, default="asset")
    resource_id: Mapped[str] = mapped_column(String(64), nullable=False)


class TenantSetting(Base):
    """租户动态系统配置：仅白名单键，值以 JSON 文本存储，禁止密钥类字段。"""

    __tablename__ = "tenant_settings"
    __table_args__ = (UniqueConstraint("tenant_id", "key", name="uq_tenant_settings_tenant_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TenantSettingRevision(Base):
    """配置变更审计：只记录白名单键的新旧 JSON 值，不含密钥材料。"""

    __tablename__ = "tenant_setting_revisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    old_value_json: Mapped[str] = mapped_column(Text, nullable=False)
    new_value_json: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserPreference(Base):
    """当前用户偏好，按租户 + 用户隔离，不共享给同租户其他人。"""

    __tablename__ = "user_preferences"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "key", name="uq_user_preferences_actor_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class LeakPassword(Base):
    """租户泄露密码库：只存 SHA-256，禁止明文落库。"""

    __tablename__ = "leak_passwords"
    __table_args__ = (UniqueConstraint("tenant_id", "sha256", name="uq_leak_passwords_tenant_hash"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReportDefinition(Base):
    """租户保存的具名报表。

    内置模板报表 ``template_key`` 指向内置模板、``sql_text`` 为空；自定义 SQL 报表
    （E-5b）``template_key='custom-sql'``、``sql_text`` 存只读 SELECT 原文，创建与运行
    两处都经 ``sql_report_guard`` 保守校验。
    """

    __tablename__ = "report_definitions"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_report_definitions_tenant_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    template_key: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    sql_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
