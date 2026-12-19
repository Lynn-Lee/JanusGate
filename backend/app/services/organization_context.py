"""E-5d 组织切换：可访问组织集合、有效激活组织与请求作用域解析。

轻量归属模型（不新增成员表）：

- 可访问集合 = 当前租户内 ``status=active`` 的组织中，用户归属组织
  ``users.organization_id`` ∪ 适用组织范围角色绑定（``scope_type='organization'``
  且 ``organization_id`` 非空，主体为本人或启用用户组，角色存在于当前租户）对应
  的组织。``is_superuser`` 或内置 ``system_admin`` 角色的系统范围有效绑定（含启用
  用户组）→ 当前租户全部 active 组织。跨租户永不可见；禁用/不存在组织不出现；
  不用 legacy ``admin`` 通配或其它角色推定全组织可见。
- 有效激活组织解析顺序：存储值 ``users.active_organization_id``（仍可访问且
  active）→ 用户归属组织（可访问）→ null。存储值失效（绑定撤销/组织停用等）必须
  回退，不得沿用旧组织上下文。
- 激活组织=X 时数据作用域 ``organization_id=X``，``team_id/project_id`` 仅保留属于
  X 且同租户的记录；RBAC 解析作用域 ``organization_ids=(X,)`` 与过滤后的
  team/project。无激活组织时 RBAC 解析不带组织/团队/项目上下文（与既有行为一致），
  数据作用域保留原始归属字段（无任何可访问组织的用户保持现状，不在本切片收紧）。

本模块只读库，不 commit；写入（切换/版本递增）由调用方事务决定。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.rbac import (
    SCOPE_ORGANIZATION,
    SCOPE_SYSTEM,
    SUBJECT_USER,
    SUBJECT_USER_GROUP,
    RoleBindingModel,
    RoleModel,
)
from app.models.tenancy import Organization, Project, Team
from app.models.user import User
from app.tenancy.scope import ActorScope


@dataclass(frozen=True)
class OrganizationContext:
    """认证边界从库解析的组织上下文。

    ``accessible`` 按 (name, id) 稳定排序，仅当前租户 active 且可访问组织。
    ``organization_id/team_id/project_id`` 是写入认证 user dict 的数据作用域字段：
    有激活组织时为激活组织与过滤后的 team/project；无激活组织时保留原始归属字段。
    """

    accessible: tuple[Organization, ...]
    active_organization_id: str | None
    organization_id: str | None
    team_id: str | None
    project_id: str | None

    @property
    def accessible_ids(self) -> tuple[str, ...]:
        return tuple(org.id for org in self.accessible)


def _subject_filter(
    bindings: list[RoleBindingModel], *, user_id: str, group_ids: tuple[str, ...]
) -> list[RoleBindingModel]:
    allowed: set[tuple[str, str]] = {(SUBJECT_USER, user_id)}
    allowed.update((SUBJECT_USER_GROUP, gid) for gid in group_ids)
    return [b for b in bindings if (b.subject_type, b.subject_id) in allowed]


async def _has_system_admin_binding(
    db: AsyncSession, *, tenant_id: str, user_id: str, group_ids: tuple[str, ...]
) -> bool:
    subject_ids = [user_id, *group_ids]
    result = await db.execute(
        select(RoleBindingModel)
        .join(RoleModel, RoleModel.id == RoleBindingModel.role_id)
        .where(
            RoleBindingModel.tenant_id == tenant_id,
            RoleModel.tenant_id == tenant_id,
            RoleBindingModel.scope_type == SCOPE_SYSTEM,
            RoleModel.builtin_key == "system_admin",
            RoleBindingModel.subject_id.in_(subject_ids),
        )
    )
    return bool(_subject_filter(list(result.scalars().all()), user_id=user_id, group_ids=group_ids))


async def _organization_binding_ids(
    db: AsyncSession, *, tenant_id: str, user_id: str, group_ids: tuple[str, ...]
) -> set[str]:
    subject_ids = [user_id, *group_ids]
    bindings_result = await db.execute(
        select(RoleBindingModel)
        .join(RoleModel, RoleModel.id == RoleBindingModel.role_id)
        .where(
            RoleBindingModel.tenant_id == tenant_id,
            RoleModel.tenant_id == tenant_id,
            RoleBindingModel.scope_type == SCOPE_ORGANIZATION,
            RoleBindingModel.organization_id.is_not(None),
            RoleBindingModel.subject_id.in_(subject_ids),
        )
    )
    applicable = _subject_filter(
        list(bindings_result.scalars().all()), user_id=user_id, group_ids=group_ids
    )
    return {str(b.organization_id) for b in applicable if b.organization_id}


async def resolve_organization_context(
    db: AsyncSession,
    *,
    user: User,
    tenant_id: str,
    group_ids: tuple[str, ...] = (),
) -> OrganizationContext:
    """从库解析可访问组织集合、有效激活组织与数据作用域字段。"""

    user_id = str(user.id)
    org_result = await db.execute(
        select(Organization).where(
            Organization.tenant_id == tenant_id,
            Organization.status == "active",
        )
    )
    active_orgs = {org.id: org for org in org_result.scalars().all()}

    full_access = bool(user.is_superuser) or await _has_system_admin_binding(
        db, tenant_id=tenant_id, user_id=user_id, group_ids=group_ids
    )
    if full_access:
        accessible_ids = set(active_orgs)
    else:
        accessible_ids = set()
        home = getattr(user, "organization_id", None)
        if home and home in active_orgs:
            accessible_ids.add(str(home))
        accessible_ids |= (
            await _organization_binding_ids(
                db, tenant_id=tenant_id, user_id=user_id, group_ids=group_ids
            )
        ) & set(active_orgs)

    accessible = tuple(
        sorted(
            (active_orgs[oid] for oid in accessible_ids if oid in active_orgs),
            key=lambda org: (org.name, org.id),
        )
    )

    home = getattr(user, "organization_id", None)
    stored = getattr(user, "active_organization_id", None)
    accessible_id_set = {org.id for org in accessible}
    if stored and stored in accessible_id_set:
        active: str | None = str(stored)
    elif home and home in accessible_id_set:
        active = str(home)
    else:
        active = None

    raw_team = getattr(user, "team_id", None)
    raw_project = getattr(user, "project_id", None)
    if active is None:
        # 无激活组织：数据作用域保留原始归属字段（兼容既有行为，不收紧）。
        return OrganizationContext(
            accessible=accessible,
            active_organization_id=None,
            organization_id=home,
            team_id=raw_team,
            project_id=raw_project,
        )

    team_id = await _filtered_team_id(db, tenant_id=tenant_id, team_id=raw_team, organization_id=active)
    project_id = await _filtered_project_id(
        db, tenant_id=tenant_id, project_id=raw_project, organization_id=active
    )
    return OrganizationContext(
        accessible=accessible,
        active_organization_id=active,
        organization_id=active,
        team_id=team_id,
        project_id=project_id,
    )


async def _filtered_team_id(
    db: AsyncSession, *, tenant_id: str, team_id: str | None, organization_id: str
) -> str | None:
    if not team_id:
        return None
    team = await db.get(Team, team_id)
    if team is None or team.tenant_id != tenant_id or team.organization_id != organization_id:
        return None
    return str(team_id)


async def _filtered_project_id(
    db: AsyncSession, *, tenant_id: str, project_id: str | None, organization_id: str
) -> str | None:
    if not project_id:
        return None
    project = await db.get(Project, project_id)
    if (
        project is None
        or project.tenant_id != tenant_id
        or project.organization_id != organization_id
    ):
        return None
    return str(project_id)


def rbac_scope_from_user(user: dict[str, Any]) -> ActorScope:
    """RBAC 解析作用域：组织范围绑定/对象权限仅对激活组织生效。

    有激活组织时 ``organization_ids=(X,)`` 并带上（已过滤的）team/project。无激活
    组织时（含无可访问组织用户回退 null）一律不带组织/团队/项目上下文——组织/团队/
    项目范围绑定与对象权限均不生效，**不**回退用原始归属 home/team/project 授权
    （收敛方向：无授权回退）。这与数据作用域不同：``actor_scope_from_user`` 对无激活
    组织用户仍从 user dict 解析原始归属字段以保留既有数据可见性（本切片不收紧），
    但 RBAC 授权不因此沿用旧组织/团队/项目权限。
    """

    tenant_id = str(user.get("tenant_id") or "default")
    user_id = str(user["id"])
    permissions = tuple(str(p) for p in user.get("permissions", ()))
    active = user.get("active_organization_id")
    if not active:
        return ActorScope(user_id=user_id, tenant_id=tenant_id, permissions=permissions)
    team_ids = tuple(str(v) for v in ([user["team_id"]] if user.get("team_id") else []) if v)
    project_ids = tuple(str(v) for v in ([user["project_id"]] if user.get("project_id") else []) if v)
    return ActorScope(
        user_id=user_id,
        tenant_id=tenant_id,
        organization_ids=(str(active),),
        team_ids=team_ids,
        project_ids=project_ids,
        permissions=permissions,
    )