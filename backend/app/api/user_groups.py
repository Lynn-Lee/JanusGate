"""用户组目录 CRUD + 成员管理（租户隔离，跨租户 404）。"""

from __future__ import annotations

from typing import Any, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_reason
from app.api.user_group_schemas import (
    UserGroupCreate,
    UserGroupListResponse,
    UserGroupMemberAdd,
    UserGroupResponse,
    UserGroupRoleSummary,
    UserGroupUpdate,
)
from app.core.database import get_db, get_read_db
from app.core.deps import current_user
from app.models.asset_tree import AssetPermissionModel
from app.models.rbac import SUBJECT_USER_GROUP, RoleBindingModel, RoleModel
from app.models.user import User
from app.models.user_group import UserGroupMembershipModel, UserGroupModel
from app.rbac.ops import new_binding_id
from app.rbac.permission_versions import (
    bump_permissions_version,
    member_user_ids_for_groups,
)
from app.rbac.permissions import has_any_permission, has_permission
from app.services.user_groups import new_membership_id, new_user_group_id
from app.tenancy.scope import ActorScope, actor_scope_from_user, scoped_select

router = APIRouter(prefix="/user-groups", tags=["用户组"])


def _not_found(code: str = "USER_GROUP_NOT_FOUND") -> NoReturn:
    raise HTTPException(status_code=404, detail=code)


def _require_list_permission(user: dict[str, Any]) -> None:
    if not has_any_permission(
        user.get("permissions", []), "rbac:read", "rbac:manage", "assets:read", "assets:write"
    ):
        _not_found("USER_GROUPS_NOT_FOUND")


def _require_manage_permission(user: dict[str, Any]) -> None:
    if not has_permission(user.get("permissions", []), "rbac:manage"):
        raise HTTPException(status_code=403, detail="缺少权限: rbac:manage")


