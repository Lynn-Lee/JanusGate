"""E-1（基线 Q-03）：平台治理管理端覆盖率补测试。

直接 await 路由协程（sqlite 内存库；审计账本由 conftest autouse audit_db 隔离），
覆盖标签 CRUD/绑定、系统配置与修订、用户偏好、泄露密码库写入/校验、报表目录与运行。
"""
from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import governance as gov
from app.api.governance_schemas import (
    LabelBindingUpdate,
    LabelCreate,
    LabelUpdate,
    LeakPasswordCheckRequest,
    LeakPasswordCreate,
    PreferenceUpdateRequest,
    ReportCreate,
    ReportRunRequest,
    SettingItem,
    SettingUpdateRequest,
)
from app.core.database import Base
from app.models.asset import Asset
from app.rbac.permissions import expand_legacy_admin_permissions
from app.services.leak_passwords import leak_password_sha256

ADMIN = {
    "id": 1, "username": "admin", "tenant_id": "tenant-a",
    "organization_id": None, "team_id": None, "project_id": None,
    "permissions": list(expand_legacy_admin_permissions(["admin"])), "group_ids": [],
}
NO_PERM = {**ADMIN, "permissions": []}


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add(Asset(name="bastion", address="10.0.0.1", tenant_id="tenant-a", platform_id=1))
        await session.commit()
    try:
        yield factory
    finally:
        await engine.dispose()


