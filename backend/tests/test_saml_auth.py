"""#t76 SAML2：HTTPS、证书验签、不自动开户、不回显断言。"""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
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
    parse_verified_assertion,
    validate_idp_certificate,
    validate_sso_url,
)
from tests.memory_redis import MemoryRedis

SAML_PROTOCOL = "urn:oasis:names:tc:SAML:2.0:protocol"
SAML_ASSERTION = "urn:oasis:names:tc:SAML:2.0:assertion"


ISSUER = "https://idp.example.test/realms/example"


def _material(algorithm: str = "rsa-sha256") -> tuple[str, bytes]:
    key = (ec.generate_private_key(ec.SECP256R1()) if algorithm == "ecdsa-sha256"
           else rsa.generate_private_key(public_exponent=65537, key_size=2048))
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


def _signed_response(
    *, key_pem: bytes, cert_pem: str, request_id: str, username: str, recipient: str,
    invalid: str = "", algorithm: str = "rsa-sha256", now: datetime | None = None,
    name_format: str = "urn:oasis:names:tc:SAML:2.0:nameid-format:persistent",
    start_seconds: int = -120, end_seconds: int = 300, confirmation_seconds: int = 300,
) -> str:
    now = now or datetime.now(UTC)
    later = (now + timedelta(seconds=end_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
    earlier = (now + timedelta(seconds=start_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
    response = etree.Element(
        f"{{{SAML_PROTOCOL}}}Response",
        ID="_response1",
        InResponseTo=request_id,
        Destination=recipient,
        Version="2.0",
    )
    etree.SubElement(response, f"{{{SAML_ASSERTION}}}Issuer").text = ISSUER
    status = etree.SubElement(response, f"{{{SAML_PROTOCOL}}}Status")
    code = etree.SubElement(status, f"{{{SAML_PROTOCOL}}}StatusCode")
    code.set("Value", "urn:oasis:names:tc:SAML:2.0:status:Success")
    assertion = etree.SubElement(response, f"{{{SAML_ASSERTION}}}Assertion", ID="_assert1")
    etree.SubElement(assertion, f"{{{SAML_ASSERTION}}}Issuer").text = "other" if invalid == "issuer" else ISSUER
    subject = etree.SubElement(assertion, f"{{{SAML_ASSERTION}}}Subject")
    name_id = etree.SubElement(subject, f"{{{SAML_ASSERTION}}}NameID", Format=name_format)
    name_id.text = username
    confirmation = etree.SubElement(subject, f"{{{SAML_ASSERTION}}}SubjectConfirmation")
    confirmation.set("Method", "urn:oasis:names:tc:SAML:2.0:cm:bearer")
    data = etree.SubElement(confirmation, f"{{{SAML_ASSERTION}}}SubjectConfirmationData")
    data.set("InResponseTo", "_other" if invalid == "request" else request_id)
    data.set("Recipient", recipient)
    data.set("NotOnOrAfter", (now + timedelta(seconds=confirmation_seconds)).isoformat())
    conditions = etree.SubElement(
        assertion,
        f"{{{SAML_ASSERTION}}}Conditions",
        NotBefore=earlier,
        NotOnOrAfter=later,
    )
    restriction = etree.SubElement(conditions, f"{{{SAML_ASSERTION}}}AudienceRestriction")
    audience = etree.SubElement(restriction, f"{{{SAML_ASSERTION}}}Audience")
    audience.text = "janusgate"
    if invalid == "audience":
        other = etree.SubElement(conditions, f"{{{SAML_ASSERTION}}}AudienceRestriction")
        etree.SubElement(other, f"{{{SAML_ASSERTION}}}Audience").text = "other"
    if invalid == "early":
        conditions.set("NotBefore", later)
    if invalid == "expired":
        conditions.set("NotOnOrAfter", (now - timedelta(minutes=2)).isoformat())
    if invalid == "recipient":
        data.set("Recipient", "other")
    if invalid == "missing":
        del data.attrib["InResponseTo"]
    if invalid == "padding":
        for tag in ("Issuer", "Audience", "NameID"):
            for element in response.iter(f"{{{SAML_ASSERTION}}}{tag}"):
                element.text = f"  {element.text}\n"
    signed_assertion = XMLSigner(
        signature_algorithm=algorithm,
        digest_algorithm="sha256",
        c14n_algorithm="http://www.w3.org/2001/10/xml-exc-c14n#",
    ).sign(assertion, key=key_pem, cert=cert_pem.encode(), reference_uri="#_assert1", id_attribute="ID")
    response.replace(assertion, signed_assertion)
    return base64.b64encode(etree.tostring(response)).decode()


def test_signed_text_normalizes_padding_and_issuer_comments():
    cert, key = _material()
    raw = base64.b64decode(_signed_response(
        key_pem=key, cert_pem=cert, request_id="_q", username="alice",
        recipient="https://sp/acs", invalid="padding",
    ))
    xml = raw.replace(ISSUER.encode(), b"<!--issuer-->" + ISSUER.encode()).replace(
        b"janusgate\n", b"janus<!--separator-->gate\n"
    )
    args = {"expected_issuer": ISSUER, "certificate_pem": cert, "expected_request_id": "_q",
            "audience": "janusgate", "recipient": "https://sp/acs"}
    assert parse_verified_assertion(xml_bytes=xml, **args).username == "alice"
    with pytest.raises(ValueError, match="SAML_ISSUER_INVALID"):
        parse_verified_assertion(xml_bytes=xml.replace(ISSUER.encode(), ISSUER.encode() + b"<!--x-->other", 1), **args)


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
    assert parse_verified_assertion(
        expected_issuer=ISSUER,
        xml_bytes=xml,
        certificate_pem=cert_pem,
        expected_request_id="_req1",
        audience="janusgate",
        recipient=recipient,
    ).username == "alice"
    tampered = xml.replace(b"alice", b"bob")
    with pytest.raises(ValueError, match="SAML_SIGNATURE_INVALID"):
        parse_verified_assertion(
            expected_issuer=ISSUER,
            xml_bytes=tampered,
            certificate_pem=cert_pem,
            expected_request_id="_req1",
            audience="janusgate",
            recipient=recipient,
        )


@pytest.mark.parametrize("invalid", [
    "before", "after", "nested", "outer_name", "outer_request", "issuer",
    "request", "missing", "audience", "early", "expired", "recipient",
])
def test_invalid_assertion_or_envelope_rejected(invalid: str) -> None:
    cert, key = _material()
    recipient = "https://sp.test/acs"
    root = etree.fromstring(base64.b64decode(_signed_response(
        key_pem=key, cert_pem=cert, request_id="_request", username="alice",
        recipient=recipient, invalid=invalid,
    )))
    extra = etree.Element(f"{{{SAML_ASSERTION}}}Assertion")
    if invalid == "before":
        root.insert(1, extra)
    elif invalid == "after":
        root.append(extra)
    elif invalid == "nested":
        root[-1].append(extra)
    elif invalid == "outer_name":
        etree.SubElement(root, f"{{{SAML_ASSERTION}}}NameID").text = "other"
    elif invalid == "outer_request":
        root.set("InResponseTo", "_other")
    with pytest.raises(ValueError):
        parse_verified_assertion(
            xml_bytes=etree.tostring(root), certificate_pem=cert, expected_request_id="_request",
            expected_issuer=ISSUER,
            audience="janusgate", recipient=recipient,
        )


def test_only_verifier_result_supplies_identity(monkeypatch) -> None:
    cert, key = _material()
    xml = base64.b64decode(_signed_response(
        key_pem=key, cert_pem=cert, request_id="_request", username="alice",
        recipient="https://sp.test/acs",
    ))
    signed = etree.fromstring(xml)[-1]
    signed.find(f"{{{SAML_ASSERTION}}}Subject/{{{SAML_ASSERTION}}}NameID").text = "verified"
    signed.set("ID", "_verified")
    monkeypatch.setattr(
        "app.services.saml_auth.XMLVerifier.verify",
        lambda *args, **kwargs: SimpleNamespace(signed_xml=signed),
    )
    result = parse_verified_assertion(
        xml_bytes=xml, certificate_pem=cert, expected_request_id="_request",
        expected_issuer=ISSUER, audience="janusgate", recipient="https://sp.test/acs",
    )
    assert (result.username, result.assertion_id) == ("verified", "_verified")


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
                idp_entity_id=ISSUER,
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
        assert state_key not in redis.values
        replay_key = next(k for k in redis.ttls if k.startswith("saml:assertion:"))
        assert 300 <= redis.ttls[replay_key] <= 360
        # 单独验证断言去重，即使请求状态仍可用也不再签发票据。
        redis.values[state_key] = json.dumps(state)
        replay = client.post(
            "/api/v1/auth/saml/acs", data={"SAMLResponse": encoded, "RelayState": relay},
            follow_redirects=False,
        )
        assert "error=" in replay.headers["location"]
        assert sum(k.startswith("saml:ticket:") for k in redis.values) == 1

    app.dependency_overrides.clear()
    assert callback.status_code == 302
    assert "provider=saml" in callback.headers["location"]
    assert "alice" not in callback.headers["location"]
    assert encoded[:40] not in callback.headers["location"]
