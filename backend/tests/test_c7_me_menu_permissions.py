"""C-7（基线 Q-05）：/auth/me 返回有效 menu_permissions。

覆盖超管全菜单、默认普通用户、内置审计员/组织管理员、自定义角色菜单、
B-3 权限变更即时性（同一令牌下一次请求即反映新菜单）与 API Key 路径。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user, get_redis
from app.core.security import hash_password
from app.main import app
from app.models.user import User
from app.rbac.constants import ALL_MENU_KEYS
from app.rbac.permissions import expand_legacy_admin_permissions
from app.services.auth import AuthService
from tests.memory_redis import MemoryRedis

ADMIN_ACTOR: dict[str, Any] = {
    "id": "999",
    "username": "root",
    "tenant_id": "default",
    "organization_id": None,
    "team_id": None,
    "project_id": None,
    "permissions": list(expand_legacy_admin_permissions(["admin"])),
    "group_ids": [],
}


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
def api(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[TestClient, None]:
    redis = MemoryRedis()
    monkeypatch.setattr("app.core.deps.AsyncSessionLocal", session_factory)

    async def _session() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _session
    app.dependency_overrides[get_read_db] = _session
    app.dependency_overrides[get_redis] = lambda: redis
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        yield client
    app.dependency_overrides.clear()


async def _seed_user(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    username: str = "alice",
    is_superuser: bool = False,
) -> User:
    async with session_factory() as session:
        user = User(
            username=username,
            password_hash=hash_password("Password123!"),
            tenant_id="default",
            is_superuser=is_superuser,
            password_changed_at=datetime.now(UTC) - timedelta(days=1),
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


def _login(api: TestClient, username: str = "alice") -> str:
    response = api.post(
        "/api/v1/auth/login", json={"username": username, "password": "Password123!"}
    )
    assert response.status_code == 200, response.text
    return str(response.json()["access_token"])


def _me(api: TestClient, token: str) -> dict[str, Any]:
    response = api.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200, response.text
    return dict(response.json())


def _as_admin() -> None:
    app.dependency_overrides[current_user] = lambda: dict(ADMIN_ACTOR)


def _as_user() -> None:
    app.dependency_overrides.pop(current_user, None)


def _builtin_role_id(api: TestClient, name: str) -> str:
    _as_admin()
    listed = api.get("/api/v1/roles/")
    assert listed.status_code == 200, listed.text
    body = listed.json()
    items = body["items"] if isinstance(body, dict) else body
    for role in items:
        if role.get("name") == name:
            return str(role["id"])
    raise AssertionError(f"builtin role {name} not found")


def _bind(api: TestClient, *, role_id: str, subject_id: str) -> None:
    _as_admin()
    created = api.post(
        "/api/v1/role-bindings/",
        json={
            "role_id": role_id,
            "subject_type": "user",
            "subject_id": subject_id,
            "scope_type": "system",
            "organization_id": None,
        },
    )
    assert created.status_code == 201, created.text


@pytest.mark.asyncio
async def test_superuser_me_returns_all_menu_keys(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_user(session_factory, username="root", is_superuser=True)
    token = _login(api, "root")
    body = _me(api, token)
    assert sorted(body["menu_permissions"]) == sorted(ALL_MENU_KEYS)
    assert "admin" in body["permissions"]


@pytest.mark.asyncio
async def test_default_user_me_returns_user_menus(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await _seed_user(session_factory)
    token = _login(api)
    body = _me(api, token)
    assert sorted(body["menu_permissions"]) == ["assets", "dashboard", "sessions"]


@pytest.mark.asyncio
async def test_auditor_binding_reflected_immediately_on_same_token(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _seed_user(session_factory)
    token = _login(api)
    assert sorted(_me(api, token)["menu_permissions"]) == ["assets", "dashboard", "sessions"]
    _bind(api, role_id=_builtin_role_id(api, "auditor"), subject_id=str(user.id))
    _as_user()
    # B-3：绑定变更递增权限版本，同一令牌下一次 /me 即重解析菜单。
    # 登录时补齐的默认 user 绑定仍在，菜单按全部有效绑定合并。
    body = _me(api, token)
    assert sorted(body["menu_permissions"]) == ["assets", "audits", "dashboard", "sessions"]
    assert "audit:read" in body["permissions"]


@pytest.mark.asyncio
async def test_org_admin_menus_exclude_settings(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _seed_user(session_factory)
    _bind(api, role_id=_builtin_role_id(api, "org_admin"), subject_id=str(user.id))
    _as_user()
    token = _login(api)
    menus = set(_me(api, token)["menu_permissions"])
    assert {"assets", "accounts", "sessions", "audits", "workflows", "tenancy", "rbac"} <= menus
    assert "settings" not in menus


@pytest.mark.asyncio
async def test_custom_role_menus_and_menu_edit_immediacy(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _seed_user(session_factory)
    _as_admin()
    created = api.post(
        "/api/v1/roles/",
        json={
            "name": "ops-view",
            "display_name": "运维只读",
            "permissions": ["assets:read", "audit:read"],
            "menu_permissions": ["assets", "audits"],
        },
    )
    assert created.status_code == 201, created.text
    role_id = str(created.json()["id"])
    _bind(api, role_id=role_id, subject_id=str(user.id))
    _as_user()
    token = _login(api)
    assert sorted(_me(api, token)["menu_permissions"]) == ["assets", "audits"]
    _as_admin()
    updated = api.patch(
        f"/api/v1/roles/{role_id}",
        json={"menu_permissions": ["assets", "audits", "sessions"]},
    )
    assert updated.status_code == 200, updated.text
    _as_user()
    assert sorted(_me(api, token)["menu_permissions"]) == ["assets", "audits", "sessions"]


@pytest.mark.asyncio
async def test_api_key_me_returns_resolved_menus(
    api: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    user = await _seed_user(session_factory)
    _bind(api, role_id=_builtin_role_id(api, "auditor"), subject_id=str(user.id))
    _as_user()
    async with session_factory() as session:
        created = await AuthService.create_api_key(session, user.id, "脚本")
    response = api.get(
        "/api/v1/auth/me",
        headers={"X-API-Key": f"{created['key_id']}:{created['secret']}"},
    )
    assert response.status_code == 200, response.text
    assert sorted(response.json()["menu_permissions"]) == ["audits", "dashboard", "sessions"]


def test_openapi_user_me_includes_menu_permissions() -> None:
    schema = app.openapi()["components"]["schemas"]["UserMeResponse"]
    assert "menu_permissions" in schema["properties"]
    assert schema["properties"]["menu_permissions"]["type"] == "array"
