"""Phase 4 tenancy management API routes."""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.schemas import AuditCategory, AuditSeverity, TypedAuditLogCreate
from app.api.audits.typed import record_typed_event
from app.api.tenancy.schemas import (
    AccessibleOrganizationsResponse,
    ActiveOrganizationSwitchRequest,
    ActiveOrganizationSwitchResponse,
    OrganizationCreate,
    OrganizationListResponse,
    OrganizationResponse,
    ProjectCreate,
    ProjectListResponse,
    ProjectResponse,
    TeamCreate,
    TeamListResponse,
    TeamResponse,
)
from app.core.database import get_db, get_read_db
from app.core.deps import current_login_user, current_user
from app.models.tenancy import Organization, Project, Team
from app.models.user import User
from app.rbac.permission_versions import bump_permissions_version
from app.rbac.permissions import require_permission_or_403
from app.rbac.resolver import RbacResolver
from app.services.organization_context import (
    rbac_scope_from_user,
    resolve_organization_context,
)
from app.services.user_groups import resolve_enabled_group_ids
from app.tenancy.scope import actor_scope_from_user, scoped_select

router = APIRouter(prefix="/tenancy", tags=["多租户"])


@router.get("/organizations", response_model=OrganizationListResponse)
async def list_organizations(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> OrganizationListResponse:
    _require_tenancy_permission(user, "tenancy:read")
    result = await db.execute(scoped_select(Organization, actor_scope_from_user(user)))
    organizations = result.scalars().all()
    items = [
        OrganizationResponse(
            id=organization.id,
            tenant_id=organization.tenant_id,
            name=organization.name,
            status=organization.status,
        )
        for organization in organizations
    ]
    return OrganizationListResponse(items=items, total=len(items))


@router.get("/organizations/accessible", response_model=AccessibleOrganizationsResponse)
async def list_accessible_organizations(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> AccessibleOrganizationsResponse:
    """E-5d：任意已认证用户可读自己的可访问组织集合与有效激活组织。

    仅当前租户内 status=active 且可访问的组织，按 (name, id) 稳定排序；不新增权限。
    """

    db_user = await _load_user(db, user)
    tenant_id = str(getattr(db_user, "tenant_id", None) or "default")
    group_ids = await resolve_enabled_group_ids(db, user_id=db_user.id, tenant_id=tenant_id)
    context = await resolve_organization_context(
        db, user=db_user, tenant_id=tenant_id, group_ids=group_ids
    )
    items = [_organization_response(org) for org in context.accessible]
    return AccessibleOrganizationsResponse(
        items=items,
        active_organization_id=context.active_organization_id,
        total=len(items),
    )


@router.post("/active-organization", response_model=ActiveOrganizationSwitchResponse)
async def switch_active_organization(
    data: ActiveOrganizationSwitchRequest,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> ActiveOrganizationSwitchResponse:
    """E-5d：切换当前激活组织。仅限 JWT 登录会话（API Key 403）。

    目标不存在/跨租户/不可访问/非 active 统一 404 ORGANIZATION_NOT_FOUND，不泄漏
    存在性。成功且上下文实际变化时同一事务写 active_organization_id + 原子递增
    permissions_version 后提交，并写审计；同当前激活组织重复切换幂等 200，不重复
    递增/审计。响应 permissions/menu_permissions 按新激活组织解析。
    """

    db_user = await _load_user(db, user)
    tenant_id = str(getattr(db_user, "tenant_id", None) or "default")
    group_ids = await resolve_enabled_group_ids(db, user_id=db_user.id, tenant_id=tenant_id)
    context = await resolve_organization_context(
        db, user=db_user, tenant_id=tenant_id, group_ids=group_ids
    )
    target = data.organization_id
    accessible_by_id = {org.id: org for org in context.accessible}
    if target not in accessible_by_id:
        raise HTTPException(status_code=404, detail="ORGANIZATION_NOT_FOUND")

    from_organization_id = context.active_organization_id
    if target != from_organization_id:
        db_user.active_organization_id = target
        await bump_permissions_version(db, tenant_id=tenant_id, user_ids=[db_user.id])
        await db.commit()
        await record_typed_event(
            category=AuditCategory.activity,
            payload=TypedAuditLogCreate(
                event_type="tenancy.organization.switched",
                action="organization.switch",
                resource_type="organization",
                resource_id=target,
                severity=AuditSeverity.low,
                message="切换当前激活组织",
                metadata={
                    "from_organization_id": from_organization_id,
                    "to_organization_id": target,
                },
            ),
            actor=user,
        )
        # 重新解析切换后的上下文（过滤后的 team/project 与新激活组织权限）。
        context = await resolve_organization_context(
            db, user=db_user, tenant_id=tenant_id, group_ids=group_ids
        )

    effective = await RbacResolver.resolve(
        db,
        actor_scope=rbac_scope_from_user(
            {
                "id": db_user.id,
                "tenant_id": tenant_id,
                "active_organization_id": context.active_organization_id,
                "team_id": context.team_id,
                "project_id": context.project_id,
            }
        ),
        group_ids=group_ids,
        is_superuser=bool(db_user.is_superuser),
    )
    return ActiveOrganizationSwitchResponse(
        active_organization_id=context.active_organization_id,
        organization=_organization_response(accessible_by_id[target]),
        permissions=list(effective.permissions),
        menu_permissions=list(effective.menu_permissions),
    )


async def _load_user(db: AsyncSession, user: dict[str, Any]) -> User:
    result = await db.execute(select(User).where(User.id == int(user["id"])))
    db_user = result.scalar_one_or_none()
    if db_user is None or not db_user.is_active:
        raise HTTPException(status_code=404, detail="用户不存在")
    return db_user


def _organization_response(org: Organization) -> OrganizationResponse:
    return OrganizationResponse(
        id=org.id,
        tenant_id=org.tenant_id,
        name=org.name,
        status=org.status,
    )


@router.post(
    "/organizations",
    response_model=OrganizationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_organization(
    data: OrganizationCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> OrganizationResponse:
    _require_tenancy_permission(user, "tenancy:write")

    tenant_id = str(user.get("tenant_id") or "default")
    existing = await db.get(Organization, data.id)
    if existing is not None and existing.tenant_id != tenant_id:
        raise HTTPException(status_code=403, detail="TENANT_SCOPE_VIOLATION")
    if existing is not None:
        raise HTTPException(status_code=400, detail="ORGANIZATION_ALREADY_EXISTS")

    organization = Organization(
        id=data.id,
        tenant_id=tenant_id,
        name=data.name,
        status=data.status,
    )
    db.add(organization)
    await db.commit()
    await db.refresh(organization)
    return OrganizationResponse(
        id=organization.id,
        tenant_id=organization.tenant_id,
        name=organization.name,
        status=organization.status,
    )


@router.get("/teams", response_model=TeamListResponse)
async def list_teams(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> TeamListResponse:
    _require_tenancy_permission(user, "tenancy:read")
    result = await db.execute(scoped_select(Team, actor_scope_from_user(user)))
    teams = result.scalars().all()
    items = [_team_response(team) for team in teams]
    return TeamListResponse(items=items, total=len(items))


@router.post(
    "/teams",
    response_model=TeamResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_team(
    data: TeamCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> TeamResponse:
    _require_tenancy_permission(user, "tenancy:write")

    tenant_id = str(user.get("tenant_id") or "default")
    organization = await db.get(Organization, data.organization_id)
    if organization is not None and organization.tenant_id != tenant_id:
        raise HTTPException(status_code=403, detail="TENANT_SCOPE_VIOLATION")
    if organization is None:
        raise HTTPException(status_code=404, detail="ORGANIZATION_NOT_FOUND")

    existing = await db.get(Team, data.id)
    if existing is not None and existing.tenant_id != tenant_id:
        raise HTTPException(status_code=403, detail="TENANT_SCOPE_VIOLATION")
    if existing is not None:
        raise HTTPException(status_code=400, detail="TEAM_ALREADY_EXISTS")

    team = Team(
        id=data.id,
        tenant_id=tenant_id,
        organization_id=data.organization_id,
        name=data.name,
    )
    db.add(team)
    await db.commit()
    await db.refresh(team)
    return _team_response(team)


@router.get("/projects", response_model=ProjectListResponse)
async def list_projects(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> ProjectListResponse:
    _require_tenancy_permission(user, "tenancy:read")
    result = await db.execute(scoped_select(Project, actor_scope_from_user(user)))
    projects = result.scalars().all()
    items = [_project_response(project) for project in projects]
    return ProjectListResponse(items=items, total=len(items))


@router.post(
    "/projects",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_project(
    data: ProjectCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> ProjectResponse:
    _require_tenancy_permission(user, "tenancy:write")

    tenant_id = str(user.get("tenant_id") or "default")
    organization = await db.get(Organization, data.organization_id)
    if organization is not None and organization.tenant_id != tenant_id:
        raise HTTPException(status_code=403, detail="TENANT_SCOPE_VIOLATION")
    if organization is None:
        raise HTTPException(status_code=404, detail="ORGANIZATION_NOT_FOUND")

    if data.team_id is not None:
        team = await db.get(Team, data.team_id)
        if team is not None and (
            team.tenant_id != tenant_id or team.organization_id != data.organization_id
        ):
            raise HTTPException(status_code=403, detail="TENANT_SCOPE_VIOLATION")
        if team is None:
            raise HTTPException(status_code=404, detail="TEAM_NOT_FOUND")

    existing = await db.get(Project, data.id)
    if existing is not None and existing.tenant_id != tenant_id:
        raise HTTPException(status_code=403, detail="TENANT_SCOPE_VIOLATION")
    if existing is not None:
        raise HTTPException(status_code=400, detail="PROJECT_ALREADY_EXISTS")

    project = Project(
        id=data.id,
        tenant_id=tenant_id,
        organization_id=data.organization_id,
        team_id=data.team_id,
        name=data.name,
        status=data.status,
    )
    db.add(project)
    await db.commit()
    await db.refresh(project)
    return _project_response(project)


def _require_tenancy_permission(user: dict[str, Any], permission: str) -> None:
    require_permission_or_403(user, permission)


def _team_response(team: Team) -> TeamResponse:
    return TeamResponse(
        id=team.id,
        tenant_id=team.tenant_id,
        organization_id=team.organization_id,
        name=team.name,
    )


def _project_response(project: Project) -> ProjectResponse:
    return ProjectResponse(
        id=project.id,
        tenant_id=project.tenant_id,
        organization_id=project.organization_id,
        team_id=project.team_id,
        name=project.name,
        status=project.status,
    )
