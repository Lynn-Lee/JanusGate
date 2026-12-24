"""Keycloak-style assertion signing and SP-initiated login with a local test IdP."""

import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import select

from app.core.database import get_db, get_read_db
from app.core.deps import current_user, get_redis
from app.main import app
from app.models.audit import AuditEventModel
from app.models.user import User
from tests.memory_redis import MemoryRedis
from tests.test_saml_auth import ISSUER, _material, _signed_response
from tests.test_saml_auth import session_factory as session_factory


@pytest.fixture
async def sp(session_factory):
    async def db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_read_db] = db
    app.dependency_overrides[current_user] = lambda: {
        "id": "admin", "tenant_id": "test", "permissions": ["auth-providers:manage"],
    }
    redis = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: redis
    async with session_factory.begin() as session:
        for name in ("jgtqa", "disabled", "mfa"):
            session.add(User(username=name, tenant_id="test", password_hash="unused",
                             is_active=name != "disabled", totp_enabled=name == "mfa"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://sp.test/api/v1/auth/saml/",
    ) as client:
        yield client, redis


async def configure(sp, cert):
    client, _ = sp
    result = await client.put("settings", json={
        "enabled": True, "display_name": "Test realm", "sso_url": f"{ISSUER}/protocol/saml",
        "certificate_pem": cert, "idp_entity_id": ISSUER,
    })
    assert result.status_code == 200 and result.json()["certificate_configured"]
    assert "BEGIN CERTIFICATE" not in result.text


async def login(sp, material, username="jgtqa", **options):
    client, redis = sp
    start = await client.get("start", params={"tenant_id": "test"})
    assert start.status_code == 302
    relay = parse_qs(urlsplit(start.headers["location"]).query)["RelayState"][0]
    state = json.loads(redis.values["saml:state:" + relay])
    cert, key = material
    form = {
        "RelayState": relay,
        "SAMLResponse": _signed_response(
            key_pem=key, cert_pem=cert, username=username, request_id=state["request_id"],
            recipient=state["acs_url"], **options,
        ),
    }
    callback = await client.post("acs", data=form)
    assert callback.status_code == 302
    assert "saml:state:" + relay not in redis.values
    return callback.headers["location"], form


async def exchange(sp, location):
    client, _ = sp
    query = parse_qs(urlsplit(location).query)
    assert query.get("provider") == ["saml"]
    result = await client.post("exchange", json={"ticket": query["ticket"][0]})
    assert result.status_code == 200
    return result


@pytest.mark.parametrize(("algorithm", "name_format"), [
    ("rsa-sha256", "2.0:nameid-format:persistent"),
    ("ecdsa-sha256", "1.1:nameid-format:emailAddress"),
    ("rsa-sha256", "1.1:nameid-format:unspecified"),
])
async def test_signed_login_and_audit(sp, audit_db, caplog, algorithm, name_format):
    material = _material(algorithm)
    await configure(sp, material[0])
    location, form = await login(
        sp, material, algorithm=algorithm, name_format="urn:oasis:names:tc:SAML:" + name_format,
    )
    result = await exchange(sp, location)
    assert result.json()["access_token"]
    async with audit_db() as ledger:
        event = (await ledger.scalars(select(AuditEventModel).where(
            AuditEventModel.event_type == "auth.login.succeeded",
        ))).one()
        assert event.actor_username == "jgtqa" and event.event_metadata["method"] == "saml"
    for marker in ("PRIVATE KEY", "SubjectConfirmationData", form["SAMLResponse"][:48],
                   material[1].decode().splitlines()[1]):
        assert marker not in location + result.text + caplog.text + str(event.event_metadata)


async def test_realm_certificate_rotation_and_failure_redaction(sp, caplog):
    await configure(sp, _material()[0])
    rotated = _material()
    failed, form = await login(sp, rotated)
    assert "error=" in failed and "ticket=" not in failed
    assert "SAML_SIGNATURE_INVALID" in caplog.text
    for marker in ("jgtqa", "PRIVATE KEY", "SubjectConfirmationData", form["SAMLResponse"][:48],
                   rotated[1].decode().splitlines()[1]):
        assert marker not in failed + caplog.text
    await configure(sp, rotated[0])
    success, _ = await login(sp, rotated)
    assert (await exchange(sp, success)).json()["access_token"]


@pytest.mark.parametrize("username", ["unknown", "disabled"])
async def test_existing_active_user_required(sp, session_factory, username):
    material = _material()
    await configure(sp, material[0])
    location, _ = await login(sp, material, username)
    assert "error=" in location and "ticket=" not in location
    async with session_factory() as db:
        assert set(await db.scalars(select(User.username))) == {"jgtqa", "disabled", "mfa"}


async def test_mfa_exchange_requires_second_factor(sp):
    material = _material()
    await configure(sp, material[0])
    location, _ = await login(sp, material, "mfa")
    data = (await exchange(sp, location)).json()
    assert data["requires_2fa"] and data["mfa_method"] == "totp"
    assert data["two_fa_token"] and not data.get("access_token")


@pytest.mark.parametrize("case", ["S1-R0", "S1-R1"])
async def test_only_one_ticket_for_assertion_id_and_relay_state(sp, case):
    client, redis = sp
    material = _material()
    await configure(sp, material[0])
    first, form = await login(sp, material)
    assert "ticket=" in first
    if case == "S1-R0":
        # New request binding, same assertion ID. Only the ID check should reject it.
        second, fresh = await login(sp, material)
        assert form["RelayState"] != fresh["RelayState"]
    else:
        second = (await client.post("acs", data=form)).headers["location"]
    assert "error=" in second and "ticket=" not in second
    assert sum(key.startswith("saml:ticket:") for key in redis.values) == 1
