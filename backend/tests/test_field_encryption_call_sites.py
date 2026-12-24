"""C-4 回归：字段密文解密失败时各调用点 fail-closed。

覆盖 TOTP、RADIUS 回落、OIDC/OAuth2 登录、邮件/短信 MFA 网关与通知渠道投递：
解密失败一律按失败处理，不回显密文/异常原文，也不把密文当秘密继续认证或外呼。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
from collections.abc import AsyncGenerator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote

import httpx
import pyotp
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import auth as auth_api
from app.api import oidc as oidc_api
from app.core.config import settings
from app.core.database import Base, get_db, get_read_db
from app.core.deps import get_redis
from app.core.field_encryption import decrypt_field, encrypt_field
from app.core.security import hash_password
from app.main import app
from app.models.oauth2 import OAuth2Provider
from app.models.oidc import OidcProvider
from app.models.radius import RadiusProvider
from app.models.user import User
from app.models.webhook import NotificationDelivery, NotificationRule, WebhookEndpoint
from app.services.auth import AuthService
from app.services.email_mfa import HttpsEmailGatewaySender
from app.services.notification_channels import (
    CHANNEL_CREDENTIAL_UNDECRYPTABLE,
    ChannelNotificationSender,
    ChannelValidationError,
    reconstruct_delivery_url,
)
from app.services.notification_delivery_worker import NotificationDeliveryWorker
from app.services.oauth2 import OAUTH2_CLIENT_SECRET_UNDECRYPTABLE, OAuth2ProviderService
from app.services.oidc import OIDC_CLIENT_SECRET_UNDECRYPTABLE, OidcService
from app.services.sms_mfa import HttpsSmsGatewaySender
from tests.memory_redis import MemoryRedis
from tests.test_auth_api_and_service import FakeDB, ScalarResult

BROKEN = "v1:dev:bm90LWEtY2lwaGVy"
PLAINTEXT = "client-secret-value"


def _tampered(ciphertext: str) -> str:
    head, key_id, payload = ciphertext.split(":")
    raw = bytearray(base64.urlsafe_b64decode(payload))
    raw[-1] ^= 0x01
    return f"{head}:{key_id}:{base64.urlsafe_b64encode(bytes(raw)).decode()}"


def _legacy(plaintext: str) -> str:
    key = hashlib.sha256(settings.SECRET_KEY.encode()).digest()
    nonce = os.urandom(12)
    return base64.urlsafe_b64encode(
        nonce + AESGCM(key).encrypt(nonce, plaintext.encode(), None)
    ).decode()


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def _install_db(factory: async_sessionmaker[AsyncSession]) -> None:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db


# ── TOTP ──


async def test_totp_verify_fails_closed_on_broken_ciphertext(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as db:
        db.add(
            User(
                id=1,
                username="alice",
                password_hash="h",
                tenant_id="default",
                totp_enabled=True,
                totp_secret=BROKEN,
            )
        )
        await db.commit()
    async with session_factory() as db:
        assert await AuthService.verify_totp(db, 1, "123456") is False
        with pytest.raises(ValueError, match="TOTP 验证码错误") as excinfo:
            await AuthService.enable_totp(db, 1, "123456")
    assert BROKEN not in str(excinfo.value)


async def test_totp_verify_fails_closed_when_legacy_disabled(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    async with session_factory() as db:
        db.add(
            User(
                id=1,
                username="alice",
                password_hash="h",
                tenant_id="default",
                totp_enabled=True,
                totp_secret=_legacy("JBSWY3DPEHPK3PXP"),
            )
        )
        await db.commit()
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_LEGACY_ENABLED", False)
    async with session_factory() as db:
        assert await AuthService.verify_totp(db, 1, "123456") is False


async def test_totp_round_trip_still_works(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    secret = pyotp.random_base32()
    async with session_factory() as db:
        db.add(
            User(
                id=1,
                username="alice",
                password_hash="h",
                tenant_id="default",
                totp_secret=encrypt_field(secret),
            )
        )
        await db.commit()
    async with session_factory() as db:
        assert await AuthService.verify_totp(db, 1, pyotp.TOTP(secret).now()) is True


# ── RADIUS 回落 ──


class RecordingRadius:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def authenticate(self, **kwargs: Any) -> bool:
        self.calls.append(kwargs)
        return True


async def test_radius_login_fails_closed_without_calling_server(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_db(session_factory)
    async with session_factory() as db:
        db.add(
            User(
                id=1,
                username="alice",
                password_hash=hash_password("local-password"),
                tenant_id="tenant-a",
                is_active=True,
            )
        )
        db.add(
            RadiusProvider(
                id="radius-1",
                tenant_id="tenant-a",
                enabled=True,
                host="radius.example.test",
                secret_encrypted=_tampered(encrypt_field("radius-secret")),
            )
        )
        await db.commit()
    fake = RecordingRadius()
    monkeypatch.setattr(auth_api, "radius_authenticator", fake)
    app.dependency_overrides[get_redis] = lambda: MemoryRedis()
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": "radius-password"}
        )
    assert response.status_code == 401
    assert response.json()["detail"] == "用户名或密码错误"
    assert fake.calls == []
    assert "radius-secret" not in response.text


# ── OIDC / OAuth2 ──


def _recording_transport(calls: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if url.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "authorization_endpoint": "https://idp.example.test/authorize",
                    "token_endpoint": "https://idp.example.test/token",
                    "userinfo_endpoint": "https://idp.example.test/userinfo",
                },
            )
        return httpx.Response(200, json={"access_token": "at", "id_token": "x.y.z"})

    return httpx.MockTransport(handler)


def test_oidc_callback_fails_closed_before_token_exchange(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OidcProvider(
        id="oidc-1",
        tenant_id="default",
        enabled=True,
        display_name="IdP",
        issuer_url="https://idp.example.test",
        client_id="client-1",
        client_secret_encrypted=_tampered(encrypt_field(PLAINTEXT)),
    )
    app.dependency_overrides[get_db] = lambda: FakeDB(ScalarResult(provider))
    app.dependency_overrides[get_read_db] = lambda: FakeDB(ScalarResult(provider))
    redis = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: redis
    calls: list[str] = []
    monkeypatch.setattr(
        oidc_api, "oidc_service", OidcService(transport=_recording_transport(calls))
    )
    redis.values["oidc:state:st1"] = json.dumps(
        {
            "tenant_id": "default",
            "provider_id": "oidc-1",
            "code_verifier": "verifier",
            "nonce": "n",
            "next": "/assets",
            "callback_url": "http://testserver/api/v1/auth/oidc/callback",
        }
    )
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/auth/oidc/callback",
            params={"code": "c1", "state": "st1"},
            follow_redirects=False,
        )
    assert response.status_code == 302
    assert "error=" in response.headers["location"]
    assert not any(url.endswith("/token") for url in calls)
    assert PLAINTEXT not in response.text
    assert BROKEN not in response.text


def test_oidc_exchange_code_raises_stable_code() -> None:
    provider = OidcProvider(
        id="oidc-1",
        tenant_id="default",
        enabled=True,
        issuer_url="https://idp.example.test",
        client_id="client-1",
        client_secret_encrypted=BROKEN,
    )
    service = OidcService(transport=_recording_transport([]))
    with pytest.raises(ValueError, match=OIDC_CLIENT_SECRET_UNDECRYPTABLE) as excinfo:
        asyncio.run(
            service.exchange_code(
                provider=provider, code="c", code_verifier="v", callback_url="http://cb"
            )
        )
    assert BROKEN not in str(excinfo.value)


def test_oauth2_to_config_raises_stable_code() -> None:
    provider = OAuth2Provider(
        id="oauth2-1",
        tenant_id="default",
        enabled=True,
        display_name="OAuth2",
        authorization_endpoint="https://idp.example.test/authorize",
        token_endpoint="https://idp.example.test/token",
        userinfo_endpoint="https://idp.example.test/userinfo",
        client_id="client-1",
        client_secret_encrypted=_tampered(encrypt_field(PLAINTEXT)),
    )
    with pytest.raises(ValueError, match=OAUTH2_CLIENT_SECRET_UNDECRYPTABLE) as excinfo:
        OAuth2ProviderService.to_config(provider)
    assert PLAINTEXT not in str(excinfo.value)


def test_oauth2_start_fails_closed_on_broken_secret() -> None:
    provider = OAuth2Provider(
        id="oauth2-1",
        tenant_id="default",
        enabled=True,
        display_name="OAuth2",
        authorization_endpoint="https://idp.example.test/authorize",
        token_endpoint="https://idp.example.test/token",
        userinfo_endpoint="https://idp.example.test/userinfo",
        client_id="client-1",
        client_secret_encrypted=BROKEN,
    )
    db = FakeDB(ScalarResult(provider))
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_read_db] = lambda: db
    app.dependency_overrides[get_redis] = lambda: MemoryRedis()
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/auth/oauth2/start?tenant_id=default", follow_redirects=False
        )
    assert response.status_code == 302
    assert "error=" in response.headers["location"]
    assert "无法登录" in unquote(response.headers["location"])
    assert BROKEN not in response.text


# ── 邮件 / 短信 MFA 网关 ──


def _gateway_endpoint(channel_type: str, credential: str) -> WebhookEndpoint:
    return WebhookEndpoint(
        id=1,
        tenant_id="default",
        name=f"{channel_type}-gateway",
        url="https://gateway.example.test/send",
        channel_type=channel_type,
        credential_encrypted=credential,
        status="active",
    )


@pytest.mark.parametrize(
    ("sender_cls", "channel_type", "stable_code", "recipient"),
    [
        (
            HttpsEmailGatewaySender,
            "email",
            "EMAIL_MFA_CHANNEL_UNAVAILABLE",
            {"email": "alice@example.test"},
        ),
        (
            HttpsSmsGatewaySender,
            "sms",
            "SMS_MFA_CHANNEL_UNAVAILABLE",
            {"phone": "+8613800000000"},
        ),
    ],
)
async def test_mfa_gateway_fails_closed_without_http_call(
    sender_cls: Any, channel_type: str, stable_code: str, recipient: dict[str, str]
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    sender = sender_cls(client=client)
    db = FakeDB(ScalarResult(_gateway_endpoint(channel_type, BROKEN)))
    with pytest.raises(ValueError, match=stable_code) as excinfo:
        await sender.send_code(db=db, tenant_id="default", code="123456", **recipient)
    await client.aclose()
    assert calls == []
    assert BROKEN not in str(excinfo.value)
    assert "123456" not in str(excinfo.value)


# ── 通知渠道投递 ──


def test_reconstruct_delivery_url_fails_closed() -> None:
    endpoint = _gateway_endpoint("dingtalk", BROKEN)
    endpoint.url = "https://oapi.dingtalk.com/robot/send"
    with pytest.raises(ChannelValidationError) as excinfo:
        reconstruct_delivery_url(endpoint)
    assert excinfo.value.code == CHANNEL_CREDENTIAL_UNDECRYPTABLE
    assert BROKEN not in str(excinfo.value)


async def test_notification_delivery_records_stable_code_and_dead_letters(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime(2026, 7, 4, 5, 40, tzinfo=UTC)
    async with session_factory() as session:
        endpoint = WebhookEndpoint(
            tenant_id="tenant-a",
            name="im",
            url="https://oapi.dingtalk.com/robot/send",
            channel_type="dingtalk",
            credential_encrypted=BROKEN,
            event_types_json=json.dumps(["audit.event.created"]),
            status="active",
        )
        session.add(endpoint)
        await session.flush()
        rule = NotificationRule(
            tenant_id="tenant-a",
            name="rule",
            event_types_json=json.dumps(["audit.event.created"]),
            webhook_endpoint_id=endpoint.id,
            status="active",
        )
        session.add(rule)
        await session.flush()
        delivery = NotificationDelivery(
            tenant_id="tenant-a",
            notification_rule_id=rule.id,
            webhook_endpoint_id=endpoint.id,
            event_type="audit.event.created",
            payload_json=json.dumps({"audit_event_id": "evt-1"}),
            status="pending",
            attempts=2,
            next_attempt_at=now - timedelta(seconds=1),
        )
        session.add(delivery)
        await session.commit()
        delivery_id = delivery.id

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    worker = NotificationDeliveryWorker(
        session_factory=session_factory,
        sender=ChannelNotificationSender(http_client=client),
        max_attempts=3,
    )
    result = await worker.run_due_once(now=now)
    await client.aclose()
    async with session_factory() as session:
        stored = await session.get(NotificationDelivery, delivery_id)
    assert calls == []
    assert result.dead_lettered == 1
    assert stored is not None
    assert stored.status == "dead_letter"
    assert stored.last_error == CHANNEL_CREDENTIAL_UNDECRYPTABLE
    assert BROKEN not in (stored.last_error or "")


async def test_legacy_credential_still_delivers(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """过渡期 legacy 密文仍可解密投递，不因升级中断既有渠道。"""

    endpoint = _gateway_endpoint("dingtalk", _legacy("dingtalk-token"))
    endpoint.url = "https://oapi.dingtalk.com/robot/send"
    url = reconstruct_delivery_url(endpoint)
    assert "access_token=dingtalk-token" in url
    assert decrypt_field(endpoint.credential_encrypted or "") == "dingtalk-token"
