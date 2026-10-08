# ruff: noqa: E402, I001
"""#t71 M3：PostgreSQL Simple Query 代理通道端到端与安全回归测试。"""

from __future__ import annotations

import asyncio
import base64
import secrets
import datetime
import ipaddress
import ssl
import struct
import tempfile
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.api.sessions.service import ConnectorDispatchRequest
from app.connectors.command_policy import CommandPolicyGuard, InMemoryCommandAuditSink
from app.connectors.session_runtime import (
    ConnectorSessionMode,
    ConnectorSessionRuntime,
    InMemorySessionConnectionResolver,
    SessionConnectionSpec,
)
from app.connectors.db_channel_errors import DB_CONNECT_DENIED_COPY, DB_TLS_CA_DENIED_COPY
from app.connectors.postgres_proxy import (
    PostgresChannelError,
    PostgresCredential,
    PostgresQueryChannel,
    PostgresTarget,
    _pack_message,
    _read_message,
    _scram_client_final,
    _ScramClientState,
    _scram_h,
    _scram_hi,
    _scram_hmac,
    _scram_xor,
)
from app.connectors.ssh_channel import CommandEvent
from app.models.acl import CommandFilterAction
from app.policy.schemas import (
    CommandDecisionResponse,
    CommandFilterEffect,
    MaskingResponse,
    ResourceRef,
    SubjectRef,
)


@dataclass
class _FakePolicy:
    effect: CommandFilterEffect = CommandFilterEffect.ALLOW
    reason: str = "COMMAND_ACCEPTED_BY_DEFAULT"
    mask_replace: tuple[str, str] | None = None

    def evaluate_command(self, request):
        return CommandDecisionResponse(
            effect=self.effect,
            action=(
                CommandFilterAction.REJECT
                if self.effect is CommandFilterEffect.DENY
                else CommandFilterAction.ACCEPT
            ),
            reason_code=self.reason,
            explain_trace=["test"],
            audit_event_id="pde_test",
        )

    def mask(self, request):
        text = request.text
        if self.mask_replace is not None:
            text = text.replace(self.mask_replace[0], self.mask_replace[1])
        return MaskingResponse(
            masked_text=text,
            redaction_count=1 if self.mask_replace else 0,
            explain_trace=[],
            audit_event_id="pde_mask",
        )


def _guard(policy: _FakePolicy) -> CommandPolicyGuard:
    return CommandPolicyGuard(
        policy,
        subject=SubjectRef(id="u1", tenant_id="t1"),
        resource=ResourceRef(id="a1", type="asset", tenant_id="t1"),
        account_id="acct",
        audit_sink=InMemoryCommandAuditSink(),
    )


@dataclass
class _RecordingSink:
    events: list[CommandEvent] = field(default_factory=list)

    async def emit(self, event: CommandEvent) -> None:
        self.events.append(event)


@dataclass
class _CapturedStartup:
    user: str
    database: str
    password: str | None


def _self_signed_cert() -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                    x509.DNSName("localhost"),
                ]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode()
    return cert_pem, key_pem


def _server_ssl_context(cert_pem: str, key_pem: str) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".pem") as cert_file:
        cert_file.write(cert_pem)
        cert_path = cert_file.name
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".pem") as key_file:
        key_file.write(key_pem)
        key_path = key_file.name
    context.load_cert_chain(cert_path, key_path)
    Path(cert_path).unlink(missing_ok=True)
    Path(key_path).unlink(missing_ok=True)
    return context


