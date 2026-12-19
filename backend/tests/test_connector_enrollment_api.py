"""C-6 连接器信任模型：enrollment token 签发/注册强制的对抗测试。

覆盖签发权限/租户隔离/摘要存储/TTL 边界/绑定成对与格式、注册成功与各类拒绝、
旧直建路径关闭、一次性原子消费（含并发）、失败不消耗 token、响应与错误脱敏。
"""
from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.audits.service import AuditEventRepository, AuditService, SiemDeliveryClient
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.audit import AuditEventModel
from app.models.connector import Connector, ConnectorEnrollmentTokenRecord
from app.rbac.permissions import expand_legacy_admin_permissions


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def install_db(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db


def install_audit(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "app.api.connectors.audit_service",
        AuditService(
            AuditEventRepository(),
            SiemDeliveryClient(),
            session_factory=session_factory,
            read_session_factory=session_factory,
        ),
    )


def install_user(*, tenant_id: str = "tenant-a", permissions: list[str] | None = None) -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": tenant_id,
        "organization_id": None,
        "team_id": None,
        "project_id": None,
        "permissions": list(expand_legacy_admin_permissions(
            permissions if permissions is not None else ["admin"]
        )),
    }


def issue(client: TestClient, **bindings: object) -> httpx.Response:
    return client.post("/api/v1/connectors/enrollment-tokens", json=bindings)


def issue_token(client: TestClient, **bindings: object) -> str:
    response = issue(client, **bindings)
    assert response.status_code == 201, response.text
    return str(response.json()["enrollment_token"])


def enroll_payload(token: str, **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "enrollment_token": token,
        "name": "koko-prod-1",
        "environment": "prod",
        "public_key_fingerprint": "sha256:connector-key",
        "capabilities": ["ssh"],
    }
    payload.update(overrides)
    return payload


def enroll(client: TestClient, token: str, **overrides: object) -> httpx.Response:
    return client.post("/api/v1/connectors/enroll", json=enroll_payload(token, **overrides))


