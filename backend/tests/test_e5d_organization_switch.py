"""E-5d 组织切换：可访问集合/激活组织/权限解析/JWT 与 API Key 语义/数据作用域/审计。

覆盖轻量归属模型下的可访问组织集合（归属组织/组织范围绑定用户与启用组/停用组排除/
system_admin 与 superuser 全组织/跨租户不可见/禁用组织排除/普通角色不越权）、切换
校验与统一 404、激活组织持久化与失效回退、perm_ver 递增与旧 JWT 即时重解析、refresh
新上下文、API Key 实时激活组织且不能切换、组织范围绑定与对象权限仅激活组织生效、
team/project 跨组织过滤、无激活组织兼容、审计稳定类型与无敏感 metadata、/auth/me 与
/rbac/effective 结果、数据查询按激活组织过滤（Organization/Account）。
"""
from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Generator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db, get_read_db
from app.core.deps import get_redis
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models.account import Account
from app.models.asset import Asset
from app.models.audit import AuditEventModel
from app.models.rbac import RoleBindingModel, RoleModel, RoleObjectPermissionModel
from app.models.tenancy import Organization, Project, Team
from app.models.user import User
from app.models.user_group import UserGroupMembershipModel, UserGroupModel
from app.rbac.ops import dump_json_list, new_binding_id, new_role_id
from app.services.auth import AuthService
from tests.memory_redis import MemoryRedis


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
def redis() -> MemoryRedis:
    return MemoryRedis()


@pytest.fixture
def api(
    session_factory: async_sessionmaker[AsyncSession],
    redis: MemoryRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[TestClient, None]:
    monkeypatch.setattr("app.core.deps.AsyncSessionLocal", session_factory)

    async def _session() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _session
    app.dependency_overrides[get_read_db] = _session
    app.dependency_overrides[get_redis] = lambda: redis
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _access(user_id: int, *, tenant_id: str = "default", perm_ver: int | None = None) -> str:
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "username": "alice",
        "tenant_id": tenant_id,
        "jti": uuid.uuid4().hex,
        "iat": int(datetime.now(UTC).timestamp()),
        "permissions": ["assets:read"],
        "menu_permissions": ["dashboard", "assets", "sessions"],
    }
    if perm_ver is not None:
        payload["perm_ver"] = perm_ver
    return create_access_token(payload)


def _jwt(
    user_id: int,
    *,
    permissions: list[str],
    perm_ver: int,
    org_ctx: str | None = None,
    extra_claims: dict[str, Any] | None = None,
    tenant_id: str = "default",
) -> str:
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "username": "alice",
        "tenant_id": tenant_id,
        "jti": uuid.uuid4().hex,
        "iat": int(datetime.now(UTC).timestamp()),
        "permissions": permissions,
        "menu_permissions": ["dashboard", "assets", "sessions"],
        "perm_ver": perm_ver,
        "org_ctx": org_ctx,
    }
    if extra_claims:
        payload.update(extra_claims)
    return create_access_token(payload)


async def _seed_org(
    sf: async_sessionmaker[AsyncSession],
    *,
    org_id: str,
    tenant_id: str = "default",
    name: str | None = None,
    status: str = "active",
) -> Organization:
    async with sf() as session:
        org = Organization(
            id=org_id, tenant_id=tenant_id, name=name or org_id, status=status
        )
        session.add(org)
        await session.commit()
        await session.refresh(org)
        return org