async def _pg_session(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    captured: list[_CapturedStartup],
) -> None:
    (length,) = struct.unpack("!I", await reader.readexactly(4))
    payload = await reader.readexactly(length - 4)
    idx = 4
    user = "postgres"
    database = "postgres"
    while idx < len(payload):
        end = payload.find(b"\x00", idx)
        if end == -1:
            break
        key = payload[idx:end].decode("ascii")
        idx = end + 1
        end = payload.find(b"\x00", idx)
        if end == -1:
            break
        value = payload[idx:end].decode("utf-8")
        idx = end + 1
        if key == "user":
            user = value
        elif key == "database":
            database = value

    password: str | None = None
    writer.write(_pack_message(b"R", struct.pack("!I", 3)))
    await writer.drain()
    msg_type, auth_payload = await _read_message(reader)
    if msg_type == b"p":
        password = auth_payload.rstrip(b"\x00").decode("utf-8")
    captured.append(_CapturedStartup(user=user, database=database, password=password))

    writer.write(_pack_message(b"R", struct.pack("!I", 0)))
    await writer.drain()
    writer.write(_pack_message(b"Z", b"I"))
    await writer.drain()

    while True:
        try:
            msg_type, query_payload = await _read_message(reader)
        except asyncio.IncompleteReadError:
            break
        if msg_type == b"Q":
            sql = query_payload.rstrip(b"\x00").decode("utf-8")
            if "fail" in sql.lower():
                writer.write(
                    _pack_message(
                        b"E",
                        b"SERROR\x00C42501\x00Mpermission denied\x00\x00",
                    )
                )
                await writer.drain()
                writer.write(_pack_message(b"Z", b"E"))
                await writer.drain()
                continue
            if sql.strip().upper().startswith("SELECT"):
                writer.write(
                    _pack_message(
                        b"T",
                        struct.pack("!h", 1)
                        + b"col\x00"
                        + struct.pack("!h", 0)
                        + struct.pack("!I", 25)
                        + b"\x00",
                    )
                )
                await writer.drain()
                writer.write(
                    _pack_message(
                        b"D",
                        struct.pack("!h", 1) + struct.pack("!i", 7) + b"row-one",
                    )
                )
                await writer.drain()
            writer.write(_pack_message(b"C", b"SELECT 1\x00"))
            await writer.drain()
            writer.write(_pack_message(b"Z", b"I"))
            await writer.drain()
        elif msg_type == b"X":
            break
    writer.close()
    await writer.wait_closed()


async def _pg_handler(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    captured: list[_CapturedStartup],
) -> None:
    await _pg_session(reader, writer, captured=captured)


@pytest.fixture
async def pg_server() -> AsyncIterator[tuple[str, int, list[_CapturedStartup]]]:
    captured: list[_CapturedStartup] = []
    server = await asyncio.start_server(
        lambda r, w: _pg_handler(r, w, captured=captured),
        host="127.0.0.1",
        port=0,
    )
    host, port = server.sockets[0].getsockname()[:2]
    try:
        yield host, port, captured
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_postgres_run_query_emits_command_event(pg_server) -> None:
    host, port, captured = pg_server
    sink = _RecordingSink()
    channel = await PostgresQueryChannel.open(
        PostgresTarget(host=host, port=port, database="appdb", username="alice"),
        PostgresCredential(password="s3cret"),
        policy=_guard(_FakePolicy()),
    )
    event = await channel.run_query("SELECT 1", sink, sequence=1)
    assert event.command == "SELECT 1"
    assert event.exit_code == 0
    assert "row-one" in event.output_excerpt
    assert sink.events[0] is event
    assert captured[0].user == "alice"
    assert captured[0].database == "appdb"
    assert captured[0].password == "s3cret"


@pytest.mark.asyncio
async def test_postgres_password_not_in_credential_repr() -> None:
    cred = PostgresCredential(password="top-secret")
    assert "top-secret" not in repr(cred)


@pytest.mark.asyncio
async def test_postgres_command_denied_before_connect(pg_server) -> None:
    host, port, captured = pg_server
    channel = await PostgresQueryChannel.open(
        PostgresTarget(host=host, port=port, database="appdb", username="alice"),
        PostgresCredential(password="s3cret"),
        policy=_guard(_FakePolicy(effect=CommandFilterEffect.DENY, reason="SQL_DENIED")),
    )
    sink = _RecordingSink()
    with pytest.raises(PostgresChannelError, match="PG_COMMAND_DENIED"):
        await channel.run_query("SELECT 1", sink, sequence=1)
    assert sink.events == []
    assert captured == []


