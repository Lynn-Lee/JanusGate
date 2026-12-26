"""W6-06：JWT 密钥环轮换（S11）与事件驱动的会话状态监听（S12）。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from time import monotonic
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import jwt
import pytest
from pydantic import ValidationError

from app.api.sessions import terminal
from app.api.sessions.timing import SessionClock
from app.core.config import Settings, settings
from app.core.security import (
    create_access_token,
    create_mfa_token,
    create_refresh_token,
    decode_token,
    decode_token_allow_expired,
)
from app.services import session_events
from app.services.session_events import notify_session_changed, session_signal

KEY_1 = "k1-" + "a" * 40
KEY_2 = "k2-" + "b" * 40


def use(monkeypatch: pytest.MonkeyPatch, keys: str, kid: str, legacy: bool = True) -> None:
    monkeypatch.setattr(settings, "JWT_SIGNING_KEYS", keys)
    monkeypatch.setattr(settings, "JWT_ACTIVE_KID", kid)
    monkeypatch.setattr(settings, "JWT_ACCEPT_LEGACY_TOKENS", legacy)


@pytest.mark.parametrize("factory", [create_access_token, create_refresh_token, create_mfa_token])
def test_rotation_lifecycle(monkeypatch: pytest.MonkeyPatch, factory: Any) -> None:
    legacy = factory({"sub": "1"})
    assert "kid" not in jwt.get_unverified_header(legacy)

    use(monkeypatch, f"k1:{KEY_1}", "k1")
    old = factory({"sub": "1"})
    assert jwt.get_unverified_header(old)["kid"] == "k1"

    use(monkeypatch, f"k1:{KEY_1},k2:{KEY_2}", "k2")
    new = factory({"sub": "1"})
    assert jwt.get_unverified_header(new)["kid"] == "k2"
    for token in (legacy, old, new):
        assert decode_token(token)["sub"] == "1"
        assert decode_token_allow_expired(token)["sub"] == "1"

    use(monkeypatch, f"k2:{KEY_2}", "k2")
    for decode in (decode_token, decode_token_allow_expired):
        with pytest.raises(jwt.InvalidTokenError):
            decode(old)
    assert decode_token(legacy)["sub"] == "1"

    use(monkeypatch, f"k2:{KEY_2}", "k2", legacy=False)
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(legacy)


def test_unknown_kid_never_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    use(monkeypatch, f"k1:{KEY_1}", "k1")
    forged = jwt.encode({"sub": "1"}, settings.SECRET_KEY, "HS256", headers={"kid": "nope"})
    wrong = jwt.encode({"sub": "1"}, KEY_2, "HS256", headers={"kid": "k1"})
    for token in (forged, wrong):
        with pytest.raises(jwt.InvalidTokenError):
            decode_token(token)


@pytest.mark.parametrize("values", [
    {"JWT_SIGNING_KEYS": f"k1:{KEY_1}", "JWT_ACTIVE_KID": "k2"},
    {"JWT_SIGNING_KEYS": f"k1:{KEY_1}"},
    {"JWT_SIGNING_KEYS": "k1:short", "JWT_ACTIVE_KID": "k1"},
    {"JWT_SIGNING_KEYS": f"k1:{KEY_1},k1:{KEY_2}", "JWT_ACTIVE_KID": "k1"},
    {"JWT_ACTIVE_KID": "k1"},
    {"JWT_ACCEPT_LEGACY_TOKENS": False},
])
def test_invalid_keyring_fails_startup_without_echoing_keys(values: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as error:
        Settings(**values)
    assert KEY_1 not in str(error.value)


# ── S12 ──


async def test_signal_wakes_immediately_and_buffers_early_notifications() -> None:
    async with session_signal("s") as signal:
        await notify_session_changed("s")
        assert await signal.wait() is True
        waiter = asyncio.create_task(signal.wait())
        await asyncio.sleep(0)
        started = monotonic()
        await notify_session_changed("s")
        assert await waiter is True
        assert monotonic() - started < 0.1


async def test_signal_falls_back_to_interval_and_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SESSION_STATUS_POLL_INTERVAL_SECONDS", 0.1)
    async with session_signal("s") as signal:
        assert await signal.wait() is False
        monkeypatch.setattr(settings, "SESSION_STATUS_POLL_INTERVAL_SECONDS", 30.0)
        assert await asyncio.wait_for(signal.wait(deadline=0.1), 1) is False


async def test_broker_outage_degrades_to_one_second_polling() -> None:
    broker = SimpleNamespace(subscribe=AsyncMock(side_effect=ConnectionError), publish=AsyncMock())
    async with session_signal("s", broker) as signal:  # type: ignore[arg-type]
        assert await asyncio.wait_for(signal.wait(), 2) is False


async def test_publish_failure_does_not_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        session_events.session_observation_broker, "publish", AsyncMock(side_effect=ConnectionError)
    )
    await notify_session_changed("s")


async def test_watch_polls_rarely_and_reacts_to_termination(monkeypatch: pytest.MonkeyPatch) -> None:
    state = SimpleNamespace(closed_at=None, status="active", failure_reason="")
    checks = 0

    async def valid(*_: Any) -> Any:
        nonlocal checks
        checks += 1
        return state

    monkeypatch.setattr(terminal, "valid", valid)
    ws = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace()),
        state=SimpleNamespace(),
        send_json=AsyncMock(),
        close=AsyncMock(),
    )
    token = SimpleNamespace(session_id="w", connector_id="gateway-x")
    clock = SessionClock(3600, (datetime.now(UTC) + timedelta(hours=1)).isoformat())
    task = asyncio.create_task(
        terminal.watch(ws, token, AsyncMock(), clock, None, AsyncMock())  # type: ignore[arg-type]
    )
    await asyncio.sleep(2.2)
    # 旧实现 1 秒一查，这里会是 2 次以上。
    assert checks == 1

    state.closed_at, state.failure_reason = datetime.now(UTC), "ADMIN_TERMINATED"
    started = monotonic()
    await notify_session_changed("w")
    await asyncio.wait_for(task, 1)
    assert monotonic() - started < 0.1
    assert checks == 2
    ws.close.assert_awaited_once_with(code=4410)


def test_clock_deadline_follows_idle_warning_and_grant() -> None:
    clock = SessionClock(600, None)
    assert 479 < clock.seconds_until_event() <= 480
    clock.warned = True
    assert 599 < clock.seconds_until_event() <= 600
    clock.grant_expires_at = (datetime.now(UTC) + timedelta(seconds=5)).isoformat()
    assert clock.seconds_until_event() <= 5
