"""#t76 通行密钥：ES256 签名、错误签名拒绝、挑战码不能复用。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncGenerator

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import auth as auth_api
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user, get_redis
from app.core.security import hash_password
from app.main import app
from app.models.passkey import PasskeyCredential
from app.models.user import User
from app.services.passkey_auth import b64url_encode


class MemoryRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        del ex
        self.values[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def delete(self, key: str) -> int:
        return 1 if self.values.pop(key, None) is not None else 0


def _auth_data(sign_count: int = 1) -> bytes:
    return hashlib.sha256(b"localhost").digest() + bytes([0x01]) + sign_count.to_bytes(4, "big")


def _sign(private_key: ec.EllipticCurvePrivateKey, authenticator_data: bytes, client_data: bytes) -> bytes:
    message = authenticator_data + hashlib.sha256(client_data).digest()
    return private_key.sign(message, ec.ECDSA(hashes.SHA256()))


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


@pytest.mark.asyncio
async def test_passkey_login_verifies_signature_and_rejects_replay(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    credential_id = b"credential-1"
    async with session_factory() as session:
        session.add(
            User(
                id=1,
                username="alice",
                email="alice@example.test",
                tenant_id="tenant-a",
                password_hash=hash_password("local"),
                is_active=True,
            )
        )
        session.add(
            PasskeyCredential(
                user_id=1,
                tenant_id="tenant-a",
                credential_id=credential_id,
                public_key_spki=public_key,
                sign_count=0,
                name="笔记本",
            )
        )
        await session.commit()

    async def override_db():
        async with session_factory() as session:
            yield session

    async def _tokens(_db: object, account: User, *, extra: dict[str, object] | None = None) -> dict[str, object]:
        del extra
        return {"sub": str(account.id), "username": account.username, "permissions": ["assets:read"]}

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    redis = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: redis
    monkeypatch.setattr(auth_api, "_token_data_for_user", _tokens)

    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        options = client.post("/api/v1/auth/passkeys/login/options", json={"username": "alice", "tenant_id": "tenant-a"})
        body = options.json()
        authenticator_data = _auth_data()
        client_data = json.dumps(
            {"type": "webauthn.get", "challenge": body["challenge"], "origin": "http://localhost:5173"},
            separators=(",", ":"),
        ).encode()
        signature = _sign(private_key, authenticator_data, client_data)
        login = client.post(
            "/api/v1/auth/passkeys/login",
            json={
                "challenge_id": body["challenge_id"],
                "credential_id": b64url_encode(credential_id),
                "client_data_json": b64url_encode(client_data),
                "authenticator_data": b64url_encode(authenticator_data),
                "signature": b64url_encode(signature),
            },
        )
        replay = client.post(
            "/api/v1/auth/passkeys/login",
            json={
                "challenge_id": body["challenge_id"],
                "credential_id": b64url_encode(credential_id),
                "client_data_json": b64url_encode(client_data),
                "authenticator_data": b64url_encode(authenticator_data),
                "signature": b64url_encode(signature),
            },
        )
        bad_options = client.post("/api/v1/auth/passkeys/login/options", json={"username": "alice", "tenant_id": "tenant-a"})
        bad = client.post(
            "/api/v1/auth/passkeys/login",
            json={
                "challenge_id": bad_options.json()["challenge_id"],
                "credential_id": b64url_encode(credential_id),
                "client_data_json": b64url_encode(client_data),
                "authenticator_data": b64url_encode(authenticator_data),
                "signature": b64url_encode(b"not-a-signature-not-a-signature-not-a-signature-1234"),
            },
        )

    app.dependency_overrides.clear()
    assert login.status_code == 200, login.text
    assert login.json()["access_token"]
    assert signature.hex() not in login.text
    assert replay.status_code == 401
    assert bad.status_code == 401
    assert bad.json()["detail"] == "无法登录"


@pytest.mark.asyncio
async def test_passkey_register_requires_login_challenge(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def override_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    redis = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: redis
    app.dependency_overrides[current_user] = lambda: {"id": 1, "username": "alice", "tenant_id": "tenant-a"}
    async with session_factory() as session:
        session.add(
            User(
                id=1,
                username="alice",
                tenant_id="tenant-a",
                password_hash=hash_password("local"),
                is_active=True,
            )
        )
        await session.commit()
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        options = client.post("/api/v1/auth/passkeys/register/options")
        challenge = options.json()["challenge"]
        authenticator_data = _auth_data(0)
        client_data = json.dumps(
            {"type": "webauthn.create", "challenge": challenge, "origin": "http://localhost:5173"},
            separators=(",", ":"),
        ).encode()
        created = client.post(
            "/api/v1/auth/passkeys/register",
            json={
                "challenge_id": options.json()["challenge_id"],
                "credential_id": b64url_encode(b"cred-register"),
                "client_data_json": b64url_encode(client_data),
                "authenticator_data": b64url_encode(authenticator_data),
                "public_key_spki": b64url_encode(public_key),
                "name": "笔记本",
            },
        )
        listed = client.get("/api/v1/auth/passkeys/")
        assert client.get("/api/v1/auth/capabilities").json()["passkey_enabled"] is True
        key_url = f"/api/v1/auth/passkeys/{created.json()['id']}"
        app.dependency_overrides[current_user] = lambda: {"id": 2, "tenant_id": "tenant-a"}
        assert client.delete(key_url).status_code == 404
        app.dependency_overrides[current_user] = lambda: {"id": 1, "tenant_id": "tenant-a"}
        assert client.delete(key_url).status_code == 204
        assert client.get("/api/v1/auth/passkeys/").json()["total"] == 0
    app.dependency_overrides.clear()
    assert created.status_code == 201
    assert public_key.hex() not in created.text
    assert listed.json()["items"][0]["name"] == "笔记本"


# --- C-8（S-12 第 16 条）：sign_count 回退拒绝（passkey 与安全密钥共享 _binding）------


def _binding_for(sign_count: int, previous: int) -> int:
    from app.services.passkey_auth import _binding

    challenge = b"challenge-bytes"
    client_data = json.dumps(
        {
            "type": "webauthn.get",
            "challenge": b64url_encode(challenge),
            "origin": "http://localhost:5173",
            "crossOrigin": False,
        }
    ).encode()
    return _binding(
        client_data_json=client_data,
        authenticator_data=_auth_data(sign_count),
        challenge=challenge,
        origin="http://localhost:5173",
        rp_id="localhost",
        expected_type="webauthn.get",
        previous_sign_count=previous,
    )


def test_sign_count_zero_rejected_when_previous_nonzero() -> None:
    # 已保存非 0 计数时拒绝回退到 0（不得把非 0 成功计数写回 0）。
    with pytest.raises(ValueError, match="PASSKEY_SIGN_COUNT_REGRESSED"):
        _binding_for(0, previous=5)


def test_sign_count_zero_accepted_when_previous_zero() -> None:
    # 已保存 0 时仍接受 0（部分 authenticator 恒返回 0）。
    assert _binding_for(0, previous=0) == 0


def test_sign_count_nonzero_regression_still_rejected() -> None:
    with pytest.raises(ValueError, match="PASSKEY_SIGN_COUNT_REGRESSED"):
        _binding_for(5, previous=5)
    with pytest.raises(ValueError, match="PASSKEY_SIGN_COUNT_REGRESSED"):
        _binding_for(3, previous=5)


def test_sign_count_forward_accepted() -> None:
    assert _binding_for(6, previous=5) == 6
    assert _binding_for(1, previous=0) == 1