@pytest.mark.asyncio
async def test_postgres_error_response_maps_nonzero_exit(pg_server) -> None:
    host, port, _ = pg_server
    sink = _RecordingSink()
    channel = await PostgresQueryChannel.open(
        PostgresTarget(host=host, port=port, database="appdb", username="alice"),
        PostgresCredential(password="s3cret"),
        policy=_guard(_FakePolicy()),
    )
    event = await channel.run_query("SELECT fail", sink, sequence=2)
    assert event.exit_code == 1
    assert "permission denied" in event.output_excerpt


@pytest.mark.asyncio
async def test_postgres_query_result_is_masked(pg_server) -> None:
    host, port, _ = pg_server
    sink = _RecordingSink()
    channel = await PostgresQueryChannel.open(
        PostgresTarget(host=host, port=port, database="appdb", username="alice"),
        PostgresCredential(password="s3cret"),
        policy=_guard(_FakePolicy(mask_replace=("row-one", "***"))),
    )
    event = await channel.run_query("SELECT 1", sink, sequence=1)
    assert "***" in event.output_excerpt
    assert "row-one" not in event.output_excerpt


@pytest.mark.asyncio
async def test_postgres_tls_required_without_ca_rejects() -> None:
    with pytest.raises(PostgresChannelError, match="PG_TLS_CA_MISSING"):
        await PostgresQueryChannel.open(
            PostgresTarget(
                host="127.0.0.1",
                port=5432,
                database="appdb",
                username="alice",
                require_tls=True,
            ),
            PostgresCredential(password="s3cret"),
            policy=_guard(_FakePolicy()),
        )


