"""B-1 refresh 轮换：POST body 契约、轮换拉黑、重用检测与令牌族吊销。"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import Base
from app.core.security import decode_token
from app.main import app
from app.services.login_sessions import session_ttl_seconds
from tests.memory_redis import MemoryRedis
from tests.test_login_sessions_t78b import (
    _activity,
    _add_user,
    _auth,
    _bind_db,
    _install_redis,
    _login,
)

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


def _refresh(client: TestClient, token: str) -> Any:
    return client.post(REFRESH_URL, json={"refresh_token": token})


@pytest.mark.asyncio
async def test_refresh_rotates_pair_and_blacklists_old_jti(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        old_jti = decode_token(issued["refresh_token"])["jti"]
        redis.ttls[f"login-session:{sid}"] = 1
        refreshed = _refresh(client, issued["refresh_token"])
        assert refreshed.status_code == 200, refreshed.text
        body = refreshed.json()
        assert body["access_token"] and body["refresh_token"]
        assert decode_token(body["access_token"])["sid"] == sid
        assert decode_token(body["refresh_token"])["sid"] == sid
        new_jti = decode_token(body["refresh_token"])["jti"]
        assert new_jti != old_jti
        assert decode_token(body["access_token"])["jti"] != new_jti
        assert redis.values.get(f"jwt:blacklist:{old_jti}") == "1"
        assert redis.ttls[f"jwt:blacklist:{old_jti}"] == session_ttl_seconds()
        assert f"jwt:blacklist:{new_jti}" not in redis.values
        assert redis.ttls[f"login-session:{sid}"] == session_ttl_seconds()


@pytest.mark.asyncio
async def test_refresh_chain_rotates_each_step(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        current = issued["refresh_token"]
        seen_jtis: list[str] = []
        for _ in range(3):
            seen_jtis.append(decode_token(current)["jti"])
            response = _refresh(client, current)
            assert response.status_code == 200, response.text
            current = response.json()["refresh_token"]
            assert decode_token(current)["sid"] == sid
        assert len(set(seen_jtis)) == 3
        for jti in seen_jtis:
            assert redis.values.get(f"jwt:blacklist:{jti}") == "1"
        assert f"jwt:blacklist:{decode_token(current)['jti']}" not in redis.values


@pytest.mark.asyncio
async def test_reused_old_refresh_is_401_and_revokes_the_whole_sid(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        refreshed = _refresh(client, issued["refresh_token"])
        assert refreshed.status_code == 200, refreshed.text
        new_access = refreshed.json()["access_token"]
        new_refresh = refreshed.json()["refresh_token"]
        assert client.get("/api/v1/auth/me", headers=_auth(new_access)).status_code == 200

        reused = _refresh(client, issued["refresh_token"])
        assert reused.status_code == 401
        assert reused.json()["detail"] == "refresh_token 无效或已过期"
        assert redis.values.get(f"jwt:revoked-sid:{sid}") == "1"
        assert client.get("/api/v1/auth/me", headers=_auth(new_access)).status_code == 401
        assert (
            client.get("/api/v1/auth/me", headers=_auth(issued["access_token"])).status_code == 401
        )
        assert _refresh(client, new_refresh).status_code == 401
        assert _refresh(client, issued["refresh_token"]).status_code == 401

    events = [
        item for item in await _activity("tenant-a") if item.event_type == "auth.refresh.reused"
    ]
    assert len(events) == 1
    assert events[0].metadata["sid"] == sid
    assert events[0].metadata["status"] == "failed"
    assert events[0].actor_username == "root"
    dumped = json.dumps(events[0].metadata, ensure_ascii=False)
    assert "eyJ" not in dumped
    assert issued["refresh_token"] not in dumped


@pytest.mark.asyncio
async def test_reuse_of_any_rotated_generation_revokes_the_sid(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        first = _refresh(client, issued["refresh_token"])
        assert first.status_code == 200, first.text
        second = _refresh(client, first.json()["refresh_token"])
        assert second.status_code == 200, second.text
        latest_access = second.json()["access_token"]

        reused = _refresh(client, first.json()["refresh_token"])
        assert reused.status_code == 401
        assert redis.values.get(f"jwt:revoked-sid:{sid}") == "1"
        assert client.get("/api/v1/auth/me", headers=_auth(latest_access)).status_code == 401
        assert _refresh(client, second.json()["refresh_token"]).status_code == 401


@pytest.mark.asyncio
async def test_query_token_is_not_a_valid_credential(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        # C-7 起登录会写 refresh cookie；先清掉，单独验证 query 不是凭据。
        client.cookies.clear()
        query_only = client.post(REFRESH_URL, params={"refresh_token": issued["refresh_token"]})
        assert query_only.status_code == 401
        assert "access_token" not in query_only.json()
        empty_body = client.post(REFRESH_URL, json={})
        assert empty_body.status_code == 401
        assert f"jwt:blacklist:{decode_token(issued['refresh_token'])['jti']}" not in redis.values
        body_ok = _refresh(client, issued["refresh_token"])
        assert body_ok.status_code == 200, body_ok.text
        mixed = client.post(
            REFRESH_URL,
            params={"refresh_token": issued["refresh_token"]},
            json={"refresh_token": body_ok.json()["refresh_token"]},
        )
        assert mixed.status_code == 200, mixed.text
        assert mixed.json()["access_token"]


@pytest.mark.asyncio
async def test_concurrent_reuse_is_decided_by_atomic_set_nx(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """预检 GET 读不到黑名单（模拟并发 stale 读）时，SET NX 仍只放行一次。"""

    class StaleReadRedis(MemoryRedis):
        async def get(self, key: str) -> str | None:
            if key.startswith("jwt:blacklist:"):
                return None
            return await super().get(key)

    _bind_db(session_factory)
    redis = StaleReadRedis()
    _install_redis(redis)
    await _add_user(session_factory, username="root", tenant_id="tenant-a", superuser=True)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        first = _refresh(client, issued["refresh_token"])
        assert first.status_code == 200, first.text
        second = _refresh(client, issued["refresh_token"])
        assert second.status_code == 401
        assert second.json()["detail"] == "refresh_token 无效或已过期"
        assert redis.values.get(f"jwt:revoked-sid:{sid}") == "1"
        assert (
            client.get("/api/v1/auth/me", headers=_auth(first.json()["access_token"])).status_code
            == 401
        )
    events = [
        item for item in await _activity("tenant-a") if item.event_type == "auth.refresh.reused"
    ]
    assert len(events) == 1


@pytest.mark.asyncio
async def test_redis_write_failure_does_not_issue(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    class BlacklistWriteDownRedis(MemoryRedis):
        async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
            if key.startswith("jwt:blacklist:"):
                raise RedisError("down")
            return await super().set(key, value, ex=ex, nx=nx)

    _bind_db(session_factory)
    redis = BlacklistWriteDownRedis()
    _install_redis(redis)
    await _add_user(session_factory, username="root", tenant_id="tenant-a", superuser=True)
    with TestClient(app) as client:
        issued = _login(client, "root")
        denied = _refresh(client, issued["refresh_token"])
        assert denied.status_code == 401
        assert denied.json()["detail"] == "refresh_token 无效或已过期"
        assert "access_token" not in denied.json()

    class SessionWriteDownRedis(MemoryRedis):
        async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
            if key.startswith("login-session:"):
                raise RedisError("down")
            return await super().set(key, value, ex=ex, nx=nx)

        async def expire(self, key: str, ttl: int) -> bool:
            if key.startswith("login-session:"):
                raise RedisError("down")
            return await super().expire(key, ttl)

    _bind_db(session_factory)
    healthy = MemoryRedis()
    _install_redis(healthy)
    with TestClient(app) as client:
        issued = _login(client, "root")
        down = SessionWriteDownRedis()
        down.values = healthy.values
        down.ttls = healthy.ttls
        _install_redis(down)
        denied = _refresh(client, issued["refresh_token"])
        assert denied.status_code == 401
        assert "access_token" not in denied.json()
        assert not any(key.startswith("jwt:blacklist:") for key in down.values)


@pytest.mark.asyncio
async def test_logout_revokes_the_rotated_refresh_too(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        refreshed = _refresh(client, issued["refresh_token"])
        assert refreshed.status_code == 200, refreshed.text
        new_access = refreshed.json()["access_token"]
        new_refresh = refreshed.json()["refresh_token"]
        logout = client.post("/api/v1/auth/logout", headers=_auth(new_access))
        assert logout.status_code == 204, logout.text
        assert redis.values.get(f"jwt:revoked-sid:{sid}") == "1"
        assert client.get("/api/v1/auth/me", headers=_auth(new_access)).status_code == 401
        assert _refresh(client, new_refresh).status_code == 401
        assert _refresh(client, issued["refresh_token"]).status_code == 401


@pytest.mark.asyncio
async def test_admin_revoke_revokes_the_rotated_refresh_too(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _setup(session_factory)
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        refreshed = _refresh(client, issued["refresh_token"])
        assert refreshed.status_code == 200, refreshed.text
        new_access = refreshed.json()["access_token"]
        revoked = client.post(
            f"/api/v1/audits/login-sessions/{sid}/revoke", headers=_auth(new_access)
        )
        assert revoked.status_code == 204, revoked.text
        assert client.get("/api/v1/auth/me", headers=_auth(new_access)).status_code == 401
        assert _refresh(client, refreshed.json()["refresh_token"]).status_code == 401
        assert _refresh(client, issued["refresh_token"]).status_code == 401


@pytest.mark.asyncio
async def test_legacy_refresh_without_sid_rotates_and_reuse_is_401(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        legacy_claims = decode_token(issued["refresh_token"])
        legacy_claims.pop("sid")
        legacy = jwt.encode(legacy_claims, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
        refreshed = _refresh(client, legacy)
        assert refreshed.status_code == 200, refreshed.text
        new_sid = decode_token(refreshed.json()["access_token"])["sid"]
        assert new_sid
        reused = _refresh(client, legacy)
        assert reused.status_code == 401
        assert reused.json()["detail"] == "refresh_token 无效或已过期"
        assert not any(key.startswith("jwt:revoked-sid:") for key in redis.values)
    events = [
        item for item in await _activity("tenant-a") if item.event_type == "auth.refresh.reused"
    ]
    assert len(events) == 1
    assert events[0].metadata["sid"] == ""


def test_openapi_contract_refresh_uses_json_body_not_query() -> None:
    openapi = json.loads((REPO_ROOT / "docs/site/openapi.json").read_text())
    operation = openapi["paths"]["/api/v1/auth/token/refresh"]["post"]
    parameters = operation.get("parameters", [])
    assert all(
        not (param.get("in") == "query" and param.get("name") == "refresh_token")
        for param in parameters
    )
    body = operation["requestBody"]
    # C-7：浏览器凭据走 HttpOnly cookie，body 可选；API 客户端仍传 refresh_token。
    assert body.get("required", False) is False
    schema = body["content"]["application/json"]["schema"]
    refs = [item["$ref"] for item in schema.get("anyOf", []) if "$ref" in item]
    if "$ref" in schema:
        refs = [schema["$ref"]]
    assert refs == ["#/components/schemas/RefreshTokenRequest"]
    model = openapi["components"]["schemas"]["RefreshTokenRequest"]
    assert "refresh_token" in model["properties"]
    assert "refresh_token" not in model.get("required", [])
    live = app.openapi()["paths"]["/api/v1/auth/token/refresh"]["post"]
    assert live == operation
