"""E-1（基线 Q-03）：会话共享/观察 join 管理端覆盖率补测试。

直接 await 路由协程（sqlite 内存库；审计账本由 conftest autouse audit_db 隔离），
覆盖 create/list/revoke/join/leave 的成功与拒绝分支：权限、非 active、参与者校验、
token 校验、过期、重复 join、幂等 leave。不发放连接材料，语义与路由一致。
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.requests import Request

from app.api import session_sharing as sharing
from app.api.session_sharing_schemas import SessionShareCreate, SessionShareJoinRequest
from app.core.database import Base
from app.models.session import SessionModel
from app.models.session_sharing import SessionShare
from app.models.user import User
from app.rbac.permissions import expand_legacy_admin_permissions

OWNER = {"id": 1, "username": "owner", "tenant_id": "tenant-a", "permissions": []}
OBSERVER = {"id": 2, "username": "observer", "tenant_id": "tenant-a", "permissions": []}
ADMIN = {"id": 9, "username": "admin", "tenant_id": "tenant-a",
         "permissions": list(expand_legacy_admin_permissions(["admin"]))}
FOREIGN = {"id": 3, "username": "foreign", "tenant_id": "tenant-b",
           "permissions": list(expand_legacy_admin_permissions(["admin"]))}
REQUEST = Request({"type": "http", "client": ("127.0.0.1", 12345)})


@pytest.fixture
async def session_factory(tmp_path) -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path}/shares.db"
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(UTC)
    async with factory() as session:
        session.add_all([
            User(id=1, username="owner", tenant_id="tenant-a", password_hash="x", is_active=True),
            User(id=2, username="observer", tenant_id="tenant-a", password_hash="x", is_active=True),
            User(id=3, username="foreign", tenant_id="tenant-b", password_hash="x", is_active=True),
            SessionModel(
                id="session-a", subject_id="1", tenant_id="tenant-a", asset_id="asset-a",
                account_id="account-a", protocol="ssh", status="active", created_at=now, updated_at=now,
            ),
        ])
        await session.commit()
    try:
        yield factory
    finally:
        await engine.dispose()


async def _create_share(session: AsyncSession, user: dict[str, Any] = OWNER) -> tuple[str, str]:
    response = await sharing.create_session_share(
        "session-a", SessionShareCreate(participant_user_id=2, expires_in_seconds=300),
        db=session, user=user,
    )
    assert response.share_token is not None
    return response.share_id, response.share_token


async def test_create_list_revoke_share_lifecycle(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        share_id, token = await _create_share(session)
        assert token
        listed = await sharing.list_session_shares("session-a", db=session, user=OWNER)
        assert listed.total == 1
        assert listed.items[0].share_id == share_id

        join = await sharing.join_shared_session(
            share_id, SessionShareJoinRequest(share_token=token), request=REQUEST, db=session, user=OBSERVER
        )
        assert join.status == "active"
        joins = await sharing.list_session_joins("session-a", db=session, user=OWNER)
        assert joins.total == 1

        revoked = await sharing.revoke_session_share(share_id, db=session, user=OWNER)
        assert revoked.status == "revoked"
        joins_after = await sharing.list_session_joins("session-a", db=session, user=OWNER)
        assert joins_after.items[0].status == "revoked"


async def test_create_share_rejects_forbidden_inactive_and_bad_participant(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        with pytest.raises(HTTPException) as exc:
            await sharing.create_session_share(
                "session-a", SessionShareCreate(participant_user_id=2), db=session, user=OBSERVER
            )
        assert exc.value.detail == "SESSION_SHARE_FORBIDDEN"

        with pytest.raises(HTTPException) as exc:
            await sharing.create_session_share(
                "session-a", SessionShareCreate(participant_user_id=1), db=session, user=OWNER
            )
        assert exc.value.detail == "SESSION_SHARE_PARTICIPANT_INVALID"

        with pytest.raises(HTTPException) as exc:
            await sharing.create_session_share(
                "session-a", SessionShareCreate(participant_user_id=3), db=session, user=OWNER
            )
        assert exc.value.detail == "SESSION_SHARE_PARTICIPANT_NOT_FOUND"

        with pytest.raises(HTTPException) as exc:
            await sharing.create_session_share(
                "missing", SessionShareCreate(participant_user_id=2), db=session, user=OWNER
            )
        assert exc.value.detail == "SESSION_NOT_FOUND"

        await session.execute(update(SessionModel).where(SessionModel.id == "session-a").values(status="closed"))
        await session.commit()
        with pytest.raises(HTTPException) as exc:
            await sharing.create_session_share(
                "session-a", SessionShareCreate(participant_user_id=2), db=session, user=OWNER
            )
        assert exc.value.detail == "SESSION_NOT_ACTIVE"


async def test_join_rejects_mismatch_invalid_token_expired_and_duplicate(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        share_id, token = await _create_share(session)

        with pytest.raises(HTTPException) as exc:
            await sharing.join_shared_session(
                share_id, SessionShareJoinRequest(share_token=token), request=REQUEST, db=session, user=OWNER
            )
        assert exc.value.detail == "SESSION_SHARE_PARTICIPANT_MISMATCH"

        with pytest.raises(HTTPException) as exc:
            await sharing.join_shared_session(
                share_id, SessionShareJoinRequest(share_token="wrong-token"), request=REQUEST, db=session, user=OBSERVER
            )
        assert exc.value.detail == "SESSION_SHARE_TOKEN_INVALID"

        await sharing.join_shared_session(
            share_id, SessionShareJoinRequest(share_token=token), request=REQUEST, db=session, user=OBSERVER
        )
        with pytest.raises(HTTPException) as exc:
            await sharing.join_shared_session(
                share_id, SessionShareJoinRequest(share_token=token), request=REQUEST, db=session, user=OBSERVER
            )
        assert exc.value.detail == "SESSION_SHARE_ALREADY_JOINED"

        await session.execute(
            update(SessionShare).where(SessionShare.id == share_id).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
        with pytest.raises(HTTPException) as exc:
            await sharing.join_shared_session(
                share_id, SessionShareJoinRequest(share_token=token), request=REQUEST,
                db=session, user={"id": 2, "tenant_id": "tenant-a", "permissions": []},
            )
        assert exc.value.detail == "SESSION_SHARE_EXPIRED"


async def test_leave_idempotent_and_forbidden_and_not_found(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        share_id, token = await _create_share(session)
        join = await sharing.join_shared_session(
            share_id, SessionShareJoinRequest(share_token=token), request=REQUEST, db=session, user=OBSERVER
        )
        left = await sharing.leave_shared_session(join.join_id, db=session, user=OBSERVER)
        assert left.status == "left"
        again = await sharing.leave_shared_session(join.join_id, db=session, user=OBSERVER)
        assert again.status == "left"

        with pytest.raises(HTTPException) as exc:
            await sharing.leave_shared_session("missing", db=session, user=OBSERVER)
        assert exc.value.detail == "SESSION_JOIN_NOT_FOUND"

        share_id2, token2 = await _create_share(session, user=ADMIN)
        join2 = await sharing.join_shared_session(
            share_id2, SessionShareJoinRequest(share_token=token2), request=REQUEST, db=session, user=OBSERVER
        )
        with pytest.raises(HTTPException) as exc:
            await sharing.leave_shared_session(join2.join_id, db=session, user={"id": 5, "tenant_id": "tenant-a", "permissions": []})
        assert exc.value.detail == "SESSION_JOIN_FORBIDDEN"
        # 管理员可代为 leave。
        admin_left = await sharing.leave_shared_session(join2.join_id, db=session, user=ADMIN)
        assert admin_left.status == "left"


async def test_cross_tenant_isolation(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        with pytest.raises(HTTPException) as exc:
            await sharing.list_session_shares("session-a", db=session, user=FOREIGN)
        assert exc.value.detail == "SESSION_NOT_FOUND"
        share_id, _ = await _create_share(session)
        with pytest.raises(HTTPException) as exc:
            await sharing.revoke_session_share(share_id, db=session, user=FOREIGN)
        assert exc.value.detail == "SESSION_SHARE_NOT_FOUND"

async def test_concurrent_share_redemption_and_replay_after_leave(session_factory):
    async with session_factory() as db:
        share_id, token = await _create_share(db)

    async def redeem():
        async with session_factory() as db:
            try:
                return await sharing.join_shared_session(
                    share_id, SessionShareJoinRequest(share_token=token),
                    request=REQUEST, db=db, user=OBSERVER,
                )
            except HTTPException as exc:
                assert exc.status_code == 409
                return None

    results = await asyncio.gather(redeem(), redeem())
    [winner] = [result for result in results if result is not None]
    assert winner.ws_ticket != token
    async with session_factory() as db:
        await sharing.leave_shared_session(winner.join_id, db=db, user=OBSERVER)
    assert await redeem() is None
