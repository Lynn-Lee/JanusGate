"""#t71 SQL Server TDS 解析器边界：短包 / 未知令牌 / 类型分支一律 fail-closed。"""

from __future__ import annotations

import asyncio
import socket
import ssl
import struct
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest

from app.connectors.command_policy import CommandPolicyGuard, InMemoryCommandAuditSink
from app.connectors.sqlserver_proxy import (
    _ENCRYPT_NOT_SUP,
    _ENCRYPT_ON,
    _TOKEN_COLMETADATA,
    _TOKEN_DONE,
    _TOKEN_DONEINPROC,
    _TOKEN_ENVCHANGE,
    _TOKEN_ERROR,
    _TOKEN_INFO,
    _TOKEN_LOGINACK,
    _TOKEN_NBCROW,
    _TOKEN_ROW,
    _TYPE_LOGIN7,
    _TYPE_PRELOGIN,
    _TYPE_SQL_BATCH,
    _TYPE_TABULAR,
    SqlServerChannelError,
    SqlServerCredential,
    SqlServerQueryChannel,
    SqlServerTarget,
    _build_prelogin,
    _build_ssl_context,
    _ColumnMeta,
    _decode_b_varchar,
    _decode_us_varchar,
    _pack_tds,
    _parse_colmetadata_us,
    _parse_error_token,
    _parse_login_response,
    _parse_prelogin_encryption,
    _parse_query_response,
    _parse_tabular_response,
    _read_row_value,
    _read_tds_message,
    _skip_type_info,
    _tls_server_hostname,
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


def _code(exc: pytest.ExceptionInfo[SqlServerChannelError]) -> str:
    return str(exc.value.code)


def _done(*, error: bool = False, token: int = _TOKEN_DONE) -> bytes:
    status = 0x10 | (0x02 if error else 0)
    return bytes([token]) + struct.pack("<HHQ", status, 0xC1, 0)


def _error_body(message: str) -> bytes:
    msg = _ucs2(message)
    body = struct.pack("<I", 50000) + bytes([1, 16])
    body += struct.pack("<H", len(msg) // 2) + msg + b"\x00\x00" + struct.pack("<I", 1)
    return struct.pack("<H", len(body)) + body


def _loginack() -> bytes:
    body = b"\x01" + struct.pack("<I", 0x74000004) + b"\x00" + struct.pack("<I", 1)
    return bytes([_TOKEN_LOGINACK]) + struct.pack("<H", len(body)) + body


def _colmeta(*type_infos: bytes) -> bytes:
    body = struct.pack("<H", len(type_infos))
    for index, type_info in enumerate(type_infos):
        name = _ucs2(f"c{index}")
        body += struct.pack("<IH", 0, 0) + type_info + struct.pack("<H", len(name) // 2) + name
    return bytes([_TOKEN_COLMETADATA]) + body


def test_credential_and_tls_preflight_fail_closed() -> None:
    with pytest.raises(SqlServerChannelError) as missing:
        SqlServerCredential(password="")
    assert _code(missing) == "SQLSERVER_CREDENTIAL_MISSING"

    with pytest.raises(SqlServerChannelError) as invalid_ca:
        _build_ssl_context(
            SqlServerTarget("db", 1433, "master", "sa", require_tls=True, server_ca="not a pem")
        )
    assert _code(invalid_ca) == "SQLSERVER_TLS_CA_INVALID"
    assert _build_ssl_context(SqlServerTarget("db", 1433, "master", "sa")) is None

    assert _tls_server_hostname("db.internal") == "db.internal"
    assert _tls_server_hostname("10.0.0.5") == "10.0.0.5"


def test_prelogin_encryption_parse_handles_truncated_and_missing_option() -> None:
    assert _parse_prelogin_encryption(_build_prelogin(encrypt=_ENCRYPT_ON)) == _ENCRYPT_ON
    # 选项表被截断：停止解析而不是越界。
    assert _parse_prelogin_encryption(b"\x00\x00") is None
    # 只有 VERSION 选项：无 ENCRYPTION 值。
    only_version = b"\x00" + struct.pack("!HH", 6, 0) + b"\xff"
    assert _parse_prelogin_encryption(only_version) is None


@pytest.mark.asyncio
async def test_read_tds_message_joins_packets_and_rejects_bad_headers() -> None:
    reader = asyncio.StreamReader()
    first = struct.pack("!BBHHBB", _TYPE_TABULAR, 0x00, 8 + 2, 0, 1, 0) + b"ab"
    reader.feed_data(first + _pack_tds(_TYPE_TABULAR, b"cd", packet_id=2))
    assert await _read_tds_message(reader) == (_TYPE_TABULAR, b"abcd")

    short = asyncio.StreamReader()
    short.feed_data(struct.pack("!BBHHBB", _TYPE_TABULAR, 0x01, 4, 0, 1, 0))
    with pytest.raises(SqlServerChannelError) as too_short:
        await _read_tds_message(short)
    assert _code(too_short) == "SQLSERVER_PROTOCOL_INVALID"

    mixed = asyncio.StreamReader()
    mixed.feed_data(
        struct.pack("!BBHHBB", _TYPE_TABULAR, 0x00, 9, 0, 1, 0)
        + b"a"
        + _pack_tds(_TYPE_PRELOGIN, b"b")
    )
    with pytest.raises(SqlServerChannelError) as mismatched:
        await _read_tds_message(mixed)
    assert _code(mismatched) == "SQLSERVER_PROTOCOL_INVALID"


def test_varchar_decoders_tolerate_truncated_buffers() -> None:
    assert _decode_b_varchar(b"", 0) == ("", 0)
    assert _decode_b_varchar(b"\x05a\x00", 0) == ("", 3)
    assert _decode_b_varchar(b"\x01a\x00", 0) == ("a", 3)
    assert _decode_us_varchar(b"\x01", 0) == ("", 0)
    assert _decode_us_varchar(b"\x09\x00a\x00", 0) == ("", 4)


def test_error_token_parse_degrades_to_generic_message() -> None:
    assert _parse_error_token(b"\x01", 0) == ("query failed", 0)
    assert _parse_error_token(struct.pack("<H", 50) + b"xx", 0) == ("query failed", 4)
    assert _parse_error_token(struct.pack("<H", 2) + b"xx", 0) == ("query failed", 4)
    body = _error_body("boom")
    assert _parse_error_token(body, 0) == ("boom", len(body))


@pytest.mark.parametrize(
    ("type_info", "consumed"),
    [
        (b"\x1f", 1),  # NULL 固定长
        (b"\x38", 1),  # INT4
        (b"\x68\x01", 2),  # BITN
        (b"\x6c\x11\x12\x02", 4),  # NUMERIC(precision/scale)
        (b"\x6d\x08", 2),  # FLOATN
        (b"\xa7" + b"\x00" * 7, 8),  # BigVarChar + collation
        (b"\xaf" + b"\x00" * 7, 8),  # BigChar
        (b"\xef" + b"\x00" * 7, 8),  # NChar
        (b"\xa5\x10\x00", 3),  # BigVarBinary
        (b"\xad\x10\x00", 3),  # BigBinary
    ],
)
def test_skip_type_info_supported_types(type_info: bytes, consumed: int) -> None:
    assert _skip_type_info(type_info, 0) == consumed


def test_skip_type_info_rejects_xml_and_unknown_types() -> None:
    assert _skip_type_info(b"", 0) == 0
    for type_info in (b"\xf1", b"\x99"):
        with pytest.raises(SqlServerChannelError) as exc:
            _skip_type_info(type_info, 0)
        assert _code(exc) == "SQLSERVER_PROTOCOL_INVALID"


def test_colmetadata_parse_handles_no_metadata_and_truncation() -> None:
    assert _parse_colmetadata_us(b"\xff\xff", 0) == ([], 2)
    for payload in (b"\x01", b"\x01\x00\x00\x00", b"\x01\x00" + b"\x00" * 6):
        with pytest.raises(SqlServerChannelError) as exc:
            _parse_colmetadata_us(payload, 0)
        assert _code(exc) == "SQLSERVER_PROTOCOL_INVALID"


def test_row_values_decode_scalar_types_nulls_and_truncation() -> None:
    nvarchar = _ColumnMeta(type_id=0xE7)
    varchar = _ColumnMeta(type_id=0xA7)
    assert _read_row_value(b"\x01", 0, nvarchar) == ("", 0)
    assert _read_row_value(b"\xff\xff", 0, nvarchar) == ("NULL", 2)
    assert _read_row_value(b"\x08\x00ab", 0, nvarchar) == ("", 4)
    assert _read_row_value(b"\x02\x00ok", 0, varchar) == ("ok", 4)

    assert _read_row_value(b"\xfe", 0, _ColumnMeta(type_id=0x30)) == ("-2", 1)
    assert _read_row_value(struct.pack("<q", 2**40), 0, _ColumnMeta(type_id=0x7F)) == (
        str(2**40),
        8,
    )
    assert _read_row_value(b"\x01", 0, _ColumnMeta(type_id=0x38)) == ("", 0)

    intn = _ColumnMeta(type_id=0x26)
    assert _read_row_value(b"", 0, intn) == ("", 0)
    assert _read_row_value(b"\x00", 0, intn) == ("NULL", 1)
    assert _read_row_value(b"\x04\x01", 0, intn) == ("", 2)
    assert _read_row_value(b"\x04" + struct.pack("<i", -7), 0, intn) == ("-7", 5)

    with pytest.raises(SqlServerChannelError):
        _read_row_value(b"\x00", 0, _ColumnMeta(type_id=0x6D))


def test_tabular_response_maps_rows_info_envchange_and_errors() -> None:
    envchange = bytes([_TOKEN_ENVCHANGE]) + struct.pack("<H", 3) + b"\x01\x00\x00"
    info = bytes([_TOKEN_INFO]) + _error_body("changed db")
    payload = (
        envchange
        + info
        + _colmeta(b"\x38", b"\xe7\x00\x01" + b"\x00" * 5)
        + bytes([_TOKEN_ROW])
        + struct.pack("<i", 42)
        + struct.pack("<H", 4)
        + _ucs2("ok")
        + _done(token=_TOKEN_DONEINPROC)
    )
    assert _parse_query_response(payload) == ("42\tok", "", 0)

    error_payload = bytes([_TOKEN_ERROR]) + _error_body("Invalid object name") + _done(error=True)
    assert _parse_query_response(error_payload) == ("", "Invalid object name", 1)
    assert _parse_query_response(_done(error=True)) == ("", "", 1)

    # 截断的 LOGINACK / ENVCHANGE / DONE：停止解析，不抛异常。
    for truncated in (
        bytes([_TOKEN_LOGINACK, 0x01]),
        bytes([_TOKEN_ENVCHANGE, 0x01]),
        bytes([_TOKEN_DONE, 0x00]),
    ):
        assert _parse_tabular_response(truncated)[:3] == ("", "", 0)

    for unsupported in (bytes([_TOKEN_NBCROW]), b"\x42"):
        with pytest.raises(SqlServerChannelError) as exc:
            _parse_tabular_response(unsupported)
        assert _code(exc) == "SQLSERVER_PROTOCOL_INVALID"


def test_login_response_requires_loginack_without_errors() -> None:
    _parse_login_response(_loginack() + _done())
    for payload in (_done(), bytes([_TOKEN_ERROR]) + _error_body("Login failed") + _loginack()):
        with pytest.raises(SqlServerChannelError) as exc:
            _parse_login_response(payload)
        assert _code(exc) == "SQLSERVER_AUTH_FAILED"


# ---------------------------------------------------------------------------
# 通道级异常路径：脚本化假 server，按顺序回放 TDS 消息。
# ---------------------------------------------------------------------------


class _AllowAllPolicy:
    def evaluate_command(self, request: object) -> CommandDecisionResponse:
        return CommandDecisionResponse(
            effect=CommandFilterEffect.ALLOW,
            action=CommandFilterAction.ACCEPT,
            reason_code="COMMAND_ACCEPTED_BY_DEFAULT",
            explain_trace=["test"],
            audit_event_id="pde_test",
        )

    def mask(self, request: object) -> MaskingResponse:
        return MaskingResponse(
            masked_text=str(getattr(request, "text", "")),
            redaction_count=0,
            explain_trace=[],
            audit_event_id="pde_mask",
        )


def _guard() -> CommandPolicyGuard:
    return CommandPolicyGuard(
        _AllowAllPolicy(),
        subject=SubjectRef(id="u1", tenant_id="t1"),
        resource=ResourceRef(id="a1", type="asset", tenant_id="t1"),
        account_id="acct",
        audit_sink=InMemoryCommandAuditSink(),
    )


@dataclass
class _Sink:
    events: list[CommandEvent] = field(default_factory=list)

    async def emit(self, event: CommandEvent) -> None:
        self.events.append(event)


async def _scripted_server(replies: list[bytes]) -> AsyncIterator[int]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            for reply in replies:
                await _read_tds_message(reader)
                writer.write(reply)
                await writer.drain()
            await reader.read()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield port
    finally:
        server.close()
        await server.wait_closed()


async def _run(port: int, *, ssl_target: bool = False) -> CommandEvent:
    target = SqlServerTarget("127.0.0.1", port, "", "sa")
    channel = await SqlServerQueryChannel.open(
        target, SqlServerCredential(password="pw"), policy=_guard(), connect_timeout=2
    )
    if ssl_target:
        # 跳过真实 CA：只验证 Prelogin 拒绝加密时在 start_tls 之前 fail-closed。
        channel._ssl = ssl.create_default_context()
    return await channel.run_query("SELECT 1", _Sink(), sequence=0)


_PRELOGIN_NO_TLS = _pack_tds(_TYPE_PRELOGIN, _build_prelogin(encrypt=_ENCRYPT_NOT_SUP))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("replies", "ssl_target", "expected"),
    [
        ([_pack_tds(_TYPE_SQL_BATCH, b"x")], False, "SQLSERVER_PROTOCOL_INVALID"),
        ([_PRELOGIN_NO_TLS], True, "SQLSERVER_TLS_NOT_AVAILABLE"),
        (
            [_PRELOGIN_NO_TLS, _pack_tds(_TYPE_LOGIN7, _loginack())],
            False,
            "SQLSERVER_AUTH_FAILED",
        ),
        (
            [
                _PRELOGIN_NO_TLS,
                _pack_tds(_TYPE_TABULAR, _loginack() + _done()),
                _pack_tds(_TYPE_PRELOGIN, _done()),
            ],
            False,
            "SQLSERVER_PROTOCOL_INVALID",
        ),
    ],
)
async def test_channel_fails_closed_on_unexpected_server_messages(
    replies: list[bytes], ssl_target: bool, expected: str
) -> None:
    async for port in _scripted_server(replies):
        with pytest.raises(SqlServerChannelError) as exc:
            await _run(port, ssl_target=ssl_target)
        assert _code(exc) == expected


@pytest.mark.asyncio
async def test_channel_maps_refused_connection_and_runs_script() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    with pytest.raises(SqlServerChannelError) as refused:
        await _run(closed_port)
    assert _code(refused) == "SQLSERVER_CONNECT_FAILED"

    row = bytes([_TOKEN_ROW]) + struct.pack("<i", 1)
    replies = [
        _PRELOGIN_NO_TLS,
        _pack_tds(_TYPE_TABULAR, _loginack() + _done()),
        _pack_tds(_TYPE_TABULAR, _colmeta(b"\x38") + row + _done()),
    ]
    async for port in _scripted_server(replies):
        channel = await SqlServerQueryChannel.open(
            SqlServerTarget("127.0.0.1", port, "app", "sa"),
            SqlServerCredential(password="pw"),
            policy=_guard(),
        )
        sink = _Sink()
        events = await channel.run_script(["SELECT 1"], sink, start_sequence=5)
        await channel.close()
    assert [(e.sequence, e.exit_code, e.output_excerpt) for e in events] == [(5, 0, "1")]
    assert sink.events == events
