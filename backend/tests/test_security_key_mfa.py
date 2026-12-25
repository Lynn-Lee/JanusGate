"""#t76-B 安全密钥：软件认证器覆盖登记、登录第二步、否定用例和回落。"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pyotp
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api import auth as auth_api
from app.api import security_keys as security_keys_api
from app.core.config import settings
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user, get_redis, keep_record_ttl_seconds
from app.core.security import create_mfa_token, encrypt_field, hash_password
from app.main import app
from app.models.audit import AuditEventModel
from app.models.security_key import SecurityKeyCredential
from app.models.user import User
from app.rbac.permissions import expand_legacy_admin_permissions
from app.services.auth import AuthService
from app.services.passkey_auth import b64url_encode
from tests.test_auth_api_and_service import FakeDB, async_value
from tests.test_auth_api_and_service import user as fake_user

PASSWORD = "Correct-1!"
ORIGIN = "http://localhost:5173"
RP_ID = "localhost"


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
    def __init__(self) -> None:
        self.calls = 0
        self.codes: list[str] = []

    async def send_code(self, **kwargs: object) -> None:
        self.calls += 1
        code = kwargs.get("code")
        if isinstance(code, str):
            self.codes.append(code)


def _auth_data(sign_count: int, *, up: bool = True, rp_id: str = RP_ID) -> bytes:
    flags = 0x01 if up else 0x00
    return hashlib.sha256(rp_id.encode()).digest() + bytes([flags]) + sign_count.to_bytes(4, "big")


def _client_data(kind: str, challenge: str, origin: str = ORIGIN) -> bytes:
    return json.dumps(
        {"type": kind, "challenge": challenge, "origin": origin},
        separators=(",", ":"),
    ).encode()


def _sign(private_key: ec.EllipticCurvePrivateKey, authenticator_data: bytes, client_data: bytes) -> bytes:
    message = authenticator_data + hashlib.sha256(client_data).digest()
    return private_key.sign(message, ec.ECDSA(hashes.SHA256()))


def _key_material() -> tuple[ec.EllipticCurvePrivateKey, bytes, bytes]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_key, public_key, hashlib.sha256(public_key).digest()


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
def redis() -> MemoryRedis:
    return MemoryRedis()


@pytest.fixture
def actor() -> dict[str, Any]:
    return {"id": 1, "username": "alice", "tenant_id": "tenant-a", "permissions": ["assets:read"]}


@pytest.fixture
def api(factory: async_sessionmaker[AsyncSession], redis: MemoryRedis, actor: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> TestClient:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    async def allow(*_args: object, **_kwargs: object) -> None:
        return None

    async def tokens(db: object, account: User, *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        del db
        payload: dict[str, Any] = {
            "sub": str(account.id),
            "username": account.username,
            "tenant_id": account.tenant_id,
            "permissions": ["assets:read"],
        }
        if extra:
            payload.update(extra)
        return payload

    @asynccontextmanager
    async def open_login_redis() -> AsyncIterator[MemoryRedis]:
        yield redis

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    app.dependency_overrides[get_redis] = lambda: redis
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_PER_MINUTE", 10_000)
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_IP_PER_MINUTE", 10_000)
    monkeypatch.setattr(auth_api, "_login_redis", open_login_redis)
    app.dependency_overrides[current_user] = lambda: actor
    monkeypatch.setattr(auth_api, "_enforce_login_acl", allow)
    monkeypatch.setattr(security_keys_api, "_enforce_login_acl", allow)
    monkeypatch.setattr(auth_api, "_token_data_for_user", tokens)
    sms = OkSender()
    email = OkSender()
    monkeypatch.setattr(auth_api, "sms_mfa_sender", sms)
    monkeypatch.setattr(auth_api, "email_mfa_sender", email)
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        client.sms = sms  # type: ignore[attr-defined]
        client.email = email  # type: ignore[attr-defined]
        yield client
    app.dependency_overrides.clear()


async def _add_user(factory: async_sessionmaker[AsyncSession], **overrides: Any) -> int:
    async with factory() as session:
        account = User(
            username=overrides.get("username", "alice"),
            display_name=overrides.get("display_name", "Alice"),
            email=overrides.get("email", "alice@example.test"),
            phone=overrides.get("phone", "13800000000"),
            tenant_id=overrides.get("tenant_id", "tenant-a"),
            password_hash=hash_password(PASSWORD),
            is_active=True,
            totp_enabled=bool(overrides.get("totp_enabled", False)),
            totp_secret=overrides.get("totp_secret"),
            sms_mfa_enabled=bool(overrides.get("sms_mfa_enabled", False)),
            email_mfa_enabled=bool(overrides.get("email_mfa_enabled", False)),
            security_key_mfa_enabled=bool(overrides.get("security_key_mfa_enabled", False)),
        )
        session.add(account)
        await session.commit()
        await session.refresh(account)
        return int(account.id)


async def _store_security_key(factory: async_sessionmaker[AsyncSession], user_id: int) -> None:
    """直接写入一把密钥并打开标志，不消耗登录时已经发出的短信或邮件验证码。"""

    async with factory() as session:
        account = await session.get(User, user_id)
        assert account is not None
        session.add(
            SecurityKeyCredential(
                user_id=user_id,
                tenant_id=str(account.tenant_id or "default"),
                credential_id=hashlib.sha256(f"key-{user_id}".encode()).digest(),
                public_key_spki=b"spki",
                sign_count=0,
                name="已登记",
                created_at=datetime.now(UTC),
            )
        )
        account.security_key_mfa_enabled = True
        await session.commit()


async def _patch_user(factory: async_sessionmaker[AsyncSession], user_id: int, **fields: Any) -> None:
    async with factory() as session:
        account = await session.get(User, user_id)
        assert account is not None
        for key, value in fields.items():
            setattr(account, key, value)
        await session.commit()


def _bind(actor: dict[str, Any], user_id: int, username: str = "alice", *, admin: bool = False) -> None:
    actor["id"] = user_id
    actor["username"] = username
    actor["permissions"] = (
        list(expand_legacy_admin_permissions(["admin"])) if admin else ["assets:read"]
    )


def _issued_token(
    user_id: int,
    *,
    kind: str,
    iat: int,
    username: str = "alice",
    sid: str | None = None,
) -> str:
    payload = {
        "sub": str(user_id),
        "username": username,
        "tenant_id": "tenant-a",
        "permissions": ["assets:read"],
        "type": kind,
        "iat": iat,
        "exp": iat + 3600,
        "jti": uuid.uuid4().hex,
    }
    if sid is not None:
        payload["sid"] = sid
    encoded = jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return encoded if isinstance(encoded, str) else encoded.decode()


def _register(
    client: TestClient,
    *,
    private_key: ec.EllipticCurvePrivateKey,
    public_key: bytes,
    credential_id: bytes,
    name: str,
    step_up_token: str | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    if step_up_token is None:
        options_step = client.post("/api/v1/auth/security-keys/step-up/options", json={"purpose": "register"})
        assert options_step.status_code == 200, options_step.text
        assert options_step.json()["method"] == "none"
        issued = client.post("/api/v1/auth/security-keys/step-up", json={"purpose": "register"})
        assert issued.status_code == 200, issued.text
        step_up_token = issued.json()["step_up_token"]
    options = client.post(
        "/api/v1/auth/security-keys/register/options",
        json={"step_up_token": step_up_token},
    )
    assert options.status_code == 200, options.text
    body = options.json()
    authenticator_data = _auth_data(0)
    client_data = _client_data("webauthn.create", body["challenge"])
    created = client.post(
        "/api/v1/auth/security-keys/register",
        json={
            "step_up_token": step_up_token,
            "name": name,
            "challenge_id": body["challenge_id"],
            "credential_id": b64url_encode(credential_id),
            "client_data_json": b64url_encode(client_data),
            "authenticator_data": b64url_encode(authenticator_data),
            "public_key_spki": b64url_encode(public_key),
        },
        headers=headers,
    )
    return created, body, step_up_token


def _assert_login(
    client: TestClient,
    *,
    private_key: ec.EllipticCurvePrivateKey,
    credential_id: bytes,
    two_fa_token: str,
    sign_count: int = 1,
    challenge: str | None = None,
    origin: str = ORIGIN,
    rp_id: str = RP_ID,
    up: bool = True,
    signature: bytes | None = None,
    credential: bytes | None = None,
    reuse_options: dict[str, Any] | None = None,
) -> Any:
    if reuse_options is None:
        options = client.post("/api/v1/auth/security-keys/login/options", json={"two_fa_token": two_fa_token})
        assert options.status_code == 200, options.text
        body = options.json()
    else:
        body = reuse_options
    authenticator_data = _auth_data(sign_count, up=up, rp_id=rp_id)
    client_data = _client_data("webauthn.get", challenge or body["challenge"], origin)
    signed = signature if signature is not None else _sign(private_key, authenticator_data, client_data)
    return client.post(
        "/api/v1/auth/security-keys/login",
        json={
            "two_fa_token": two_fa_token,
            "challenge_id": body["challenge_id"],
            "credential_id": b64url_encode(credential if credential is not None else credential_id),
            "client_data_json": b64url_encode(client_data),
            "authenticator_data": b64url_encode(authenticator_data),
            "signature": b64url_encode(signed),
        },
    ), body


@pytest.mark.asyncio
async def test_register_and_login_issues_session_without_key_material(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
) -> None:
    user_id = await _add_user(factory)
    _bind(actor, user_id)
    private_key, public_key, credential_id = _key_material()
    created, options, _token = _register(
        api, private_key=private_key, public_key=public_key, credential_id=credential_id, name="办公室"
    )
    assert created.status_code == 201, created.text
    assert created.json()["name"] == "办公室"
    assert "public_key" not in created.json()
    assert b64url_encode(public_key) not in created.text
    assert options["authenticator_attachment"] == "cross-platform"
    assert options["resident_key"] == "discouraged"
    assert options["user_verification"] == "discouraged"
    assert options["exclude_credentials"] == []

    listed = api.get("/api/v1/auth/security-keys/")
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert b64url_encode(public_key) not in listed.text
    assert b64url_encode(credential_id) not in listed.text

    login = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
    assert login.status_code == 200, login.text
    assert login.json()["requires_2fa"] is True
    assert login.json()["mfa_method"] == "security_key"
    assert login.json()["access_token"] == ""
    finished, _body = _assert_login(
        api,
        private_key=private_key,
        credential_id=credential_id,
        two_fa_token=login.json()["two_fa_token"],
        sign_count=2,
    )
    assert finished.status_code == 200, finished.text
    assert finished.json()["access_token"]
    assert finished.json()["requires_2fa"] is False
    assert b64url_encode(public_key) not in finished.text


@pytest.mark.asyncio
async def test_login_rejects_negative_assertions(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
) -> None:
    user_id = await _add_user(factory)
    _bind(actor, user_id)
    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api, private_key=private_key, public_key=public_key, credential_id=credential_id, name="主键"
    )
    assert created.status_code == 201

    other_private, _other_public, other_id = _key_material()
    cases = [
        {"challenge": "wrong-challenge-value"},
        {"origin": "https://evil.example"},
        {"rp_id": "evil.example"},
        {"up": False},
        {"signature": b"not-a-signature-not-a-signature-not-a-signature-1234"},
        {"credential": other_id},
    ]
    for case in cases:
        login = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
        finished, _body = _assert_login(
            api,
            private_key=other_private if "credential" in case else private_key,
            credential_id=credential_id,
            two_fa_token=login.json()["two_fa_token"],
            sign_count=3,
            **case,
        )
        assert finished.status_code == 401, case
        assert finished.json()["detail"] == "无法登录"
        assert b64url_encode(public_key) not in finished.text

    login = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
    token = login.json()["two_fa_token"]
    first, body = _assert_login(
        api, private_key=private_key, credential_id=credential_id, two_fa_token=token, sign_count=4
    )
    assert first.status_code == 200, first.text
    options = api.post("/api/v1/auth/security-keys/login/options", json={"two_fa_token": token})
    assert options.status_code == 401
    replay, _ignored = _assert_login(
        api,
        private_key=private_key,
        credential_id=credential_id,
        two_fa_token=token,
        sign_count=4,
        reuse_options=body,
    )
    assert replay.status_code == 401
    assert replay.json()["detail"] == "无法登录"

    again = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
    regressed, _body = _assert_login(
        api,
        private_key=private_key,
        credential_id=credential_id,
        two_fa_token=again.json()["two_fa_token"],
        sign_count=4,
    )
    assert regressed.status_code == 401
    assert regressed.json()["detail"] == "无法登录"


@pytest.mark.asyncio
async def test_deleted_key_cannot_login_and_priority_falls_back(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
) -> None:
    secret = pyotp.random_base32()
    user_id = await _add_user(
        factory,
        totp_enabled=True,
        totp_secret=encrypt_field(secret),
        sms_mfa_enabled=True,
        email_mfa_enabled=True,
        email="alice@example.test",
    )
    _bind(actor, user_id)
    code = pyotp.TOTP(secret).now()
    failed = api.post("/api/v1/auth/security-keys/step-up", json={"purpose": "register", "code": "000000"})
    assert failed.status_code == 400
    assert failed.json()["detail"] == "验证失败"
    issued = api.post("/api/v1/auth/security-keys/step-up", json={"purpose": "register", "code": code})
    assert issued.status_code == 200, issued.text
    private_key, public_key, credential_id = _key_material()
    created, first_options, _token = _register(
        api,
        private_key=private_key,
        public_key=public_key,
        credential_id=credential_id,
        name="主键",
        step_up_token=issued.json()["step_up_token"],
    )
    assert created.status_code == 201, created.text

    step_options = api.post("/api/v1/auth/security-keys/step-up/options", json={"purpose": "register"})
    assert step_options.json()["method"] == "security_key"
    assert credential_id and b64url_encode(credential_id) in {
        item["id"] for item in step_options.json()["allow_credentials"]
    }
    assert "public_key" not in step_options.text
    authenticator_data = _auth_data(5)
    client_data = _client_data("webauthn.get", step_options.json()["challenge"])
    signature = _sign(private_key, authenticator_data, client_data)
    stepped = api.post(
        "/api/v1/auth/security-keys/step-up",
        json={
            "purpose": "register",
            "challenge_id": step_options.json()["challenge_id"],
            "credential_id": b64url_encode(credential_id),
            "client_data_json": b64url_encode(client_data),
            "authenticator_data": b64url_encode(authenticator_data),
            "signature": b64url_encode(signature),
        },
    )
    assert stepped.status_code == 200, stepped.text
    second_private, second_public, second_id = _key_material()
    second, second_options, _second_token = _register(
        api,
        private_key=second_private,
        public_key=second_public,
        credential_id=second_id,
        name="备用",
        step_up_token=stepped.json()["step_up_token"],
    )
    assert second.status_code == 201, second.text
    assert any(item["id"] == b64url_encode(credential_id) for item in second_options["exclude_credentials"])

    fresh_step = api.post("/api/v1/auth/security-keys/step-up/options", json={"purpose": "register"})
    fresh_data = _auth_data(6)
    fresh_client = _client_data("webauthn.get", fresh_step.json()["challenge"])
    fresh_sig = _sign(private_key, fresh_data, fresh_client)
    fresh_token = api.post(
        "/api/v1/auth/security-keys/step-up",
        json={
            "purpose": "register",
            "challenge_id": fresh_step.json()["challenge_id"],
            "credential_id": b64url_encode(credential_id),
            "client_data_json": b64url_encode(fresh_client),
            "authenticator_data": b64url_encode(fresh_data),
            "signature": b64url_encode(fresh_sig),
        },
    )
    assert fresh_token.status_code == 200, fresh_token.text
    duplicated, _options, _token = _register(
        api,
        private_key=private_key,
        public_key=public_key,
        credential_id=credential_id,
        name="重复",
        step_up_token=fresh_token.json()["step_up_token"],
    )
    assert duplicated.status_code == 409
    assert duplicated.json()["detail"] == "这把安全密钥已登记"

    login = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
    assert login.json()["mfa_method"] == "security_key"
    assert api.sms.calls == 0  # type: ignore[attr-defined]
    bypass = api.post(
        "/api/v1/auth/login/2fa",
        json={"two_fa_token": login.json()["two_fa_token"], "totp_code": pyotp.TOTP(secret).now()},
    )
    assert bypass.status_code == 401
    assert bypass.json()["detail"] == "无法登录"

    deleted_login = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
    removed = _assert_login(
        api,
        private_key=second_private,
        credential_id=second_id,
        two_fa_token=deleted_login.json()["two_fa_token"],
        sign_count=1,
    )[0]
    assert removed.status_code == 200
    delete_step = api.post("/api/v1/auth/security-keys/step-up/options", json={"purpose": "delete"})
    delete_data = _auth_data(7)
    delete_client = _client_data("webauthn.get", delete_step.json()["challenge"])
    delete_sig = _sign(private_key, delete_data, delete_client)
    delete_token = api.post(
        "/api/v1/auth/security-keys/step-up",
        json={
            "purpose": "delete",
            "challenge_id": delete_step.json()["challenge_id"],
            "credential_id": b64url_encode(credential_id),
            "client_data_json": b64url_encode(delete_client),
            "authenticator_data": b64url_encode(delete_data),
            "signature": b64url_encode(delete_sig),
        },
    )
    assert delete_token.status_code == 200, delete_token.text
    deleted = api.post(
        f"/api/v1/auth/security-keys/{second.json()['id']}/delete",
        json={"step_up_token": delete_token.json()["step_up_token"]},
    )
    assert deleted.status_code == 204, deleted.text
    after_delete = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
    stale, _body = _assert_login(
        api,
        private_key=second_private,
        credential_id=second_id,
        two_fa_token=after_delete.json()["two_fa_token"],
        sign_count=2,
    )
    assert after_delete.json()["mfa_method"] == "security_key"
    assert stale.status_code == 401
    assert stale.json()["detail"] == "无法登录"

    # 删掉最后一把后回落 TOTP，再回落短信、邮件，最后不再要求二次验证。
    last_step = api.post("/api/v1/auth/security-keys/step-up/options", json={"purpose": "delete"})
    last_data = _auth_data(8)
    last_client = _client_data("webauthn.get", last_step.json()["challenge"])
    last_sig = _sign(private_key, last_data, last_client)
    last_token = api.post(
        "/api/v1/auth/security-keys/step-up",
        json={
            "purpose": "delete",
            "challenge_id": last_step.json()["challenge_id"],
            "credential_id": b64url_encode(credential_id),
            "client_data_json": b64url_encode(last_client),
            "authenticator_data": b64url_encode(last_data),
            "signature": b64url_encode(last_sig),
        },
    )
    listed = api.get("/api/v1/auth/security-keys/")
    remaining_id = next(item["id"] for item in listed.json()["items"] if item["name"] == "主键")
    removed_last = api.post(
        f"/api/v1/auth/security-keys/{remaining_id}/delete",
        json={"step_up_token": last_token.json()["step_up_token"]},
    )
    assert removed_last.status_code == 204, removed_last.text
    totp_login = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
    assert totp_login.json()["mfa_method"] == "totp"
    assert api.sms.calls == 0  # type: ignore[attr-defined]

    await _patch_user(factory, user_id, totp_enabled=False)
    sms_login = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
    assert sms_login.status_code == 200, sms_login.text
    assert sms_login.json()["mfa_method"] == "sms"
    assert api.sms.calls == 1  # type: ignore[attr-defined]

    await _patch_user(factory, user_id, sms_mfa_enabled=False)
    email_login = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
    assert email_login.json()["mfa_method"] == "email"
    assert api.email.calls == 1  # type: ignore[attr-defined]

    await _patch_user(factory, user_id, email_mfa_enabled=False)
    plain = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
    assert plain.json()["requires_2fa"] is False
    assert plain.json()["access_token"]


@pytest.mark.asyncio
def _assert_stale_ticket_rejected(api: TestClient, ticket: str, code: str) -> None:
    rejected = api.post(
        "/api/v1/auth/login/2fa",
        json={"two_fa_token": ticket, "totp_code": code},
    )
    assert rejected.status_code == 401
    assert rejected.json()["detail"] == "无法登录"
    assert rejected.json().get("access_token") in {None, ""}


@pytest.mark.asyncio
async def test_login_2fa_rejects_totp_ticket_issued_before_security_key_registration(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
) -> None:
    secret = pyotp.random_base32()
    user_id = await _add_user(factory, totp_enabled=True, totp_secret=encrypt_field(secret))
    _bind(actor, user_id)
    login = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
    assert login.status_code == 200, login.text
    assert login.json()["mfa_method"] == "totp"
    ticket = login.json()["two_fa_token"]
    code = pyotp.TOTP(secret).now()
    issued = api.post("/api/v1/auth/security-keys/step-up", json={"purpose": "register", "code": code})
    assert issued.status_code == 200, issued.text
    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api,
        private_key=private_key,
        public_key=public_key,
        credential_id=credential_id,
        name="后登记",
        step_up_token=issued.json()["step_up_token"],
    )
    assert created.status_code == 201, created.text
    _assert_stale_ticket_rejected(api, ticket, code)
    forged = create_mfa_token({"sub": str(user_id), "username": "alice", "mfa_method": "totp"})
    _assert_stale_ticket_rejected(api, forged, code)


@pytest.mark.asyncio
async def test_login_2fa_rejects_sms_ticket_issued_before_security_key_registration(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
) -> None:
    user_id = await _add_user(factory, sms_mfa_enabled=True, phone="13800000000")
    _bind(actor, user_id)
    login = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
    assert login.status_code == 200, login.text
    assert login.json()["mfa_method"] == "sms"
    await _store_security_key(factory, user_id)
    _assert_stale_ticket_rejected(api, login.json()["two_fa_token"], api.sms.codes[-1])  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_login_2fa_rejects_email_ticket_issued_before_security_key_registration(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
) -> None:
    user_id = await _add_user(factory, email_mfa_enabled=True, email="alice@example.test")
    _bind(actor, user_id)
    login = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
    assert login.status_code == 200, login.text
    assert login.json()["mfa_method"] == "email"
    await _store_security_key(factory, user_id)
    _assert_stale_ticket_rejected(api, login.json()["two_fa_token"], api.email.codes[-1])  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_cannot_register_for_someone_else_or_without_login(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
) -> None:
    alice = await _add_user(factory, username="alice", email="alice@example.test")
    bob = await _add_user(factory, username="bob", email="bob@example.test")
    _bind(actor, alice)
    issued = api.post("/api/v1/auth/security-keys/step-up", json={"purpose": "register"})
    assert issued.status_code == 200
    _bind(actor, bob, "bob")
    rejected = api.post(
        "/api/v1/auth/security-keys/register/options",
        json={"step_up_token": issued.json()["step_up_token"]},
    )
    assert rejected.status_code == 400
    assert rejected.json()["detail"] == "登记失败"
    app.dependency_overrides.pop(current_user)
    anonymous = api.get("/api/v1/auth/security-keys/")
    assert anonymous.status_code == 401


@pytest.mark.asyncio
async def test_admin_clear_rejects_self_and_restores_fallback(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
) -> None:
    admin_id = await _add_user(factory, username="admin", email="admin@example.test")
    target_id = await _add_user(
        factory,
        username="bob",
        email="bob@example.test",
        totp_enabled=False,
    )
    other_tenant = await _add_user(factory, username="cara", email="cara@example.test", tenant_id="tenant-b")
    _bind(actor, target_id, "bob")
    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api, private_key=private_key, public_key=public_key, credential_id=credential_id, name="Bob 的钥匙"
    )
    assert created.status_code == 201

    _bind(actor, admin_id, "admin", admin=True)
    unconfirmed = api.post(f"/api/v1/admin/users/{target_id}/security-keys/clear", json={"confirm": False})
    assert unconfirmed.status_code == 400
    self_clear = api.post(f"/api/v1/admin/users/{admin_id}/security-keys/clear", json={"confirm": True})
    assert self_clear.status_code == 403
    assert self_clear.json()["detail"] == "不能清除自己的安全密钥"
    missing = api.post(f"/api/v1/admin/users/{other_tenant}/security-keys/clear", json={"confirm": True})
    assert missing.status_code == 404
    cleared = api.post(f"/api/v1/admin/users/{target_id}/security-keys/clear", json={"confirm": True})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json() == {"cleared": 1, "other_mfa_remaining": False}
    assert b64url_encode(public_key) not in cleared.text
    login = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "bob", "password": PASSWORD})
    assert login.json()["requires_2fa"] is False

    actor["permissions"] = []
    forbidden = api.post(f"/api/v1/admin/users/{target_id}/security-keys/clear", json={"confirm": True})
    assert forbidden.status_code == 403


@pytest.mark.asyncio
async def test_audit_omits_credential_material(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
    audit_db: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _add_user(factory)
    _bind(actor, user_id)
    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api, private_key=private_key, public_key=public_key, credential_id=credential_id, name="审计"
    )
    assert created.status_code == 201
    login = api.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": PASSWORD})
    failed, _body = _assert_login(
        api,
        private_key=private_key,
        credential_id=credential_id,
        two_fa_token=login.json()["two_fa_token"],
        origin="https://evil.example",
    )
    assert failed.status_code == 401
    async with audit_db() as session:
        rows = (await session.execute(select(AuditEventModel))).scalars().all()
    blob = json.dumps([row.event_metadata for row in rows], ensure_ascii=False)
    assert b64url_encode(public_key) not in blob
    assert "webauthn.get" not in blob
    assert "attestation" not in blob
    assert any(row.event_type == "security_key.registered" for row in rows)
    assert any(row.event_type == "security_key.mfa_failed" for row in rows)


@pytest.mark.asyncio
async def test_passkey_login_still_requires_security_key(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
) -> None:
    user_id = await _add_user(factory)
    _bind(actor, user_id)
    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api, private_key=private_key, public_key=public_key, credential_id=credential_id, name="第二因子"
    )
    assert created.status_code == 201
    passkey_private, passkey_public, passkey_id = _key_material()
    options = api.post("/api/v1/auth/passkeys/register/options")
    assert options.status_code == 200, options.text
    authenticator_data = _auth_data(0)
    client_data = _client_data("webauthn.create", options.json()["challenge"])
    registered = api.post(
        "/api/v1/auth/passkeys/register",
        json={
            "challenge_id": options.json()["challenge_id"],
            "credential_id": b64url_encode(passkey_id),
            "client_data_json": b64url_encode(client_data),
            "authenticator_data": b64url_encode(authenticator_data),
            "public_key_spki": b64url_encode(passkey_public),
            "name": "通行密钥",
        },
    )
    assert registered.status_code == 201, registered.text
    login_options = api.post("/api/v1/auth/passkeys/login/options", json={"tenant_id": "tenant-a", "username": "alice"})
    login_data = _auth_data(1)
    login_client = _client_data("webauthn.get", login_options.json()["challenge"])
    login_sig = _sign(passkey_private, login_data, login_client)
    passed = api.post(
        "/api/v1/auth/passkeys/login",
        json={
            "challenge_id": login_options.json()["challenge_id"],
            "credential_id": b64url_encode(passkey_id),
            "client_data_json": b64url_encode(login_client),
            "authenticator_data": b64url_encode(login_data),
            "signature": b64url_encode(login_sig),
        },
    )
    assert passed.status_code == 200, passed.text
    assert passed.json()["requires_2fa"] is True
    assert passed.json()["mfa_method"] == "security_key"
    finished, _body = _assert_login(
        api,
        private_key=private_key,
        credential_id=credential_id,
        two_fa_token=passed.json()["two_fa_token"],
        sign_count=3,
    )
    assert finished.status_code == 200, finished.text
    assert finished.json()["access_token"]


def test_ldap_login_prefers_security_key_over_totp(monkeypatch: pytest.MonkeyPatch) -> None:
    app.dependency_overrides[get_db] = lambda: FakeDB()
    app.dependency_overrides[get_read_db] = lambda: FakeDB()
    monkeypatch.setattr(settings, "LDAP_ENABLED", True)
    monkeypatch.setattr(AuthService, "authenticate", async_value(None))
    account = fake_user(security_key_mfa_enabled=True, totp_enabled=True, sms_mfa_enabled=True)

    async def _ldap(*_args: object, **_kwargs: object) -> User:
        return account

    async def _allow(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(auth_api, "_ldap_login_user", _ldap)
    monkeypatch.setattr(auth_api, "_enforce_login_acl", _allow)
    app.dependency_overrides[get_redis] = lambda: MemoryRedis()
    with TestClient(app) as client:
        response = client.post("/api/v1/auth/login", json={"username": "alice", "password": PASSWORD})
    app.dependency_overrides.clear()
    assert response.status_code == 200, response.text
    assert response.json()["mfa_method"] == "security_key"
    assert response.json()["requires_2fa"] is True
    assert response.json()["access_token"] == ""


def test_user_without_security_key_keeps_password_session(monkeypatch: pytest.MonkeyPatch) -> None:
    app.dependency_overrides[get_db] = lambda: FakeDB()
    monkeypatch.setattr(AuthService, "authenticate", async_value(fake_user(totp_enabled=False)))

    async def _allow(*_args: object, **_kwargs: object) -> None:
        return None

    async def _tokens(db: object, account: User, *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        del db, extra
        return {"sub": str(account.id), "username": account.username, "permissions": ["assets:read"]}

    monkeypatch.setattr(auth_api, "_enforce_login_acl", _allow)
    monkeypatch.setattr(auth_api, "_token_data_for_user", _tokens)
    monkeypatch.setattr(auth_api, "create_access_token", lambda payload: f"access:{payload['sub']}")
    monkeypatch.setattr(auth_api, "create_refresh_token", lambda payload: f"refresh:{payload['sub']}")
    app.dependency_overrides[get_redis] = lambda: MemoryRedis()
    with TestClient(app) as client:
        response = client.post("/api/v1/auth/login", json={"username": "alice", "password": PASSWORD})
    app.dependency_overrides.clear()
    assert response.status_code == 200
    assert response.json()["requires_2fa"] is False
    assert response.json()["access_token"] == "access:1"


def _use_real_current_user(actor: dict[str, Any] | None) -> None:
    if actor is None:
        app.dependency_overrides.pop(current_user, None)
        return
    app.dependency_overrides[current_user] = lambda: actor


def _me_status(client: TestClient, token: str) -> int:
    response = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    return response.status_code


@pytest.mark.asyncio
async def test_registration_revokes_other_sessions_and_keeps_current(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
    audit_db: async_sessionmaker[AsyncSession],
    redis: MemoryRedis,
) -> None:
    user_id = await _add_user(factory)
    password_changed_at = datetime.now(UTC) - timedelta(days=1)
    await _patch_user(factory, user_id, password_changed_at=password_changed_at)
    _bind(actor, user_id)
    seen_ttl: list[int] = []
    original_set = redis.set

    async def capturing_set(key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if key.startswith("jwt:kept-session:") and ex is not None:
            seen_ttl.append(ex)
        return await original_set(key, value, ex=ex, nx=nx)

    redis.set = capturing_set  # type: ignore[method-assign]
    issued_at = int(datetime.now(UTC).timestamp())
    current_sid = uuid.uuid4().hex
    other_sid = uuid.uuid4().hex
    current_access = _issued_token(user_id, kind="access", iat=issued_at - 60, sid=current_sid)
    current_refresh = _issued_token(user_id, kind="refresh", iat=issued_at - 60, sid=current_sid)
    older_refresh = _issued_token(user_id, kind="refresh", iat=issued_at - 120, sid=uuid.uuid4().hex)
    other_access = _issued_token(user_id, kind="access", iat=issued_at - 30, sid=other_sid)
    other_refresh = _issued_token(user_id, kind="refresh", iat=issued_at - 30, sid=other_sid)

    _use_real_current_user(None)
    assert _me_status(api, current_access) == 200
    assert _me_status(api, other_access) == 200
    before = api.post("/api/v1/auth/token/refresh", json={"refresh_token": older_refresh})
    assert before.status_code == 200, before.text
    older_renewed = before.json()["refresh_token"]
    _use_real_current_user(actor)

    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api,
        private_key=private_key,
        public_key=public_key,
        credential_id=credential_id,
        name="登记后撤销",
        headers={"Authorization": f"Bearer {current_access}"},
    )
    assert created.status_code == 201, created.text
    assert current_access not in created.text
    assert current_refresh not in created.text

    stale = api.post("/api/v1/auth/token/refresh", json={"refresh_token": older_renewed})
    assert stale.status_code == 401
    other_refresh_response = api.post(
        "/api/v1/auth/token/refresh", json={"refresh_token": other_refresh}
    )
    assert other_refresh_response.status_code == 401
    kept = api.post("/api/v1/auth/token/refresh", json={"refresh_token": current_refresh})
    assert kept.status_code == 200, kept.text
    minted_access = kept.json()["access_token"]
    assert minted_access

    async with factory() as session:
        account = await session.get(User, user_id)
        assert account is not None
        stored_changed = account.password_changed_at
        assert stored_changed is not None
        if stored_changed.tzinfo is None:
            stored_changed = stored_changed.replace(tzinfo=UTC)
        assert stored_changed == password_changed_at
        assert account.sessions_revoked_at is not None

    _use_real_current_user(None)
    assert _me_status(api, current_access) == 200
    assert _me_status(api, minted_access) == 200
    assert _me_status(api, other_access) == 401
    assert redis.values
    assert all("eyJ" not in value for value in redis.values.values())
    assert any(key.startswith("jwt:kept-session:") for key in redis.values)
    assert seen_ttl
    assert seen_ttl[0] >= 7 * 24 * 60 * 60
    assert seen_ttl[0] >= settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60
    assert seen_ttl[0] == keep_record_ttl_seconds()

    async with audit_db() as session:
        rows = (await session.execute(select(AuditEventModel))).scalars().all()
    revoked = [row for row in rows if row.event_type == "security_key.sessions_revoked"]
    assert len(revoked) == 1
    assert revoked[0].event_metadata == {"kept_sessions": 1}
    blob = json.dumps(
        {"message": revoked[0].message, "metadata": revoked[0].event_metadata},
        ensure_ascii=False,
    )
    assert current_access not in blob
    assert current_refresh not in blob
    assert older_refresh not in blob
    assert "eyJ" not in blob


@pytest.mark.asyncio
async def test_registration_cleans_other_login_session_records(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
    redis: MemoryRedis,
) -> None:
    # C-8（第 30 条）：登记撤销其它会话时清理 login-session 键与租户索引，保留当前、不误删他人。
    from app.services.login_sessions import (
        index_key,
        list_login_sessions,
        register_login_session,
        session_key,
    )

    user_id = await _add_user(factory)
    other_user_id = await _add_user(factory, username="bob", email="bob@example.test")
    await _patch_user(factory, user_id, password_changed_at=datetime.now(UTC) - timedelta(days=1))
    _bind(actor, user_id)
    async with factory() as session:
        account = await session.get(User, user_id)
        other = await session.get(User, other_user_id)
    assert account is not None and other is not None
    issued_at = datetime.now(UTC)
    current_sid = uuid.uuid4().hex
    other_sid1 = uuid.uuid4().hex
    other_sid2 = uuid.uuid4().hex
    bob_sid = uuid.uuid4().hex
    for sid, usr in (
        (current_sid, account), (other_sid1, account), (other_sid2, account), (bob_sid, other)
    ):
        await register_login_session(
            redis, sid=sid, user=usr, method="password", ip="1.1.1.1", user_agent="t", issued_at=issued_at
        )
    current_access = _issued_token(
        user_id, kind="access", iat=int(issued_at.timestamp()) - 60, sid=current_sid
    )
    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api,
        private_key=private_key,
        public_key=public_key,
        credential_id=credential_id,
        name="清理会话",
        headers={"Authorization": f"Bearer {current_access}"},
    )
    assert created.status_code == 201, created.text
    assert session_key(current_sid) in redis.values
    assert session_key(other_sid1) not in redis.values
    assert session_key(other_sid2) not in redis.values
    assert session_key(bob_sid) in redis.values  # 其它用户不受影响
    listed = await list_login_sessions(redis, tenant_id="tenant-a")
    sids = {item["sid"] for item in listed}
    assert current_sid in sids
    assert other_sid1 not in sids and other_sid2 not in sids
    assert bob_sid in sids
    assert other_sid1 not in redis.values.get(index_key("tenant-a"), "")


@pytest.mark.asyncio
async def test_registration_commit_failure_does_not_clean_sessions(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
    redis: MemoryRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # C-8（第 30 条）：清理只在 DB 提交成功后做；提交失败不得提前删 Redis 会话。
    from sqlalchemy.exc import IntegrityError

    from app.services.login_sessions import register_login_session, session_key

    user_id = await _add_user(factory)
    await _patch_user(factory, user_id, password_changed_at=datetime.now(UTC) - timedelta(days=1))
    _bind(actor, user_id)
    async with factory() as session:
        account = await session.get(User, user_id)
    assert account is not None
    issued_at = datetime.now(UTC)
    current_sid = uuid.uuid4().hex
    other_sid = uuid.uuid4().hex
    for sid in (current_sid, other_sid):
        await register_login_session(
            redis, sid=sid, user=account, method="password", ip="1.1.1.1", user_agent="t", issued_at=issued_at
        )
    current_access = _issued_token(
        user_id, kind="access", iat=int(issued_at.timestamp()) - 60, sid=current_sid
    )

    async def failing_commit(self: AsyncSession) -> None:
        raise IntegrityError("stmt", {}, Exception("conflict"))

    async def noop_rollback(self: AsyncSession) -> None:
        return None

    monkeypatch.setattr(AsyncSession, "commit", failing_commit)
    monkeypatch.setattr(AsyncSession, "rollback", noop_rollback)
    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api,
        private_key=private_key,
        public_key=public_key,
        credential_id=credential_id,
        name="提交失败",
        headers={"Authorization": f"Bearer {current_access}"},
    )
    assert created.status_code == 409
    # 提交失败：其它会话键未被清理。
    assert session_key(other_sid) in redis.values
    assert session_key(current_sid) in redis.values


@pytest.mark.asyncio
async def test_admin_clear_does_not_revoke_sessions(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
    audit_db: async_sessionmaker[AsyncSession],
    redis: MemoryRedis,
) -> None:
    admin_id = await _add_user(factory, username="admin", email="admin@example.test")
    user_id = await _add_user(factory, username="bob", email="bob@example.test")
    issued_cutoff = datetime.now(UTC) - timedelta(days=1)
    await _patch_user(factory, user_id, password_changed_at=issued_cutoff)
    _bind(actor, user_id, "bob")
    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api,
        private_key=private_key,
        public_key=public_key,
        credential_id=credential_id,
        name="清除不撤会话",
    )
    assert created.status_code == 201, created.text
    issued_at = int(datetime.now(UTC).timestamp())
    access = _issued_token(user_id, kind="access", iat=issued_at - 30, username="bob")
    refresh = _issued_token(user_id, kind="refresh", iat=issued_at - 30, username="bob")

    async with factory() as session:
        account = await session.get(User, user_id)
        assert account is not None
        before_cutoff = account.password_changed_at

    _bind(actor, admin_id, "admin", admin=True)
    cleared = api.post(f"/api/v1/admin/users/{user_id}/security-keys/clear", json={"confirm": True})
    assert cleared.status_code == 200, cleared.text

    async with factory() as session:
        account = await session.get(User, user_id)
        assert account is not None
        assert account.password_changed_at == before_cutoff
        assert account.sessions_revoked_at is None
    assert not any(key.startswith("jwt:kept-session:") for key in redis.values)
    kept = api.post("/api/v1/auth/token/refresh", json={"refresh_token": refresh})
    assert kept.status_code == 200, kept.text
    _use_real_current_user(None)
    assert _me_status(api, access) == 200

    async with audit_db() as session:
        rows = (await session.execute(select(AuditEventModel))).scalars().all()
    assert any(row.event_type == "security_key.admin_cleared" for row in rows)
    assert not any(row.event_type == "security_key.sessions_revoked" for row in rows)


@pytest.mark.asyncio
async def test_registration_revokes_same_second_other_session(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
) -> None:
    user_id = await _add_user(factory)
    await _patch_user(factory, user_id, password_changed_at=datetime.now(UTC) - timedelta(days=1))
    _bind(actor, user_id)
    issued_at = int(datetime.now(UTC).timestamp()) - 60
    current_sid = uuid.uuid4().hex
    other_sid = uuid.uuid4().hex
    current_access = _issued_token(user_id, kind="access", iat=issued_at, sid=current_sid)
    current_refresh = _issued_token(user_id, kind="refresh", iat=issued_at, sid=current_sid)
    other_access = _issued_token(user_id, kind="access", iat=issued_at, sid=other_sid)
    other_refresh = _issued_token(user_id, kind="refresh", iat=issued_at, sid=other_sid)

    _use_real_current_user(None)
    assert _me_status(api, current_access) == 200
    assert _me_status(api, other_access) == 200
    _use_real_current_user(actor)

    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api,
        private_key=private_key,
        public_key=public_key,
        credential_id=credential_id,
        name="同一秒其它会话",
        headers={"Authorization": f"Bearer {current_access}"},
    )
    assert created.status_code == 201, created.text

    kept_refresh = api.post("/api/v1/auth/token/refresh", json={"refresh_token": current_refresh})
    assert kept_refresh.status_code == 200, kept_refresh.text
    other_refresh_response = api.post(
        "/api/v1/auth/token/refresh", json={"refresh_token": other_refresh}
    )
    assert other_refresh_response.status_code == 401

    _use_real_current_user(None)
    assert _me_status(api, current_access) == 200
    assert _me_status(api, kept_refresh.json()["access_token"]) == 200
    assert _me_status(api, other_access) == 401


@pytest.mark.asyncio
async def test_missing_keep_record_rejects_current_session_too(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
    redis: MemoryRedis,
) -> None:
    user_id = await _add_user(factory)
    await _patch_user(factory, user_id, password_changed_at=datetime.now(UTC) - timedelta(days=1))
    _bind(actor, user_id)
    issued_at = int(datetime.now(UTC).timestamp()) - 60
    current_sid = uuid.uuid4().hex
    other_sid = uuid.uuid4().hex
    current_access = _issued_token(user_id, kind="access", iat=issued_at, sid=current_sid)
    current_refresh = _issued_token(user_id, kind="refresh", iat=issued_at, sid=current_sid)
    other_refresh = _issued_token(user_id, kind="refresh", iat=issued_at, sid=other_sid)
    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api,
        private_key=private_key,
        public_key=public_key,
        credential_id=credential_id,
        name="记录缺失",
        headers={"Authorization": f"Bearer {current_access}"},
    )
    assert created.status_code == 201, created.text
    first_kept = api.post("/api/v1/auth/token/refresh", json={"refresh_token": current_refresh})
    assert first_kept.status_code == 200, first_kept.text
    current_renewed = first_kept.json()["refresh_token"]

    for key in list(redis.values):
        if key.startswith("jwt:kept-session:"):
            del redis.values[key]

    assert (
        api.post("/api/v1/auth/token/refresh", json={"refresh_token": current_renewed}).status_code
        == 401
    )
    assert (
        api.post("/api/v1/auth/token/refresh", json={"refresh_token": other_refresh}).status_code
        == 401
    )
    _use_real_current_user(None)
    assert _me_status(api, current_access) == 401

    async def unavailable(key: str) -> str | None:
        if key.startswith("jwt:kept-session:"):
            raise ConnectionError("redis down")
        return None

    redis.get = unavailable  # type: ignore[method-assign]
    redis.values[f"jwt:kept-session:{user_id}"] = f"1:{current_sid}"
    assert (
        api.post("/api/v1/auth/token/refresh", json={"refresh_token": current_renewed}).status_code
        == 401
    )
    assert _me_status(api, current_access) == 401


@pytest.mark.asyncio
async def test_keep_record_write_failure_revokes_current_session_too(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
    audit_db: async_sessionmaker[AsyncSession],
    redis: MemoryRedis,
) -> None:
    user_id = await _add_user(factory)
    password_changed_at = datetime.now(UTC) - timedelta(days=1)
    await _patch_user(factory, user_id, password_changed_at=password_changed_at)
    _bind(actor, user_id)
    issued_at = int(datetime.now(UTC).timestamp()) - 60
    current_sid = uuid.uuid4().hex
    current_access = _issued_token(user_id, kind="access", iat=issued_at, sid=current_sid)
    current_refresh = _issued_token(user_id, kind="refresh", iat=issued_at, sid=current_sid)
    original_set = redis.set

    async def failing_set(key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if key.startswith("jwt:kept-session:"):
            raise ConnectionError("redis down")
        return await original_set(key, value, ex=ex, nx=nx)

    redis.set = failing_set  # type: ignore[method-assign]
    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api,
        private_key=private_key,
        public_key=public_key,
        credential_id=credential_id,
        name="写入失败",
        headers={"Authorization": f"Bearer {current_access}"},
    )
    assert created.status_code == 201, created.text
    assert not any(key.startswith("jwt:kept-session:") for key in redis.values)

    async with factory() as session:
        account = await session.get(User, user_id)
        assert account is not None
        stored_changed = account.password_changed_at
        assert stored_changed is not None
        if stored_changed.tzinfo is None:
            stored_changed = stored_changed.replace(tzinfo=UTC)
        assert stored_changed == password_changed_at
        assert account.sessions_revoked_at is not None

    assert (
        api.post("/api/v1/auth/token/refresh", json={"refresh_token": current_refresh}).status_code
        == 401
    )
    _use_real_current_user(None)
    assert _me_status(api, current_access) == 401

    async with audit_db() as session:
        rows = (await session.execute(select(AuditEventModel))).scalars().all()
    revoked = [row for row in rows if row.event_type == "security_key.sessions_revoked"]
    assert len(revoked) == 1
    assert revoked[0].event_metadata == {"kept_sessions": 0}


def _claim(token: str, name: str) -> Any:
    payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
    return payload[name]


@pytest.mark.asyncio
async def test_refresh_before_registration_keeps_the_current_refresh(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
) -> None:
    user_id = await _add_user(factory)
    await _patch_user(factory, user_id, password_changed_at=datetime.now(UTC) - timedelta(days=1))
    _bind(actor, user_id)
    issued_at = int(datetime.now(UTC).timestamp()) - 120
    current_sid = uuid.uuid4().hex
    other_sid = uuid.uuid4().hex
    refresh = _issued_token(user_id, kind="refresh", iat=issued_at, sid=current_sid)
    other_refresh = _issued_token(user_id, kind="refresh", iat=issued_at, sid=other_sid)

    first = api.post("/api/v1/auth/token/refresh", json={"refresh_token": refresh})
    assert first.status_code == 200, first.text
    current_access = first.json()["access_token"]
    current_refresh = first.json()["refresh_token"]
    assert _claim(current_access, "sid") == current_sid
    assert _claim(current_refresh, "sid") == current_sid
    assert _claim(current_access, "jti") != _claim(current_refresh, "jti")

    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api,
        private_key=private_key,
        public_key=public_key,
        credential_id=credential_id,
        name="先刷新再登记",
        headers={"Authorization": f"Bearer {current_access}"},
    )
    assert created.status_code == 201, created.text

    second = api.post("/api/v1/auth/token/refresh", json={"refresh_token": current_refresh})
    assert second.status_code == 200, second.text
    minted_access = second.json()["access_token"]
    assert _claim(minted_access, "sid") == current_sid
    assert _claim(second.json()["refresh_token"], "sid") == current_sid
    assert (
        api.post("/api/v1/auth/token/refresh", json={"refresh_token": other_refresh}).status_code
        == 401
    )

    _use_real_current_user(None)
    assert _me_status(api, current_access) == 200
    assert _me_status(api, minted_access) == 200


@pytest.mark.asyncio
async def test_refresh_in_registration_second_opens_me(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frozen = datetime.now(UTC).replace(microsecond=0)

    class _Clock:
        @staticmethod
        def now(tz: object = None) -> datetime:
            del tz
            return frozen

        @staticmethod
        def fromtimestamp(value: float, tz: object = None) -> datetime:
            return datetime.fromtimestamp(value, tz)  # type: ignore[arg-type]

    monkeypatch.setattr(security_keys_api, "datetime", _Clock)
    monkeypatch.setattr("app.core.security.datetime", _Clock)

    user_id = await _add_user(factory)
    await _patch_user(factory, user_id, password_changed_at=datetime.now(UTC) - timedelta(days=1))
    _bind(actor, user_id)
    current_sid = uuid.uuid4().hex
    issued_at = int(frozen.timestamp()) - 30
    current_access = _issued_token(user_id, kind="access", iat=issued_at, sid=current_sid)
    current_refresh = _issued_token(user_id, kind="refresh", iat=issued_at, sid=current_sid)
    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api,
        private_key=private_key,
        public_key=public_key,
        credential_id=credential_id,
        name="同一秒刷新",
        headers={"Authorization": f"Bearer {current_access}"},
    )
    assert created.status_code == 201, created.text

    refreshed = api.post("/api/v1/auth/token/refresh", json={"refresh_token": current_refresh})
    assert refreshed.status_code == 200, refreshed.text
    minted_access = refreshed.json()["access_token"]
    assert _claim(minted_access, "sid") == current_sid
    assert int(_claim(minted_access, "iat")) < int(frozen.timestamp()) + 1

    _use_real_current_user(None)
    me = api.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {minted_access}"})
    assert me.status_code == 200, me.text


@pytest.mark.asyncio
async def test_redis_connection_error_on_me_and_refresh_is_401(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
    redis: MemoryRedis,
) -> None:
    from redis.exceptions import ConnectionError as RedisConnectionError

    user_id = await _add_user(factory)
    await _patch_user(factory, user_id, password_changed_at=datetime.now(UTC) - timedelta(days=1))
    _bind(actor, user_id)
    issued_at = int(datetime.now(UTC).timestamp()) - 60
    current_sid = uuid.uuid4().hex
    current_access = _issued_token(user_id, kind="access", iat=issued_at, sid=current_sid)
    current_refresh = _issued_token(user_id, kind="refresh", iat=issued_at, sid=current_sid)
    private_key, public_key, credential_id = _key_material()
    created, _options, _token = _register(
        api,
        private_key=private_key,
        public_key=public_key,
        credential_id=credential_id,
        name="连接失败",
        headers={"Authorization": f"Bearer {current_access}"},
    )
    assert created.status_code == 201, created.text
    first_ok = api.post("/api/v1/auth/token/refresh", json={"refresh_token": current_refresh})
    assert first_ok.status_code == 200, first_ok.text
    current_renewed = first_ok.json()["refresh_token"]

    calls = {"count": 0}

    async def unavailable(_key: str) -> str | None:
        calls["count"] += 1
        if calls["count"] == 1:
            raise ConnectionError("redis down")
        raise RedisConnectionError("redis down")

    redis.get = unavailable  # type: ignore[method-assign]
    _use_real_current_user(None)
    me = api.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {current_access}"})
    assert me.status_code == 401
    assert me.json()["detail"] == "无法验证凭据"
    refreshed = api.post("/api/v1/auth/token/refresh", json={"refresh_token": current_renewed})
    assert refreshed.status_code == 401
    assert refreshed.json()["detail"] == "refresh_token 无效或已过期"


@pytest.mark.asyncio
async def test_concurrent_last_key_deletes_lock_the_user_row(
    factory: async_sessionmaker[AsyncSession],
    redis: MemoryRedis,
) -> None:
    """第二把删除要等第一把提交后再数剩余密钥。

    SQLite 不执行 FOR UPDATE。这里用同一把锁模拟 PostgreSQL 把行锁留到 commit，
    并断言删除路径编出来的语句在 PostgreSQL 上带 FOR UPDATE。
    """

    import asyncio

    from sqlalchemy import func
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.ext.asyncio import AsyncSession as SessionType

    from app.api.security_keys import DeleteRequest, _sync_flag, delete_security_key

    user_id = await _add_user(factory, security_key_mfa_enabled=True)
    async with factory() as session:
        now = datetime.now(UTC)
        session.add_all(
            [
                SecurityKeyCredential(
                    user_id=user_id,
                    tenant_id="tenant-a",
                    credential_id=b"key-one-bytes-0001",
                    public_key_spki=b"spki",
                    sign_count=0,
                    name="one",
                    created_at=now,
                ),
                SecurityKeyCredential(
                    user_id=user_id,
                    tenant_id="tenant-a",
                    credential_id=b"key-two-bytes-0002",
                    public_key_spki=b"spki",
                    sign_count=0,
                    name="two",
                    created_at=now,
                ),
            ]
        )
        await session.commit()
        rows = list(
            (await session.scalars(select(SecurityKeyCredential).where(SecurityKeyCredential.user_id == user_id))).all()
        )
    key_ids = [int(row.id) for row in rows]
    assert len(key_ids) == 2
    for _key_id, token in zip(key_ids, ("step-up-token-one", "step-up-token-two"), strict=True):
        redis.values[f"security-key:step-up:{token}"] = json.dumps({"user_id": user_id, "purpose": "delete"})

    gate = asyncio.Lock()
    entered = 0
    first_inside = asyncio.Event()
    release_first = asyncio.Event()
    locked_sql: list[str] = []
    original_execute = SessionType.execute
    original_commit = SessionType.commit
    original_sync = _sync_flag

    async def execute(self: SessionType, statement: object, *args: object, **kwargs: object) -> object:
        if getattr(statement, "_for_update_arg", None) is not None:
            locked_sql.append(str(statement.compile(dialect=postgresql.dialect())))  # type: ignore[attr-defined]
            await gate.acquire()
            self._test_row_lock = True  # type: ignore[attr-defined]
        return await original_execute(self, statement, *args, **kwargs)  # type: ignore[arg-type]

    async def commit(self: SessionType, *args: object, **kwargs: object) -> None:
        try:
            await original_commit(self, *args, **kwargs)  # type: ignore[arg-type]
        finally:
            if getattr(self, "_test_row_lock", False):
                self._test_row_lock = False  # type: ignore[attr-defined]
                gate.release()

    async def pausing(db: AsyncSession, account: User) -> int:
        nonlocal entered
        entered += 1
        if entered == 1:
            first_inside.set()
            await release_first.wait()
        return await original_sync(db, account)

    SessionType.execute = execute  # type: ignore[method-assign]
    SessionType.commit = commit  # type: ignore[method-assign]
    security_keys_api._sync_flag = pausing
    actor = {"id": user_id, "username": "alice", "tenant_id": "tenant-a", "permissions": ["assets:read"]}
    try:
        async def run(key_id: int, token: str) -> None:
            async with factory() as session:
                await delete_security_key(
                    key_id,
                    DeleteRequest(step_up_token=token),
                    session,
                    redis,  # type: ignore[arg-type]
                    actor,
                )

        first = asyncio.create_task(run(key_ids[0], "step-up-token-one"))
        await asyncio.wait_for(first_inside.wait(), timeout=2)
        assert entered == 1
        second = asyncio.create_task(run(key_ids[1], "step-up-token-two"))
        await asyncio.sleep(0.05)
        assert entered == 1
        release_first.set()
        await asyncio.wait_for(asyncio.gather(first, second), timeout=2)
    finally:
        SessionType.execute = original_execute  # type: ignore[method-assign]
        SessionType.commit = original_commit  # type: ignore[method-assign]
        security_keys_api._sync_flag = original_sync

    assert locked_sql
    assert all("FOR UPDATE" in sql for sql in locked_sql)
    async with factory() as session:
        account = await session.get(User, user_id)
        remaining = await session.scalar(
            select(func.count()).select_from(SecurityKeyCredential).where(SecurityKeyCredential.user_id == user_id)
        )
    assert account is not None
    assert account.security_key_mfa_enabled is False
    assert int(remaining or 0) == 0
