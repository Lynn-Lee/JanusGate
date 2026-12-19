"""A-2 初始管理员 bootstrap CLI：创建、权限、口令策略、幂等与脱敏。"""

from __future__ import annotations

import io
import logging
from collections.abc import AsyncGenerator
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.audits.service import audit_service
from app.cli import __main__ as cli_main
from app.cli.bootstrap import BOOTSTRAP_EVENT, bootstrap_admin
from app.core.database import Base, DatabaseEngines
from app.core.security import verify_password
from app.models.audit import AuditEventModel
from app.models.governance import TenantSetting
from app.models.rbac import RoleBindingModel, RoleModel
from app.models.tenancy import Tenant
from app.models.user import User
from app.rbac.resolver import RbacResolver
from app.services.auth import AuthService
from app.services.leak_passwords import LEAK_LIST_REJECT_MESSAGE
from app.services.tenant_settings import dump_setting_value
from app.tenancy.scope import ActorScope

STRONG_PASSWORD = "Str0ng-Boot!strap"
OTHER_STRONG_PASSWORD = "An0ther-Boot!strap"


@pytest.fixture
async def engine() -> AsyncGenerator[Any, None]:
    test_engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with test_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        yield test_engine
    finally:
        await test_engine.dispose()


@pytest.fixture
def factory(engine: Any) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


class _KeepAliveEngine:
    """测试共享内存库：吞掉 CLI 退出前的 dispose，避免第二次执行丢库。"""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    async def dispose(self) -> None:
        return None


