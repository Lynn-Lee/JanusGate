"""E-4b admin 通配符收敛：静态门禁 + 权限矩阵 + legacy 兼容边界。

覆盖：
- app 代码不再散落 ``"admin"`` 通配捷径（AST 静态扫描，仅集中常量定义白名单）。
- system_admin 显式完整权限集合覆盖 app 内全部守卫/权限集引用的权限名。
- 受限内置角色（org_admin/auditor/user）权限集合不扩张、不收缩，兼容展开不命中。
- legacy 含 ``admin`` 的角色经 resolver 展开为显式完整集合；旧 system_admin 行、
  旧 JWT 快照同样展开，管理员能力保持。
- scoped_select 显式作用域权限：system_admin/legacy 展开全租户，受限角色按维度过滤。
- 新增 admin-only 显式权限的路由矩阵：system_admin 放行，受限角色 403。
"""

from __future__ import annotations

import ast
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user, get_redis
from app.core.security import create_access_token
from app.main import app
from app.models.rbac import RoleBindingModel, RoleModel
from app.models.tenancy import Organization
from app.models.user import User
from app.rbac.constants import (
    BUILTIN_AUDITOR,
    BUILTIN_ORG_ADMIN,
    BUILTIN_ROLE_DEFINITIONS,
    BUILTIN_SYSTEM_ADMIN,
    BUILTIN_USER,
)
from app.rbac.ops import dump_json_list, new_binding_id, new_role_id
from app.rbac.permissions import (
    LEGACY_ADMIN_PERMISSION,
    SCOPE_TENANT_WIDE_PERMISSION,
    SYSTEM_ADMIN_PERMISSIONS,
    expand_legacy_admin_permissions,
    has_any_permission,
    has_permission,
    require_any_permission_or_403,
    require_permission_or_403,
)
from app.rbac.repository import ensure_builtin_roles
from app.rbac.resolver import RbacResolver
from app.tenancy.scope import ActorScope, scoped_select
from tests.memory_redis import MemoryRedis

APP_ROOT = Path(__file__).resolve().parents[2] / "app"

# app 代码中唯一允许出现裸 ``"admin"`` 字面量的位置：集中兼容常量定义。
_ADMIN_LITERAL_WHITELIST = {APP_ROOT / "rbac" / "permissions.py"}

# 形如 domain:action 但不是权限名的字面量（CAS 协议属性/元素名）。
_NON_PERMISSION_COLON_LITERALS = {"cas:user", "cas:authenticationSuccess"}

# 收敛后新增、仅 system_admin 持有的显式权限；受限角色不得命中。
ADMIN_ONLY_PERMISSIONS = frozenset(
    {
        "governance:manage",
        "license:manage",
        "users:manage",
        "sessions:revoke",
        "sessions:manage",
        "security-keys:manage",
        "auth-providers:manage",
        "vault:break-glass",
        SCOPE_TENANT_WIDE_PERMISSION,
    }
)


def _builtin_permissions(key: str) -> tuple[str, ...]:
    raw = BUILTIN_ROLE_DEFINITIONS[key]["permissions"]
    assert isinstance(raw, (list, tuple))
    return tuple(str(item) for item in raw)


def _app_python_files() -> list[Path]:
    return [p for p in APP_ROOT.rglob("*.py") if "__pycache__" not in p.parts]


def test_no_scattered_admin_wildcard_literal_in_app() -> None:
    """AST 扫描：除集中常量定义外，app 任何文件不得再出现裸 ``admin`` 字面量。

    反向注入：在任意守卫文件加回 ``"admin" in permissions`` 之类捷径应失败。
    """
    offenders: list[str] = []
    for path in _app_python_files():
        if path in _ADMIN_LITERAL_WHITELIST:
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and node.value == LEGACY_ADMIN_PERMISSION:
                offenders.append(f"{path.relative_to(APP_ROOT)}:{node.lineno}")
    assert not offenders, f"散落 admin 通配字面量: {offenders}"