async def test_label_crud_and_asset_binding(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        from sqlalchemy import select
        asset_id = (await session.execute(select(Asset.id))).scalar_one()
        created = await gov.create_label(LabelCreate(name="生产", color="#ff0000"), db=session, user=ADMIN)
        assert created.name == "生产"
        listed = await gov.list_labels(db=session, user=ADMIN)
        assert listed.total == 1

        updated = await gov.update_label(
            created.id, LabelUpdate(name="生产2", color="#00ff00"), db=session, user=ADMIN
        )
        assert updated.name == "生产2"
        bound = await gov.replace_label_assets(
            created.id, LabelBindingUpdate(asset_ids=[asset_id]), db=session, user=ADMIN
        )
        assert bound.asset_ids == [asset_id]

        with pytest.raises(HTTPException) as exc:
            await gov.replace_label_assets(created.id, LabelBindingUpdate(asset_ids=[9999]), db=session, user=ADMIN)
        assert exc.value.detail == "ASSET_NOT_FOUND"

        await gov.delete_label(created.id, db=session, user=ADMIN)
        with pytest.raises(HTTPException) as exc:
            await gov.update_label(created.id, LabelUpdate(name="x"), db=session, user=ADMIN)
        assert exc.value.detail == "LABEL_NOT_FOUND"


async def test_label_validation_and_permission(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        with pytest.raises(HTTPException) as exc:
            await gov.create_label(LabelCreate(name="  "), db=session, user=ADMIN)
        assert exc.value.detail == "名称不能为空"
        with pytest.raises(HTTPException) as exc:
            await gov.create_label(LabelCreate(name="x", color="zzzzzzz"), db=session, user=ADMIN)
        assert exc.value.detail == "LABEL_COLOR_INVALID"
        with pytest.raises(HTTPException) as exc:
            await gov.list_labels(db=session, user=NO_PERM)
        assert exc.value.status_code == 403
        created = await gov.create_label(LabelCreate(name="ok"), db=session, user=ADMIN)
        with pytest.raises(HTTPException) as exc:
            await gov.update_label(created.id, LabelUpdate(name="  "), db=session, user=ADMIN)
        assert exc.value.detail == "名称不能为空"


async def test_settings_preferences_and_revisions(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        await gov.put_settings(
            SettingUpdateRequest(items=[SettingItem(key="password_min_length", value=12)]),
            db=session, user=ADMIN,
        )
        settings = await gov.get_settings(db=session, user=ADMIN)
        values = {item.key: item.value for item in settings.items}
        assert values["password_min_length"] == 12

        revisions = await gov.list_setting_revisions(db=session, user=ADMIN)
        assert revisions.total >= 1
        assert revisions.items[0].key == "password_min_length"

        with pytest.raises(HTTPException) as exc:
            await gov.put_settings(
                SettingUpdateRequest(items=[SettingItem(key="signing_secret", value="x")]),
                db=session, user=ADMIN,
            )
        assert exc.value.status_code == 400

        await gov.put_preferences(
            PreferenceUpdateRequest(items=[SettingItem(key="theme", value="dark")]),
            db=session, user=ADMIN,
        )
        prefs = await gov.get_preferences(db=session, user=ADMIN)
        assert {item.key: item.value for item in prefs.items}["theme"] == "dark"
        with pytest.raises(HTTPException) as exc:
            await gov.put_preferences(
                PreferenceUpdateRequest(items=[SettingItem(key="bogus", value="x")]),
                db=session, user=ADMIN,
            )
        assert exc.value.status_code == 400
        with pytest.raises(HTTPException) as exc:
            await gov.get_settings(db=session, user=NO_PERM)
        assert exc.value.status_code == 403


async def test_leak_password_write_check_and_validation(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        created = await gov.create_leak_password(
            LeakPasswordCreate(password="PlainText123!"), db=session, user=ADMIN
        )
        assert created.sha256 == leak_password_sha256("PlainText123!")
        listed = await gov.list_leak_passwords(db=session, user=ADMIN)
        assert listed.total == 1
        assert listed.builtin_count >= 0

        check = await gov.check_leak_password(
            LeakPasswordCheckRequest(password="PlainText123!"), db=session, user=ADMIN
        )
        assert check.leaked is True

        # 幂等：同哈希再写不新增。
        again = await gov.create_leak_password(
            LeakPasswordCreate(sha256=created.sha256), db=session, user=ADMIN
        )
        assert again.id == created.id

        with pytest.raises(HTTPException) as exc:
            await gov.create_leak_password(LeakPasswordCreate(), db=session, user=ADMIN)
        assert exc.value.detail == "LEAK_PASSWORD_INPUT_REQUIRED"
        with pytest.raises(HTTPException) as exc:
            await gov.create_leak_password(
                LeakPasswordCreate(password="PlainText123!", sha256="0" * 64), db=session, user=ADMIN
            )
        assert exc.value.detail == "LEAK_PASSWORD_HASH_MISMATCH"
        with pytest.raises(HTTPException) as exc:
            await gov.create_leak_password(LeakPasswordCreate(sha256="not-a-hash"), db=session, user=ADMIN)
        assert exc.value.status_code == 400


async def test_report_catalog_create_and_run(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        listed = await gov.list_reports(db=session, user=ADMIN)
        assert listed.total >= 2
        assert any(item.builtin for item in listed.items)

        created = await gov.create_report(
            ReportCreate(name="我的汇总", template_key="audit-summary"), db=session, user=ADMIN
        )
        assert created.builtin is False

        by_template = await gov.run_report(
            ReportRunRequest(template_key="audit-summary"), db=session, user=ADMIN
        )
        assert by_template.template_key == "audit-summary"
        by_id = await gov.run_report(ReportRunRequest(report_id=created.id), db=session, user=ADMIN)
        assert by_id.template_key == "audit-summary"
        soc2 = await gov.run_report(ReportRunRequest(template_key="soc2-access"), db=session, user=ADMIN)
        assert soc2.template_key == "soc2-access"
        assert "metadata" not in soc2.result

        with pytest.raises(HTTPException) as exc:
            await gov.create_report(ReportCreate(name="x", template_key="unknown"), db=session, user=ADMIN)
        assert exc.value.detail == "REPORT_TEMPLATE_UNKNOWN"
        with pytest.raises(HTTPException) as exc:
            await gov.create_report(ReportCreate(name="  ", template_key="audit-summary"), db=session, user=ADMIN)
        assert exc.value.detail == "名称不能为空"
        with pytest.raises(HTTPException) as exc:
            await gov.run_report(ReportRunRequest(report_id=9999), db=session, user=ADMIN)
        assert exc.value.detail == "REPORT_NOT_FOUND"
        with pytest.raises(HTTPException) as exc:
            await gov.run_report(ReportRunRequest(), db=session, user=ADMIN)
        assert exc.value.detail == "REPORT_TEMPLATE_REQUIRED"
        with pytest.raises(HTTPException) as exc:
            await gov.run_report(ReportRunRequest(template_key="unknown"), db=session, user=ADMIN)
        assert exc.value.detail == "REPORT_TEMPLATE_UNKNOWN"