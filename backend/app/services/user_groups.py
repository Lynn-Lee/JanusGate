"""用户组成员解析：鉴权边界只信 DB 成员表，忽略 JWT 伪造的 group_ids。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user_group import UserGroupMembershipModel, UserGroupModel


async def resolve_enabled_group_ids(
    db: AsyncSession,
    *,
    user_id: int | str,
    tenant_id: str,
) -> tuple[str, ...]:
    """返回用户在租户内已启用组的 ID；停用组不计入有效授权。"""

    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return ()

    result = await db.execute(
        select(UserGroupModel.id)
        .join(
            UserGroupMembershipModel,
            UserGroupMembershipModel.group_id == UserGroupModel.id,
        )
        .where(
            UserGroupMembershipModel.user_id == uid,
            UserGroupMembershipModel.tenant_id == tenant_id,
            UserGroupModel.tenant_id == tenant_id,
            UserGroupModel.enabled.is_(True),
        )
        .order_by(UserGroupModel.id.asc())
    )
    return tuple(str(row[0]) for row in result.all())


def new_user_group_id() -> str:
    from uuid import uuid4

    return f"ug_{uuid4().hex}"


def new_membership_id() -> str:
    from uuid import uuid4

    return f"ugm_{uuid4().hex}"
