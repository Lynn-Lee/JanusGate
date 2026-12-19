"""B-3 权限即时性：每用户权限版本的原子递增与受影响用户解析。

版本存在 ``users.permissions_version``，必须与影响权限的 RBAC 变更在同一事务提交；
JWT 携带 ``perm_ver``，认证边界发现不一致时实时重解析当前权限（不沿用旧快照）。
本模块只写 UPDATE/SELECT，不 commit：提交与回滚由调用方的事务决定。
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.rbac import SUBJECT_USER, SUBJECT_USER_GROUP, RoleBindingModel
from app.models.user import User
from app.models.user_group import UserGroupMembershipModel


def _numeric_user_ids(user_ids: Iterable[int | str]) -> list[int]:
    """把用户 id 归一为去重排序的整数列表；非数字（历史脏数据）跳过，不抛错。"""

    numeric: set[int] = set()
    for uid in user_ids:
        try:
            numeric.add(int(uid))
        except (TypeError, ValueError):
            continue
    return sorted(numeric)


async def bump_permissions_version(
    db: AsyncSession, *, tenant_id: str, user_ids: Iterable[int | str]
) -> None:
    """在调用方事务内为指定用户原子递增权限版本。不 commit。

    调用方必须把 RBAC 变更与本递增放在同一事务提交；事务失败整体回滚，
    版本不会前进。空集合、非数字 id 或不存在的用户是安全空操作。
    """

    ids = _numeric_user_ids(user_ids)
    if not ids:
        return
    await db.execute(
        update(User)
        .where(User.tenant_id == tenant_id, User.id.in_(ids))
        .values(permissions_version=User.permissions_version + 1)
    )


async def member_user_ids_for_groups(
    db: AsyncSession, *, tenant_id: str, group_ids: Iterable[str]
) -> set[int]:
    """解析用户组成员的用户 id（含停用组的成员，启用与否由权限解析器判定）。

    没有组或没有成员时返回空集合；查询失败向上抛出，由调用方事务回滚。
    """

    gids = sorted({str(gid) for gid in group_ids})
    if not gids:
        return set()
    result = await db.execute(
        select(UserGroupMembershipModel.user_id).where(
            UserGroupMembershipModel.tenant_id == tenant_id,
            UserGroupMembershipModel.group_id.in_(gids),
        )
    )
    return {int(row[0]) for row in result.all()}


async def affected_user_ids_for_subject(
    db: AsyncSession, *, tenant_id: str, subject_type: str, subject_id: str
) -> set[int]:
    """角色绑定主体对应的受影响用户：user 主体本人，user_group 主体全体成员。

    非数字 user 主体 id 跳过；未知主体类型返回空集合，不抛错。
    """

    if subject_type == SUBJECT_USER:
        return set(_numeric_user_ids([subject_id]))
    if subject_type == SUBJECT_USER_GROUP:
        return await member_user_ids_for_groups(
            db, tenant_id=tenant_id, group_ids=[subject_id]
        )
    return set()


async def affected_user_ids_for_role(
    db: AsyncSession, *, tenant_id: str, role_id: str
) -> set[int]:
    """角色变更影响的用户：直接绑定的用户，加上绑定该角色的用户组的成员。

    没有绑定时返回空集合；查询失败向上抛出，由调用方事务回滚。
    """

    result = await db.execute(
        select(RoleBindingModel.subject_type, RoleBindingModel.subject_id).where(
            RoleBindingModel.tenant_id == tenant_id,
            RoleBindingModel.role_id == role_id,
        )
    )
    user_ids: set[int] = set()
    group_ids: set[str] = set()
    for subject_type, subject_id in result.all():
        if subject_type == SUBJECT_USER:
            user_ids.update(_numeric_user_ids([subject_id]))
        elif subject_type == SUBJECT_USER_GROUP:
            group_ids.add(str(subject_id))
    user_ids |= await member_user_ids_for_groups(
        db, tenant_id=tenant_id, group_ids=group_ids
    )
    return user_ids


async def bump_role_permissions_version(
    db: AsyncSession, *, tenant_id: str, role_id: str
) -> None:
    """为角色变更影响的所有用户递增权限版本。不 commit，与角色变更同事务。"""

    affected = await affected_user_ids_for_role(db, tenant_id=tenant_id, role_id=role_id)
    await bump_permissions_version(db, tenant_id=tenant_id, user_ids=affected)


async def bump_subject_permissions_version(
    db: AsyncSession, *, tenant_id: str, subject_type: str, subject_id: str
) -> None:
    """为角色绑定主体（用户或用户组成员）递增权限版本。不 commit，与绑定变更同事务。"""

    affected = await affected_user_ids_for_subject(
        db, tenant_id=tenant_id, subject_type=subject_type, subject_id=subject_id
    )
    await bump_permissions_version(db, tenant_id=tenant_id, user_ids=affected)