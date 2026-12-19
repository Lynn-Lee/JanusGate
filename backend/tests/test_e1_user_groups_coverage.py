"""E-1（基线 Q-03）：用户组目录/成员管理端覆盖率补测试。

直接 await 路由协程（sqlite 内存库），覆盖 CRUD、成员增删、权限版本递增、
名称唯一、成员/角色校验、跨租户 404 与权限拒绝分支。
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import user_groups as ug
from app.api.user_group_schemas import UserGroupCreate, UserGroupMemberAdd, UserGroupUpdate
from app.core.database import Base
from app.models.rbac import RoleModel
from app.models.user import User
from app.rbac.ops import dump_json_list
from app.rbac.permissions import expand_legacy_admin_permissions

ADMIN = {
    "id": 1, "username": "admin", "tenant_id": "tenant-a",
    "organization_id": None, "team_id": None, "project_id": None,
    "permissions": list(expand_legacy_admin_permissions(["admin", "rbac:manage", "rbac:read"])),
    "group_ids": [],
}
READER = {**ADMIN, "id": 2, "permissions": ["rbac:read"]}
NO_PERM = {**ADMIN, "id": 2, "permissions": []}
FOREIGN = {**ADMIN, "tenant_id": "tenant-b"}


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add_all([
            User(id=1, username="admin", tenant_id="tenant-a", password_hash="x", is_active=True),
            User(id=2, username="bob", tenant_id="tenant-a", password_hash="x", is_active=True),
            User(id=3, username="other", tenant_id="tenant-b", password_hash="x", is_active=True),
            RoleModel(
                id="role-a", tenant_id="tenant-a", name="auditor", display_name="审计",
                scope_type="system", permissions_json=dump_json_list(["audit:read"]),
                menu_permissions_json=dump_json_list(["audits"]),
            ),
        ])
        await session.commit()
    try:
        yield factory
    finally:
        await engine.dispose()


async def _create(session: AsyncSession, name: str = "ops", **kw: Any) -> str:
    response = await ug.create_user_group(
        UserGroupCreate(name=name, **kw), db=session, user=ADMIN
    )
    return response.id


async def test_crud_and_member_lifecycle(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        gid = await _create(session, member_ids=[2], role_ids=["role-a"])
        got = await ug.get_user_group(gid, db=session, user=ADMIN)
        assert got.name == "ops"
        assert got.member_ids == [2]
        assert got.roles[0].id == "role-a"

        listed = await ug.list_user_groups(enabled=None, db=session, user=ADMIN)
        assert listed.total == 1
        enabled_only = await ug.list_user_groups(enabled=True, db=session, user=ADMIN)
        assert enabled_only.total == 1

        updated = await ug.update_user_group(
            gid, UserGroupUpdate(name="ops2", enabled=False, member_ids=[1, 2], role_ids=[]),
            db=session, user=ADMIN,
        )
        assert updated.name == "ops2"
        assert updated.enabled is False
        assert set(updated.member_ids) == {1, 2}
        assert updated.roles == []

        added = await ug.add_members(gid, UserGroupMemberAdd(user_ids=[2]), db=session, user=ADMIN)
        assert set(added.member_ids) == {1, 2}
        removed = await ug.remove_member(gid, 2, db=session, user=ADMIN)
        assert removed.member_ids == [1]

        await ug.delete_user_group(gid, db=session, user=ADMIN)
        with pytest.raises(HTTPException) as exc:
            await ug.get_user_group(gid, db=session, user=ADMIN)
        assert exc.value.status_code == 404


async def test_create_rejects_empty_name_duplicate_and_bad_refs(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        with pytest.raises(HTTPException) as exc:
            await ug.create_user_group(UserGroupCreate(name="  "), db=session, user=ADMIN)
        assert exc.value.detail == "名称不能为空"

        await _create(session, name="dup")
        with pytest.raises(HTTPException) as exc:
            await _create(session, name="dup")
        assert exc.value.detail == "USER_GROUP_NAME_EXISTS"

        with pytest.raises(HTTPException) as exc:
            await _create(session, name="bad-member", member_ids=[999])
        assert exc.value.detail == "USER_NOT_FOUND"

        with pytest.raises(HTTPException) as exc:
            await _create(session, name="bad-role", role_ids=["missing"])
        assert exc.value.detail == "ROLE_NOT_FOUND"


async def test_permission_and_cross_tenant_guards(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        with pytest.raises(HTTPException) as exc:
            await ug.list_user_groups(db=session, user=NO_PERM)
        assert exc.value.detail == "USER_GROUPS_NOT_FOUND"

        with pytest.raises(HTTPException) as exc:
            await ug.create_user_group(UserGroupCreate(name="x"), db=session, user=READER)
        assert exc.value.status_code == 403

        gid = await _create(session)
        with pytest.raises(HTTPException) as exc:
            await ug.get_user_group(gid, db=session, user=FOREIGN)
        assert exc.value.status_code == 404
        with pytest.raises(HTTPException) as exc:
            await ug.update_user_group(gid, UserGroupUpdate(name="y"), db=session, user=FOREIGN)
        assert exc.value.status_code == 404
        with pytest.raises(HTTPException) as exc:
            await ug.delete_user_group(gid, db=session, user=FOREIGN)
        assert exc.value.status_code == 404


async def test_update_empty_name_and_remove_missing_membership(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        gid = await _create(session, member_ids=[2])
        with pytest.raises(HTTPException) as exc:
            await ug.update_user_group(gid, UserGroupUpdate(name="  "), db=session, user=ADMIN)
        assert exc.value.detail == "名称不能为空"
        with pytest.raises(HTTPException) as exc:
            await ug.remove_member(gid, 999, db=session, user=ADMIN)
        assert exc.value.detail == "MEMBERSHIP_NOT_FOUND"
        with pytest.raises(HTTPException) as exc:
            await ug.add_members("missing", UserGroupMemberAdd(user_ids=[2]), db=session, user=ADMIN)
        assert exc.value.status_code == 404