@pytest.fixture
def client(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[TestClient, None]:
    install_db(session_factory)
    install_audit(session_factory, monkeypatch)
    install_user()
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


# --- 签发：权限 / 租户 / 摘要存储 / TTL / 绑定校验 -----------------------------


def test_issue_requires_connector_write_permission(client: TestClient) -> None:
    install_user(permissions=["assets:read"])
    response = issue(client)
    assert response.status_code == 403


def test_issue_returns_plaintext_once_and_stores_only_digest(
    client: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    response = issue(client)
    assert response.status_code == 201
    body = response.json()
    plaintext = body["enrollment_token"]
    assert plaintext.startswith("jge_")
    assert body["mtls_bound"] is False
    assert body["attestation_bound"] is False

    async def check() -> None:
        async with session_factory() as session:
            record = (
                await session.execute(select(ConnectorEnrollmentTokenRecord))
            ).scalar_one()
            assert record.token_digest == hashlib.sha256(plaintext.encode()).hexdigest()
            assert record.token_digest != plaintext
            for column in (
                record.connector_name,
                record.environment,
                record.public_key_fingerprint,
                record.mtls_certificate_fingerprint,
                record.attestation_nonce,
                record.attestation_digest,
                record.created_by,
            ):
                assert column != plaintext
            assert record.used_at is None
            assert record.tenant_id == "tenant-a"

    asyncio.run(check())


def test_issue_ttl_bounds_and_default(client: TestClient) -> None:
    assert issue(client, ttl_seconds=59).status_code == 422
    assert issue(client, ttl_seconds=86401).status_code == 422
    default = issue(client)
    assert default.status_code == 201
    assert default.json()["ttl_seconds"] == 900
    bounded = issue(client, ttl_seconds=60)
    assert bounded.status_code == 201


def test_issue_attestation_must_be_paired(client: TestClient) -> None:
    only_nonce = issue(client, attestation_nonce="nonce-1")
    assert only_nonce.status_code == 400
    assert only_nonce.json()["code"] == "INVALID_CONNECTOR_ATTESTATION_BINDING"
    only_digest = issue(client, attestation_digest="sha256:attest")
    assert only_digest.status_code == 400
    paired = issue(client, attestation_nonce="nonce-1", attestation_digest="sha256:attest")
    assert paired.status_code == 201
    assert paired.json()["attestation_bound"] is True


def test_issue_rejects_bad_fingerprint_formats(client: TestClient) -> None:
    bad_key = issue(client, public_key_fingerprint="not-sha256")
    assert bad_key.status_code == 400
    assert bad_key.json()["code"] == "INVALID_CONNECTOR_FINGERPRINT"
    bad_mtls = issue(client, mtls_certificate_fingerprint="not-sha256")
    assert bad_mtls.status_code == 400
    assert bad_mtls.json()["code"] == "INVALID_CONNECTOR_MTLS_FINGERPRINT"


def test_issue_writes_audit_without_secrets(
    client: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    plaintext = issue_token(client, mtls_certificate_fingerprint="sha256:cert")
    digest = hashlib.sha256(plaintext.encode()).hexdigest()

    async def check() -> None:
        async with session_factory() as session:
            event = (
                await session.execute(
                    select(AuditEventModel).where(
                        AuditEventModel.event_type == "connector.enrollment_token.issued"
                    )
                )
            ).scalar_one()
            assert event.tenant_id == "tenant-a"
            assert event.event_metadata["mtls_bound"] is True
            serialized = str(event.event_metadata) + str(event.message)
            assert plaintext not in serialized
            assert digest not in serialized

    asyncio.run(check())


def test_issue_tenant_isolation(client: TestClient) -> None:
    install_user(tenant_id="tenant-a")
    token_a = issue_token(client)
    created = enroll(client, token_a)
    assert created.status_code == 201
    assert created.json()["tenant_id"] == "tenant-a"

    install_user(tenant_id="tenant-b")
    # B 租户看不到 A 的连接器。
    listing = client.get("/api/v1/connectors/")
    assert listing.json()["total"] == 0
    # A 的 token 在 B 调用者上下文注册仍归属 A（租户来自 token，而非调用者）。
    reused = enroll(client, issue_token(client))
    assert reused.status_code == 201
    assert reused.json()["tenant_id"] == "tenant-b"


# --- 注册：成功 / 旧路径关闭 / 各类拒绝 ---------------------------------------


def test_enroll_success_without_binding(client: TestClient) -> None:
    token = issue_token(client)
    response = enroll(client, token)
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "active"
    assert body["mtls_bound"] is False
    assert body["attestation_bound"] is False
    assert "enrollment_token" not in body
    assert "attestation_digest" not in body
    assert "private_key" not in body


def test_enroll_success_with_mtls_binding(client: TestClient) -> None:
    token = issue_token(client, mtls_certificate_fingerprint="sha256:cert")
    response = enroll(client, token, mtls_certificate_fingerprint="sha256:cert")
    assert response.status_code == 201
    assert response.json()["mtls_bound"] is True


def test_enroll_success_with_attestation_binding(client: TestClient) -> None:
    token = issue_token(
        client, attestation_nonce="nonce-1", attestation_digest="sha256:attest"
    )
    response = enroll(
        client,
        token,
        attestation_nonce="nonce-1",
        attestation_digest="sha256:attest",
    )
    assert response.status_code == 201
    body = response.json()
    assert body["attestation_bound"] is True
    assert "attestation_digest" not in body
    assert "nonce-1" not in str(body)


def test_old_direct_create_path_is_closed(client: TestClient) -> None:
    # 免 enrollment token 的旧直建路径已移除：仅 admin JWT 不得 201。
    response = client.post(
        "/api/v1/connectors/",
        json={
            "name": "rogue",
            "environment": "prod",
            "public_key_fingerprint": "sha256:rogue",
            "capabilities": ["ssh"],
        },
    )
    assert response.status_code in (404, 405)
    assert response.status_code != 201


def test_enroll_invalid_token(client: TestClient) -> None:
    response = enroll(client, "jge_does-not-exist")
    assert response.status_code == 401
    assert response.json()["code"] == "INVALID_ENROLLMENT_TOKEN"
    assert "jge_does-not-exist" not in response.text


def test_enroll_already_used(client: TestClient) -> None:
    token = issue_token(client)
    assert enroll(client, token).status_code == 201
    replay = enroll(client, token, name="koko-prod-2")
    assert replay.status_code == 409
    assert replay.json()["code"] == "ENROLLMENT_TOKEN_ALREADY_USED"


def test_enroll_expired_token(
    client: TestClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    token = issue_token(client)

    async def expire() -> None:
        async with session_factory() as session:
            await session.execute(
                update(ConnectorEnrollmentTokenRecord).values(
                    expires_at=datetime.now(UTC) - timedelta(seconds=1)
                )
            )
            await session.commit()

    asyncio.run(expire())
    response = enroll(client, token)
    assert response.status_code == 401
    assert response.json()["code"] == "ENROLLMENT_TOKEN_EXPIRED"


@pytest.mark.parametrize(
    ("bindings", "overrides", "code"),
    [
        ({"connector_name": "bound-name"}, {"name": "other-name"}, "ENROLLMENT_TOKEN_BINDING_MISMATCH"),
        ({"environment": "staging"}, {"environment": "prod"}, "ENROLLMENT_TOKEN_BINDING_MISMATCH"),
        (
            {"public_key_fingerprint": "sha256:expected"},
            {"public_key_fingerprint": "sha256:actual"},
            "ENROLLMENT_TOKEN_BINDING_MISMATCH",
        ),
        (
            {"mtls_certificate_fingerprint": "sha256:cert"},
            {"mtls_certificate_fingerprint": "sha256:other"},
            "ENROLLMENT_TOKEN_BINDING_MISMATCH",
        ),
        (
            {"attestation_nonce": "nonce-1", "attestation_digest": "sha256:attest"},
            {"attestation_nonce": "nonce-2", "attestation_digest": "sha256:attest"},
            "CONNECTOR_ATTESTATION_MISMATCH",
        ),
        (
            {"attestation_nonce": "nonce-1", "attestation_digest": "sha256:attest"},
            {"attestation_nonce": "nonce-1", "attestation_digest": "sha256:other"},
            "CONNECTOR_ATTESTATION_MISMATCH",
        ),
    ],
)
def test_enroll_binding_mismatch(
    client: TestClient, bindings: dict[str, object], overrides: dict[str, object], code: str
) -> None:
    token = issue_token(client, **bindings)
    response = enroll(client, token, **overrides)
    assert response.status_code in (400, 403)
    assert response.json()["code"] == code


def test_enroll_mtls_bound_but_missing(client: TestClient) -> None:
    token = issue_token(client, mtls_certificate_fingerprint="sha256:cert")
    response = enroll(client, token)  # 未提供 mtls
    assert response.status_code == 403
    assert response.json()["code"] == "ENROLLMENT_TOKEN_BINDING_MISMATCH"


def test_enroll_attestation_bound_but_missing(client: TestClient) -> None:
    token = issue_token(
        client, attestation_nonce="nonce-1", attestation_digest="sha256:attest"
    )
    response = enroll(client, token)
    assert response.status_code == 400
    assert response.json()["code"] == "CONNECTOR_ATTESTATION_REQUIRED"


def test_enroll_unbound_token_rejects_self_asserted_binding(client: TestClient) -> None:
    token = issue_token(client)
    mtls = enroll(client, token, mtls_certificate_fingerprint="sha256:cert")
    assert mtls.status_code == 403
    assert mtls.json()["code"] == "ENROLLMENT_TOKEN_BINDING_MISMATCH"
    attest = enroll(client, token, attestation_nonce="n", attestation_digest="sha256:a")
    assert attest.status_code == 403
    assert attest.json()["code"] == "ENROLLMENT_TOKEN_BINDING_MISMATCH"


def test_enroll_bad_fingerprint_format(client: TestClient) -> None:
    token = issue_token(client)
    bad_key = enroll(client, token, public_key_fingerprint="not-sha256")
    assert bad_key.status_code == 400
    assert bad_key.json()["code"] == "INVALID_CONNECTOR_FINGERPRINT"
    token2 = issue_token(client, mtls_certificate_fingerprint="sha256:cert")
    bad_mtls = enroll(client, token2, mtls_certificate_fingerprint="not-sha256")
    assert bad_mtls.status_code == 400
    assert bad_mtls.json()["code"] == "INVALID_CONNECTOR_MTLS_FINGERPRINT"


def test_failed_binding_does_not_consume_token(client: TestClient) -> None:
    token = issue_token(client, connector_name="bound-name")
    mismatch = enroll(client, token, name="wrong-name")
    assert mismatch.status_code == 403
    # 失败后原 token 仍可用于正确请求。
    ok = enroll(client, token, name="bound-name")
    assert ok.status_code == 201
    assert ok.json()["name"] == "bound-name"


def test_enroll_does_not_echo_token_on_error(client: TestClient) -> None:
    token = issue_token(client, connector_name="bound-name")
    response = enroll(client, token, name="wrong-name")
    assert token not in response.text


# --- 并发原子消费 -------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_enroll_only_one_wins(tmp_path: object) -> None:
    from pathlib import Path

    db_path = Path(str(tmp_path)) / "concurrent.sqlite"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}", connect_args={"timeout": 30}
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    install_db(factory)
    install_user()

    async with factory() as session:
        plaintext = "jge_concurrent-token"
        session.add(
            ConnectorEnrollmentTokenRecord(
                tenant_id="tenant-a",
                token_digest=hashlib.sha256(plaintext.encode()).hexdigest(),
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
        await session.commit()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        responses = await asyncio.gather(
            ac.post("/api/v1/connectors/enroll", json=enroll_payload(plaintext, name="c-1")),
            ac.post("/api/v1/connectors/enroll", json=enroll_payload(plaintext, name="c-2")),
        )
    statuses = sorted(response.status_code for response in responses)
    assert statuses == [201, 409], [r.text for r in responses]
    codes = {r.json().get("code") for r in responses if r.status_code == 409}
    assert codes == {"ENROLLMENT_TOKEN_ALREADY_USED"}

    async with factory() as session:
        connectors = (await session.execute(select(Connector))).scalars().all()
        assert len(connectors) == 1
        record = (
            await session.execute(select(ConnectorEnrollmentTokenRecord))
        ).scalar_one()
        assert record.used_at is not None
        assert record.used_by_connector_id == connectors[0].id

    app.dependency_overrides.clear()
    await engine.dispose()
