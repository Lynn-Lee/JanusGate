"""PR #91 评审修复：慢观察者背压、跨租户资产探测、水印开关理由。"""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import pytest
from sqlalchemy import select, update
from starlette.websockets import WebSocket
from test_w5b3_collab_windows import join
from test_wave2b import BASE, SESSION, client  # noqa: F401

from app.core.config import settings
from app.models.asset import Asset
from app.models.audit import AuditEventModel
from app.models.governance import TenantSettingRevision
from app.models.session_sharing import SessionShare
from app.services import pty_fanout, session_observation
from app.services.pty_fanout import PtyFanout, control_channel
from app.services.session_observation import (
    InMemorySessionObservationBroker,
    SubscriptionOverflowError,
)

SHARING = BASE + "/session-sharing"


async def test_stalled_subscriber_is_bounded_and_does_not_block_publisher(monkeypatch):
    monkeypatch.setattr(session_observation, "SUBSCRIBER_QUEUE_SIZE", 8)
    broker = InMemorySessionObservationBroker()
    stalled = await broker.subscribe("s")
    healthy = await broker.subscribe("s")
    received = []
    for index in range(1000):
        await asyncio.wait_for(broker.publish("s", {"index": index}), 1)
        received.append((await healthy.receive(timeout=1))["index"])
        assert stalled._queue.qsize() <= 8
    assert received == list(range(1000))
    await asyncio.wait_for(stalled.wait_overflow(), 1)
    with pytest.raises(SubscriptionOverflowError):
        await stalled.receive(timeout=1)
    assert broker._subscribers["s"] == {healthy}
    await stalled.aclose()
    await healthy.aclose()
    assert "s" not in broker._subscribers


async def test_overflow_wakes_a_waiting_receiver(monkeypatch):
    monkeypatch.setattr(session_observation, "SUBSCRIBER_QUEUE_SIZE", 2)
    broker = InMemorySessionObservationBroker()
    subscription = await broker.subscribe("s")
    waiting = asyncio.create_task(subscription.receive(timeout=5))
    await asyncio.sleep(0)
    for index in range(3):
        await broker.publish("s", {"index": index})
    with pytest.raises(SubscriptionOverflowError):
        await waiting


async def test_fanout_resubscribes_after_control_overflow(monkeypatch):
    monkeypatch.setattr(session_observation, "SUBSCRIBER_QUEUE_SIZE", 2)
    broker = InMemorySessionObservationBroker()

    class Owner:
        async def send_json(self, frame): ...

    fanout = PtyFanout(broker, "s")
    task = asyncio.create_task(fanout.run(Owner()))
    await asyncio.sleep(0)
    for _ in range(10):
        await broker.publish(control_channel("s"), {"type": "noise"})
    await asyncio.sleep(0.05)
    await broker.publish(control_channel("s"), {"type": "hello", "pid": "a"})
    await asyncio.sleep(0.05)
    assert [p["participant_id"] for p in fanout.participants()] == ["a"]
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.fixture
def stalled_observer(monkeypatch):
    """只让分享观察端的二进制发送永久卡住，发起人连接照常。"""

    stalled: list[str] = []
    real_send = WebSocket.send_bytes

    async def send_bytes(self, data):
        if "/session-sharing/" in self.url.path:
            stalled.append(self.url.path)
            await asyncio.Event().wait()
        await real_send(self, data)

    monkeypatch.setattr(WebSocket, "send_bytes", send_bytes)
    return stalled


def close_code(socket) -> int:
    for _ in range(20):
        message = socket.receive()
        if message["type"] == "websocket.close":
            return message["code"]
    raise AssertionError("observer was not closed")


def echo(owner, text: str) -> None:
    owner.send_json({"type": "input", "data": text})
    for _ in range(20):
        message = owner.receive_json()
        if message["type"] == "output" and text in message["data"]:
            return
    raise AssertionError("owner session stopped echoing")


def wait_until(condition) -> None:
    for _ in range(200):
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("condition not met")


