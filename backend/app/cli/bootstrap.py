"""A-2 初始管理员 bootstrap：创建首个可登录的系统管理员。

权限模型沿用现有约定：``users.is_superuser=True`` + 内置 ``system_admin`` 角色绑定
（``ensure_superuser_binding``，与登录路径 ``_token_data_for_user`` 同一函数）。
口令校验复用 ``enforce_new_password``（复杂度 + 租户最小长度 + 泄露密码库）。

幂等语义：同名用户已是本租户、本地来源、激活的系统管理员时直接返回 ``exists``，
不校验口令、不覆盖密码、不改任何状态；同名但租户/来源/角色/激活状态不符时清晰失败，
不接管、不复活、不修改既有用户。

输出与审计只含用户名、租户与用户 id，不含明文口令、password_hash 或令牌。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.core.security import hash_password
from app.models.user import User
from app.rbac.repository import ensure_superuser_binding
from app.services.auth_type_norm import normalize_auth_type
from app.services.leak_passwords import enforce_new_password
from app.tenancy.tenant import ensure_tenant

logger = logging.getLogger(__name__)

# 与 users.username 列宽和登录 schema 上限一致。
USERNAME_MAX_LENGTH = 30
EMAIL_MAX_LENGTH = 100

BOOTSTRAP_EVENT = "admin.bootstrapped"


@dataclass(frozen=True)
class BootstrapResult:
    status: Literal["created", "exists"]
    user_id: int
    username: str
    tenant_id: str


def _is_matching_admin(user: User, tenant_id: str) -> bool:
    return (
        user.tenant_id == tenant_id
        and normalize_auth_type(user.auth_type) == "local"
        and user.is_superuser
        and user.is_active
    )


def _conflict_message(user: User, tenant_id: str) -> str:
    if user.tenant_id != tenant_id:
        return f"用户名 {user.username} 已存在且属于其它租户，拒绝创建或接管"
    if normalize_auth_type(user.auth_type) != "local":
        return f"用户名 {user.username} 已存在且非本地账号，拒绝接管"
    if not user.is_active:
        return f"用户名 {user.username} 已存在但已停用，本命令不重新启用用户"
    return f"用户名 {user.username} 已存在但不是管理员，本命令不修改既有用户"


async def _find_user(db: AsyncSession, username: str) -> User | None:
    result = await db.execute(select(User).where(User.username == username))
    return result.scalar_one_or_none()


async def bootstrap_admin(
    db: AsyncSession,
    *,
    username: str,
    password: str | None,
    email: str = "",
    tenant_id: str = "default",
) -> BootstrapResult:
    """创建首个系统管理员；已存在同一管理员时幂等返回，不覆盖密码。"""

    username = username.strip()
    if not username:
        raise ValueError("用户名不能为空")
    if len(username) > USERNAME_MAX_LENGTH:
        raise ValueError(f"用户名长度不能超过 {USERNAME_MAX_LENGTH} 个字符")
    email = email.strip()
    if len(email) > EMAIL_MAX_LENGTH:
        raise ValueError(f"邮箱长度不能超过 {EMAIL_MAX_LENGTH} 个字符")
    tenant_id = tenant_id.strip() or "default"

    existing = await _find_user(db, username)
    if existing is not None:
        if _is_matching_admin(existing, tenant_id):
            return BootstrapResult(
                status="exists",
                user_id=existing.id,
                username=existing.username,
                tenant_id=existing.tenant_id,
            )
        raise ValueError(_conflict_message(existing, tenant_id))

    if not password:
        raise ValueError("未提供口令，无法创建管理员")

    await ensure_tenant(db, tenant_id)
    await enforce_new_password(db, tenant_id=tenant_id, password=password)
    user = User(
        username=username,
        display_name=username,
        email=email,
        tenant_id=tenant_id,
        password_hash=hash_password(password),
        password_changed_at=datetime.now(UTC),
        is_active=True,
        is_superuser=True,
        auth_type="local",
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        # 并发抢先建了同名用户：按已存在路径重新判定，不覆盖对方。
        await db.rollback()
        raced = await _find_user(db, username)
        if raced is not None and _is_matching_admin(raced, tenant_id):
            return BootstrapResult(
                status="exists",
                user_id=raced.id,
                username=raced.username,
                tenant_id=raced.tenant_id,
            )
        raise ValueError(f"用户名 {username} 已存在，拒绝创建或接管") from None
    await db.refresh(user)

    await ensure_superuser_binding(db, tenant_id=tenant_id, user_id=str(user.id))
    await _record_bootstrap_audit(user)
    return BootstrapResult(
        status="created",
        user_id=user.id,
        username=user.username,
        tenant_id=user.tenant_id,
    )


async def _record_bootstrap_audit(user: User) -> None:
    from app.api.audits.service import audit_service

    try:
        await audit_service.create_event(
            AuditEventCreate(
                event_type=BOOTSTRAP_EVENT,
                category=AuditCategory.auth,
                action="admin.bootstrap",
                resource_type="user",
                resource_id=str(user.id),
                severity=AuditSeverity.high,
                message="初始管理员已由 CLI 创建",
                metadata={
                    "source": "cli",
                    "username": user.username,
                    "tenant_id": user.tenant_id,
                },
            ),
            {"id": str(user.id), "username": user.username, "tenant_id": user.tenant_id},
        )
    except Exception as exc:
        # 审计失败不回滚业务，也不把异常原文（可能含连接串）写进日志。
        logger.error("bootstrap admin audit failed: %s", type(exc).__name__)