def test_system_admin_explicit_set_covers_every_guard_permission() -> None:
    """system_admin 显式完整集合覆盖 app 内全部 domain:action 权限名。

    反向注入：守卫改用未纳入集合的新权限名应失败。
    """
    referenced: set[str] = set()
    for path in _app_python_files():
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and ":" in node.value
                and node.value not in _NON_PERMISSION_COLON_LITERALS
            ):
                parts = node.value.split(":")
                if len(parts) == 2 and all(
                    part and part[0].islower() and part.replace("-", "").isalnum()
                    for part in parts
                ):
                    referenced.add(node.value)
    assert referenced, "未提取到任何权限名，扫描失效"
    missing = referenced - set(SYSTEM_ADMIN_PERMISSIONS)
    assert not missing, f"system_admin 显式集合缺守卫权限: {sorted(missing)}"
    # 兼容标记本身不是显式权限，不应混入完整集合。
    assert LEGACY_ADMIN_PERMISSION not in SYSTEM_ADMIN_PERMISSIONS


def test_central_helpers_are_exact_match_not_wildcard() -> None:
    """集中判定只认精确成员；``admin`` 标记不再触发任何通配放行。"""
    legacy_only = [LEGACY_ADMIN_PERMISSION]
    assert not has_permission(legacy_only, "assets:read")
    assert not has_any_permission(legacy_only, "assets:read", "rbac:manage")
    with pytest.raises(HTTPException) as exc:
        require_permission_or_403({"permissions": legacy_only}, "assets:read")
    assert exc.value.status_code == 403
    assert exc.value.detail == "缺少权限: assets:read"
    with pytest.raises(HTTPException) as exc_any:
        require_any_permission_or_403({"permissions": legacy_only}, "assets:read", "audit:read")
    assert exc_any.value.status_code == 403
    assert exc_any.value.detail == "缺少权限: assets:read"
    # 显式权限精确命中。
    require_permission_or_403({"permissions": ["assets:read"]}, "assets:read")
    require_any_permission_or_403({"permissions": ["audit:read"]}, "assets:read", "audit:read")


@pytest.mark.parametrize("permission", sorted(SYSTEM_ADMIN_PERMISSIONS))
def test_each_explicit_permission_grants_and_missing_denies(permission: str) -> None:
    """穷举：仅持该显式权限即放行；缺失即 403，口径与既有守卫一致。"""
    require_permission_or_403({"permissions": [permission]}, permission)
    with pytest.raises(HTTPException) as exc:
        require_permission_or_403({"permissions": []}, permission)
    assert exc.value.status_code == 403
    assert exc.value.detail == f"缺少权限: {permission}"


@pytest.mark.parametrize("role_key", [BUILTIN_ORG_ADMIN, BUILTIN_AUDITOR, BUILTIN_USER])
def test_restricted_builtin_roles_do_not_expand(role_key: str) -> None:
    """受限角色权限集合收敛前后不变：兼容展开不命中，且不含 admin-only 权限。"""
    perms = _builtin_permissions(role_key)
    assert LEGACY_ADMIN_PERMISSION not in perms
    assert tuple(sorted(expand_legacy_admin_permissions(perms))) == tuple(sorted(perms))
    assert not (set(perms) & ADMIN_ONLY_PERMISSIONS)


def test_system_admin_builtin_definition_is_full_explicit_set() -> None:
    perms = set(_builtin_permissions(BUILTIN_SYSTEM_ADMIN))
    assert set(SYSTEM_ADMIN_PERMISSIONS) <= perms
    assert LEGACY_ADMIN_PERMISSION in perms  # 仅作 UI/兼容标记保留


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


