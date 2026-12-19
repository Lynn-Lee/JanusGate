"""B-2 登出必吊销 sid：过期 access 仍可登出，签名与归属校验不放宽。"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import Base
from app.core.security import create_mfa_token, decode_token
from app.main import app
from app.models.user import User
from tests.memory_redis import MemoryRedis
from tests.test_login_sessions_t78b import (
    _activity,
    _add_user,
    _auth,
    _bind_db,
    _install_redis,
    _login,
)

LOGOUT_URL = "/api/v1/auth/logout"
REFRESH_URL = "/api/v1/auth/token/refresh"
REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


async def _setup(
    session_factory: async_sessionmaker[AsyncSession],
) -> MemoryRedis:
    _bind_db(session_factory)
    redis = _install_redis()
    await _add_user(session_factory, username="root", tenant_id="tenant-a", superuser=True)
    return redis


def _expired_access(access_token: str) -> str:
    """把一枚有效 access 的 exp/iat 挪到过去，用服务端密钥重签。"""

    claims = decode_token(access_token)
    now = datetime.now(UTC)
    claims["iat"] = now - timedelta(hours=2)
    claims["exp"] = now - timedelta(hours=1)
    return jwt.encode(claims, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def _resign(claims: dict[str, Any], key: str | None = None) -> str:
    return jwt.encode(claims, key or settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


@pytest.mark.asyncio
async def test_expired_access_logout_revokes_sid_including_rotated_refresh(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        refreshed = client.post(REFRESH_URL, json={"refresh_token": issued["refresh_token"]})
        assert refreshed.status_code == 200, refreshed.text
        new_access = refreshed.json()["access_token"]
        new_refresh = refreshed.json()["refresh_token"]

        expired = _expired_access(new_access)
        assert client.get("/api/v1/auth/me", headers=_auth(expired)).status_code == 401
        logout = client.post(LOGOUT_URL, headers=_auth(expired))
        assert logout.status_code == 204, logout.text
        assert redis.values.get(f"jwt:revoked-sid:{sid}") == "1"
        assert client.get("/api/v1/auth/me", headers=_auth(new_access)).status_code == 401
        assert client.post(REFRESH_URL, json={"refresh_token": new_refresh}).status_code == 401
        assert (
            client.post(REFRESH_URL, json={"refresh_token": issued["refresh_token"]}).status_code
            == 401
        )

    events = [item for item in await _activity("tenant-a") if item.event_type == "auth.logout"]
    assert len(events) == 1
    assert events[0].metadata["sid"] == sid
    assert events[0].actor_username == "root"


@pytest.mark.asyncio
async def test_expired_access_logout_revokes_unrotated_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        expired = _expired_access(issued["access_token"])
        logout = client.post(LOGOUT_URL, headers=_auth(expired))
        assert logout.status_code == 204, logout.text
        assert redis.values.get(f"jwt:revoked-sid:{sid}") == "1"
        assert (
            client.post(
                REFRESH_URL, json={"refresh_token": issued["refresh_token"]}
            ).status_code
            == 401
        )


@pytest.mark.asyncio
async def test_forged_signature_cannot_revoke(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        forged = _resign(
            decode_token(issued["access_token"]), key="attacker-key-0123456789abcdef0123456789"
        )
        logout = client.post(LOGOUT_URL, headers=_auth(forged))
        assert logout.status_code == 401
        assert f"jwt:revoked-sid:{sid}" not in redis.values
        assert client.get("/api/v1/auth/me", headers=_auth(issued["access_token"])).status_code == 200


@pytest.mark.asyncio
async def test_missing_credentials_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _setup(session_factory)
    with TestClient(app) as client:
        assert client.post(LOGOUT_URL).status_code == 401
        assert client.post(LOGOUT_URL, headers={"Authorization": "Basic abc"}).status_code == 401
        assert client.post(LOGOUT_URL, headers={"Authorization": "Bearer "}).status_code == 401


@pytest.mark.asyncio
async def test_foreign_sid_cannot_be_revoked_by_another_user(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    await _add_user(session_factory, username="mallory", tenant_id="tenant-a", superuser=False)
    async with session_factory() as session:
        attacker_id = (
            await session.execute(select(User.id).where(User.username == "mallory"))
        ).scalar_one()
    with TestClient(app) as client:
        victim = _login(client, "root")
        victim_sid = decode_token(victim["access_token"])["sid"]
        # 用服务端密钥重签（模拟密钥泄露外的最坏情形）：sub 是攻击者，sid 指向受害者。
        claims = decode_token(victim["access_token"])
        claims["sub"] = str(attacker_id)
        claims["username"] = "mallory"
        crafted = _resign(claims)
        logout = client.post(LOGOUT_URL, headers=_auth(crafted))
        assert logout.status_code == 401
        assert f"jwt:revoked-sid:{victim_sid}" not in redis.values
        assert client.get("/api/v1/auth/me", headers=_auth(victim["access_token"])).status_code == 200


@pytest.mark.asyncio
async def test_refresh_or_mfa_token_cannot_logout(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        assert client.post(LOGOUT_URL, headers=_auth(issued["refresh_token"])).status_code == 401
        mfa = create_mfa_token({"sub": "1", "username": "root", "mfa_method": "totp"})
        assert client.post(LOGOUT_URL, headers=_auth(mfa)).status_code == 401
        assert f"jwt:revoked-sid:{sid}" not in redis.values


@pytest.mark.asyncio
async def test_already_revoked_session_logout_is_401(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        first = client.post(LOGOUT_URL, headers=_auth(issued["access_token"]))
        assert first.status_code == 204, first.text
        second = client.post(LOGOUT_URL, headers=_auth(issued["access_token"]))
        assert second.status_code == 401
        expired = _expired_access(issued["access_token"])
        assert client.post(LOGOUT_URL, headers=_auth(expired)).status_code == 401


@pytest.mark.asyncio
async def test_inactive_user_cannot_logout(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        async with session_factory() as session:
            account = (
                await session.execute(select(User).where(User.username == "root"))
            ).scalar_one()
            account.is_active = False
            await session.commit()
        expired = _expired_access(issued["access_token"])
        assert client.post(LOGOUT_URL, headers=_auth(expired)).status_code == 401
        assert f"jwt:revoked-sid:{sid}" not in redis.values


@pytest.mark.asyncio
async def test_session_record_gone_still_revokes_by_signature(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        # 模拟会话键随 TTL 消失：签名仍证明 sid 属于该用户，登出应补写吊销键。
        del redis.values[f"login-session:{sid}"]
        expired = _expired_access(issued["access_token"])
        logout = client.post(LOGOUT_URL, headers=_auth(expired))
        assert logout.status_code == 204, logout.text
        assert redis.values.get(f"jwt:revoked-sid:{sid}") == "1"


@pytest.mark.asyncio
async def test_expired_access_without_sid_is_noop(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        claims = decode_token(issued["access_token"])
        claims.pop("sid")
        legacy = _expired_access(_resign(claims))
        logout = client.post(LOGOUT_URL, headers=_auth(legacy))
        assert logout.status_code == 204, logout.text
        assert not any(key.startswith("jwt:revoked-sid:") for key in redis.values)


@pytest.mark.asyncio
async def test_redis_read_failure_is_401_write_failure_is_503(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    class ReadDownRedis(MemoryRedis):
        async def get(self, key: str) -> str | None:
            raise RedisError("down")

    _bind_db(session_factory)
    healthy = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        down = ReadDownRedis()
        down.values = healthy.values
        down.ttls = healthy.ttls
        _install_redis(down)
        assert client.post(LOGOUT_URL, headers=_auth(issued["access_token"])).status_code == 401

    class RevokeWriteDownRedis(MemoryRedis):
        async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
            if key.startswith("jwt:revoked-sid:"):
                raise RedisError("down")
            return await super().set(key, value, ex=ex, nx=nx)

    _install_redis(healthy)
    with TestClient(app) as client:
        issued = _login(client, "root")
        down_write = RevokeWriteDownRedis()
        down_write.values = healthy.values
        down_write.ttls = healthy.ttls
        _install_redis(down_write)
        response = client.post(LOGOUT_URL, headers=_auth(issued["access_token"]))
        assert response.status_code == 503
        assert response.json()["detail"] == "暂时无法登出"


@pytest.mark.asyncio
async def test_api_key_logout_is_safe_noop(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.core.deps.AsyncSessionLocal", session_factory)
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        created = client.post(
            "/api/v1/auth/apikeys", json={"name": "script"}, headers=_auth(issued["access_token"])
        )
        assert created.status_code == 200, created.text
        key = created.json()
        raw = f"{key['key_id']}:{key['secret']}"
        logout = client.post(LOGOUT_URL, headers={"X-API-Key": raw})
        assert logout.status_code == 204, logout.text
        assert f"jwt:revoked-sid:{sid}" not in redis.values
        assert client.get("/api/v1/auth/me", headers=_auth(issued["access_token"])).status_code == 200


@pytest.mark.asyncio
async def test_logout_with_valid_access_still_revokes(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        logout = client.post(LOGOUT_URL, headers=_auth(issued["access_token"]))
        assert logout.status_code == 204, logout.text
        assert redis.values.get(f"jwt:revoked-sid:{sid}") == "1"
        assert client.get("/api/v1/auth/me", headers=_auth(issued["access_token"])).status_code == 401

def test_openapi_logout_description_matches_live() -> None:
    openapi = json.loads((REPO_ROOT / "docs/site/openapi.json").read_text())
    operation = openapi["paths"]["/api/v1/auth/logout"]["post"]
    assert "允许已过期的 access token" in operation["description"]
    live = app.openapi()["paths"]["/api/v1/auth/logout"]["post"]
    assert live == operation