@pytest.mark.asyncio
async def test_postgres_tls_query_with_pinned_ca() -> None:
    cert_pem, key_pem = _self_signed_cert()
    captured: list[_CapturedStartup] = []
    server_ssl = _server_ssl_context(cert_pem, key_pem)

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        header = await reader.readexactly(8)
        _length, code = struct.unpack("!II", header)
        assert code == 80877103
        writer.write(b"S")
        await writer.drain()
        await writer.start_tls(server_ssl)
        await _pg_session(reader, writer, captured=captured)

    server = await asyncio.start_server(handler, host="127.0.0.1", port=0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        channel = await PostgresQueryChannel.open(
            PostgresTarget(
                host=host,
                port=port,
                database="appdb",
                username="alice",
                require_tls=True,
                server_ca=cert_pem,
            ),
            PostgresCredential(password="s3cret"),
            policy=_guard(_FakePolicy()),
        )
        event = await asyncio.wait_for(
            channel.run_query("SELECT 1", _RecordingSink(), sequence=1),
            timeout=10,
        )
        assert event.exit_code == 0
        assert "row-one" in event.output_excerpt
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_session_runtime_opens_postgres_channel(pg_server) -> None:
    host, port, _ = pg_server
    resolver = InMemorySessionConnectionResolver()
    resolver.register(
        tenant_id="t1",
        asset_id="a1",
        account_id="acct",
        protocol="postgresql",
        spec=SessionConnectionSpec(
            mode=ConnectorSessionMode.DB_POSTGRESQL,
            postgres_target=PostgresTarget(
                host=host, port=port, database="appdb", username="alice"
            ),
            postgres_credential=PostgresCredential(password="s3cret"),
        ),
    )
    runtime = ConnectorSessionRuntime(resolver, command_policy=_guard(_FakePolicy()))
    record = await runtime.open(
        ConnectorDispatchRequest(
            session_id="sess-db",
            connector_id="conn-1",
            tenant_id="t1",
            subject_id="u1",
            asset_id="a1",
            account_id="acct",
            protocol="postgresql",
        )
    )
    assert record.mode is ConnectorSessionMode.DB_POSTGRESQL
    event = await record.channel.run_query("SELECT 1", _RecordingSink(), sequence=0)
    assert event.exit_code == 0
    await runtime.close(record.connector_session_id)



# ---------------------------------------------------------------------------
# #t71 SCRAM-SHA-256 fake server + regressions
# ---------------------------------------------------------------------------


def _scram_server_stored(password: str, salt: bytes, iterations: int) -> tuple[bytes, bytes]:
    salted = _scram_hi(password.encode("utf-8"), salt, iterations)
    client_key = _scram_hmac(salted, b"Client Key")
    stored_key = _scram_h(client_key)
    server_key = _scram_hmac(salted, b"Server Key")
    return stored_key, server_key


async def _pg_scram_session(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    captured: list[_CapturedStartup],
    password: str = "s3cret",
) -> None:
    (length,) = struct.unpack("!I", await reader.readexactly(4))
    payload = await reader.readexactly(length - 4)
    idx = 4
    user = "postgres"
    database = "postgres"
    while idx < len(payload):
        end = payload.find(b"\x00", idx)
        if end == -1:
            break
        key = payload[idx:end].decode("ascii")
        idx = end + 1
        end = payload.find(b"\x00", idx)
        if end == -1:
            break
        value = payload[idx:end].decode("utf-8")
        idx = end + 1
        if key == "user":
            user = value
        elif key == "database":
            database = value

    # AuthenticationSASL
    writer.write(_pack_message(b"R", struct.pack("!I", 10) + b"SCRAM-SHA-256\x00\x00"))
    await writer.drain()

    msg_type, init_payload = await _read_message(reader)
    assert msg_type == b"p"
    assert init_payload.startswith(b"SCRAM-SHA-256\x00")
    rest = init_payload[len(b"SCRAM-SHA-256\x00") :]
    (client_first_len,) = struct.unpack("!i", rest[:4])
    client_first = rest[4 : 4 + client_first_len]
    assert client_first.startswith(b"n,,")
    client_first_bare = client_first[3:]
    client_nonce = client_first_bare.split(b"r=", 1)[1]

    salt = secrets.token_bytes(16)
    iterations = 4096
    server_nonce = client_nonce + base64.b64encode(secrets.token_bytes(12))
    server_first = (
        b"r="
        + server_nonce
        + b",s="
        + base64.b64encode(salt)
        + b",i="
        + str(iterations).encode("ascii")
    )
    writer.write(_pack_message(b"R", struct.pack("!I", 11) + server_first))
    await writer.drain()

    msg_type, final_payload = await _read_message(reader)
    assert msg_type == b"p"
    # client-final: c=...,r=...,p=...
    attrs = {}
    for part in final_payload.split(b","):
        if b"=" in part:
            k, v = part.split(b"=", 1)
            attrs[k] = v
    proof_b64 = attrs[b"p"]
    client_proof = base64.b64decode(proof_b64)
    client_final_without_proof = b"c=" + attrs[b"c"] + b",r=" + attrs[b"r"]
    auth_message = client_first_bare + b"," + server_first + b"," + client_final_without_proof
    stored_key, server_key = _scram_server_stored(password, salt, iterations)
    client_signature = _scram_hmac(stored_key, auth_message)
    client_key = _scram_xor(client_proof, client_signature)
    if _scram_h(client_key) != stored_key:
        writer.write(
            _pack_message(b"E", b"SFATAL\x00C28P01\x00Mpassword authentication failed\x00\x00")
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()
        return
    server_signature = _scram_hmac(server_key, auth_message)
    writer.write(_pack_message(b"R", struct.pack("!I", 12) + b"v=" + base64.b64encode(server_signature)))
    await writer.drain()
    writer.write(_pack_message(b"R", struct.pack("!I", 0)))
    await writer.drain()
    writer.write(_pack_message(b"Z", b"I"))
    await writer.drain()

    captured.append(_CapturedStartup(user=user, database=database, password=None))

    while True:
        try:
            msg_type, query_payload = await _read_message(reader)
        except asyncio.IncompleteReadError:
            break
        if msg_type == b"Q":
            sql = query_payload.rstrip(b"\x00").decode("utf-8")
            if sql.strip().upper().startswith("SELECT"):
                writer.write(
                    _pack_message(
                        b"D",
                        struct.pack("!h", 1) + struct.pack("!i", 7) + b"row-one",
                    )
                )
                await writer.drain()
            writer.write(_pack_message(b"C", b"SELECT 1\x00"))
            await writer.drain()
            writer.write(_pack_message(b"Z", b"I"))
            await writer.drain()
        elif msg_type == b"X":
            break
    writer.close()
    await writer.wait_closed()


@pytest.mark.asyncio
async def test_postgres_scram_sha256_query_emits_masked_command_event() -> None:
    captured: list[_CapturedStartup] = []

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await _pg_scram_session(reader, writer, captured=captured)

    server = await asyncio.start_server(handler, host="127.0.0.1", port=0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        channel = await PostgresQueryChannel.open(
            PostgresTarget(host=host, port=port, database="appdb", username="alice"),
            PostgresCredential(password="s3cret"),
            policy=_guard(_FakePolicy(mask_replace=("row-one", "***"))),
        )
        event = await channel.run_query("SELECT 1", _RecordingSink(), sequence=1)
        assert event.exit_code == 0
        assert "***" in event.output_excerpt
        assert "row-one" not in event.output_excerpt
        assert captured[0].user == "alice"
        assert captured[0].password is None  # SCRAM 不传明文口令
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_postgres_unsupported_auth_fail_closed() -> None:
    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        (length,) = struct.unpack("!I", await reader.readexactly(4))
        await reader.readexactly(length - 4)
        # MD5 (type 5) — 本刀 Out
        writer.write(_pack_message(b"R", struct.pack("!I", 5) + b"abcd"))
        await writer.drain()
        await asyncio.sleep(0.05)
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(handler, host="127.0.0.1", port=0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        channel = await PostgresQueryChannel.open(
            PostgresTarget(host=host, port=port, database="appdb", username="alice"),
            PostgresCredential(password="s3cret"),
            policy=_guard(_FakePolicy()),
        )
        with pytest.raises(PostgresChannelError, match="PG_AUTH_UNSUPPORTED") as excinfo:
            await channel.run_query("SELECT 1", _RecordingSink(), sequence=1)
        assert excinfo.value.code == "PG_AUTH_UNSUPPORTED"
        assert excinfo.value.user_facing_copy == DB_CONNECT_DENIED_COPY
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_postgres_tls_ca_missing_user_copy() -> None:
    with pytest.raises(PostgresChannelError, match="PG_TLS_CA_MISSING") as excinfo:
        await PostgresQueryChannel.open(
            PostgresTarget(
                host="127.0.0.1",
                port=5432,
                database="appdb",
                username="alice",
                require_tls=True,
            ),
            PostgresCredential(password="s3cret"),
            policy=_guard(_FakePolicy()),
        )
    assert excinfo.value.user_facing_copy == DB_TLS_CA_DENIED_COPY


@pytest.mark.asyncio
async def test_postgres_policy_block_user_copy_before_connect(pg_server) -> None:
    """DENY / REVIEW（allowed=False）建连前阻断，用户文案「无法连接」。"""

    from app.connectors.command_policy import CommandPolicyDecision

    host, port, captured = pg_server
    sink = _RecordingSink()
    guard = _guard(_FakePolicy())

    async def _blocked(command: str):
        return CommandPolicyDecision(
            allowed=False,
            effect=CommandFilterEffect.REVIEW,
            reason_code="command_review_pending",
            audit_event_id="aud_review",
        )

    guard.authorize = _blocked  # type: ignore[method-assign]
    channel = await PostgresQueryChannel.open(
        PostgresTarget(host=host, port=port, database="appdb", username="alice"),
        PostgresCredential(password="s3cret"),
        policy=guard,
    )
    with pytest.raises(PostgresChannelError, match="PG_COMMAND_DENIED") as excinfo:
        await channel.run_query("SELECT 1", sink, sequence=1)
    assert excinfo.value.user_facing_copy == DB_CONNECT_DENIED_COPY
    assert sink.events == []
    assert captured == []


def test_scram_client_final_rejects_incomplete_server_first_state() -> None:
    # SCRAM server-first 未解析完整时显式 fail-closed（替代 assert，-O 下仍生效）。
    state = _ScramClientState(client_nonce=b"n", client_first_bare=b"n=,r=n", client_first=b"n,,n=,r=n")
    with pytest.raises(PostgresChannelError, match="PG_AUTH_FAILED"):
        _scram_client_final(state, "pw")
