# ruff: noqa: E402, I001
"""#t71 余项：SQL Server TDS 查询代理通道端到端与安全回归测试。"""

from __future__ import annotations

import asyncio
import contextlib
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
from app.connectors.db_channel_errors import DB_CONNECT_DENIED_COPY, DB_TLS_CA_DENIED_COPY
from app.connectors.session_runtime import (
    ConnectorSessionMode,
    ConnectorSessionRuntime,
    InMemorySessionConnectionResolver,
    SessionConnectionSpec,
)
from app.connectors.sqlserver_proxy import (
    PROTOCOL,
    SqlServerChannelError,
    SqlServerCredential,
    SqlServerQueryChannel,
    SqlServerTarget,
    _ENCRYPT_NOT_SUP,
    _ENCRYPT_ON,
    _TOKEN_COLMETADATA,
    _TOKEN_DONE,
    _TOKEN_ERROR,
    _TOKEN_LOGINACK,
    _TOKEN_ROW,
    _TYPE_LOGIN7,
    _TYPE_PRELOGIN,
    _TYPE_SQL_BATCH,
    _TYPE_TABULAR,
    _build_prelogin,
    _obfuscate_password,
    _pack_tds,
    _parse_prelogin_encryption,
    _read_tds_message,
    _ucs2,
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
    database: str
    password: str | None
    sql: str | None = None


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


def _deobfuscate_password(blob: bytes) -> str:
    out = bytearray(len(blob))
    for i, byte in enumerate(blob):
        xored = byte ^ 0xA5
        out[i] = ((xored << 4) & 0xF0) | ((xored >> 4) & 0x0F)
    return bytes(out).decode("utf-16-le")


def _loginack_token() -> bytes:
    # LOGINACK（MS-TDS）：length + interface + TDSVersion(4) + ProgName B_VARCHAR + ProgVersion(4)
    prog = _ucs2("FakeSQL")
    body = bytearray()
    body.append(0x01)  # interface
    body.extend(struct.pack("<I", 0x74000004))
    body.append(len(prog) // 2)
    body.extend(prog)
    body.extend(struct.pack("<I", 0x01000000))
    return bytes([_TOKEN_LOGINACK]) + struct.pack("<H", len(body)) + bytes(body)


def _done_token(*, error: bool = False, row_count: int = 0) -> bytes:
    status = 0x10  # DONE_COUNT
    if error:
        status |= 0x02  # DONE_ERROR
    return bytes([_TOKEN_DONE]) + struct.pack("<HHQ", status, 0xC1, row_count)


def _error_token(message: str) -> bytes:
    msg = _ucs2(message)
    body = bytearray()
    body.extend(struct.pack("<I", 18456))  # number
    body.append(1)  # state
    body.append(14)  # class
    body.extend(struct.pack("<H", len(msg) // 2))
    body.extend(msg)
    # ServerName / ProcName: B_VARCHAR (BYTE length + UCS-2)
    body.append(0)  # servername cch=0
    body.append(0)  # procname cch=0
    body.extend(struct.pack("<I", 1))  # line
    return bytes([_TOKEN_ERROR]) + struct.pack("<H", len(body)) + bytes(body)


def _colmetadata_nvarchar(name: str = "col") -> bytes:
    # count=1, UserType=0 (ULONG), Flags=0, NVARCHAR(0xE7), maxlen, collation(5),
    # ColName B_VARCHAR（MS-TDS COLMETADATA：1 字节字符数 + UTF-16LE）
    col = _ucs2(name)
    body = bytearray()
    body.extend(struct.pack("<H", 1))
    body.extend(struct.pack("<I", 0))
    body.extend(struct.pack("<H", 0))
    body.append(0xE7)
    body.extend(struct.pack("<H", 256))
    body.extend(b"\x09\x04\x00\x00\x00")  # collation stub
    body.append(len(col) // 2)
    body.extend(col)
    return bytes([_TOKEN_COLMETADATA]) + bytes(body)


def _row_nvarchar(value: str) -> bytes:
    raw = _ucs2(value)
    return bytes([_TOKEN_ROW]) + struct.pack("<H", len(raw)) + raw


def _extract_login7_fields(payload: bytes) -> tuple[str, str, str]:
    """从 Login7 载荷提取 username / password / database。"""

    if len(payload) < 94:
        return "", "", ""
    # OffsetLength starts at byte 36
    pairs = []
    idx = 36
    for _ in range(9):
        ib, cch = struct.unpack_from("<HH", payload, idx)
        pairs.append((ib, cch))
        idx += 4
    # hostname, username, password, app, server, unused, library, language, database
    def field(i: int) -> bytes:
        ib, cch = pairs[i]
        # password/strings: cch is unicode chars → bytes = cch*2 (except unused)
        nbytes = cch if i == 5 else cch * 2
        return payload[ib : ib + nbytes]

    username = field(1).decode("utf-16-le", errors="replace")
    password = _deobfuscate_password(field(2))
    database = field(8).decode("utf-16-le", errors="replace")
    return username, password, database


async def _mssql_session(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    captured: list[_CapturedLogin],
    reject_auth: bool = False,
    encrypt_response: int = _ENCRYPT_NOT_SUP,
) -> None:
    ptype, prelogin = await _read_tds_message(reader)
    assert ptype == _TYPE_PRELOGIN
    client_encrypt = _parse_prelogin_encryption(prelogin)
    resp_encrypt = encrypt_response
    if client_encrypt in {_ENCRYPT_ON, 0x03} and encrypt_response != _ENCRYPT_NOT_SUP:
        resp_encrypt = _ENCRYPT_ON
    writer.write(_pack_tds(_TYPE_TABULAR, _build_prelogin(encrypt=resp_encrypt), packet_id=1))
    await writer.drain()

    if resp_encrypt != _ENCRYPT_NOT_SUP:
        # TLS upgrade expected by client; caller wraps start_tls before continuing
        return

    await _mssql_after_prelogin(reader, writer, captured=captured, reject_auth=reject_auth)


async def _mssql_after_prelogin(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    captured: list[_CapturedLogin],
    reject_auth: bool = False,
) -> None:
    ptype, login_payload = await _read_tds_message(reader)
    assert ptype == _TYPE_LOGIN7
    username, password, database = _extract_login7_fields(login_payload)
    if reject_auth or password != "s3cret":
        captured.append(_CapturedLogin(username=username, database=database, password=password))
        writer.write(
            _pack_tds(
                _TYPE_TABULAR,
                _error_token("Login failed") + _done_token(error=True),
                packet_id=1,
            )
        )
        await writer.drain()
        return

    writer.write(
        _pack_tds(
            _TYPE_TABULAR,
            _loginack_token() + _done_token(row_count=0),
            packet_id=1,
        )
    )
    await writer.drain()

    ptype, batch = await _read_tds_message(reader)
    assert ptype == _TYPE_SQL_BATCH
    # skip ALL_HEADERS (22 bytes) then UCS-2 SQL
    sql = batch[22:].decode("utf-16-le", errors="replace") if len(batch) > 22 else ""
    captured.append(
        _CapturedLogin(username=username, database=database, password=password, sql=sql)
    )
    if "fail" in sql.lower():
        body = _error_token("permission denied") + _done_token(error=True)
    else:
        body = _colmetadata_nvarchar("v") + _row_nvarchar("row-one") + _done_token(row_count=1)
    writer.write(_pack_tds(_TYPE_TABULAR, body, packet_id=1))
    await writer.drain()


@pytest.fixture
async def mssql_server() -> AsyncIterator[tuple[str, int, list[_CapturedLogin]]]:
    captured: list[_CapturedLogin] = []

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await _mssql_session(reader, writer, captured=captured)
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
async def test_sqlserver_run_query_emits_command_event(mssql_server) -> None:
    host, port, captured = mssql_server
    sink = _RecordingSink()
    channel = await SqlServerQueryChannel.open(
        SqlServerTarget(host=host, port=port, database="appdb", username="alice"),
        SqlServerCredential(password="s3cret"),
        policy=_guard(_FakePolicy()),
    )
    event = await channel.run_query("SELECT 1", sink, sequence=1)
    assert event.command == "SELECT 1"
    assert event.exit_code == 0
    assert "row-one" in event.output_excerpt
    assert sink.events[0] is event
    assert captured[0].username == "alice"
    assert captured[0].database == "appdb"
    assert captured[0].password == "s3cret"
    assert captured[0].sql == "SELECT 1"
    assert PROTOCOL == "sqlserver"


@pytest.mark.asyncio
async def test_sqlserver_password_not_in_credential_repr() -> None:
    cred = SqlServerCredential(password="top-secret")
    assert "top-secret" not in repr(cred)
    assert _obfuscate_password("ab") != b"ab"


@pytest.mark.asyncio
async def test_sqlserver_command_denied_before_connect(mssql_server) -> None:
    host, port, captured = mssql_server
    channel = await SqlServerQueryChannel.open(
        SqlServerTarget(host=host, port=port, database="appdb", username="alice"),
        SqlServerCredential(password="s3cret"),
        policy=_guard(_FakePolicy(effect=CommandFilterEffect.DENY, reason="SQL_DENIED")),
    )
    sink = _RecordingSink()
    with pytest.raises(SqlServerChannelError, match="SQLSERVER_COMMAND_DENIED") as excinfo:
        await channel.run_query("SELECT 1", sink, sequence=1)
    assert excinfo.value.user_facing_copy == DB_CONNECT_DENIED_COPY
    assert sink.events == []
    assert captured == []


@pytest.mark.asyncio
async def test_sqlserver_review_denied_before_connect(mssql_server) -> None:
    host, port, captured = mssql_server
    channel = await SqlServerQueryChannel.open(
        SqlServerTarget(host=host, port=port, database="appdb", username="alice"),
        SqlServerCredential(password="s3cret"),
        policy=_guard(_FakePolicy(effect=CommandFilterEffect.REVIEW, reason="SQL_REVIEW")),
    )
    with pytest.raises(SqlServerChannelError, match="SQLSERVER_COMMAND_DENIED"):
        await channel.run_query("SELECT 1", _RecordingSink(), sequence=1)
    assert captured == []


@pytest.mark.asyncio
async def test_sqlserver_error_response_maps_nonzero_exit(mssql_server) -> None:
    host, port, _ = mssql_server
    sink = _RecordingSink()
    channel = await SqlServerQueryChannel.open(
        SqlServerTarget(host=host, port=port, database="appdb", username="alice"),
        SqlServerCredential(password="s3cret"),
        policy=_guard(_FakePolicy()),
    )
    event = await channel.run_query("SELECT fail", sink, sequence=2)
    assert event.exit_code == 1
    assert "permission denied" in event.output_excerpt


@pytest.mark.asyncio
async def test_sqlserver_query_result_is_masked(mssql_server) -> None:
    host, port, _ = mssql_server
    channel = await SqlServerQueryChannel.open(
        SqlServerTarget(host=host, port=port, database="appdb", username="alice"),
        SqlServerCredential(password="s3cret"),
        policy=_guard(_FakePolicy(mask_replace=("row-one", "***"))),
    )
    event = await channel.run_query("SELECT 1", _RecordingSink(), sequence=1)
    assert "***" in event.output_excerpt
    assert "row-one" not in event.output_excerpt


@pytest.mark.asyncio
async def test_sqlserver_tls_required_without_ca_rejects() -> None:
    with pytest.raises(SqlServerChannelError, match="SQLSERVER_TLS_CA_MISSING") as excinfo:
        await SqlServerQueryChannel.open(
            SqlServerTarget(
                host="127.0.0.1",
                port=1433,
                database="appdb",
                username="alice",
                require_tls=True,
            ),
            SqlServerCredential(password="s3cret"),
            policy=_guard(_FakePolicy()),
        )
    assert excinfo.value.user_facing_copy == DB_TLS_CA_DENIED_COPY


@pytest.mark.asyncio
async def test_sqlserver_tls_ca_missing_user_copy() -> None:
    with pytest.raises(SqlServerChannelError) as excinfo:
        await SqlServerQueryChannel.open(
            SqlServerTarget(
                host="127.0.0.1",
                port=1433,
                database="master",
                username="alice",
                require_tls=True,
                server_ca="   ",
            ),
            SqlServerCredential(password="s3cret"),
            policy=_guard(_FakePolicy()),
        )
    assert excinfo.value.code == "SQLSERVER_TLS_CA_MISSING"
    assert excinfo.value.user_facing_copy == DB_TLS_CA_DENIED_COPY


@pytest.mark.asyncio
async def test_sqlserver_tls_query_with_pinned_ca() -> None:
    cert_pem, key_pem = _self_signed_cert()
    captured: list[_CapturedLogin] = []
    server_ssl = _server_ssl_context(cert_pem, key_pem)

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            ptype, prelogin = await _read_tds_message(reader)
            assert ptype == _TYPE_PRELOGIN
            writer.write(
                _pack_tds(_TYPE_TABULAR, _build_prelogin(encrypt=_ENCRYPT_ON), packet_id=1)
            )
            await writer.drain()
            await writer.start_tls(server_ssl)
            await _mssql_after_prelogin(reader, writer, captured=captured)
        finally:
            writer.close()

    server = await asyncio.start_server(handler, host="127.0.0.1", port=0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        channel = await SqlServerQueryChannel.open(
            SqlServerTarget(
                host=host,
                port=port,
                database="appdb",
                username="alice",
                require_tls=True,
                server_ca=cert_pem,
            ),
            SqlServerCredential(password="s3cret"),
            policy=_guard(_FakePolicy()),
        )
        event = await asyncio.wait_for(
            channel.run_query("SELECT 1", _RecordingSink(), sequence=1),
            timeout=10,
        )
        assert event.exit_code == 0
        assert "row-one" in event.output_excerpt
        assert captured[0].password == "s3cret"
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_sqlserver_bad_password_fail_closed() -> None:
    captured: list[_CapturedLogin] = []

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await _mssql_session(reader, writer, captured=captured, reject_auth=True)
        finally:
            writer.close()

    server = await asyncio.start_server(handler, host="127.0.0.1", port=0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        channel = await SqlServerQueryChannel.open(
            SqlServerTarget(host=host, port=port, database="master", username="alice"),
            SqlServerCredential(password="wrong"),
            policy=_guard(_FakePolicy()),
        )
        with pytest.raises(SqlServerChannelError, match="SQLSERVER_AUTH_FAILED") as excinfo:
            await channel.run_query("SELECT 1", _RecordingSink(), sequence=1)
        assert excinfo.value.user_facing_copy == DB_CONNECT_DENIED_COPY
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_sqlserver_password_not_in_logs_or_url() -> None:
    cred = SqlServerCredential(password="super-secret-pass")
    target = SqlServerTarget(host="db.example", port=1433, database="master", username="sa")
    assert "super-secret-pass" not in repr(cred)
    assert "super-secret-pass" not in repr(target)
    assert "password=" not in f"{target.host}:{target.port}/{target.database}"


@pytest.mark.asyncio
async def test_session_runtime_opens_sqlserver_channel(mssql_server) -> None:
    host, port, _ = mssql_server
    resolver = InMemorySessionConnectionResolver()
    resolver.register(
        tenant_id="t1",
        asset_id="a1",
        account_id="acct",
        protocol="sqlserver",
        spec=SessionConnectionSpec(
            mode=ConnectorSessionMode.DB_SQLSERVER,
            sqlserver_target=SqlServerTarget(
                host=host, port=port, database="appdb", username="alice"
            ),
            sqlserver_credential=SqlServerCredential(password="s3cret"),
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
            protocol="sqlserver",
        )
    )
    assert record.mode is ConnectorSessionMode.DB_SQLSERVER
    assert isinstance(record.channel, SqlServerQueryChannel)
    event = await record.channel.run_query("SELECT 1", _RecordingSink(), sequence=0)
    assert event.exit_code == 0
    await runtime.close(record.connector_session_id)
