"""管理端用户列表。只读，不含口令、公钥或 TOTP 秘钥。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.database import get_read_db
from app.core.deps import current_user
from app.models.security_key import SecurityKeyCredential
from app.models.user import User
from app.services.auth_type_norm import normalize_auth_type
from app.services.mfa_method import (
    effective_mfa_method,
    mfa_method_after_security_key_clear,
)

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
    if "admin" not in user.get("permissions", []):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="缺少权限: admin")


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