@pytest.mark.parametrize(
    "cause,code", [("timeout", 1013), ("overflow", 1013), ("revoked", 4409), ("expired", 4409)]
)
def test_stalled_observer_is_disconnected_without_affecting_owner(
    client, audit_db, monkeypatch, stalled_observer, cause, code  # noqa: F811
):
    c, who = client
    # "expired" 直接改库，不经通知路径，靠兜底轮询发现。
    monkeypatch.setattr(settings, "SESSION_STATUS_POLL_INTERVAL_SECONDS", 1.0)
    monkeypatch.setattr(pty_fanout, "SEND_TIMEOUT_SECONDS", 0.2 if cause == "timeout" else 60)
    if cause == "overflow":
        monkeypatch.setattr(session_observation, "SUBSCRIBER_QUEUE_SIZE", 4)
    joined = join(c, who, "readonly")
    who.update(id=1, permissions=["sessions:connect"])
    ticket = c.post(SESSION + "/ws-ticket").json()["ws_ticket"]

    async def expire():
        async with audit_db.begin() as db:
            await db.execute(
                update(SessionShare).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )

    with c.websocket_connect(SESSION + "/terminal/ws") as owner:
        owner.send_json({"type": "auth", "ticket": ticket})
        with c.websocket_connect(f"{SHARING}/joins/{joined['join_id']}/ws") as observer:
            observer.send_json({"type": "auth", "ticket": joined["ws_ticket"]})
            assert observer.receive_json()["type"] == "session.observation.ready"
            echo(owner, "first")
            wait_until(lambda: stalled_observer)
            started = time.monotonic()
            if cause == "overflow":
                for index in range(12):
                    echo(owner, f"flood{index}")
            elif cause == "revoked":
                revoked = c.post(f"{SHARING}/shares/{joined['share_id']}/revoke")
                assert revoked.status_code == 200, revoked.text
            elif cause == "expired":
                c.portal.call(expire)
            assert close_code(observer) == code
            assert time.monotonic() - started < 5
        echo(owner, "still-alive")
        owner.send_json({"type": "close"})


def test_cross_tenant_asset_update_is_indistinguishable_from_missing(client, audit_db):  # noqa: F811
    c, who = client
    who.update(permissions=["assets:write"])

    async def foreign():
        async with audit_db.begin() as db:
            db.add(Asset(id=12, tenant_id="other", name="B", address="b.example.org", platform_id=1))

    c.portal.call(foreign)
    body = {"rdp_tls_mode": "pinned", "rdp_cert_fingerprint": ""}
    cross = c.patch(BASE + "/assets/12", json=body)
    missing = c.patch(BASE + "/assets/999", json=body)
    assert (cross.status_code, cross.json()["detail"]) == (404, missing.json()["detail"])
    assert missing.status_code == 404


def test_watermark_change_requires_and_records_reason(client, audit_db):  # noqa: F811
    c, who = client
    who["permissions"] = ["governance:manage"]
    path = BASE + "/governance/settings"
    off = {"items": [{"key": "terminal_watermark_enabled", "value": False}]}
    del c.headers["reason"]

    missing = c.put(path, json=off)
    assert missing.status_code == 422
    assert missing.json()["detail"][0]["loc"] == ["header", "reason"]
    assert c.put(path, json=off, headers={"reason": "%20"}).status_code == 422
    assert c.get(BASE + "/auth/me").json()["watermark_enabled"] is True
    # 水印未变化的保存沿用原行为，不要求理由。
    unchanged = {"items": [
        {"key": "terminal_watermark_enabled", "value": True},
        {"key": "password_min_length", "value": 12},
    ]}
    assert c.put(path, json=unchanged).status_code == 200

    assert c.put(path, json=off, headers={"reason": quote("合规豁免")}).status_code == 200

    async def recorded():
        async with audit_db() as db:
            events = list(await db.scalars(
                select(AuditEventModel).where(AuditEventModel.event_type == "governance.setting.updated")
            ))
            revisions = list(await db.scalars(
                select(TenantSettingRevision).where(TenantSettingRevision.key == "terminal_watermark_enabled")
            ))
            return events, revisions

    events, revisions = c.portal.call(recorded)
    assert [e.event_metadata for e in events if "合规豁免" in str(e.event_metadata)]
    assert len(revisions) == 1


