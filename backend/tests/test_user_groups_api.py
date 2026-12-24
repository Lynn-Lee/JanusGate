"""用户组目录 CRUD、成员、跨租户、effective 与资产授权证据。"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.asset import Asset
from app.models.asset_tree import ASSET_RESOURCE, CONNECT_ACTION, AssetPermissionModel
from app.models.rbac import RoleBindingModel, RoleModel
from app.models.user import User
from app.models.user_group import UserGroupMembershipModel, UserGroupModel
from app.policy.asset_permission import find_effective_connect_permission
from app.rbac.ops import dump_json_list, new_binding_id, new_role_id
from app.rbac.permissions import expand_legacy_admin_permissions
from app.rbac.resolver import RbacResolver
from app.services.user_groups import resolve_enabled_group_ids
from app.tenancy.scope import ActorScope


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def install_db(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db


def install_user(
    *,
    tenant_id: str,
    permissions: list[str],
    user_id: int | str = 1,
    group_ids: list[str] | None = None,
) -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": user_id,
        "username": "alice",
        "tenant_id": tenant_id,
        "organization_id": None,
        "team_id": None,
        "project_id": None,
        "permissions": list(expand_legacy_admin_permissions(permissions)),
        "group_ids": list(group_ids or []),
    }


async def seed_user(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    user_id: int,
    tenant_id: str,
    username: str,
) -> None:
    async with session_factory() as session:
        session.add(
            User(
                id=user_id,
                username=username,
                password_hash="x",
                tenant_id=tenant_id,
                is_active=True,
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_user_group_crud_membership_and_cross_tenant(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_user(session_factory, user_id=1, tenant_id="tenant-a", username="alice")
    await seed_user(session_factory, user_id=2, tenant_id="tenant-a", username="bob")
    await seed_user(session_factory, user_id=3, tenant_id="tenant-b", username="other")

    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        install_user(tenant_id="tenant-a", permissions=["admin", "rbac:manage", "rbac:read"])
        empty = client.get("/api/v1/user-groups/")
        assert empty.status_code == 200
        assert empty.json()["total"] == 0

        created = client.post(
            "/api/v1/user-groups/",
            json={"name": "ops", "enabled": True, "member_ids": [1], "role_ids": []},
        )
        assert created.status_code == 201
        body = created.json()
        group_id = body["id"]
        assert body["name"] == "ops"
        assert body["enabled"] is True
        assert body["member_count"] == 1
        assert body["member_ids"] == [1]

        dup = client.post("/api/v1/user-groups/", json={"name": "ops"})
        assert dup.status_code == 400
        assert dup.json()["detail"] == "USER_GROUP_NAME_EXISTS"

        added = client.post(
            f"/api/v1/user-groups/{group_id}/members",
            json={"user_ids": [2]},
        )
        assert added.status_code == 200
        assert sorted(added.json()["member_ids"]) == [1, 2]
        assert added.json()["member_count"] == 2

        removed = client.delete(f"/api/v1/user-groups/{group_id}/members/2")
        assert removed.status_code == 200
        assert removed.json()["member_ids"] == [1]

        disabled = client.patch(
            f"/api/v1/user-groups/{group_id}",
            json={"enabled": False},
        )
        assert disabled.status_code == 200
        assert disabled.json()["enabled"] is False

        enabled_only = client.get("/api/v1/user-groups/", params={"enabled": True})
        assert enabled_only.status_code == 200
        assert enabled_only.json()["total"] == 0

        install_user(tenant_id="tenant-b", permissions=["admin", "rbac:manage"])
        cross = client.get(f"/api/v1/user-groups/{group_id}")
        assert cross.status_code == 404
        cross_del = client.delete(f"/api/v1/user-groups/{group_id}")
        assert cross_del.status_code == 404

        install_user(tenant_id="tenant-a", permissions=["admin", "rbac:manage"])
        deleted = client.delete(f"/api/v1/user-groups/{group_id}")
        assert deleted.status_code == 204
        gone = client.get(f"/api/v1/user-groups/{group_id}")
        assert gone.status_code == 404


@pytest.mark.asyncio
async def test_membership_drives_effective_and_ignores_forged_claims(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_user(session_factory, user_id=42, tenant_id="tenant-a", username="member")

    async with session_factory() as session:
        role = RoleModel(
            id=new_role_id(),
            tenant_id="tenant-a",
            name="group_auditor",
            display_name="组审计",
            scope_type="system",
            permissions_json=dump_json_list(["audit:read"]),
            menu_permissions_json=dump_json_list(["audits"]),
        )
        group = UserGroupModel(
            id="ug_auditors",
            tenant_id="tenant-a",
            name="auditors",
            enabled=True,
        )
        session.add_all([role, group])
        session.add(
            RoleBindingModel(
                id=new_binding_id(),
                tenant_id="tenant-a",
                role_id=role.id,
                subject_type="user_group",
                subject_id=group.id,
                scope_type="system",
            )
        )
        await session.commit()

        # 无成员：解析为空；伪造 JWT group_ids 也不该被 resolve 采纳
        empty_ids = await resolve_enabled_group_ids(
            session, user_id=42, tenant_id="tenant-a"
        )
        assert empty_ids == ()
        before = await RbacResolver.resolve(
            session,
            actor_scope=ActorScope(user_id="42", tenant_id="tenant-a"),
            group_ids=empty_ids,
        )
        assert "audit:read" not in before.permissions

        session.add(
            UserGroupMembershipModel(
                id="ugm_1",
                tenant_id="tenant-a",
                group_id=group.id,
                user_id=42,
            )
        )
        await session.commit()

        joined = await resolve_enabled_group_ids(
            session, user_id=42, tenant_id="tenant-a"
        )
        assert joined == ("ug_auditors",)
        after = await RbacResolver.resolve(
            session,
            actor_scope=ActorScope(user_id="42", tenant_id="tenant-a"),
            group_ids=joined,
        )
        assert "audit:read" in after.permissions

        with TestClient(app) as client:
            # effective 只吃 current_user.group_ids；模拟 deps 从 DB 解析后的结果
            install_user(
                tenant_id="tenant-a",
                permissions=["assets:read"],
                user_id=42,
                group_ids=list(joined),
            )
            effective = client.get("/api/v1/rbac/effective")
            assert effective.status_code == 200
            assert "audit:read" in effective.json()["permissions"]

            # 伪造声明：覆盖为假 group_ids 时 effective 不含组权限
            install_user(
                tenant_id="tenant-a",
                permissions=["assets:read"],
                user_id=42,
                group_ids=["forged-group"],
            )
            forged = client.get("/api/v1/rbac/effective")
            assert forged.status_code == 200
            assert "audit:read" not in forged.json()["permissions"]

        # 离开组后解析为空

        await session.execute(
            delete(UserGroupMembershipModel).where(
                UserGroupMembershipModel.user_id == 42
            )
        )
        await session.commit()
        left = await resolve_enabled_group_ids(
            session, user_id=42, tenant_id="tenant-a"
        )
        assert left == ()
        after_leave = await RbacResolver.resolve(
            session,
            actor_scope=ActorScope(user_id="42", tenant_id="tenant-a"),
            group_ids=left,
        )
        assert "audit:read" not in after_leave.permissions

        # 停用组：成员仍在但解析排除
        session.add(
            UserGroupMembershipModel(
                id="ugm_2",
                tenant_id="tenant-a",
                group_id=group.id,
                user_id=42,
            )
        )
        group.enabled = False
        await session.commit()
        disabled_ids = await resolve_enabled_group_ids(
            session, user_id=42, tenant_id="tenant-a"
        )
        assert disabled_ids == ()


@pytest.mark.asyncio
async def test_group_asset_permission_member_vs_non_member_vs_admin(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """组资产授权：成员可连；非成员不可；admin 不绕过 AssetPermission 门。"""

    install_db(session_factory)
    await seed_user(session_factory, user_id=10, tenant_id="tenant-a", username="member")
    await seed_user(session_factory, user_id=11, tenant_id="tenant-a", username="outsider")
    await seed_user(session_factory, user_id=99, tenant_id="tenant-a", username="admin")

    async with session_factory() as session:
        group = UserGroupModel(
            id="ug_ops",
            tenant_id="tenant-a",
            name="ops",
            enabled=True,
        )
        session.add(group)
        session.add(
            UserGroupMembershipModel(
                id="ugm_ops_10",
                tenant_id="tenant-a",
                group_id=group.id,
                user_id=10,
            )
        )
        session.add(
            Asset(
                id=100,
                name="host-a",
                address="10.0.0.100",
                tenant_id="tenant-a",
                platform_id=1,
            )
        )
        session.add(
            AssetPermissionModel(
                id="ap_group_100",
                tenant_id="tenant-a",
                subject_id=group.id,
                subject_type="user_group",
                resource_type=ASSET_RESOURCE,
                resource_id="100",
                account_id="",
                protocol="",
                action=CONNECT_ACTION,
            )
        )
        await session.commit()

        member_ids = await resolve_enabled_group_ids(
            session, user_id=10, tenant_id="tenant-a"
        )
        outsider_ids = await resolve_enabled_group_ids(
            session, user_id=11, tenant_id="tenant-a"
        )
        admin_ids = await resolve_enabled_group_ids(
            session, user_id=99, tenant_id="tenant-a"
        )
        assert member_ids == ("ug_ops",)
        assert outsider_ids == ()
        assert admin_ids == ()


        perm_rows = list(
            (await session.execute(select(AssetPermissionModel))).scalars().all()
        )

        member_hit, _ = find_effective_connect_permission(
            subject_id="10",
            subject_group_ids=member_ids,
            tenant_id="tenant-a",
            asset_id="100",
            asset_node_id=None,
            permissions=perm_rows,
            nodes_by_id={},
        )
        outsider_hit, _ = find_effective_connect_permission(
            subject_id="11",
            subject_group_ids=outsider_ids,
            tenant_id="tenant-a",
            asset_id="100",
            asset_node_id=None,
            permissions=perm_rows,
            nodes_by_id={},
        )
        admin_hit, _ = find_effective_connect_permission(
            subject_id="99",
            subject_group_ids=admin_ids,
            tenant_id="tenant-a",
            asset_id="100",
            asset_node_id=None,
            permissions=perm_rows,
            nodes_by_id={},
        )
        assert member_hit is not None
        assert outsider_hit is None
        assert admin_hit is None  # admin 不绕过组资产门；本切片不扩展 bypass

        with TestClient(app) as client:
            install_user(
                tenant_id="tenant-a",
                permissions=["assets:read", "sessions:connect"],
                user_id=10,
                group_ids=list(member_ids),
            )
            visible = client.get("/api/v1/assets/")
            assert visible.status_code == 200
            assert any(item["id"] == 100 for item in visible.json())

            install_user(
                tenant_id="tenant-a",
                permissions=["admin", "assets:read", "sessions:connect"],
                user_id=99,
                group_ids=[],
            )
            admin_visible = client.get("/api/v1/assets/")
            assert admin_visible.status_code == 200
            assert all(item["id"] != 100 for item in admin_visible.json())

            # 离开组：立刻无授权

            await session.execute(
                delete(UserGroupMembershipModel).where(
                    UserGroupMembershipModel.user_id == 10
                )
            )
            await session.commit()
            left_ids = await resolve_enabled_group_ids(
                session, user_id=10, tenant_id="tenant-a"
            )
            install_user(
                tenant_id="tenant-a",
                permissions=["assets:read", "sessions:connect"],
                user_id=10,
                group_ids=list(left_ids),
            )
            after_leave = client.get("/api/v1/assets/")
            assert after_leave.status_code == 200
            assert all(item["id"] != 100 for item in after_leave.json())


@pytest.mark.asyncio
async def test_delete_group_removes_asset_permissions_keeps_users(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_user(session_factory, user_id=7, tenant_id="tenant-a", username="keepme")

    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        install_user(tenant_id="tenant-a", permissions=["admin", "rbac:manage", "assets:write"])
        created = client.post(
            "/api/v1/user-groups/",
            json={"name": "temp", "member_ids": [7]},
        )
        assert created.status_code == 201
        group_id = created.json()["id"]

        async with session_factory() as session:
            session.add(
                AssetPermissionModel(
                    id="ap_temp",
                    tenant_id="tenant-a",
                    subject_id=group_id,
                    subject_type="user_group",
                    resource_type=ASSET_RESOURCE,
                    resource_id="1",
                    action=CONNECT_ACTION,
                )
            )
            await session.commit()

        deleted = client.delete(f"/api/v1/user-groups/{group_id}")
        assert deleted.status_code == 204

        async with session_factory() as session:

            perms = (
                await session.execute(
                    select(AssetPermissionModel).where(
                        AssetPermissionModel.id == "ap_temp"
                    )
                )
            ).scalar_one_or_none()
            assert perms is None
            user = (
                await session.execute(select(User).where(User.id == 7))
            ).scalar_one_or_none()
            assert user is not None
            assert user.username == "keepme"