@pytest.mark.asyncio
async def test_legacy_custom_role_expands_via_resolver(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await ensure_builtin_roles(session, "tenant-a")
        role = RoleModel(
            id=new_role_id(),
            tenant_id="tenant-a",
            name="legacy_super",
            display_name="存量管理员",
            scope_type="system",
            is_builtin=False,
            permissions_json=dump_json_list([LEGACY_ADMIN_PERMISSION, "assets:read"]),
            menu_permissions_json=dump_json_list([]),
        )
        session.add(role)
        session.add(
            RoleBindingModel(
                id=new_binding_id(),
                tenant_id="tenant-a",
                role_id=role.id,
                subject_type="user",
                subject_id="42",
                scope_type="system",
            )
        )
        await session.commit()
        effective = await RbacResolver.resolve(
            session, actor_scope=ActorScope(user_id="42", tenant_id="tenant-a")
        )
        expected = tuple(sorted(set(SYSTEM_ADMIN_PERMISSIONS) | {LEGACY_ADMIN_PERMISSION}))
        assert effective.permissions == expected


@pytest.mark.asyncio
async def test_legacy_system_admin_old_row_expands_for_superuser(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """既有租户 system_admin 旧行仅含 ``admin``：superuser 解析仍获完整能力。"""
    async with session_factory() as session:
        session.add(
            RoleModel(
                id=new_role_id(),
                tenant_id="tenant-a",
                name="system_admin",
                display_name="系统管理员",
                scope_type="system",
                is_builtin=True,
                builtin_key=BUILTIN_SYSTEM_ADMIN,
                permissions_json=dump_json_list([LEGACY_ADMIN_PERMISSION]),
                menu_permissions_json=dump_json_list(["dashboard"]),
            )
        )
        await session.commit()
        effective = await RbacResolver.resolve(
            session,
            actor_scope=ActorScope(user_id="1", tenant_id="tenant-a"),
            is_superuser=True,
        )
        assert set(SYSTEM_ADMIN_PERMISSIONS) <= set(effective.permissions)
        assert LEGACY_ADMIN_PERMISSION in effective.permissions


@pytest.mark.asyncio
async def test_restricted_role_resolver_output_unchanged(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await ensure_builtin_roles(session, "tenant-a")
        for key in (BUILTIN_ORG_ADMIN, BUILTIN_AUDITOR, BUILTIN_USER):
            role = (
                await session.execute(
                    select(RoleModel).where(
                        RoleModel.tenant_id == "tenant-a", RoleModel.builtin_key == key
                    )
                )
            ).scalar_one()
            # 绑定该角色后验证有效权限集合与内置定义逐项一致、不扩张。
            session.add(
                RoleBindingModel(
                    id=new_binding_id(),
                    tenant_id="tenant-a",
                    role_id=role.id,
                    subject_type="user",
                    subject_id=f"u-{key}",
                    scope_type="system",
                )
            )
            await session.commit()
            effective = await RbacResolver.resolve(
                session, actor_scope=ActorScope(user_id=f"u-{key}", tenant_id="tenant-a")
            )
            assert set(effective.permissions) == set(_builtin_permissions(key))
            assert not (set(effective.permissions) & ADMIN_ONLY_PERMISSIONS)


@pytest.mark.asyncio
async def test_scoped_select_explicit_scope_permission(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        session.add(Organization(id="org-1", tenant_id="tenant-a", name="一"))
        session.add(Organization(id="org-2", tenant_id="tenant-a", name="二"))
        await session.commit()

        wide = ActorScope(
            user_id="1", tenant_id="tenant-a", permissions=(SCOPE_TENANT_WIDE_PERMISSION,)
        )
        rows = (await session.execute(scoped_select(Organization, wide))).scalars().all()
        assert {r.id for r in rows} == {"org-1", "org-2"}

        # legacy admin 经兼容展开后含显式作用域权限，全租户能力保持。
        legacy_expanded = ActorScope(
            user_id="1",
            tenant_id="tenant-a",
            permissions=expand_legacy_admin_permissions([LEGACY_ADMIN_PERMISSION]),
        )
        rows = (await session.execute(scoped_select(Organization, legacy_expanded))).scalars().all()
        assert {r.id for r in rows} == {"org-1", "org-2"}

        # 受限角色（org_admin）无作用域权限，按组织维度过滤。
        scoped = ActorScope(
            user_id="2",
            tenant_id="tenant-a",
            organization_ids=("org-1",),
            permissions=_builtin_permissions(BUILTIN_ORG_ADMIN),
        )
        rows = (await session.execute(scoped_select(Organization, scoped))).scalars().all()
        assert {r.id for r in rows} == {"org-1"}

        # 裸 legacy 标记不再被 scoped_select 当通配（必须经兼容展开）。
        bare_legacy = ActorScope(
            user_id="3",
            tenant_id="tenant-a",
            organization_ids=("org-1",),
            permissions=(LEGACY_ADMIN_PERMISSION,),
        )
        rows = (await session.execute(scoped_select(Organization, bare_legacy))).scalars().all()
        assert {r.id for r in rows} == {"org-1"}


@pytest.fixture
def api(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[TestClient, None]:
    redis = MemoryRedis()

    async def _session() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _session
    app.dependency_overrides[get_read_db] = _session
    app.dependency_overrides[get_redis] = lambda: redis
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


def _install_actor(permissions: list[str]) -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": "1",
        "username": "actor",
        "tenant_id": "tenant-a",
        "organization_id": None,
        "team_id": None,
        "project_id": None,
        "permissions": permissions,
    }


# 新增 admin-only 显式权限对应的只读路由矩阵。
ADMIN_ONLY_ROUTE_MATRIX = [
    ("/api/v1/governance/settings", "governance:manage"),
    ("/api/v1/admin/license-summary", "license:manage"),
    ("/api/v1/admin/users/", "users:manage"),
    ("/api/v1/auth/oidc/settings", "auth-providers:manage"),
]


@pytest.mark.parametrize("path,permission", ADMIN_ONLY_ROUTE_MATRIX)
def test_admin_only_routes_allow_system_admin_and_deny_restricted(
    api: TestClient, path: str, permission: str
) -> None:
    assert permission in SYSTEM_ADMIN_PERMISSIONS
    _install_actor(list(expand_legacy_admin_permissions([LEGACY_ADMIN_PERMISSION])))
    assert api.get(path).status_code != 403, path

    for role_key in (BUILTIN_ORG_ADMIN, BUILTIN_AUDITOR, BUILTIN_USER):
        _install_actor(list(_builtin_permissions(role_key)))
        response = api.get(path)
        assert response.status_code == 403, (path, role_key, response.text)
        assert response.json()["detail"] == f"缺少权限: {permission}"


@pytest.mark.asyncio
async def test_legacy_jwt_snapshot_keeps_admin_capability(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """历史 JWT 仅含 ``admin`` 且 perm_ver 一致（走快照快路径）：管理员不失权。"""
    redis = MemoryRedis()

    async def _session() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _session
    app.dependency_overrides[get_read_db] = _session
    app.dependency_overrides[get_redis] = lambda: redis
    async with session_factory() as session:
        user = User(
            username="legacy-admin",
            password_hash="hashed",
            tenant_id="tenant-a",
            is_superuser=False,
            password_changed_at=datetime.now(UTC) - timedelta(days=1),
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        version = int(user.permissions_version or 0)
        user_id = user.id

    token = create_access_token(
        {
            "sub": str(user_id),
            "username": "legacy-admin",
            "tenant_id": "tenant-a",
            "jti": uuid.uuid4().hex,
            "iat": int(datetime.now(UTC).timestamp()),
            "permissions": [LEGACY_ADMIN_PERMISSION],
            "menu_permissions": ["dashboard"],
            "perm_ver": version,
            "org_ctx": None,
        }
    )
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        me = client.get("/api/v1/auth/me", headers=headers)
        assert me.status_code == 200, me.text
        perms = set(me.json()["permissions"])
        assert set(SYSTEM_ADMIN_PERMISSIONS) <= perms
        assert LEGACY_ADMIN_PERMISSION in perms
        for path, _permission in ADMIN_ONLY_ROUTE_MATRIX:
            assert client.get(path, headers=headers).status_code != 403, path
    app.dependency_overrides.clear()