@router.get("/", response_model=UserGroupListResponse)
async def list_user_groups(
    enabled: bool | None = Query(default=None),
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> UserGroupListResponse:
    _require_list_permission(user)
    actor_scope = actor_scope_from_user(user)
    statement = scoped_select(UserGroupModel, actor_scope).order_by(
        UserGroupModel.name.asc(), UserGroupModel.id.asc()
    )
    if enabled is not None:
        statement = statement.where(UserGroupModel.enabled.is_(enabled))
    result = await db.execute(statement)
    groups = list(result.scalars().all())
    items = [
        await _group_response(db, actor_scope, group) for group in groups
    ]
    return UserGroupListResponse(items=items, total=len(items))


@router.post("/", response_model=UserGroupResponse, status_code=status.HTTP_201_CREATED, dependencies=[Depends(audit_reason, scope="function")])
async def create_user_group(
    data: UserGroupCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> UserGroupResponse:
    _require_manage_permission(user)
    actor_scope = actor_scope_from_user(user)
    name = data.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="名称不能为空")
    await _ensure_unique_name(db, actor_scope, name)
    member_ids = await _validate_member_ids(db, actor_scope, data.member_ids)
    role_ids = await _validate_role_ids(db, actor_scope, data.role_ids)

    group = UserGroupModel(
        id=new_user_group_id(),
        tenant_id=actor_scope.tenant_id,
        name=name,
        enabled=bool(data.enabled),
    )
    db.add(group)
    await db.flush()
    await _replace_members(db, actor_scope, group.id, member_ids)
    await _replace_role_bindings(db, actor_scope, group.id, role_ids)
    await bump_permissions_version(
        db, tenant_id=actor_scope.tenant_id, user_ids=member_ids
    )
    await db.commit()
    await db.refresh(group)
    return await _group_response(db, actor_scope, group)


@router.get("/{group_id}", response_model=UserGroupResponse)
async def get_user_group(
    group_id: str,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> UserGroupResponse:
    _require_list_permission(user)
    actor_scope = actor_scope_from_user(user)
    group = await _get_scoped_group(db, actor_scope, group_id)
    return await _group_response(db, actor_scope, group)


@router.patch("/{group_id}", response_model=UserGroupResponse, dependencies=[Depends(audit_reason, scope="function")])
async def update_user_group(
    group_id: str,
    data: UserGroupUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> UserGroupResponse:
    _require_manage_permission(user)
    actor_scope = actor_scope_from_user(user)
    group = await _get_scoped_group(db, actor_scope, group_id)
    payload = data.model_dump(exclude_unset=True)
    # 启用状态、成员或组角色变更都影响成员权限快照；先取旧成员，替换后新旧成员都递增版本。
    affected: set[int] = set()
    if {"enabled", "member_ids", "role_ids"} & payload.keys():
        affected |= await member_user_ids_for_groups(
            db, tenant_id=actor_scope.tenant_id, group_ids=[group.id]
        )
    if "name" in payload:
        name = str(payload["name"] or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="名称不能为空")
        await _ensure_unique_name(db, actor_scope, name, exclude_id=group.id)
        group.name = name
    if "enabled" in payload:
        group.enabled = bool(payload["enabled"])
    if "member_ids" in payload:
        member_ids = await _validate_member_ids(
            db, actor_scope, list(payload["member_ids"] or [])
        )
        affected.update(member_ids)
        await _replace_members(db, actor_scope, group.id, member_ids)
    if "role_ids" in payload:
        role_ids = await _validate_role_ids(
            db, actor_scope, list(payload["role_ids"] or [])
        )
        await _replace_role_bindings(db, actor_scope, group.id, role_ids)
    await bump_permissions_version(
        db, tenant_id=actor_scope.tenant_id, user_ids=affected
    )
    await db.commit()
    await db.refresh(group)
    return await _group_response(db, actor_scope, group)


@router.delete("/{group_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response, dependencies=[Depends(audit_reason, scope="function")])
async def delete_user_group(
    group_id: str,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> Response:
    """删除用户组：移除资产授权与角色绑定；成员账号保留。"""

    _require_manage_permission(user)
    actor_scope = actor_scope_from_user(user)
    group = await _get_scoped_group(db, actor_scope, group_id)
    await bump_permissions_version(
        db,
        tenant_id=actor_scope.tenant_id,
        user_ids=await member_user_ids_for_groups(
            db, tenant_id=actor_scope.tenant_id, group_ids=[group.id]
        ),
    )
    await db.execute(
        delete(AssetPermissionModel).where(
            AssetPermissionModel.tenant_id == actor_scope.tenant_id,
            AssetPermissionModel.subject_type == SUBJECT_USER_GROUP,
            AssetPermissionModel.subject_id == group.id,
        )
    )
    await db.execute(
        delete(RoleBindingModel).where(
            RoleBindingModel.tenant_id == actor_scope.tenant_id,
            RoleBindingModel.subject_type == SUBJECT_USER_GROUP,
            RoleBindingModel.subject_id == group.id,
        )
    )
    await db.execute(
        delete(UserGroupMembershipModel).where(
            UserGroupMembershipModel.group_id == group.id
        )
    )
    await db.delete(group)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{group_id}/members",
    response_model=UserGroupResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(audit_reason, scope="function")],
)
async def add_members(
    group_id: str,
    data: UserGroupMemberAdd,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> UserGroupResponse:
    _require_manage_permission(user)
    actor_scope = actor_scope_from_user(user)
    group = await _get_scoped_group(db, actor_scope, group_id)
    user_ids = await _validate_member_ids(db, actor_scope, data.user_ids)
    existing = await _member_ids_for_groups(db, actor_scope, [group.id])
    current = set(existing.get(group.id, []))
    added: list[int] = []
    for uid in user_ids:
        if uid in current:
            continue
        db.add(
            UserGroupMembershipModel(
                id=new_membership_id(),
                tenant_id=actor_scope.tenant_id,
                group_id=group.id,
                user_id=uid,
            )
        )
        current.add(uid)
        added.append(uid)
    await bump_permissions_version(
        db, tenant_id=actor_scope.tenant_id, user_ids=added
    )
    await db.commit()
    await db.refresh(group)
    return await _group_response(db, actor_scope, group)


@router.delete(
    "/{group_id}/members/{user_id}",
    response_model=UserGroupResponse,
    dependencies=[Depends(audit_reason, scope="function")],
)
async def remove_member(
    group_id: str,
    user_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> UserGroupResponse:
    _require_manage_permission(user)
    actor_scope = actor_scope_from_user(user)
    group = await _get_scoped_group(db, actor_scope, group_id)
    result = await db.execute(
        select(UserGroupMembershipModel).where(
            UserGroupMembershipModel.tenant_id == actor_scope.tenant_id,
            UserGroupMembershipModel.group_id == group.id,
            UserGroupMembershipModel.user_id == user_id,
        )
    )
    membership = result.scalar_one_or_none()
    if membership is None:
        raise HTTPException(status_code=404, detail="MEMBERSHIP_NOT_FOUND")
    await bump_permissions_version(
        db, tenant_id=actor_scope.tenant_id, user_ids=[user_id]
    )
    await db.delete(membership)
    await db.commit()
    await db.refresh(group)
    return await _group_response(db, actor_scope, group)


async def _get_scoped_group(
    db: AsyncSession, actor_scope: ActorScope, group_id: str
) -> UserGroupModel:
    result = await db.execute(
        scoped_select(UserGroupModel, actor_scope).where(UserGroupModel.id == group_id)
    )
    group = result.scalar_one_or_none()
    if group is None:
        _not_found()
    return group


async def _ensure_unique_name(
    db: AsyncSession,
    actor_scope: ActorScope,
    name: str,
    *,
    exclude_id: str | None = None,
) -> None:
    statement = scoped_select(UserGroupModel, actor_scope).where(
        UserGroupModel.name == name
    )
    if exclude_id is not None:
        statement = statement.where(UserGroupModel.id != exclude_id)
    result = await db.execute(statement)
    if result.scalar_one_or_none() is not None:
        raise HTTPException(status_code=400, detail="USER_GROUP_NAME_EXISTS")


async def _validate_member_ids(
    db: AsyncSession, actor_scope: ActorScope, user_ids: list[int]
) -> list[int]:
    unique: list[int] = []
    seen: set[int] = set()
    for uid in user_ids:
        if uid in seen:
            continue
        seen.add(uid)
        unique.append(uid)
    if not unique:
        return []
    result = await db.execute(
        scoped_select(User, actor_scope).where(User.id.in_(unique))
    )
    found = {user.id for user in result.scalars().all()}
    missing = [uid for uid in unique if uid not in found]
    if missing:
        raise HTTPException(status_code=400, detail="USER_NOT_FOUND")
    return unique


async def _validate_role_ids(
    db: AsyncSession, actor_scope: ActorScope, role_ids: list[str]
) -> list[str]:
    unique: list[str] = []
    seen: set[str] = set()
    for role_id in role_ids:
        rid = str(role_id).strip()
        if not rid or rid in seen:
            continue
        seen.add(rid)
        unique.append(rid)
    if not unique:
        return []
    result = await db.execute(
        scoped_select(RoleModel, actor_scope).where(RoleModel.id.in_(unique))
    )
    found = {role.id for role in result.scalars().all()}
    missing = [rid for rid in unique if rid not in found]
    if missing:
        raise HTTPException(status_code=400, detail="ROLE_NOT_FOUND")
    return unique


async def _replace_members(
    db: AsyncSession, actor_scope: ActorScope, group_id: str, user_ids: list[int]
) -> None:
    await db.execute(
        delete(UserGroupMembershipModel).where(
            UserGroupMembershipModel.group_id == group_id
        )
    )
    for uid in user_ids:
        db.add(
            UserGroupMembershipModel(
                id=new_membership_id(),
                tenant_id=actor_scope.tenant_id,
                group_id=group_id,
                user_id=uid,
            )
        )


async def _replace_role_bindings(
    db: AsyncSession, actor_scope: ActorScope, group_id: str, role_ids: list[str]
) -> None:
    await db.execute(
        delete(RoleBindingModel).where(
            RoleBindingModel.tenant_id == actor_scope.tenant_id,
            RoleBindingModel.subject_type == SUBJECT_USER_GROUP,
            RoleBindingModel.subject_id == group_id,
        )
    )
    for role_id in role_ids:
        db.add(
            RoleBindingModel(
                id=new_binding_id(),
                tenant_id=actor_scope.tenant_id,
                role_id=role_id,
                subject_type=SUBJECT_USER_GROUP,
                subject_id=group_id,
                scope_type="system",
                organization_id=None,
            )
        )


async def _member_ids_for_groups(
    db: AsyncSession, actor_scope: ActorScope, group_ids: list[str]
) -> dict[str, list[int]]:
    if not group_ids:
        return {}
    result = await db.execute(
        select(UserGroupMembershipModel)
        .where(
            UserGroupMembershipModel.tenant_id == actor_scope.tenant_id,
            UserGroupMembershipModel.group_id.in_(group_ids),
        )
        .order_by(UserGroupMembershipModel.user_id.asc())
    )
    mapped: dict[str, list[int]] = {gid: [] for gid in group_ids}
    for row in result.scalars().all():
        mapped.setdefault(row.group_id, []).append(row.user_id)
    return mapped


async def _roles_for_groups(
    db: AsyncSession, actor_scope: ActorScope, group_ids: list[str]
) -> dict[str, list[RoleModel]]:
    if not group_ids:
        return {}
    result = await db.execute(
        select(RoleBindingModel).where(
            RoleBindingModel.tenant_id == actor_scope.tenant_id,
            RoleBindingModel.subject_type == SUBJECT_USER_GROUP,
            RoleBindingModel.subject_id.in_(group_ids),
        )
    )
    bindings = list(result.scalars().all())
    role_ids = sorted({binding.role_id for binding in bindings})
    roles_by_id: dict[str, RoleModel] = {}
    if role_ids:
        roles_result = await db.execute(
            scoped_select(RoleModel, actor_scope).where(RoleModel.id.in_(role_ids))
        )
        roles_by_id = {role.id: role for role in roles_result.scalars().all()}
    mapped: dict[str, list[RoleModel]] = {gid: [] for gid in group_ids}
    for binding in bindings:
        role = roles_by_id.get(binding.role_id)
        if role is None:
            continue
        mapped.setdefault(binding.subject_id, []).append(role)
    for gid, roles in mapped.items():
        mapped[gid] = sorted(roles, key=lambda item: item.name)
    return mapped


async def _group_response(
    db: AsyncSession, actor_scope: ActorScope, group: UserGroupModel
) -> UserGroupResponse:
    members = await _member_ids_for_groups(db, actor_scope, [group.id])
    roles_map = await _roles_for_groups(db, actor_scope, [group.id])
    member_ids = members.get(group.id, [])
    roles = roles_map.get(group.id, [])
    return UserGroupResponse(
        id=group.id,
        tenant_id=group.tenant_id,
        name=group.name,
        enabled=bool(group.enabled),
        member_count=len(member_ids),
        member_ids=member_ids,
        role_ids=[role.id for role in roles],
        roles=[
            UserGroupRoleSummary(
                id=role.id, name=role.name, display_name=role.display_name
            )
            for role in roles
        ],
    )
