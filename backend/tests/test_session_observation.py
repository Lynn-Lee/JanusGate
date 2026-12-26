"""#t78 会话观察事件 broker 契约测试。"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.main import app
from app.models.session import SessionModel
from app.models.session_sharing import SessionJoinRecord, SessionShare
from app.services.session_events import session_signal
from app.services.session_observation import (
    InMemorySessionObservationBroker,
    RedisSessionObservationBroker,
)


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


@pytest.mark.asyncio
async def test_in_memory_observation_broker_delivers_session_scoped_events() -> None:
    broker = InMemorySessionObservationBroker()
    subscription = await broker.subscribe("session-a")
    event = {
        "type": "session.command",
        "session_id": "session-a",
        "command": "whoami",
        "output_excerpt": "uid=1000",
    }

    await broker.publish("session-a", event)

    assert await subscription.receive(timeout=0.1) == event
    await broker.publish("session-b", {"type": "session.command", "session_id": "session-b"})
    with pytest.raises(asyncio.TimeoutError):
        await subscription.receive(timeout=0.01)
    await subscription.aclose()


class FakeRedisPubSub:
    def __init__(self) -> None:
        self.messages: asyncio.Queue[dict[str, object]] = asyncio.Queue()
        self.channels: list[str] = []
        self.closed = False

    async def subscribe(self, channel: str) -> None:
        self.channels.append(channel)

    async def unsubscribe(self, channel: str) -> None:
        self.channels.remove(channel)

    async def get_message(self, *, ignore_subscribe_messages: bool, timeout: float):
        try:
            return await asyncio.wait_for(self.messages.get(), timeout=timeout)
        except TimeoutError:
            return None

    async def aclose(self) -> None:
        self.closed = True


class FakeRedis:
    def __init__(self) -> None:
        self.pubsub_client = FakeRedisPubSub()
        self.published: list[tuple[str, str]] = []

    def pubsub(self) -> FakeRedisPubSub:
        return self.pubsub_client

    async def publish(self, channel: str, message: str) -> int:
        self.published.append((channel, message))
        await self.pubsub_client.messages.put(
            {"type": "message", "data": message.encode("utf-8")}
        )
        return 1


@pytest.mark.asyncio
async def test_redis_observation_broker_publishes_json_and_reads_messages() -> None:
    redis = FakeRedis()
    broker = RedisSessionObservationBroker(redis, channel_prefix="test:session-observation:")
    subscription = await broker.subscribe("session-a")
    event = {"type": "session.command", "session_id": "session-a", "sequence": 1}

    await broker.publish("session-a", event)

    assert redis.published[0][0] == "test:session-observation:session-a"
    assert json.loads(redis.published[0][1]) == event
    assert await subscription.receive(timeout=0.1) == event
    await subscription.aclose()
    assert redis.pubsub_client.closed is True


@pytest.mark.asyncio
async def test_session_signal_closes_pubsub_when_unsubscribe_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = FakeRedis()
    broker = RedisSessionObservationBroker(redis, channel_prefix="test")
    unsubscribe = AsyncMock(side_effect=ConnectionError)
    monkeypatch.setattr(redis.pubsub_client, "unsubscribe", unsubscribe)
    async with session_signal("session-a", broker):
        assert not redis.pubsub_client.closed
    unsubscribe.assert_awaited_once()
    assert redis.pubsub_client.closed


@pytest.mark.asyncio
async def test_join_websocket_requires_active_share_and_sends_ready_event(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def override_db():
        async with session_factory() as session:
            yield session

    await _seed_join(session_factory)
    app.dependency_overrides[get_db] = override_db
    import app.api.session_sharing as sharing_api

    broker = InMemorySessionObservationBroker()
    original_broker = sharing_api.session_observation_broker
    sharing_api.session_observation_broker = broker
    try:
        with TestClient(app) as client, client.websocket_connect(
            "/api/v1/session-sharing/joins/join-1/ws"
        ) as websocket:
            websocket.send_json({"type": "auth", "ticket": "observe-token"})
            assert websocket.receive_json() == {
                "type": "session.observation.ready",
                "session_id": "session-a",
                "join_id": "join-1",
            }
    finally:
        sharing_api.session_observation_broker = original_broker


async def _seed_join(session_factory: async_sessionmaker[AsyncSession]) -> None:
    now = datetime.now(UTC)
    async with session_factory() as session:
        session.add(
            SessionModel(
                id="session-a",
                subject_id="owner-1",
                tenant_id="tenant-a",
                asset_id="asset-a",
                account_id="account-a",
                protocol="ssh",
                status="active",
                connection_url="connector-runtime://hidden",
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            SessionShare(
                id="share-1",
                tenant_id="tenant-a",
                session_id="session-a",
                owner_subject_id="owner-1",
                participant_subject_id="observer-1",
                token_digest=hashlib.sha256(b"observe:join-1:observe-token").hexdigest(),
                status="active",
                expires_at=now + timedelta(minutes=5),
                created_at=now,
            )
        )
        session.add(
            SessionJoinRecord(
                id="join-1",
                tenant_id="tenant-a",
                share_id="share-1",
                session_id="session-a",
                participant_subject_id="observer-1",
                status="active",
                joined_at=now,
            )
        )
        await session.commit()