async def _seed_user(
    sf: async_sessionmaker[AsyncSession],
    *,
    username: str = "alice",
    tenant_id: str = "default",
    organization_id: str | None = None,
    team_id: str | None = None,
    project_id: str | None = None,
    active_organization_id: str | None = None,
    is_superuser: bool = False,
) -> User:
    async with sf() as session:
        user = User(
            username=username,
            password_hash=hash_password("Password123!"),
            tenant_id=tenant_id,
            organization_id=organization_id,
            team_id=team_id,
            project_id=project_id,
            active_organization_id=active_organization_id,
            is_superuser=is_superuser,
            password_changed_at=datetime.now(UTC) - timedelta(days=1),
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


async def _seed_role(
    sf: async_sessionmaker[AsyncSession],
    *,
    name: str,
    permissions: list[str],
    tenant_id: str = "default",
    scope_type: str = "system",
    organization_id: str | None = None,
    builtin_key: str | None = None,
    menus: list[str] | None = None,
) -> str:
    async with sf() as session:
        role = RoleModel(
            id=new_role_id(),
            tenant_id=tenant_id,
            name=name,
            display_name=name,
            scope_type=scope_type,
            organization_id=organization_id,
            is_builtin=builtin_key is not None,
            builtin_key=builtin_key,
            permissions_json=dump_json_list(permissions),
            menu_permissions_json=dump_json_list(menus or []),
        )
        session.add(role)
        await session.commit()
        return role.id


async def _seed_binding(
    sf: async_sessionmaker[AsyncSession],
    *,
    role_id: str,
    subject_id: str,
    subject_type: str = "user",
    scope_type: str = "system",
    organization_id: str | None = None,
    tenant_id: str = "default",
) -> None:
    async with sf() as session:
        session.add(
            RoleBindingModel(
                id=new_binding_id(),
                tenant_id=tenant_id,
                role_id=role_id,
                subject_type=subject_type,
                subject_id=subject_id,
                scope_type=scope_type,
                organization_id=organization_id,
            )
        )
        await session.commit()


async def _seed_group(
    sf: async_sessionmaker[AsyncSession],
    *,
    group_id: str,
    user_id: int,
    enabled: bool = True,
    tenant_id: str = "default",
) -> None:
    async with sf() as session:
        session.add(
            UserGroupModel(id=group_id, tenant_id=tenant_id, name=group_id, enabled=enabled)
        )
        session.add(
            UserGroupMembershipModel(
                id=f"ugm_{uuid.uuid4().hex}",
                tenant_id=tenant_id,
                group_id=group_id,
                user_id=user_id,
            )
        )
        await session.commit()


async def _version(sf: async_sessionmaker[AsyncSession], user_id: int) -> int:
    async with sf() as session:
        return int(
            (
                await session.execute(
                    select(User.permissions_version).where(User.id == user_id)
                )
            ).scalar_one()
        )


async def _active_org(sf: async_sessionmaker[AsyncSession], user_id: int) -> str | None:
    async with sf() as session:
        return (
            await session.execute(
                select(User.active_organization_id).where(User.id == user_id)
            )
        ).scalar_one()


def _accessible(api: TestClient, token: str) -> dict[str, Any]:
    response = api.get("/api/v1/tenancy/organizations/accessible", headers=_auth(token))
    assert response.status_code == 200, response.text
    return dict(response.json())


def _switch(api: TestClient, token: str, organization_id: str) -> Any:
    return api.post(
        "/api/v1/tenancy/active-organization",
        json={"organization_id": organization_id},
        headers=_auth(token),
    )


# --- 可访问组织集合 ---------------------------------------------------------


@pytest.mark.asyncio
async def test_accessible_includes_home_and_binding_orgs_only_active_same_tenant(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-home", name="Home")
    await _seed_org(session_factory, org_id="org-bind", name="Bind")
    await _seed_org(session_factory, org_id="org-disabled", name="Disabled", status="disabled")
    await _seed_org(session_factory, org_id="org-other", tenant_id="tenant-b", name="Other")
    user = await _seed_user(session_factory, organization_id="org-home")
    role_id = await _seed_role(
        session_factory, name="org-role", permissions=["assets:read"],
        scope_type="organization", organization_id="org-bind",
    )
    await _seed_binding(
        session_factory, role_id=role_id, subject_id=str(user.id),
        scope_type="organization", organization_id="org-bind",
    )
    # 指向禁用组织的绑定不纳入；跨租户组织永不可见。
    disabled_role = await _seed_role(
        session_factory, name="disabled-role", permissions=["assets:read"],
        scope_type="organization", organization_id="org-disabled",
    )
    await _seed_binding(
        session_factory, role_id=disabled_role, subject_id=str(user.id),
        scope_type="organization", organization_id="org-disabled",
    )
    data = _accessible(api, _access(user.id))
    ids = {item["id"] for item in data["items"]}
    assert ids == {"org-home", "org-bind"}
    assert data["active_organization_id"] == "org-home"
    assert data["total"] == 2
    # 稳定排序 (name, id)：Bind 在 Home 前。
    assert [item["id"] for item in data["items"]] == ["org-bind", "org-home"]
    assert all(item["status"] == "active" for item in data["items"])
    assert all(item["tenant_id"] == "default" for item in data["items"])


@pytest.mark.asyncio
async def test_accessible_via_enabled_group_and_excludes_disabled_group(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-enabled")
    await _seed_org(session_factory, org_id="org-disabled-group")
    user = await _seed_user(session_factory)
    await _seed_group(session_factory, group_id="grp-on", user_id=user.id, enabled=True)
    await _seed_group(session_factory, group_id="grp-off", user_id=user.id, enabled=False)
    role_on = await _seed_role(
        session_factory, name="on", permissions=["assets:read"],
        scope_type="organization", organization_id="org-enabled",
    )
    await _seed_binding(
        session_factory, role_id=role_on, subject_id="grp-on", subject_type="user_group",
        scope_type="organization", organization_id="org-enabled",
    )
    role_off = await _seed_role(
        session_factory, name="off", permissions=["assets:read"],
        scope_type="organization", organization_id="org-disabled-group",
    )
    await _seed_binding(
        session_factory, role_id=role_off, subject_id="grp-off", subject_type="user_group",
        scope_type="organization", organization_id="org-disabled-group",
    )
    data = _accessible(api, _access(user.id))
    assert {item["id"] for item in data["items"]} == {"org-enabled"}
    assert data["active_organization_id"] is None


@pytest.mark.asyncio
async def test_superuser_and_system_admin_see_all_active_orgs(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-a")
    await _seed_org(session_factory, org_id="org-b")
    await _seed_org(session_factory, org_id="org-off", status="disabled")
    await _seed_org(session_factory, org_id="org-x", tenant_id="tenant-b")
    superuser = await _seed_user(session_factory, username="root", is_superuser=True)
    data = _accessible(api, _access(superuser.id))
    assert {item["id"] for item in data["items"]} == {"org-a", "org-b"}

    admin = await _seed_user(session_factory, username="admin")
    admin_role = await _seed_role(
        session_factory, name="system_admin", permissions=["admin"], builtin_key="system_admin"
    )
    await _seed_binding(session_factory, role_id=admin_role, subject_id=str(admin.id))
    data = _accessible(api, _access(admin.id))
    assert {item["id"] for item in data["items"]} == {"org-a", "org-b"}


@pytest.mark.asyncio
async def test_system_admin_via_enabled_group_grants_all_orgs(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-a")
    await _seed_org(session_factory, org_id="org-b")
    user = await _seed_user(session_factory)
    await _seed_group(session_factory, group_id="grp-admin", user_id=user.id, enabled=True)
    admin_role = await _seed_role(
        session_factory, name="system_admin", permissions=["admin"], builtin_key="system_admin"
    )
    await _seed_binding(
        session_factory, role_id=admin_role, subject_id="grp-admin", subject_type="user_group"
    )
    data = _accessible(api, _access(user.id))
    assert {item["id"] for item in data["items"]} == {"org-a", "org-b"}


@pytest.mark.asyncio
async def test_plain_system_role_does_not_grant_all_orgs(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-a")
    await _seed_org(session_factory, org_id="org-b")
    user = await _seed_user(session_factory)
    # 普通系统范围角色（非 system_admin）不推定全组织可见。
    role_id = await _seed_role(session_factory, name="ops", permissions=["assets:read"])
    await _seed_binding(session_factory, role_id=role_id, subject_id=str(user.id))
    data = _accessible(api, _access(user.id))
    assert data["items"] == []
    assert data["active_organization_id"] is None


# --- 切换校验与统一 404 -----------------------------------------------------


@pytest.mark.asyncio
async def test_switch_unified_404_for_missing_cross_tenant_inaccessible_inactive(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-home")
    await _seed_org(session_factory, org_id="org-noaccess")
    await _seed_org(session_factory, org_id="org-off", status="disabled")
    await _seed_org(session_factory, org_id="org-other", tenant_id="tenant-b")
    user = await _seed_user(session_factory, organization_id="org-home")
    token = _access(user.id)
    for target in ("org-missing", "org-other", "org-noaccess", "org-off"):
        response = _switch(api, token, target)
        assert response.status_code == 404, target
        assert response.json()["detail"] == "ORGANIZATION_NOT_FOUND"
    # 统一 404 不泄漏存在性，且未写入激活组织。
    assert await _active_org(session_factory, user.id) is None


@pytest.mark.asyncio
async def test_switch_persists_bumps_version_and_audits(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
    audit_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_org(session_factory, org_id="org-home")
    await _seed_org(session_factory, org_id="org-target")
    user = await _seed_user(session_factory, organization_id="org-home")
    role_id = await _seed_role(
        session_factory, name="target-role", permissions=["accounts:read"],
        scope_type="organization", organization_id="org-target",
    )
    await _seed_binding(
        session_factory, role_id=role_id, subject_id=str(user.id),
        scope_type="organization", organization_id="org-target",
    )
    before = await _version(session_factory, user.id)
    response = _switch(api, _access(user.id), "org-target")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["active_organization_id"] == "org-target"
    assert body["organization"]["id"] == "org-target"
    assert "accounts:read" in body["permissions"]
    assert await _active_org(session_factory, user.id) == "org-target"
    assert await _version(session_factory, user.id) == before + 1

    async with audit_db() as session:
        events = (
            await session.execute(
                select(AuditEventModel).where(
                    AuditEventModel.event_type == "tenancy.organization.switched"
                )
            )
        ).scalars().all()
    assert len(events) == 1
    event = events[0]
    assert event.resource_type == "organization"
    assert event.resource_id == "org-target"
    assert event.event_metadata == {
        "from_organization_id": "org-home",
        "to_organization_id": "org-target",
    }


@pytest.mark.asyncio
async def test_switch_idempotent_no_extra_bump_or_audit(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
    audit_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_org(session_factory, org_id="org-home")
    user = await _seed_user(session_factory, organization_id="org-home")
    token = _access(user.id)
    first = _switch(api, token, "org-home")
    assert first.status_code == 200
    version_after_first = await _version(session_factory, user.id)
    for _ in range(3):
        again = _switch(api, token, "org-home")
        assert again.status_code == 200
        assert again.json()["active_organization_id"] == "org-home"
    assert await _version(session_factory, user.id) == version_after_first
    async with audit_db() as session:
        count = (
            await session.execute(
                select(AuditEventModel).where(
                    AuditEventModel.event_type == "tenancy.organization.switched"
                )
            )
        ).scalars().all()
    # 归属组织即激活组织，重复切换不产生审计。
    assert len(count) == 0


# --- 激活组织失效回退 -------------------------------------------------------


@pytest.mark.asyncio
async def test_active_org_falls_back_when_org_disabled(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-home")
    await _seed_org(session_factory, org_id="org-active")
    user = await _seed_user(
        session_factory, organization_id="org-home", active_organization_id="org-active"
    )
    role_id = await _seed_role(
        session_factory, name="r", permissions=["assets:read"],
        scope_type="organization", organization_id="org-active",
    )
    await _seed_binding(
        session_factory, role_id=role_id, subject_id=str(user.id),
        scope_type="organization", organization_id="org-active",
    )
    assert _accessible(api, _access(user.id))["active_organization_id"] == "org-active"
    # 停用激活组织后回退到仍可访问的归属组织。
    async with session_factory() as session:
        org = await session.get(Organization, "org-active")
        assert org is not None
        org.status = "disabled"
        await session.commit()
    data = _accessible(api, _access(user.id))
    assert data["active_organization_id"] == "org-home"
    assert {item["id"] for item in data["items"]} == {"org-home"}


@pytest.mark.asyncio
async def test_active_org_falls_back_to_null_when_binding_revoked(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-bind")
    user = await _seed_user(session_factory, active_organization_id="org-bind")
    role_id = await _seed_role(
        session_factory, name="r", permissions=["assets:read"],
        scope_type="organization", organization_id="org-bind",
    )
    await _seed_binding(
        session_factory, role_id=role_id, subject_id=str(user.id),
        scope_type="organization", organization_id="org-bind",
    )
    assert _accessible(api, _access(user.id))["active_organization_id"] == "org-bind"
    async with session_factory() as session:
        bindings = (
            await session.execute(
                select(RoleBindingModel).where(RoleBindingModel.subject_id == str(user.id))
            )
        ).scalars().all()
        for binding in bindings:
            await session.delete(binding)
        await session.commit()
    data = _accessible(api, _access(user.id))
    assert data["active_organization_id"] is None
    assert data["items"] == []


# --- JWT / refresh / API Key 语义 ------------------------------------------


@pytest.mark.asyncio
async def test_old_jwt_reresolves_new_org_permissions_after_switch(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-home")
    await _seed_org(session_factory, org_id="org-target")
    user = await _seed_user(session_factory, organization_id="org-home")
    role_id = await _seed_role(
        session_factory, name="target-role", permissions=["accounts:read"],
        scope_type="organization", organization_id="org-target",
    )
    await _seed_binding(
        session_factory, role_id=role_id, subject_id=str(user.id),
        scope_type="organization", organization_id="org-target",
    )
    version = await _version(session_factory, user.id)
    old_token = _access(user.id, perm_ver=version)
    me_before = api.get("/api/v1/auth/me", headers=_auth(old_token))
    assert "accounts:read" not in me_before.json()["permissions"]
    assert _switch(api, old_token, "org-target").status_code == 200
    # 旧 JWT（perm_ver 已过期）下一次请求实时重解析新组织权限，不 401、不沿用旧快照。
    me_after = api.get("/api/v1/auth/me", headers=_auth(old_token))
    assert me_after.status_code == 200
    assert "accounts:read" in me_after.json()["permissions"]
    assert me_after.json()["active_organization_id"] == "org-target"


@pytest.mark.asyncio
async def test_refresh_resigns_new_org_context(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-home")
    await _seed_org(session_factory, org_id="org-target")
    user = await _seed_user(session_factory, organization_id="org-home")
    role_id = await _seed_role(
        session_factory, name="target-role", permissions=["accounts:read"],
        scope_type="organization", organization_id="org-target",
    )
    await _seed_binding(
        session_factory, role_id=role_id, subject_id=str(user.id),
        scope_type="organization", organization_id="org-target",
    )
    login = api.post(
        "/api/v1/auth/login", json={"tenant_id": user.tenant_id, "username": user.username, "password": "Password123!"}
    )
    assert login.status_code == 200, login.text
    tokens = login.json()
    assert _switch(api, tokens["access_token"], "org-target").status_code == 200
    refreshed = api.post(
        "/api/v1/auth/token/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert refreshed.status_code == 200, refreshed.text
    new_access = refreshed.json()["access_token"]
    me = api.get("/api/v1/auth/me", headers=_auth(new_access))
    assert me.json()["active_organization_id"] == "org-target"
    assert "accounts:read" in me.json()["permissions"]


@pytest.mark.asyncio
async def test_api_key_uses_active_org_but_cannot_switch(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-home")
    await _seed_org(session_factory, org_id="org-target")
    user = await _seed_user(session_factory, organization_id="org-home")
    role_id = await _seed_role(
        session_factory, name="target-role", permissions=["accounts:read"],
        scope_type="organization", organization_id="org-target",
    )
    await _seed_binding(
        session_factory, role_id=role_id, subject_id=str(user.id),
        scope_type="organization", organization_id="org-target",
    )
    async with session_factory() as session:
        key = await AuthService.create_api_key(session, user.id, "ci")
    header = {"X-API-Key": f"{key['key_id']}:{key['secret']}"}
    # 切换前：API Key 按归属组织解析，无 target 权限。
    me_before = api.get("/api/v1/auth/me", headers=header)
    assert "accounts:read" not in me_before.json()["permissions"]
    # 用登录会话切换到 target。
    assert _switch(api, _access(user.id), "org-target").status_code == 200
    # API Key 每次请求实时按当前激活组织解析。
    me_after = api.get("/api/v1/auth/me", headers=header)
    assert "accounts:read" in me_after.json()["permissions"]
    assert me_after.json()["active_organization_id"] == "org-target"
    # API Key 不能调用切换接口。
    denied = api.post(
        "/api/v1/tenancy/active-organization",
        json={"organization_id": "org-home"},
        headers=header,
    )
    assert denied.status_code == 403


# --- 组织范围绑定/对象权限仅激活组织生效 ------------------------------------


@pytest.mark.asyncio
async def test_org_binding_only_applies_for_active_org(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-a")
    await _seed_org(session_factory, org_id="org-b")
    user = await _seed_user(session_factory, organization_id="org-a")
    role_b = await _seed_role(
        session_factory, name="b-role", permissions=["accounts:read"],
        scope_type="organization", organization_id="org-b",
    )
    await _seed_binding(
        session_factory, role_id=role_b, subject_id=str(user.id),
        scope_type="organization", organization_id="org-b",
    )
    token = _access(user.id)
    # 激活 org-a 时 org-b 绑定不生效。
    me_a = api.get("/api/v1/auth/me", headers=_auth(token))
    assert me_a.json()["active_organization_id"] == "org-a"
    assert "accounts:read" not in me_a.json()["permissions"]
    effective_a = api.get("/api/v1/rbac/effective", headers=_auth(token))
    assert "accounts:read" not in effective_a.json()["permissions"]
    # 切换到 org-b 后生效。
    assert _switch(api, token, "org-b").status_code == 200
    me_b = api.get("/api/v1/auth/me", headers=_auth(token))
    assert "accounts:read" in me_b.json()["permissions"]
    effective_b = api.get("/api/v1/rbac/effective", headers=_auth(token))
    assert "accounts:read" in effective_b.json()["permissions"]


@pytest.mark.asyncio
async def test_object_permission_filtered_by_active_org(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-a")
    await _seed_org(session_factory, org_id="org-b")
    user = await _seed_user(session_factory, organization_id="org-a")
    # org-b 范围角色使用户可访问 org-b；对象权限挂在该角色上、指向 org-b。
    role_b = await _seed_role(
        session_factory, name="obj-role-b", permissions=["assets:read"],
        scope_type="organization", organization_id="org-b",
    )
    await _seed_binding(
        session_factory, role_id=role_b, subject_id=str(user.id),
        scope_type="organization", organization_id="org-b",
    )
    async with session_factory() as session:
        session.add(
            RoleObjectPermissionModel(
                id=f"rop_{uuid.uuid4().hex}",
                tenant_id="default",
                role_id=role_b,
                resource_type="organization",
                resource_id="org-b",
                action="accounts:read",
            )
        )
        await session.commit()
    token = _access(user.id)
    # 激活 org-a：org-b 角色与指向 org-b 的对象权限均不生效。
    eff_a = api.get("/api/v1/rbac/effective", headers=_auth(token))
    assert "accounts:read" not in eff_a.json()["permissions"]
    assert _switch(api, token, "org-b").status_code == 200
    eff_b = api.get("/api/v1/rbac/effective", headers=_auth(token))
    assert "accounts:read" in eff_b.json()["permissions"]
    assert any(
        item["resource_id"] == "org-b" and item["action"] == "accounts:read"
        for item in eff_b.json()["object_permissions"]
    )


# --- team/project 跨组织过滤与数据作用域 ------------------------------------


@pytest.mark.asyncio
async def test_team_project_filtered_to_active_org(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-a")
    await _seed_org(session_factory, org_id="org-b")
    async with session_factory() as session:
        session.add(Team(id="team-b", tenant_id="default", organization_id="org-b", name="T"))
        session.add(
            Project(id="proj-b", tenant_id="default", organization_id="org-b", name="P")
        )
        await session.commit()
    # 归属 org-a，但 team/project 指向 org-b：激活 org-a 时丢弃跨组织 team/project。
    user = await _seed_user(
        session_factory, organization_id="org-a", team_id="team-b", project_id="proj-b"
    )
    role_id = await _seed_role(session_factory, name="tenancy", permissions=["tenancy:read"])
    await _seed_binding(session_factory, role_id=role_id, subject_id=str(user.id))
    token = _access(user.id)
    eff = api.get("/api/v1/rbac/effective", headers=_auth(token))
    assert eff.status_code == 200
    # 数据作用域：org-a 激活时组织列表只含 org-a（team/project 已丢弃，不泄漏 org-b）。
    orgs = api.get("/api/v1/tenancy/organizations", headers=_auth(token))
    assert orgs.status_code == 200
    assert {item["id"] for item in orgs.json()["items"]} == {"org-a"}


@pytest.mark.asyncio
async def test_account_data_scope_filtered_by_active_org(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-a")
    await _seed_org(session_factory, org_id="org-b")
    async with session_factory() as session:
        asset = Asset(name="host", address="10.0.0.1", platform_id=1, tenant_id="default")
        session.add(asset)
        await session.flush()
        session.add(
            Account(
                asset_id=asset.id, username="a", secret_id="s-a",
                tenant_id="default", organization_id="org-a",
            )
        )
        session.add(
            Account(
                asset_id=asset.id, username="b", secret_id="s-b",
                tenant_id="default", organization_id="org-b",
            )
        )
        await session.commit()
    user = await _seed_user(session_factory, organization_id="org-a")
    role_id = await _seed_role(session_factory, name="accounts", permissions=["accounts:read"])
    await _seed_binding(session_factory, role_id=role_id, subject_id=str(user.id))
    role_b = await _seed_role(
        session_factory, name="accounts-b", permissions=["accounts:read"],
        scope_type="organization", organization_id="org-b",
    )
    await _seed_binding(
        session_factory, role_id=role_b, subject_id=str(user.id),
        scope_type="organization", organization_id="org-b",
    )
    token = _access(user.id)
    list_a = api.get("/api/v1/accounts/", headers=_auth(token))
    assert list_a.status_code == 200, list_a.text
    assert {item["username"] for item in list_a.json()["items"]} == {"a"}
    assert _switch(api, token, "org-b").status_code == 200
    list_b = api.get("/api/v1/accounts/", headers=_auth(token))
    assert {item["username"] for item in list_b.json()["items"]} == {"b"}


@pytest.mark.asyncio
async def test_no_accessible_org_keeps_legacy_scope(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    # 无任何可访问组织且无激活组织：保持既有作用域行为（不收紧）。
    user = await _seed_user(session_factory)
    role_id = await _seed_role(session_factory, name="tenancy", permissions=["tenancy:read"])
    await _seed_binding(session_factory, role_id=role_id, subject_id=str(user.id))
    token = _access(user.id)
    data = _accessible(api, token)
    assert data["items"] == []
    assert data["active_organization_id"] is None
    me = api.get("/api/v1/auth/me", headers=_auth(token))
    assert me.json()["active_organization_id"] is None
    assert me.json()["organizations"] == []


# --- /auth/me 与模型/迁移 ---------------------------------------------------


@pytest.mark.asyncio
async def test_me_returns_active_org_and_accessible_list(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-home", name="Home")
    await _seed_org(session_factory, org_id="org-bind", name="Bind")
    user = await _seed_user(session_factory, organization_id="org-home")
    role_id = await _seed_role(
        session_factory, name="r", permissions=["assets:read"],
        scope_type="organization", organization_id="org-bind",
    )
    await _seed_binding(
        session_factory, role_id=role_id, subject_id=str(user.id),
        scope_type="organization", organization_id="org-bind",
    )
    me = api.get("/api/v1/auth/me", headers=_auth(_access(user.id)))
    assert me.status_code == 200
    body = me.json()
    assert body["active_organization_id"] == "org-home"
    assert {org["id"] for org in body["organizations"]} == {"org-home", "org-bind"}
    assert all({"id", "name", "status"} <= set(org) for org in body["organizations"])


def test_user_model_and_migration_define_active_organization_id() -> None:
    from pathlib import Path

    assert "active_organization_id" in User.__table__.columns
    column = User.__table__.columns["active_organization_id"]
    assert column.nullable is True
    versions = Path(__file__).resolve().parents[1] / "alembic" / "versions"
    migration = next(versions.glob("*e5d1a2b3c4d5*.py")).read_text()
    assert 'down_revision: str | None = "e5b1a2b3c4d5"' in migration
    assert "active_organization_id" in migration
    assert "users" in migration


# --- P2-1 回归：激活组织回退 null 时旧 JWT 不得沿用旧组织权限 ------------------


@pytest.mark.asyncio
async def test_p2_1_disabled_org_fallback_null_reresolves_old_jwt(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-x")
    # 用户仅通过组织范围绑定可达 org-x（无归属组织）。
    user = await _seed_user(session_factory)
    role_id = await _seed_role(
        session_factory, name="x-role", permissions=["accounts:read"],
        scope_type="organization", organization_id="org-x",
    )
    await _seed_binding(
        session_factory, role_id=role_id, subject_id=str(user.id),
        scope_type="organization", organization_id="org-x",
    )
    assert _switch(api, _access(user.id), "org-x").status_code == 200
    version = await _version(session_factory, user.id)
    # perm_ver 匹配、org_ctx=org-x 的旧 JWT（快照含 org-x 角色权限）。
    token = _jwt(user.id, permissions=["accounts:read"], perm_ver=version, org_ctx="org-x")
    me_before = api.get("/api/v1/auth/me", headers=_auth(token))
    assert me_before.json()["active_organization_id"] == "org-x"
    assert "accounts:read" in me_before.json()["permissions"]

    # 带外停用 org-x（不递增 perm_ver）。
    async with session_factory() as session:
        org = await session.get(Organization, "org-x")
        assert org is not None
        org.status = "disabled"
        await session.commit()
    assert await _version(session_factory, user.id) == version  # 版本未变

    # 旧 JWT 下一次请求：上下文回退 null，权限强制重解析，不 401、不沿用旧组织权限。
    me_after = api.get("/api/v1/auth/me", headers=_auth(token))
    assert me_after.status_code == 200
    assert me_after.json()["active_organization_id"] is None
    assert me_after.json()["organizations"] == []
    assert "accounts:read" not in me_after.json()["permissions"]
    # 残留权限不得读取租户级账号数据。
    accounts = api.get("/api/v1/accounts/", headers=_auth(token))
    assert accounts.status_code == 403


# --- P3-2 对抗：伪造/携带 JWT 组织声明不采纳，权限与数据仍按 DB ------------------


@pytest.mark.asyncio
async def test_forged_jwt_org_claim_does_not_override_db_context(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-a")
    await _seed_org(session_factory, org_id="org-b")
    async with session_factory() as session:
        asset = Asset(name="host", address="10.0.0.1", platform_id=1, tenant_id="default")
        session.add(asset)
        await session.flush()
        session.add(Account(asset_id=asset.id, username="a", secret_id="s-a",
                            tenant_id="default", organization_id="org-a"))
        session.add(Account(asset_id=asset.id, username="b", secret_id="s-b",
                            tenant_id="default", organization_id="org-b"))
        await session.commit()
    user = await _seed_user(session_factory, organization_id="org-a")
    role_id = await _seed_role(session_factory, name="accounts", permissions=["accounts:read"])
    await _seed_binding(session_factory, role_id=role_id, subject_id=str(user.id))
    version = await _version(session_factory, user.id)
    # 伪造声明：声称 org-b、并附带越权 permissions 与 organization_id 声明。
    token = _jwt(
        user.id, permissions=["accounts:read", "accounts:write"], perm_ver=version,
        org_ctx="org-b", extra_claims={"organization_id": "org-b"},
    )
    me = api.get("/api/v1/auth/me", headers=_auth(token))
    assert me.status_code == 200
    assert me.json()["active_organization_id"] == "org-a"  # DB 归属，非伪造 org-b
    assert "accounts:write" not in me.json()["permissions"]  # 伪造越权权限被拒
    assert {org["id"] for org in me.json()["organizations"]} == {"org-a"}
    accounts = api.get("/api/v1/accounts/", headers=_auth(token))
    assert accounts.status_code == 200
    assert {item["username"] for item in accounts.json()["items"]} == {"a"}  # 不泄漏 org-b


@pytest.mark.asyncio
async def test_forged_jwt_org_claim_without_access_grants_nothing(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-b")
    user = await _seed_user(session_factory)  # 无归属、无绑定
    version = await _version(session_factory, user.id)
    token = _jwt(
        user.id, permissions=["accounts:read"], perm_ver=version,
        org_ctx="org-b", extra_claims={"organization_id": "org-b"},
    )
    me = api.get("/api/v1/auth/me", headers=_auth(token))
    assert me.status_code == 200
    assert me.json()["active_organization_id"] is None
    assert me.json()["organizations"] == []
    assert "accounts:read" not in me.json()["permissions"]
    assert api.get("/api/v1/accounts/", headers=_auth(token)).status_code == 403


# --- P3-A 回归：缺 org_ctx 声明的升级前旧令牌回退 null 也强制重解析 --------------


@pytest.mark.asyncio
async def test_p3a_legacy_token_without_org_ctx_reresolves_on_fallback(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_org(session_factory, org_id="org-x")
    user = await _seed_user(session_factory)  # 仅绑定可达 org-x，无归属
    role_id = await _seed_role(
        session_factory, name="x-role", permissions=["accounts:read"],
        scope_type="organization", organization_id="org-x",
    )
    await _seed_binding(
        session_factory, role_id=role_id, subject_id=str(user.id),
        scope_type="organization", organization_id="org-x",
    )
    assert _switch(api, _access(user.id), "org-x").status_code == 200
    version = await _version(session_factory, user.id)
    # 升级前签发的旧令牌：perm_ver 匹配但缺 org_ctx 声明。
    legacy_token = create_access_token(
        {
            "sub": str(user.id),
            "username": "alice",
            "tenant_id": "default",
            "jti": uuid.uuid4().hex,
            "iat": int(datetime.now(UTC).timestamp()),
            "permissions": ["accounts:read"],
            "menu_permissions": ["dashboard", "assets", "sessions"],
            "perm_ver": version,
        }
    )
    # 带外停用 org-x（不递增 perm_ver），有效激活组织回退 null。
    async with session_factory() as session:
        org = await session.get(Organization, "org-x")
        assert org is not None
        org.status = "disabled"
        await session.commit()
    me = api.get("/api/v1/auth/me", headers=_auth(legacy_token))
    assert me.status_code == 200  # 不 401
    assert me.json()["active_organization_id"] is None
    assert "accounts:read" not in me.json()["permissions"]  # 不残留旧组织权限
    assert api.get("/api/v1/accounts/", headers=_auth(legacy_token)).status_code == 403


@pytest.mark.asyncio
async def test_org_ctx_matching_fast_path_preserved(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    # 无组织用户：带 org_ctx=None 且 perm_ver 匹配的令牌仍走快照快路径（B-3 语义不变）。
    user = await _seed_user(session_factory)
    role_id = await _seed_role(session_factory, name="super", permissions=["admin"])
    await _seed_binding(session_factory, role_id=role_id, subject_id=str(user.id))
    version = await _version(session_factory, user.id)
    token = _jwt(user.id, permissions=["assets:read"], perm_ver=version, org_ctx=None)
    me = api.get("/api/v1/auth/me", headers=_auth(token))
    assert me.status_code == 200
    assert me.json()["permissions"] == ["assets:read"]  # 信任签发快照，未重解析为 admin