@pytest.fixture
def cli(
    engine: Any,
    factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> async_sessionmaker[AsyncSession]:
    monkeypatch.setattr(cli_main, "AsyncSessionLocal", factory)
    keeper = _KeepAliveEngine(engine)
    monkeypatch.setattr(cli_main, "database_engines", DatabaseEngines(writer=keeper, reader=keeper))
    monkeypatch.delenv(cli_main.PASSWORD_ENV_VAR, raising=False)
    return factory


async def _create_admin(
    factory: async_sessionmaker[AsyncSession],
    *,
    username: str = "admin",
    password: str | None = STRONG_PASSWORD,
    email: str = "admin@example.test",
    tenant_id: str = "default",
) -> Any:
    async with factory() as db:
        return await bootstrap_admin(
            db, username=username, password=password, email=email, tenant_id=tenant_id
        )


async def _get_user(factory: async_sessionmaker[AsyncSession], username: str) -> User | None:
    async with factory() as db:
        result = await db.execute(select(User).where(User.username == username))
        return result.scalar_one_or_none()


async def test_created_admin_can_login_and_has_admin_permissions(
    factory: async_sessionmaker[AsyncSession],
    audit_db: async_sessionmaker[AsyncSession],
) -> None:
    result = await _create_admin(factory)
    assert result.status == "created"

    async with factory() as db:
        user = await AuthService.authenticate(db, "admin", STRONG_PASSWORD)
        assert user is not None
        assert user.id == result.user_id
        assert user.is_superuser is True
        assert user.auth_type == "local"
        assert user.email == "admin@example.test"

        tenant = (
            await db.execute(select(Tenant).where(Tenant.id == "default"))
        ).scalar_one_or_none()
        assert tenant is not None

        binding = (
            await db.execute(
                select(RoleBindingModel)
                .join(RoleModel, RoleModel.id == RoleBindingModel.role_id)
                .where(
                    RoleBindingModel.subject_id == str(user.id),
                    RoleModel.builtin_key == "system_admin",
                )
            )
        ).scalar_one_or_none()
        assert binding is not None
        assert binding.tenant_id == "default"

        effective = await RbacResolver.resolve(
            db,
            actor_scope=ActorScope(user_id=str(user.id), tenant_id="default"),
            is_superuser=True,
        )
        assert "admin" in effective.permissions
        assert "rbac:manage" in effective.permissions
        assert "settings" in effective.menu_permissions

    async with audit_db() as db:
        event = (
            await db.execute(
                select(AuditEventModel).where(AuditEventModel.event_type == BOOTSTRAP_EVENT)
            )
        ).scalar_one_or_none()
        assert event is not None
        assert event.actor_id == str(result.user_id)
        assert event.event_metadata["username"] == "admin"
        assert event.event_metadata["tenant_id"] == "default"
        serialized = str(event.event_metadata)
        assert STRONG_PASSWORD not in serialized
        assert user.password_hash not in serialized


async def test_weak_password_rejected(factory: async_sessionmaker[AsyncSession]) -> None:
    with pytest.raises(ValueError, match="大写"):
        await _create_admin(factory, password="weakpass")
    assert await _get_user(factory, "admin") is None


async def test_leaked_password_rejected(factory: async_sessionmaker[AsyncSession]) -> None:
    with pytest.raises(ValueError, match=LEAK_LIST_REJECT_MESSAGE):
        await _create_admin(factory, password="Admin123!")
    assert await _get_user(factory, "admin") is None


async def test_tenant_min_length_overlay_enforced(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with factory() as db:
        db.add(
            TenantSetting(
                tenant_id="default",
                key="password_min_length",
                value_json=dump_setting_value(16),
                updated_by="test",
            )
        )
        await db.commit()
    with pytest.raises(ValueError, match="16"):
        await _create_admin(factory, password="Str0ng-Boot!")
    assert await _get_user(factory, "admin") is None


async def test_rerun_is_idempotent_and_keeps_password(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    created = await _create_admin(factory)
    before = await _get_user(factory, "admin")
    assert before is not None
    original_hash = before.password_hash

    again = await _create_admin(factory, password=OTHER_STRONG_PASSWORD)
    assert again.status == "exists"
    assert again.user_id == created.user_id

    no_password = await _create_admin(factory, password=None)
    assert no_password.status == "exists"

    after = await _get_user(factory, "admin")
    assert after is not None
    assert after.password_hash == original_hash
    assert verify_password(STRONG_PASSWORD, after.password_hash)
    assert not verify_password(OTHER_STRONG_PASSWORD, after.password_hash)
    async with factory() as db:
        count = len((await db.execute(select(User))).scalars().all())
        assert count == 1


async def test_existing_non_admin_user_is_not_taken_over(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with factory() as db:
        db.add(
            User(
                username="admin",
                tenant_id="default",
                password_hash="existing-hash",
                is_superuser=False,
            )
        )
        await db.commit()
    with pytest.raises(ValueError, match="不是管理员"):
        await _create_admin(factory)
    after = await _get_user(factory, "admin")
    assert after is not None
    assert after.password_hash == "existing-hash"
    assert after.is_superuser is False


async def test_existing_admin_in_other_tenant_fails(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _create_admin(factory, tenant_id="tenant-b")
    with pytest.raises(ValueError, match="其它租户"):
        await _create_admin(factory, tenant_id="tenant-a")


async def test_disabled_admin_is_not_reenabled(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _create_admin(factory)
    async with factory() as db:
        user = (
            await db.execute(select(User).where(User.username == "admin"))
        ).scalar_one()
        user.is_active = False
        await db.commit()
    with pytest.raises(ValueError, match="停用"):
        await _create_admin(factory)
    after = await _get_user(factory, "admin")
    assert after is not None
    assert after.is_active is False


async def test_directory_managed_user_is_not_taken_over(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with factory() as db:
        db.add(
            User(
                username="admin",
                tenant_id="default",
                password_hash="existing-hash",
                is_superuser=True,
                auth_type="ldap",
            )
        )
        await db.commit()
    with pytest.raises(ValueError, match="非本地账号"):
        await _create_admin(factory)


async def test_username_validation(factory: async_sessionmaker[AsyncSession]) -> None:
    with pytest.raises(ValueError, match="用户名不能为空"):
        await _create_admin(factory, username="   ")
    with pytest.raises(ValueError, match="30"):
        await _create_admin(factory, username="x" * 31)


async def test_missing_password_fails_clearly(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    with pytest.raises(ValueError, match="未提供口令"):
        await _create_admin(factory, password=None)
    assert await _get_user(factory, "admin") is None


async def test_audit_failure_does_not_break_creation(
    factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def _broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("secret-connection-detail")

    monkeypatch.setattr(audit_service, "create_event", _broken)
    with caplog.at_level(logging.ERROR):
        result = await _create_admin(factory)
    assert result.status == "created"
    assert "RuntimeError" in caplog.text
    assert "secret-connection-detail" not in caplog.text


def _stdin(text: str) -> io.StringIO:
    return io.StringIO(text)


def test_main_creates_admin_from_stdin(
    cli: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli_main.sys, "stdin", _stdin(STRONG_PASSWORD + "\n"))
    code = cli_main.main(
        ["create-admin", "--username", "admin", "--email", "admin@example.test"]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "已创建管理员 admin" in captured.out
    assert STRONG_PASSWORD not in captured.out + captured.err


def test_main_password_from_env(
    cli: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(cli_main.PASSWORD_ENV_VAR, STRONG_PASSWORD)
    monkeypatch.setattr(cli_main.sys, "stdin", _stdin(""))
    code = cli_main.main(["create-admin", "--username", "admin"])
    captured = capsys.readouterr()
    assert code == 0
    assert STRONG_PASSWORD not in captured.out + captured.err


def test_main_explicit_password_warns_but_works(
    cli: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli_main.sys, "stdin", _stdin(""))
    code = cli_main.main(
        ["create-admin", "--username", "admin", "--password", STRONG_PASSWORD]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "shell 历史" in captured.err
    assert STRONG_PASSWORD not in captured.out + captured.err


def test_main_rerun_exits_zero_without_overwrite(
    cli: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli_main.sys, "stdin", _stdin(STRONG_PASSWORD + "\n"))
    assert cli_main.main(["create-admin", "--username", "admin"]) == 0
    capsys.readouterr()
    monkeypatch.setattr(cli_main.sys, "stdin", _stdin(OTHER_STRONG_PASSWORD + "\n"))
    assert cli_main.main(["create-admin", "--username", "admin"]) == 0
    captured = capsys.readouterr()
    assert "已存在" in captured.out
    assert OTHER_STRONG_PASSWORD not in captured.out + captured.err


def test_main_weak_password_exits_one_without_plaintext(
    cli: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli_main.sys, "stdin", _stdin("weakpass\n"))
    code = cli_main.main(["create-admin", "--username", "admin"])
    captured = capsys.readouterr()
    assert code == 1
    assert "weakpass" not in captured.out + captured.err
    assert "大写" in captured.err


def test_main_missing_password_exits_one(
    cli: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli_main.sys, "stdin", _stdin(""))
    code = cli_main.main(["create-admin", "--username", "admin"])
    captured = capsys.readouterr()
    assert code == 1
    assert "未提供口令" in captured.err


def test_main_db_failure_hides_connection_details(
    cli: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def _broken(*_args: Any, **_kwargs: Any) -> None:
        raise OperationalError(
            "SELECT 1", {}, Exception("postgresql://user:secretpw@db:5432/janusgate")
        )

    monkeypatch.setattr(cli_main, "bootstrap_admin", _broken)
    monkeypatch.setattr(cli_main.sys, "stdin", _stdin(STRONG_PASSWORD + "\n"))
    code = cli_main.main(["create-admin", "--username", "admin"])
    captured = capsys.readouterr()
    assert code == 1
    assert "OperationalError" in captured.err
    assert "secretpw" not in captured.out + captured.err
    assert STRONG_PASSWORD not in captured.out + captured.err