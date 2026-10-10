"""#t76 SAML2：HTTPS、证书验签、不自动开户、不回显断言。"""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from lxml import etree
from signxml import XMLSigner
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import auth as auth_api
from app.api import saml as saml_api
from app.core.database import Base, get_db, get_read_db
from app.core.deps import get_redis
from app.core.security import hash_password
from app.main import app
from app.models.saml import SamlProvider
from app.models.user import User
from app.services.saml_auth import (
    parse_verified_username,
    validate_idp_certificate,
    validate_sso_url,
)

SAML_PROTOCOL = "urn:oasis:names:tc:SAML:2.0:protocol"
SAML_ASSERTION = "urn:oasis:names:tc:SAML:2.0:assertion"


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


def _material() -> tuple[str, bytes]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "idp.test")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return cert_pem, key_pem


def _signed_response(*, key_pem: bytes, cert_pem: str, request_id: str, username: str, recipient: str) -> str:
    now = datetime.now(UTC)
    later = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    earlier = (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    response = etree.Element(
        f"{{{SAML_PROTOCOL}}}Response",
        ID="_response1",
        InResponseTo=request_id,
        Version="2.0",
    )
    status = etree.SubElement(response, f"{{{SAML_PROTOCOL}}}Status")
    code = etree.SubElement(status, f"{{{SAML_PROTOCOL}}}StatusCode")
    code.set("Value", "urn:oasis:names:tc:SAML:2.0:status:Success")
    assertion = etree.SubElement(response, f"{{{SAML_ASSERTION}}}Assertion", ID="_assert1")
    name_id = etree.SubElement(assertion, f"{{{SAML_ASSERTION}}}NameID")
    name_id.text = username
    subject = etree.SubElement(assertion, f"{{{SAML_ASSERTION}}}Subject")
    confirmation = etree.SubElement(subject, f"{{{SAML_ASSERTION}}}SubjectConfirmation")
    data = etree.SubElement(confirmation, f"{{{SAML_ASSERTION}}}SubjectConfirmationData")
    data.set("Recipient", recipient)
    data.set("NotOnOrAfter", later)
    conditions = etree.SubElement(
        assertion,
        f"{{{SAML_ASSERTION}}}Conditions",
        NotBefore=earlier,
        NotOnOrAfter=later,
    )
    restriction = etree.SubElement(conditions, f"{{{SAML_ASSERTION}}}AudienceRestriction")
    audience = etree.SubElement(restriction, f"{{{SAML_ASSERTION}}}Audience")
    audience.text = "janusgate"
    signed_assertion = XMLSigner(
        signature_algorithm="rsa-sha256",
        digest_algorithm="sha256",
        c14n_algorithm="http://www.w3.org/2001/10/xml-exc-c14n#",
    ).sign(assertion, key=key_pem, cert=cert_pem.encode(), reference_uri="#_assert1", id_attribute="ID")
    response.replace(assertion, signed_assertion)
    return base64.b64encode(etree.tostring(response)).decode()


def test_saml_rejects_http_sso_and_private_keys() -> None:
    with pytest.raises(ValueError, match="SAML_SSO_MUST_BE_HTTPS"):
        validate_sso_url("http://idp.example.test/sso")
    with pytest.raises(ValueError, match="SAML_CERTIFICATE_INVALID"):
        validate_idp_certificate("-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----")


def test_signed_assertion_returns_username_and_tamper_fails() -> None:
    cert_pem, key_pem = _material()
    recipient = "http://testserver/api/v1/auth/saml/acs"
    encoded = _signed_response(
        key_pem=key_pem,
        cert_pem=cert_pem,
        request_id="_req1",
        username="alice",
        recipient=recipient,
    )
    xml = base64.b64decode(encoded)
    assert parse_verified_username(
        xml_bytes=xml,
        certificate_pem=cert_pem,
        expected_request_id="_req1",
        audience="janusgate",
        recipient=recipient,
    ) == "alice"
    tampered = xml.replace(b"alice", b"bob")
    with pytest.raises(ValueError, match="SAML_SIGNATURE_INVALID"):
        parse_verified_username(
            xml_bytes=tampered,
            certificate_pem=cert_pem,
            expected_request_id="_req1",
            audience="janusgate",
            recipient=recipient,
        )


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
async def test_saml_acs_binds_existing_user_without_echoing_assertion(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cert_pem, key_pem = _material()

    async def override_db():
        async with session_factory() as session:
            yield session

    async def _allow(*_args: object, **_kwargs: object) -> None:
        return None

    async def _tokens(_db: object, account: User, *, extra: dict[str, object] | None = None) -> dict[str, object]:
        del extra
        return {"sub": str(account.id), "username": account.username, "permissions": ["assets:read"]}

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    redis = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: redis
    monkeypatch.setattr(saml_api, "_enforce_login_acl", _allow)
    monkeypatch.setattr(auth_api, "_token_data_for_user", _tokens)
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
        session.add(
            SamlProvider(
                id="saml1",
                tenant_id="tenant-a",
                enabled=True,
                display_name="公司 SAML",
                sso_url="https://idp.example.test/sso",
                certificate_pem=cert_pem,
            )
        )
        await session.commit()

    with TestClient(app) as client:
        start = client.get("/api/v1/auth/saml/start?tenant_id=tenant-a&next=//evil.example", follow_redirects=False)
        assert start.status_code == 302
        assert start.headers["location"].startswith("https://idp.example.test/sso?")
        assert "evil.example" not in start.headers["location"]
        state_key = next(key for key in redis.values if key.startswith("saml:state:"))
        state = json.loads(redis.values[state_key])
        relay = state_key.removeprefix("saml:state:")
        encoded = _signed_response(
            key_pem=key_pem,
            cert_pem=cert_pem,
            request_id=state["request_id"],
            username="alice",
            recipient=state["acs_url"],
        )
        callback = client.post(
            "/api/v1/auth/saml/acs",
            data={"SAMLResponse": encoded, "RelayState": relay},
            follow_redirects=False,
        )

    app.dependency_overrides.clear()
    assert callback.status_code == 302
    assert "provider=saml" in callback.headers["location"]
    assert "alice" not in callback.headers["location"]
    assert encoded[:40] not in callback.headers["location"]
