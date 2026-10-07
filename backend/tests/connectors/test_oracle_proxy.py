# ruff: noqa: E402, I001
"""#t71 余项：Oracle TNS/Net 查询代理通道端到端与安全回归测试。"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import ipaddress
import ssl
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
from app.connectors.db_channel_errors import DB_CONNECT_DENIED_COPY, DB_TLS_CA_DENIED_COPY
from app.connectors.oracle_proxy import (
    PROTOCOL,
    OracleChannelError,
    OracleCredential,
    OracleQueryChannel,
    OracleTarget,
    _FLAG_TLS,
    _TNS_ACCEPT,
    _TNS_CONNECT,
    _TNS_DATA,
    _TNS_REFUSE,
    _build_accept_payload,
    _build_auth_resp,
    _build_query_resp,
    _deobfuscate_password,
    _obfuscate_password,
    _pack_data,
    _pack_tns,
    _parse_auth_req,
    _parse_connect_flags,
    _parse_query_req,
    _read_tns_message,
    _unpack_data,
)
from app.connectors.session_runtime import (
    ConnectorSessionMode,
    ConnectorSessionRuntime,
    InMemorySessionConnectionResolver,
    SessionConnectionSpec,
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
class _CapturedLogin:
    username: str
    service: str
    password: str | None
    sql: str | None = None
    connect_tls: bool = False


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


async def _oracle_after_accept(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    captured: list[_CapturedLogin],
    reject_auth: bool = False,
    connect_tls: bool = False,
) -> None:
    msg_type, auth_body = await _read_tns_message(reader)
    assert msg_type == _TNS_DATA
    username, service, password = _parse_auth_req(_unpack_data(auth_body))
    if reject_auth or password != "s3cret":
        captured.append(
            _CapturedLogin(
                username=username,
                service=service,
                password=password,
                connect_tls=connect_tls,
            )
        )
        writer.write(
            _pack_tns(_TNS_DATA, _pack_data(_build_auth_resp(ok=False, message="Login failed")))
        )
        await writer.drain()
        return

    writer.write(_pack_tns(_TNS_DATA, _pack_data(_build_auth_resp(ok=True))))
    await writer.drain()

    msg_type, query_body = await _read_tns_message(reader)
    assert msg_type == _TNS_DATA
    sql = _parse_query_req(_unpack_data(query_body))
    captured.append(
        _CapturedLogin(
            username=username,
            service=service,
            password=password,
            sql=sql,
            connect_tls=connect_tls,
        )
    )
    if "fail" in sql.lower():
        resp = _build_query_resp(exit_code=1, stdout="", stderr="permission denied")
    else:
        resp = _build_query_resp(exit_code=0, stdout="row-one", stderr="")
    writer.write(_pack_tns(_TNS_DATA, _pack_data(resp)))
    await writer.drain()


async def _oracle_session(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    captured: list[_CapturedLogin],
    reject_auth: bool = False,
    offer_tls: bool = False,
) -> None:
    msg_type, connect_payload = await _read_tns_message(reader)
    assert msg_type == _TNS_CONNECT
    client_flags = _parse_connect_flags(connect_payload)
    want_tls = bool(client_flags & _FLAG_TLS)
    if want_tls and not offer_tls:
        writer.write(_pack_tns(_TNS_ACCEPT, _build_accept_payload(offer_tls=False)))
        await writer.drain()
        return
    writer.write(_pack_tns(_TNS_ACCEPT, _build_accept_payload(offer_tls=offer_tls and want_tls)))
    await writer.drain()
    if offer_tls and want_tls:
        return
    await _oracle_after_accept(
        reader, writer, captured=captured, reject_auth=reject_auth, connect_tls=False
    )


@pytest.fixture
async def oracle_server() -> AsyncIterator[tuple[str, int, list[_CapturedLogin]]]:
    captured: list[_CapturedLogin] = []

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await _oracle_session(reader, writer, captured=captured)
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    server = await asyncio.start_server(handler, host="127.0.0.1", port=0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        yield host, port, captured
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_oracle_run_query_emits_command_event(oracle_server) -> None:
    host, port, captured = oracle_server
    sink = _RecordingSink()
    channel = await OracleQueryChannel.open(
        OracleTarget(host=host, port=port, service="ORCL", username="alice"),
        OracleCredential(password="s3cret"),
        policy=_guard(_FakePolicy()),
    )
    event = await channel.run_query("SELECT 1 FROM DUAL", sink, sequence=1)
    assert event.command == "SELECT 1 FROM DUAL"
    assert event.exit_code == 0
    assert "row-one" in event.output_excerpt
    assert sink.events[0] is event
    assert captured[0].username == "alice"
    assert captured[0].service == "ORCL"
    assert captured[0].password == "s3cret"
    assert captured[0].sql == "SELECT 1 FROM DUAL"
    assert PROTOCOL == "oracle"


@pytest.mark.asyncio
async def test_oracle_password_not_in_credential_repr() -> None:
    cred = OracleCredential(password="top-secret")
    assert "top-secret" not in repr(cred)
    assert _obfuscate_password("ab") != b"ab"
    assert _deobfuscate_password(_obfuscate_password("ab")) == "ab"


@pytest.mark.asyncio
async def test_oracle_command_denied_before_connect(oracle_server) -> None:
    host, port, captured = oracle_server
    channel = await OracleQueryChannel.open(
        OracleTarget(host=host, port=port, service="ORCL", username="alice"),
        OracleCredential(password="s3cret"),
        policy=_guard(_FakePolicy(effect=CommandFilterEffect.DENY, reason="SQL_DENIED")),
    )
    sink = _RecordingSink()
    with pytest.raises(OracleChannelError, match="ORACLE_COMMAND_DENIED") as excinfo:
        await channel.run_query("SELECT 1 FROM DUAL", sink, sequence=1)
    assert excinfo.value.user_facing_copy == DB_CONNECT_DENIED_COPY
    assert sink.events == []
    assert captured == []


@pytest.mark.asyncio
async def test_oracle_review_denied_before_connect(oracle_server) -> None:
    host, port, captured = oracle_server
    channel = await OracleQueryChannel.open(
        OracleTarget(host=host, port=port, service="ORCL", username="alice"),
        OracleCredential(password="s3cret"),
        policy=_guard(_FakePolicy(effect=CommandFilterEffect.REVIEW, reason="SQL_REVIEW")),
    )
    with pytest.raises(OracleChannelError, match="ORACLE_COMMAND_DENIED"):
        await channel.run_query("SELECT 1 FROM DUAL", _RecordingSink(), sequence=1)
    assert captured == []


@pytest.mark.asyncio
async def test_oracle_error_response_maps_nonzero_exit(oracle_server) -> None:
    host, port, _ = oracle_server
    sink = _RecordingSink()
    channel = await OracleQueryChannel.open(
        OracleTarget(host=host, port=port, service="ORCL", username="alice"),
        OracleCredential(password="s3cret"),
        policy=_guard(_FakePolicy()),
    )
    event = await channel.run_query("SELECT fail FROM DUAL", sink, sequence=2)
    assert event.exit_code == 1
    assert "permission denied" in event.output_excerpt


@pytest.mark.asyncio
async def test_oracle_query_result_is_masked(oracle_server) -> None:
    host, port, _ = oracle_server
    channel = await OracleQueryChannel.open(
        OracleTarget(host=host, port=port, service="ORCL", username="alice"),
        OracleCredential(password="s3cret"),
        policy=_guard(_FakePolicy(mask_replace=("row-one", "***"))),
    )
    event = await channel.run_query("SELECT 1 FROM DUAL", _RecordingSink(), sequence=1)
    assert "***" in event.output_excerpt
    assert "row-one" not in event.output_excerpt


@pytest.mark.asyncio
async def test_oracle_tls_required_without_ca_rejects() -> None:
    with pytest.raises(OracleChannelError, match="ORACLE_TLS_CA_MISSING") as excinfo:
        await OracleQueryChannel.open(
            OracleTarget(
                host="127.0.0.1",
                port=1521,
                service="ORCL",
                username="alice",
                require_tls=True,
            ),
            OracleCredential(password="s3cret"),
            policy=_guard(_FakePolicy()),
        )
    assert excinfo.value.user_facing_copy == DB_TLS_CA_DENIED_COPY


@pytest.mark.asyncio
async def test_oracle_tls_ca_missing_user_copy() -> None:
    with pytest.raises(OracleChannelError) as excinfo:
        await OracleQueryChannel.open(
            OracleTarget(
                host="127.0.0.1",
                port=1521,
                service="ORCL",
                username="alice",
                require_tls=True,
                server_ca="   ",
            ),
            OracleCredential(password="s3cret"),
            policy=_guard(_FakePolicy()),
        )
    assert excinfo.value.code == "ORACLE_TLS_CA_MISSING"
    assert excinfo.value.user_facing_copy == DB_TLS_CA_DENIED_COPY


@pytest.mark.asyncio
async def test_oracle_tls_query_with_pinned_ca() -> None:
    cert_pem, key_pem = _self_signed_cert()
    captured: list[_CapturedLogin] = []
    server_ssl = _server_ssl_context(cert_pem, key_pem)

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            msg_type, connect_payload = await _read_tns_message(reader)
            assert msg_type == _TNS_CONNECT
            assert _parse_connect_flags(connect_payload) & _FLAG_TLS
            writer.write(_pack_tns(_TNS_ACCEPT, _build_accept_payload(offer_tls=True)))
            await writer.drain()
            await writer.start_tls(server_ssl)
            await _oracle_after_accept(
                reader, writer, captured=captured, connect_tls=True
            )
        finally:
            writer.close()

    server = await asyncio.start_server(handler, host="127.0.0.1", port=0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        channel = await OracleQueryChannel.open(
            OracleTarget(
                host=host,
                port=port,
                service="ORCL",
                username="alice",
                require_tls=True,
                server_ca=cert_pem,
            ),
            OracleCredential(password="s3cret"),
            policy=_guard(_FakePolicy()),
        )
        event = await asyncio.wait_for(
            channel.run_query("SELECT 1 FROM DUAL", _RecordingSink(), sequence=1),
            timeout=10,
        )
        assert event.exit_code == 0
        assert "row-one" in event.output_excerpt
        assert captured[0].password == "s3cret"
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_oracle_tls_not_available_fail_closed() -> None:
    captured: list[_CapturedLogin] = []
    cert_pem, _key = _self_signed_cert()

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await _oracle_session(reader, writer, captured=captured, offer_tls=False)
        finally:
            writer.close()

    server = await asyncio.start_server(handler, host="127.0.0.1", port=0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        channel = await OracleQueryChannel.open(
            OracleTarget(
                host=host,
                port=port,
                service="ORCL",
                username="alice",
                require_tls=True,
                server_ca=cert_pem,
            ),
            OracleCredential(password="s3cret"),
            policy=_guard(_FakePolicy()),
        )
        with pytest.raises(OracleChannelError, match="ORACLE_TLS_NOT_AVAILABLE") as excinfo:
            await channel.run_query("SELECT 1 FROM DUAL", _RecordingSink(), sequence=1)
        assert excinfo.value.user_facing_copy == DB_CONNECT_DENIED_COPY
        assert captured == []
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_oracle_bad_password_fail_closed() -> None:
    captured: list[_CapturedLogin] = []

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await _oracle_session(reader, writer, captured=captured, reject_auth=True)
        finally:
            writer.close()

    server = await asyncio.start_server(handler, host="127.0.0.1", port=0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        channel = await OracleQueryChannel.open(
            OracleTarget(host=host, port=port, service="ORCL", username="alice"),
            OracleCredential(password="wrong"),
            policy=_guard(_FakePolicy()),
        )
        with pytest.raises(OracleChannelError, match="ORACLE_AUTH_FAILED") as excinfo:
            await channel.run_query("SELECT 1 FROM DUAL", _RecordingSink(), sequence=1)
        assert excinfo.value.user_facing_copy == DB_CONNECT_DENIED_COPY
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_oracle_password_not_in_logs_or_url() -> None:
    cred = OracleCredential(password="super-secret-pass")
    target = OracleTarget(host="db.example", port=1521, service="ORCL", username="system")
    assert "super-secret-pass" not in repr(cred)
    assert "super-secret-pass" not in repr(target)
    assert "password=" not in f"{target.host}:{target.port}/{target.service}"


@pytest.mark.asyncio
async def test_session_runtime_opens_oracle_channel(oracle_server) -> None:
    host, port, _ = oracle_server
    resolver = InMemorySessionConnectionResolver()
    resolver.register(
        tenant_id="t1",
        asset_id="a1",
        account_id="acct",
        protocol="oracle",
        spec=SessionConnectionSpec(
            mode=ConnectorSessionMode.DB_ORACLE,
            oracle_target=OracleTarget(host=host, port=port, service="ORCL", username="alice"),
            oracle_credential=OracleCredential(password="s3cret"),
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
            protocol="oracle",
        )
    )
    assert record.mode is ConnectorSessionMode.DB_ORACLE
    assert isinstance(record.channel, OracleQueryChannel)
    event = await record.channel.run_query("SELECT 1 FROM DUAL", _RecordingSink(), sequence=0)
    assert event.exit_code == 0
    await runtime.close(record.connector_session_id)


@pytest.mark.asyncio
async def test_oracle_refuse_on_connect_fail_closed() -> None:
    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            msg_type, _ = await _read_tns_message(reader)
            assert msg_type == _TNS_CONNECT
            writer.write(_pack_tns(_TNS_REFUSE, b"\x00\x07refused"))
            await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(handler, host="127.0.0.1", port=0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        channel = await OracleQueryChannel.open(
            OracleTarget(host=host, port=port, service="ORCL", username="alice"),
            OracleCredential(password="s3cret"),
            policy=_guard(_FakePolicy()),
        )
        with pytest.raises(OracleChannelError, match="ORACLE_AUTH_FAILED") as excinfo:
            await channel.run_query("SELECT 1 FROM DUAL", _RecordingSink(), sequence=1)
        assert excinfo.value.user_facing_copy == DB_CONNECT_DENIED_COPY
    finally:
        server.close()
        await server.wait_closed()
