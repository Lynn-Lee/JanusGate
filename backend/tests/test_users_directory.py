"""B-7：GET /api/v1/users/ 用户目录权限收紧与分页回归。

默认 assets:read 与空权限不再放行；仅管理/配置权限可列出本租户活跃用户；
limit/offset 分页（默认 50，1..200，offset>=0），username asc, id asc 稳定排序。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.user import User
from app.rbac.permissions import expand_legacy_admin_permissions


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def clear_overrides() -> None:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def _install(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: str = "tenant-a",
    permissions: list[str],
) -> None:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": tenant_id,
        "organization_id": None,
        "team_id": None,
        "project_id": None,
        "permissions": list(expand_legacy_admin_permissions(permissions)),
    }


async def _seed(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    user_id: int,
    username: str,
    tenant_id: str = "tenant-a",
    is_active: bool = True,
) -> None:
    async with session_factory() as session:
        session.add(
            User(
                id=user_id,
                username=username,
                tenant_id=tenant_id,
                password_hash="x",
                is_active=is_active,
                display_name="",
            )
        )
        await session.commit()


ALLOWED_PERMISSIONS = [
    "admin",
    "acl:read",
    "rbac:read",
    "rbac:manage",
    "workflow:admin",
    "webhooks:read",
    "webhooks:write",
    "notifications:read",
    "notifications:write",
    "assets:write",
]


@pytest.mark.parametrize("permission", ALLOWED_PERMISSIONS)
@pytest.mark.asyncio
async def test_management_permissions_can_list_directory(
    session_factory: async_sessionmaker[AsyncSession], permission: str
) -> None:
    await _seed(session_factory, user_id=42, username="bob")
    _install(session_factory, permissions=[permission])
    with TestClient(app) as client:
        response = client.get("/api/v1/users/")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["username"] == "bob"
    assert body["limit"] == 50
    assert body["offset"] == 0


@pytest.mark.parametrize(
    "permissions",
    [
        [],
        ["assets:read"],
        ["assets:read", "sessions:connect"],
        ["sessions:connect"],
        ["audit:read"],
        ["accounts:read"],
        ["assets:test"],
    ],
)
@pytest.mark.asyncio
async def test_default_and_unrelated_permissions_are_denied(
    session_factory: async_sessionmaker[AsyncSession], permissions: list[str]
) -> None:
    await _seed(session_factory, user_id=42, username="bob")
    _install(session_factory, permissions=permissions)
    with TestClient(app) as client:
        response = client.get("/api/v1/users/")
    assert response.status_code == 404
    assert response.json()["detail"] == "USERS_NOT_FOUND"


@pytest.mark.asyncio
async def test_directory_is_tenant_isolated_and_hides_inactive(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory, user_id=42, username="bob")
    await _seed(session_factory, user_id=7, username="carol", tenant_id="tenant-b")
    await _seed(session_factory, user_id=8, username="inactive", is_active=False)
    _install(session_factory, permissions=["admin"])
    with TestClient(app) as client:
        listed_a = client.get("/api/v1/users/")
        _install(session_factory, tenant_id="tenant-b", permissions=["admin"])
        listed_b = client.get("/api/v1/users/")
    assert listed_a.status_code == 200
    assert listed_a.json()["total"] == 1
    assert listed_a.json()["items"] == [
        {"id": 42, "username": "bob", "display_name": "", "auth_type": "local"}
    ]
    assert "password" not in listed_a.json()["items"][0]
    assert "password_hash" not in listed_a.json()["items"][0]
    assert listed_b.json()["items"] == [
        {"id": 7, "username": "carol", "display_name": "", "auth_type": "local"}
    ]


@pytest.mark.asyncio
async def test_directory_pagination_limit_offset_and_total(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    # 乱序插入，验证 username asc 稳定排序（username 全局唯一）。
    for user_id, username in [(5, "dave"), (1, "bob"), (4, "alice"), (3, "eve"), (2, "carol")]:
        await _seed(session_factory, user_id=user_id, username=username)
    _install(session_factory, permissions=["acl:read"])
    with TestClient(app) as client:
        page1 = client.get("/api/v1/users/", params={"limit": 2, "offset": 0})
        page2 = client.get("/api/v1/users/", params={"limit": 2, "offset": 2})
        page3 = client.get("/api/v1/users/", params={"limit": 2, "offset": 4})
        beyond = client.get("/api/v1/users/", params={"limit": 2, "offset": 6})
    assert page1.status_code == page2.status_code == page3.status_code == 200
    assert page1.json()["total"] == page2.json()["total"] == page3.json()["total"] == 5
    assert [item["username"] for item in page1.json()["items"]] == ["alice", "bob"]
    assert [item["id"] for item in page1.json()["items"]] == [4, 1]
    assert [item["id"] for item in page2.json()["items"]] == [2, 5]
    assert [item["id"] for item in page3.json()["items"]] == [3]
    assert page2.json()["limit"] == 2
    assert page2.json()["offset"] == 2
    assert beyond.json()["items"] == []
    assert beyond.json()["total"] == 5


@pytest.mark.asyncio
async def test_directory_pagination_parameter_validation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _install(session_factory, permissions=["acl:read"])
    with TestClient(app) as client:
        assert client.get("/api/v1/users/", params={"limit": 0}).status_code == 422
        assert client.get("/api/v1/users/", params={"limit": 201}).status_code == 422
        assert client.get("/api/v1/users/", params={"offset": -1}).status_code == 422
        assert client.get("/api/v1/users/", params={"limit": 200}).status_code == 200
        assert client.get("/api/v1/users/").json()["limit"] == 50