"""#t78 会话共享与监控联机控制面回归测试。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.session import SessionModel
from app.models.session_sharing import SessionShare
from app.models.user import User
from app.rbac.permissions import expand_legacy_admin_permissions


@pytest.fixture
async def session_factory() -> async_sessionmaker[AsyncSession]:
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


def install_db(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async def override_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db


def install_user(*, user_id: int, username: str, tenant_id: str, permissions: list[str]) -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": user_id,
        "username": username,
        "tenant_id": tenant_id,
        "permissions": list(expand_legacy_admin_permissions(permissions)),
    }


async def seed_session(session_factory: async_sessionmaker[AsyncSession]) -> None:
    now = datetime.now(UTC)
    async with session_factory() as session:
        session.add_all(
            [
                User(
                    id=1,
                    username="owner",
                    tenant_id="tenant-a",
                    password_hash="not-a-real-password-hash",
                    is_active=True,
                ),
                User(
                    id=2,
                    username="observer",
                    tenant_id="tenant-a",
                    password_hash="not-a-real-password-hash",
                    is_active=True,
                ),
                User(
                    id=3,
                    username="foreign",
                    tenant_id="tenant-b",
                    password_hash="not-a-real-password-hash",
                    is_active=True,
                ),
                SessionModel(
                    id="session-a",
                    subject_id="1",
                    tenant_id="tenant-a",
                    asset_id="asset-a",
                    account_id="account-a",
                    protocol="ssh",
                    status="active",
                    connection_url="wss://internal.example/session-a",
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        await session.commit()


@pytest.mark.asyncio
async def test_session_share_join_and_leave_is_scoped_and_does_not_expose_connection_data(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_session(session_factory)
    install_user(user_id=1, username="owner", tenant_id="tenant-a", permissions=[])

    with TestClient(app) as client:
        created = client.post(
            "/api/v1/session-sharing/sessions/session-a/shares",
            json={"participant_user_id": 2, "expires_in_seconds": 300},
        )
        assert created.status_code == 201, created.text
        share = created.json()
        assert share["status"] == "active"
        assert share["participant_user_id"] == "2"
        assert share["share_token"]
        assert "token_digest" not in share
        assert "connection_url" not in share

        install_user(user_id=2, username="observer", tenant_id="tenant-a", permissions=[])
        joined = client.post(
            f"/api/v1/session-sharing/shares/{share['share_id']}/join",
            json={"share_token": share["share_token"]},
        )
        assert joined.status_code == 201, joined.text
        join = joined.json()
        assert join["status"] == "active"
        assert join["session_id"] == "session-a"
        assert "connection_url" not in join
        assert "connection_token" not in join

        left = client.post(f"/api/v1/session-sharing/joins/{join['join_id']}/leave")
        assert left.status_code == 200, left.text
        assert left.json()["status"] == "left"

    async with session_factory() as session:
        session_model = await session.get(SessionModel, "session-a")
        assert session_model is not None
        assert session_model.connection_url == "wss://internal.example/session-a"


@pytest.mark.asyncio
async def test_session_share_rejects_cross_tenant_participant_and_non_owner_access(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_session(session_factory)

    with TestClient(app) as client:
        install_user(user_id=1, username="owner", tenant_id="tenant-a", permissions=[])
        foreign = client.post(
            "/api/v1/session-sharing/sessions/session-a/shares",
            json={"participant_user_id": 3, "expires_in_seconds": 300},
        )
        assert foreign.status_code == 404
        assert foreign.json()["detail"] == "SESSION_SHARE_PARTICIPANT_NOT_FOUND"

        install_user(user_id=2, username="observer", tenant_id="tenant-a", permissions=[])
        forbidden = client.post(
            "/api/v1/session-sharing/sessions/session-a/shares",
            json={"participant_user_id": 2, "expires_in_seconds": 300},
        )
        assert forbidden.status_code == 403


@pytest.mark.asyncio
async def test_session_share_expiry_is_fail_closed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_session(session_factory)
    install_user(user_id=1, username="owner", tenant_id="tenant-a", permissions=[])

    with TestClient(app) as client:
        created = client.post(
            "/api/v1/session-sharing/sessions/session-a/shares",
            json={"participant_user_id": 2, "expires_in_seconds": 60},
        )
        assert created.status_code == 201
        share = created.json()

    async with session_factory() as session:
        share_model = await session.get(SessionShare, share["share_id"])
        assert share_model is not None
        share_model.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()

    with TestClient(app) as client:
        install_user(user_id=2, username="observer", tenant_id="tenant-a", permissions=[])
        expired = client.post(
            f"/api/v1/session-sharing/shares/{share['share_id']}/join",
            json={"share_token": share["share_token"]},
        )
        assert expired.status_code == 410
        assert expired.json()["detail"] == "SESSION_SHARE_EXPIRED"
