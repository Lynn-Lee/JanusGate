"""租户内用户管理。响应不含口令、公钥或 TOTP 秘钥。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.api.audits.reason import audit_access_change, audit_reason
from app.api.audits.typed import record_operate_after_commit
from app.core.database import get_db, get_read_db
from app.core.deps import current_login_user, current_user
from app.models.asset_favorite import AssetFavorite
from app.models.asset_tree import AssetPermissionModel
from app.models.rbac import RoleBindingModel
from app.models.security_key import SecurityKeyCredential
from app.models.session import SessionModel
from app.models.user import ApiKey, User
from app.rbac.permissions import require_permission_or_403
from app.services.auth import AuthService
from app.services.auth_type_norm import normalize_auth_type, normalized_auth_type
from app.services.mfa_method import (
    effective_mfa_method,
    mfa_method_after_security_key_clear,
)
from app.services.session_events import notify_sessions_where

router = APIRouter(prefix="/admin/users", tags=["用户"])


class AdminUserItem(BaseModel):
    id: int
    username: str
    display_name: str
    email: str
    auth_type: str
    is_active: bool
    security_key_count: int
    mfa_method: str | None
    mfa_method_after_security_key_clear: str | None


class AdminUserListResponse(BaseModel):
    items: list[AdminUserItem]
    total: int
    limit: int
    offset: int


def _require_admin(user: dict[str, Any]) -> None:
    require_permission_or_403(user, "users:manage")


def display_auth_type(value: str | None) -> str:
    """与登录使用同一组首尾空白。空来源按 local。"""

    return normalize_auth_type(value) or "local"


def _contains_pattern(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _search_clause(term: str) -> ColumnElement[bool]:
    pattern = _contains_pattern(term)
    return or_(
        User.username.ilike(pattern, escape="\\"),
        User.display_name.ilike(pattern, escape="\\"),
        User.email.ilike(pattern, escape="\\"),
    )


def _to_item(account: User, key_count: int) -> AdminUserItem:
    return AdminUserItem(
        id=account.id,
        username=account.username,
        display_name=account.display_name or "",
        email=account.email or "",
        auth_type=display_auth_type(account.auth_type),
        is_active=bool(account.is_active),
        security_key_count=key_count,
        mfa_method=effective_mfa_method(account),
        mfa_method_after_security_key_clear=mfa_method_after_security_key_clear(account),
    )


@router.get("/", response_model=AdminUserListResponse)
async def list_admin_users(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    q: str | None = Query(default=None, max_length=100),
    auth_type: str | None = None,
    is_active: bool | None = None,
) -> AdminUserListResponse:
    """列出当前租户的用户。

    仅管理员。其它租户的用户不会出现。按用户名、再按 id 排序。
    ``q`` 匹配用户名、显示名或邮箱，大小写不敏感。查询失败时由框架返回 500，
    不写审计。响应不含口令哈希、公钥、TOTP 秘钥或手机号。
    """

    _require_admin(user)
    tenant_id = str(user.get("tenant_id") or "default")
    key_counts = (
        select(
            SecurityKeyCredential.user_id.label("user_id"),
            func.count(SecurityKeyCredential.id).label("key_count"),
        )
        .where(SecurityKeyCredential.tenant_id == tenant_id)
        .group_by(SecurityKeyCredential.user_id)
        .subquery()
    )
    filters: list[ColumnElement[bool]] = [User.tenant_id == tenant_id]
    if auth_type:
        filters.append(
            func.coalesce(func.nullif(normalized_auth_type(User.auth_type), ""), "local")
            == auth_type
        )
    if is_active is not None:
        filters.append(User.is_active == is_active)
    needle = (q or "").strip()
    if needle:
        filters.append(_search_clause(needle))
    total_result = await db.execute(select(func.count()).select_from(User).where(*filters))
    total = int(total_result.scalar_one())
    rows = await db.execute(
        select(User, func.coalesce(key_counts.c.key_count, 0))
        .outerjoin(key_counts, key_counts.c.user_id == User.id)
        .where(*filters)
        .order_by(User.username.asc(), User.id.asc())
        .limit(limit)
        .offset(offset)
    )
    items = [_to_item(account, int(count or 0)) for account, count in rows.all()]
    return AdminUserListResponse(items=items, total=total, limit=limit, offset=offset)


class AdminUserUpdate(BaseModel, extra="forbid"):
    display_name: str | None = Field(None, max_length=50)
    email: str | None = Field(None, max_length=100, pattern=r"^$|^[^\s@]+@[^\s@]+\.[^\s@]+$")
    is_active: bool | None = None


class AdminUserCreate(AdminUserUpdate):
    username: str = Field(min_length=1, max_length=30, pattern=r"^\S+$")
    password: SecretStr
    is_active: bool = True


class AdminPasswordReset(BaseModel, extra="forbid"):
    new_password: SecretStr


async def _target(
    db: AsyncSession, actor: dict[str, Any], uid: int, *, removing: bool = False
) -> User:
    _require_admin(actor)
    tenant = str(actor.get("tenant_id") or "default")
    if removing and str(actor["id"]) == str(uid):
        raise HTTPException(400, "USER_SELF_PROTECTED")
    # Lock active superusers in a stable order before either destructive transition.
    if removing:
        admins = (
            await db.scalars(
                select(User.id)
                .where(
                    User.tenant_id == tenant, User.is_superuser.is_(True), User.is_active.is_(True)
                )
                .order_by(User.id)
                .with_for_update()
            )
        ).all()
        if list(admins) == [uid]:
            raise HTTPException(400, "LAST_SUPER_ADMIN")
    account = await db.scalar(
        select(User).where(User.tenant_id == tenant, User.id == uid).with_for_update()
    )
    if account is None:
        raise HTTPException(404, "USER_NOT_FOUND")
    if account.is_superuser and not await db.scalar(
        select(User.is_superuser).where(
            User.tenant_id == tenant, User.id == int(actor["id"]), User.is_active.is_(True)
        )
    ):
        raise HTTPException(403, "SUPER_ADMIN_REQUIRED")
    return account


async def _unique_email(db: AsyncSession, tenant: str, email: str | None, exclude: int = 0) -> None:
    if email and await db.scalar(
        select(User.id).where(
            User.tenant_id == tenant, User.id != exclude, func.lower(User.email) == email.lower()
        )
    ):
        raise HTTPException(409, "EMAIL_EXISTS")


async def _audit(actor: dict[str, Any], uid: int, action: str, **metadata: Any) -> None:
    await record_operate_after_commit(
        actor=actor,
        action=action,
        resource_type="user",
        resource_id=str(uid),
        message=action,
        metadata=metadata,
    )


async def _notify_user_sessions(db: AsyncSession, tenant: str, uid: int) -> None:
    await notify_sessions_where(
        db, SessionModel.tenant_id == tenant, SessionModel.subject_id == str(uid)
    )


@router.post("/")
async def create_user(
    data: AdminUserCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> AdminUserItem:
    _require_admin(user)
    tenant = str(user.get("tenant_id") or "default")
    await _unique_email(db, tenant, data.email)
    try:
        account = await AuthService.create_user(
            db,
            data.username,
            data.password.get_secret_value(),
            data.email or "",
            tenant,
            display_name=data.display_name,
            is_active=data.is_active,
        )
    except ValueError as exc:
        raise HTTPException(400, "PASSWORD_POLICY_REJECTED") from exc
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "USERNAME_EXISTS") from exc
    await _audit(user, account.id, "user.create", is_active=account.is_active)
    return _to_item(account, 0)


@router.patch("/{user_id}", dependencies=[Depends(audit_access_change({"is_active"}), scope="function")])
async def update_user(
    user_id: int,
    data: AdminUserUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> AdminUserItem:
    account = await _target(db, user, user_id, removing=data.is_active is False)
    await _unique_email(db, account.tenant_id, data.email, user_id)
    changes = data.model_dump(exclude_none=True)
    if data.email is not None and data.email != account.email and account.email_mfa_enabled:
        raise HTTPException(400, "RESET_EMAIL_MFA_FIRST")
    for key, value in changes.items():
        setattr(account, key, value)
    if data.is_active is False:
        account.sessions_revoked_at = datetime.now(UTC)
    count = await db.scalar(
        select(func.count())
        .select_from(SecurityKeyCredential)
        .where(
            SecurityKeyCredential.tenant_id == account.tenant_id,
            SecurityKeyCredential.user_id == user_id,
        )
    )
    await db.commit()
    if data.is_active is False:
        await _notify_user_sessions(db, account.tenant_id, user_id)
    await _audit(
        user, user_id, "user.update", changed_fields=sorted(changes), is_active=account.is_active
    )
    return _to_item(account, count or 0)


@router.delete("/{user_id}", dependencies=[Depends(audit_reason, scope="function")])
async def delete_user(
    user_id: int, db: AsyncSession = Depends(get_db), user: dict[str, Any] = Depends(current_login_user)
) -> dict[str, str]:
    account = await _target(db, user, user_id, removing=True)
    await db.execute(
        delete(AssetFavorite).where(
            AssetFavorite.tenant_id == account.tenant_id, AssetFavorite.user_id == str(user_id)
        )
    )
    for model in (RoleBindingModel, AssetPermissionModel):
        await db.execute(
            delete(model).where(
                model.tenant_id == account.tenant_id,
                model.subject_type == "user",
                model.subject_id == str(user_id),
            )
        )
    await db.execute(delete(ApiKey).where(ApiKey.user_id == user_id))
    await db.delete(account)
    await db.commit()
    await _notify_user_sessions(db, account.tenant_id, user_id)
    await _audit(user, user_id, "user.delete", resource_name=account.username)
    return {"status": "ok"}


@router.post("/{user_id}/reset-password", dependencies=[Depends(audit_reason, scope="function")])
async def reset_password(
    user_id: int,
    data: AdminPasswordReset,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> dict[str, str]:
    account = await _target(db, user, user_id)
    if display_auth_type(account.auth_type) != "local":
        raise HTTPException(400, "EXTERNAL_PASSWORD")
    try:
        await AuthService.reset_local_password(db, user_id, data.new_password.get_secret_value())
    except ValueError as exc:
        raise HTTPException(400, "PASSWORD_POLICY_REJECTED") from exc
    await _audit(user, user_id, "user.reset_password")
    return {"status": "ok"}


@router.post("/{user_id}/mfa/reset", dependencies=[Depends(audit_reason, scope="function")])
async def reset_mfa(
    user_id: int, db: AsyncSession = Depends(get_db), user: dict[str, Any] = Depends(current_login_user)
) -> dict[str, str]:
    account = await _target(db, user, user_id)
    account.totp_secret = None
    account.totp_enabled = account.sms_mfa_enabled = account.email_mfa_enabled = False
    account.sessions_revoked_at = datetime.now(UTC)
    await db.commit()
    await _audit(user, user_id, "user.reset_mfa")
    return {"status": "ok"}
