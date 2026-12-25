"""B-3 权限即时性：权限版本签发、变更原子递增、认证边界实时重解析。

覆盖角色授予/收回（含高权限）、角色权限/菜单变更、对象权限、用户组成员/
启用/角色/删除、refresh 携带新版本、旧令牌与非法版本的重解析、Redis 故障
fail-closed、API Key 实时解析回归，以及版本递增与变更同事务的原子性。
"""
from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user, get_redis
from app.core.security import create_access_token, create_refresh_token, decode_token, hash_password
from app.main import app
from app.models.rbac import RoleBindingModel
from app.models.user import User
from app.rbac.ops import new_binding_id, new_role_id
from app.rbac.permission_versions import bump_permissions_version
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
def redis() -> MemoryRedis:
    return MemoryRedis()


@pytest.fixture
def api(
    session_factory: async_sessionmaker[AsyncSession],
    redis: MemoryRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[TestClient, None]:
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


def _as_admin() -> None:
    app.dependency_overrides[current_user] = lambda: dict(ADMIN_ACTOR)


def _as_user(actor: dict[str, Any] | None) -> None:
    if actor is None:
        app.dependency_overrides.pop(current_user, None)
    else:
        app.dependency_overrides[current_user] = lambda: actor


async def _seed_user(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    username: str = "alice",
    tenant_id: str = "default",
    is_superuser: bool = False,
) -> User:
    async with session_factory() as session:
        user = User(
            username=username,
            password_hash="hashed",
            tenant_id=tenant_id,
            is_superuser=is_superuser,
            password_changed_at=datetime.now(UTC) - timedelta(days=1),
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


async def _version(session_factory: async_sessionmaker[AsyncSession], user_id: int) -> int:
    async with session_factory() as session:
        value = (
            await session.execute(
                select(User.permissions_version).where(User.id == user_id)
            )
        ).scalar_one()
    return int(value)


def _access(
    user_id: int,
    *,
    permissions: list[str],
    perm_ver: int | None,
    sid: str | None = None,
) -> str:
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "username": "alice",
        "tenant_id": "default",
        "jti": uuid.uuid4().hex,
        "iat": int(datetime.now(UTC).timestamp()),
        "permissions": permissions,
        # C-7：菜单键与权限同快照；缺失声明的旧令牌会触发重解析。
        "menu_permissions": ["dashboard", "assets", "sessions"],
        # E-5d：升级后令牌带组织快照标记；无组织用户为 None，与 DB 有效激活组织
        # 一致时走快路径（缺 org_ctx 声明的升级前旧令牌一律重解析，见 test_e5d）。
        "org_ctx": None,
    }
    if perm_ver is not None:
        payload["perm_ver"] = perm_ver
    if sid is not None:
        payload["sid"] = sid
    return create_access_token(payload)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _me_permissions(api: TestClient, token: str) -> list[str]:
    response = api.get("/api/v1/auth/me", headers=_auth(token))
    assert response.status_code == 200, response.text
    return list(response.json()["permissions"])


async def _create_role(
    api: TestClient, *, name: str, permissions: list[str], menus: list[str] | None = None
) -> str:
    _as_admin()
    created = api.post(
        "/api/v1/roles/",
        json={
            "name": name,
            "display_name": name,
            "permissions": permissions,
            "menu_permissions": menus or [],
        },
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


async def _bind(
    api: TestClient,
    *,
    role_id: str,
    subject_type: str = "user",
    subject_id: str,
) -> str:
    _as_admin()
    created = api.post(
        "/api/v1/role-bindings/",
        json={
            "role_id": role_id,
            "subject_type": subject_type,
            "subject_id": subject_id,
            "scope_type": "system",
            "organization_id": None,
        },
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


@pytest.mark.asyncio
async def test_login_token_carries_current_permission_version(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        user = User(
            username="alice",
            password_hash=hash_password("Password123!"),
            tenant_id="default",
            password_changed_at=datetime.now(UTC) - timedelta(days=1),
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        user_id = user.id

    _as_user(None)
    response = api.post(
        "/api/v1/auth/login", json={"username": "alice", "password": "Password123!"}
    )
    assert response.status_code == 200, response.text
    payload = decode_token(response.json()["access_token"])
    assert payload["perm_ver"] == await _version(session_factory, user_id)
    refresh_payload = decode_token(response.json()["refresh_token"])
    assert refresh_payload["perm_ver"] == payload["perm_ver"]


@pytest.mark.asyncio
async def test_role_grant_takes_effect_immediately_on_old_access(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    token = _access(user.id, permissions=["assets:read", "sessions:connect"], perm_ver=0)
    _as_user(None)
    assert api.get("/api/v1/roles/", headers=_auth(token)).status_code == 403

    role_id = await _create_role(api, name="ops", permissions=["rbac:read"])
    await _bind(api, role_id=role_id, subject_id=str(user.id))
    assert await _version(session_factory, user.id) == 1

    _as_user(None)
    assert api.get("/api/v1/roles/", headers=_auth(token)).status_code == 200
    assert "rbac:read" in _me_permissions(api, token)


@pytest.mark.asyncio
async def test_high_privilege_revocation_is_immediate(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    role_id = await _create_role(api, name="super", permissions=["admin"])
    binding_id = await _bind(api, role_id=role_id, subject_id=str(user.id))
    version = await _version(session_factory, user.id)
    token = _access(user.id, permissions=["admin"], perm_ver=version)
    _as_user(None)
    assert api.get("/api/v1/admin/users/", headers=_auth(token)).status_code == 200

    _as_admin()
    deleted = api.delete(f"/api/v1/role-bindings/{binding_id}")
    assert deleted.status_code == 204, deleted.text

    _as_user(None)
    assert api.get("/api/v1/admin/users/", headers=_auth(token)).status_code == 403
    assert "admin" not in _me_permissions(api, token)


@pytest.mark.asyncio
async def test_role_permission_update_downgrades_immediately(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    role_id = await _create_role(api, name="ops", permissions=["rbac:read"])
    await _bind(api, role_id=role_id, subject_id=str(user.id))
    version = await _version(session_factory, user.id)
    token = _access(user.id, permissions=["rbac:read"], perm_ver=version)
    _as_user(None)
    assert api.get("/api/v1/roles/", headers=_auth(token)).status_code == 200

    _as_admin()
    patched = api.patch(f"/api/v1/roles/{role_id}", json={"permissions": ["assets:read"]})
    assert patched.status_code == 200, patched.text

    _as_user(None)
    assert api.get("/api/v1/roles/", headers=_auth(token)).status_code == 403
    assert "rbac:read" not in _me_permissions(api, token)


@pytest.mark.asyncio
async def test_menu_only_change_bumps_version(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    role_id = await _create_role(api, name="ops", permissions=["rbac:read"])
    await _bind(api, role_id=role_id, subject_id=str(user.id))
    before = await _version(session_factory, user.id)

    _as_admin()
    patched = api.patch(f"/api/v1/roles/{role_id}", json={"menu_permissions": ["audits"]})
    assert patched.status_code == 200, patched.text
    assert await _version(session_factory, user.id) == before + 1

    # 仅改显示名/描述不影响权限，不递增版本。
    renamed = api.patch(f"/api/v1/roles/{role_id}", json={"display_name": "运维"})
    assert renamed.status_code == 200, renamed.text
    assert await _version(session_factory, user.id) == before + 1


@pytest.mark.asyncio
async def test_object_permission_addition_is_immediate(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    role_id = await _create_role(api, name="ops", permissions=["assets:read"])
    await _bind(api, role_id=role_id, subject_id=str(user.id))
    version = await _version(session_factory, user.id)
    token = _access(user.id, permissions=["assets:read"], perm_ver=version)
    _as_user(None)
    assert "assets:write" not in _me_permissions(api, token)

    _as_admin()
    added = api.post(
        f"/api/v1/roles/{role_id}/object-permissions",
        json={"resource_type": "asset", "resource_id": "1", "action": "assets:write"},
    )
    assert added.status_code == 201, added.text

    _as_user(None)
    assert "assets:write" in _me_permissions(api, token)


@pytest.mark.asyncio
async def test_group_membership_add_and_remove_are_immediate(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    role_id = await _create_role(api, name="ops", permissions=["rbac:read"])
    _as_admin()
    created = api.post(
        "/api/v1/user-groups/",
        json={"name": "ops-team", "enabled": True, "member_ids": [], "role_ids": [role_id]},
    )
    assert created.status_code == 201, created.text
    group_id = created.json()["id"]

    token = _access(
        user.id,
        permissions=["assets:read"],
        perm_ver=await _version(session_factory, user.id),
    )
    _as_user(None)
    assert api.get("/api/v1/roles/", headers=_auth(token)).status_code == 403

    _as_admin()
    added = api.post(f"/api/v1/user-groups/{group_id}/members", json={"user_ids": [user.id]})
    assert added.status_code == 200, added.text
    _as_user(None)
    assert api.get("/api/v1/roles/", headers=_auth(token)).status_code == 200

    _as_admin()
    removed = api.delete(f"/api/v1/user-groups/{group_id}/members/{user.id}")
    assert removed.status_code == 200, removed.text
    _as_user(None)
    assert api.get("/api/v1/roles/", headers=_auth(token)).status_code == 403


@pytest.mark.asyncio
async def test_group_disable_and_enable_are_immediate(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    role_id = await _create_role(api, name="ops", permissions=["rbac:read"])
    _as_admin()
    created = api.post(
        "/api/v1/user-groups/",
        json={
            "name": "ops-team",
            "enabled": True,
            "member_ids": [user.id],
            "role_ids": [role_id],
        },
    )
    assert created.status_code == 201, created.text
    group_id = created.json()["id"]
    token = _access(
        user.id,
        permissions=["rbac:read"],
        perm_ver=await _version(session_factory, user.id),
    )
    _as_user(None)
    assert api.get("/api/v1/roles/", headers=_auth(token)).status_code == 200

    _as_admin()
    disabled = api.patch(f"/api/v1/user-groups/{group_id}", json={"enabled": False})
    assert disabled.status_code == 200, disabled.text
    _as_user(None)
    assert api.get("/api/v1/roles/", headers=_auth(token)).status_code == 403

    _as_admin()
    enabled = api.patch(f"/api/v1/user-groups/{group_id}", json={"enabled": True})
    assert enabled.status_code == 200, enabled.text
    _as_user(None)
    assert api.get("/api/v1/roles/", headers=_auth(token)).status_code == 200


@pytest.mark.asyncio
async def test_group_role_replacement_and_delete_are_immediate(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    role_id = await _create_role(api, name="ops", permissions=["rbac:read"])
    _as_admin()
    created = api.post(
        "/api/v1/user-groups/",
        json={
            "name": "ops-team",
            "enabled": True,
            "member_ids": [user.id],
            "role_ids": [role_id],
        },
    )
    assert created.status_code == 201, created.text
    group_id = created.json()["id"]
    token = _access(
        user.id,
        permissions=["rbac:read"],
        perm_ver=await _version(session_factory, user.id),
    )
    _as_user(None)
    assert api.get("/api/v1/roles/", headers=_auth(token)).status_code == 200

    _as_admin()
    replaced = api.patch(f"/api/v1/user-groups/{group_id}", json={"role_ids": []})
    assert replaced.status_code == 200, replaced.text
    _as_user(None)
    assert api.get("/api/v1/roles/", headers=_auth(token)).status_code == 403

    _as_admin()
    restored = api.patch(f"/api/v1/user-groups/{group_id}", json={"role_ids": [role_id]})
    assert restored.status_code == 200, restored.text
    _as_user(None)
    assert api.get("/api/v1/roles/", headers=_auth(token)).status_code == 200

    _as_admin()
    deleted = api.delete(f"/api/v1/user-groups/{group_id}")
    assert deleted.status_code == 204, deleted.text
    _as_user(None)
    assert api.get("/api/v1/roles/", headers=_auth(token)).status_code == 403


@pytest.mark.asyncio
async def test_group_member_replacement_bumps_old_and_new_members(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await _seed_user(session_factory, username="alice")
    bob = await _seed_user(session_factory, username="bob")
    role_id = await _create_role(api, name="ops", permissions=["rbac:read"])
    _as_admin()
    created = api.post(
        "/api/v1/user-groups/",
        json={
            "name": "ops-team",
            "enabled": True,
            "member_ids": [alice.id],
            "role_ids": [role_id],
        },
    )
    assert created.status_code == 201, created.text
    group_id = created.json()["id"]
    alice_before = await _version(session_factory, alice.id)
    bob_before = await _version(session_factory, bob.id)

    replaced = api.patch(
        f"/api/v1/user-groups/{group_id}", json={"member_ids": [bob.id]}
    )
    assert replaced.status_code == 200, replaced.text
    assert await _version(session_factory, alice.id) == alice_before + 1
    assert await _version(session_factory, bob.id) == bob_before + 1


@pytest.mark.asyncio
async def test_refresh_issues_new_version_and_permissions(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
    redis: MemoryRedis,
) -> None:
    user = await _seed_user(session_factory)
    sid = uuid.uuid4().hex
    old_version = await _version(session_factory, user.id)
    refresh = create_refresh_token(
        {
            "sub": str(user.id),
            "username": "alice",
            "tenant_id": "default",
            "jti": uuid.uuid4().hex,
            "iat": int(datetime.now(UTC).timestamp()),
            "sid": sid,
            "perm_ver": old_version,
        }
    )
    role_id = await _create_role(api, name="ops", permissions=["rbac:read"])
    await _bind(api, role_id=role_id, subject_id=str(user.id))
    assert await _version(session_factory, user.id) == old_version + 1

    _as_user(None)
    response = api.post("/api/v1/auth/token/refresh", json={"refresh_token": refresh})
    assert response.status_code == 200, response.text
    new_access = response.json()["access_token"]
    payload = decode_token(new_access)
    assert payload["perm_ver"] == await _version(session_factory, user.id)
    assert "rbac:read" in payload["permissions"]
    assert payload["sid"] == sid
    assert api.get("/api/v1/roles/", headers=_auth(new_access)).status_code == 200

    # B-1 回归：旧 refresh 已拉黑，重用统一 401。
    reused = api.post("/api/v1/auth/token/refresh", json={"refresh_token": refresh})
    assert reused.status_code == 401
    assert redis.values


@pytest.mark.asyncio
async def test_legacy_token_without_perm_ver_is_reresolved_not_trusted(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    # 旧令牌快照声称 admin，但没有任何绑定：重解析后必须立即降级，不得沿用。
    token = _access(user.id, permissions=["admin"], perm_ver=None)
    _as_user(None)
    assert api.get("/api/v1/admin/users/", headers=_auth(token)).status_code == 403
    assert "admin" not in _me_permissions(api, token)


@pytest.mark.asyncio
@pytest.mark.parametrize("delta", [-1, 1])
async def test_wrong_perm_ver_is_reresolved(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
    delta: int,
) -> None:
    user = await _seed_user(session_factory)
    version = await _version(session_factory, user.id)
    token = _access(user.id, permissions=["admin"], perm_ver=version + delta)
    _as_user(None)
    assert api.get("/api/v1/admin/users/", headers=_auth(token)).status_code == 403


@pytest.mark.asyncio
async def test_matching_version_uses_snapshot_without_reparse(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    role_id = await _create_role(api, name="super", permissions=["admin"])
    await _bind(api, role_id=role_id, subject_id=str(user.id))
    version = await _version(session_factory, user.id)
    # 版本一致时信任签发时的快照（版本一致即代表签发后无权限变更）。
    token = _access(user.id, permissions=["assets:read"], perm_ver=version)
    _as_user(None)
    assert api.get("/api/v1/admin/users/", headers=_auth(token)).status_code == 403
    assert _me_permissions(api, token) == ["assets:read"]


@pytest.mark.asyncio
async def test_deactivated_user_is_rejected_immediately(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    token = _access(user.id, permissions=["assets:read"], perm_ver=0)
    _as_user(None)
    assert api.get("/api/v1/auth/me", headers=_auth(token)).status_code == 200

    async with session_factory() as session:
        stored = await session.get(User, user.id)
        assert stored is not None
        stored.is_active = False
        await session.commit()

    assert api.get("/api/v1/auth/me", headers=_auth(token)).status_code == 401


@pytest.mark.asyncio
async def test_api_key_live_resolution_regression(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    async with session_factory() as session:
        key = await AuthService.create_api_key(session, user.id, "ci")
    header = {"X-API-Key": f"{key['key_id']}:{key['secret']}"}
    _as_user(None)
    assert "rbac:read" not in api.get("/api/v1/auth/me", headers=header).json()["permissions"]

    role_id = await _create_role(api, name="ops", permissions=["rbac:read"])
    await _bind(api, role_id=role_id, subject_id=str(user.id))

    _as_user(None)
    assert "rbac:read" in api.get("/api/v1/auth/me", headers=header).json()["permissions"]


@pytest.mark.asyncio
async def test_redis_unavailable_still_fail_closed(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    token = _access(user.id, permissions=["assets:read"], perm_ver=0)

    class _DownRedis:
        async def get(self, key: str) -> None:
            del key
            raise ConnectionError("redis down")

    app.dependency_overrides[get_redis] = lambda: _DownRedis()
    _as_user(None)
    assert api.get("/api/v1/auth/me", headers=_auth(token)).status_code == 401


@pytest.mark.asyncio
async def test_ensure_default_binding_tolerates_multiple_bindings(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """存在性检查不得因用户已有多条直接绑定而抛 MultipleResultsFound。"""

    from app.rbac.repository import ensure_default_user_binding

    user = await _seed_user(session_factory)
    for name in ("ops-a", "ops-b"):
        role_id = await _create_role(api, name=name, permissions=["assets:read"])
        await _bind(api, role_id=role_id, subject_id=str(user.id))
    before = await _version(session_factory, user.id)
    async with session_factory() as session:
        created = await ensure_default_user_binding(
            session, tenant_id="default", user_id=str(user.id)
        )
    assert created is None
    assert await _version(session_factory, user.id) == before


@pytest.mark.asyncio
async def test_bump_and_change_commit_or_rollback_together(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    role_id = new_role_id()

    # 回滚：绑定与版本递增一起消失。
    async with session_factory() as session:
        session.add(
            RoleBindingModel(
                id=new_binding_id(),
                tenant_id="default",
                role_id=role_id,
                subject_type="user",
                subject_id=str(user.id),
                scope_type="system",
                organization_id=None,
            )
        )
        await bump_permissions_version(db=session, tenant_id="default", user_ids=[user.id])
        await session.rollback()
    assert await _version(session_factory, user.id) == 0
    async with session_factory() as session:
        bindings = (
            await session.execute(
                select(RoleBindingModel).where(RoleBindingModel.role_id == role_id)
            )
        ).scalars().all()
    assert bindings == []

    # 提交：绑定与版本递增一起落库，且只提交一次。
    async with session_factory() as session:
        session.add(
            RoleBindingModel(
                id=new_binding_id(),
                tenant_id="default",
                role_id=role_id,
                subject_type="user",
                subject_id=str(user.id),
                scope_type="system",
                organization_id=None,
            )
        )
        await bump_permissions_version(db=session, tenant_id="default", user_ids=[user.id])
        await session.commit()
    assert await _version(session_factory, user.id) == 1


@pytest.mark.asyncio
async def test_repeated_bumps_accumulate_atomically(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    for expected in (1, 2, 3):
        async with session_factory() as session:
            await bump_permissions_version(
                db=session, tenant_id="default", user_ids=[user.id, user.id]
            )
            await session.commit()
        assert await _version(session_factory, user.id) == expected


@pytest.mark.asyncio
async def test_bump_is_tenant_scoped_and_skips_unknown_users(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await _seed_user(session_factory, username="alice", tenant_id="tenant-a")
    bob = await _seed_user(session_factory, username="bob", tenant_id="tenant-b")
    async with session_factory() as session:
        await bump_permissions_version(
            db=session,
            tenant_id="tenant-a",
            user_ids=[alice.id, bob.id, 999999, "not-numeric"],
        )
        await session.commit()
    assert await _version(session_factory, alice.id) == 1
    assert await _version(session_factory, bob.id) == 0
