"""密码登录选出的二次验证必须与 mfa_method 纯函数一致。

登录分支仍写在 api/auth.py。这里走真实 POST /api/v1/auth/login，
将来那条链一改，这组测试就会红。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api import auth as auth_api
from app.core.config import settings
from app.core.database import Base, get_db, get_read_db
from app.core.deps import get_redis
from app.core.security import hash_password
from app.main import app
from app.models.user import User
from app.services.mfa_method import (
    effective_mfa_method,
    mfa_method_after_security_key_clear,
)

PASSWORD = "Correct-1!"


class MemoryRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        del ex
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def delete(self, key: str) -> int:
        return 1 if self.values.pop(key, None) is not None else 0


class OkSender:
    async def send_code(self, **kwargs: object) -> None:
        del kwargs


@pytest.fixture
async def factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield session_factory
    finally:
        await engine.dispose()


@pytest.fixture
def api(factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch) -> TestClient:
    redis = MemoryRedis()

    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    @asynccontextmanager
    async def open_login_redis() -> AsyncIterator[MemoryRedis]:
        yield redis

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    app.dependency_overrides[get_redis] = lambda: redis
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_PER_MINUTE", 10_000)
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_IP_PER_MINUTE", 10_000)
    monkeypatch.setattr(settings, "LDAP_ENABLED", False)
    monkeypatch.setattr(auth_api, "_login_redis", open_login_redis)
    monkeypatch.setattr(auth_api, "sms_mfa_sender", OkSender())
    monkeypatch.setattr(auth_api, "email_mfa_sender", OkSender())
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


async def _add_user(
    factory: async_sessionmaker[AsyncSession],
    *,
    username: str,
    totp: bool,
    sms: bool,
    email: bool,
    security_key: bool,
) -> User:
    async with factory() as session:
        account = User(
            username=username,
            display_name=username,
            email=f"{username}@example.test",
            phone="13800000000",
            tenant_id="tenant-a",
            password_hash=hash_password(PASSWORD),
            is_active=True,
            auth_type="local",
            totp_enabled=totp,
            totp_secret="stored-totp-secret" if totp else None,
            sms_mfa_enabled=sms,
            email_mfa_enabled=email,
            security_key_mfa_enabled=security_key,
        )
        session.add(account)
        await session.commit()
        await session.refresh(account)
        return account


def _observed_method(body: dict[str, Any]) -> str | None:
    if body.get("requires_2fa"):
        method = body.get("mfa_method")
        assert isinstance(method, str) and method
        return method
    assert body.get("mfa_method", "") in ("", None)
    assert body.get("access_token")
    return None


@pytest.mark.parametrize("totp", [False, True])
@pytest.mark.parametrize("sms", [False, True])
@pytest.mark.parametrize("email", [False, True])
async def test_password_login_matches_mfa_selectors(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    totp: bool,
    sms: bool,
    email: bool,
) -> None:
    suffix = f"{int(totp)}{int(sms)}{int(email)}"
    plain = await _add_user(
        factory,
        username=f"plain{suffix}",
        totp=totp,
        sms=sms,
        email=email,
        security_key=False,
    )
    with_key = await _add_user(
        factory,
        username=f"keyed{suffix}",
        totp=totp,
        sms=sms,
        email=email,
        security_key=True,
    )

    plain_login = api.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "username": plain.username, "password": PASSWORD},
    )
    keyed_login = api.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "username": with_key.username, "password": PASSWORD},
    )
    assert plain_login.status_code == 200, plain_login.text
    assert keyed_login.status_code == 200, keyed_login.text
    plain_method = _observed_method(plain_login.json())
    keyed_method = _observed_method(keyed_login.json())

    assert effective_mfa_method(plain) == plain_method
    assert mfa_method_after_security_key_clear(plain) == plain_method
    assert effective_mfa_method(with_key) == keyed_method == "security_key"
    assert mfa_method_after_security_key_clear(with_key) == plain_method
