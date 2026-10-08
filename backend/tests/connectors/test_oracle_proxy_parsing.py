"""#t71 Oracle TNS 子集编解码边界：短包 / 坏魔数 / 非预期包类型一律 fail-closed。"""

from __future__ import annotations

import asyncio
import socket
import ssl
import struct
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest

from app.connectors.command_policy import CommandPolicyGuard, InMemoryCommandAuditSink
from app.connectors.oracle_proxy import (
    _FLAG_TLS,
    _JG_MAGIC,
    _TNS_ACCEPT,
    _TNS_ACK,
    _TNS_DATA,
    _TNS_REFUSE,
    OracleChannelError,
    OracleCredential,
    OracleQueryChannel,
    OracleTarget,
    _build_accept_payload,
    _build_auth_req,
    _build_auth_resp,
    _build_connect_payload,
    _build_query_req,
    _build_query_resp,
    _build_refuse_payload,
    _build_ssl_context,
    _pack_data,
    _pack_tns,
    _parse_accept_flags,
    _parse_auth_req,
    _parse_auth_resp,
    _parse_connect_data,
    _parse_connect_flags,
    _parse_query_req,
    _parse_query_resp,
    _parse_refuse_reason,
    _read_tns_message,
    _tls_server_hostname,
    _unpack_data,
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


def _code(exc: pytest.ExceptionInfo[OracleChannelError]) -> str:
    return str(exc.value.code)


def test_credential_and_tls_preflight_fail_closed() -> None:
    with pytest.raises(OracleChannelError) as missing:
        OracleCredential(password="")
    assert _code(missing) == "ORACLE_CREDENTIAL_MISSING"

    with pytest.raises(OracleChannelError) as invalid_ca:
        _build_ssl_context(
            OracleTarget("db", 1521, "ORCL", "scott", require_tls=True, server_ca="garbage")
        )
    assert _code(invalid_ca) == "ORACLE_TLS_CA_INVALID"
    assert _build_ssl_context(OracleTarget("db", 1521, "ORCL", "scott")) is None
    assert _tls_server_hostname("oracle.internal") == "oracle.internal"
    assert _tls_server_hostname("10.1.2.3") == "10.1.2.3"


@pytest.mark.asyncio
async def test_read_tns_message_rejects_short_length() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(struct.pack("!HHBBH", 4, 0, _TNS_DATA, 0, 0))
    with pytest.raises(OracleChannelError) as exc:
        await _read_tns_message(reader)
    assert _code(exc) == "ORACLE_PROTOCOL_INVALID"

    ok = asyncio.StreamReader()
    ok.feed_data(_pack_tns(_TNS_ACK, b"xy"))
    assert await _read_tns_message(ok) == (_TNS_ACK, b"xy")


def test_connect_and_accept_payload_round_trip_and_short_inputs() -> None:
    payload = _build_connect_payload(
        host="db", port=1521, service="ORCLPDB", username="scott", request_tls=True
    )
    assert _parse_connect_flags(payload) == _FLAG_TLS
    assert "(SERVICE_NAME=ORCLPDB)" in _parse_connect_data(payload)
    assert "(USER=scott)" in _parse_connect_data(payload)
    assert _parse_connect_flags(b"\x00") == 0
    assert _parse_connect_data(b"\x00") == ""
    # 偏移越界：回退为固定前缀之后的数据，而不是越界读。
    bogus = struct.pack("!HHII", 9999, 5, 0, 0) + b"hello"
    assert _parse_connect_data(bogus) == "hello"

    assert _parse_accept_flags(_build_accept_payload(offer_tls=True)) == _FLAG_TLS
    assert _parse_accept_flags(_build_accept_payload(offer_tls=False)) == 0
    assert _parse_accept_flags(b"") == 0


def test_refuse_reason_and_data_framing() -> None:
    assert _parse_refuse_reason(_build_refuse_payload("ORA-12514")) == "ORA-12514"
    assert _parse_refuse_reason(b"\x00") == "refused"
    assert _parse_refuse_reason(_build_refuse_payload("")) == "refused"
    assert _unpack_data(_pack_data(b"inner")) == b"inner"
    with pytest.raises(OracleChannelError) as exc:
        _unpack_data(b"\x00")
    assert _code(exc) == "ORACLE_PROTOCOL_INVALID"


def test_auth_request_round_trip_and_malformed_frames() -> None:
    frame = _build_auth_req(username="scott", service="ORCL", password="tiger")
    assert b"tiger" not in frame
    assert _parse_auth_req(frame) == ("scott", "ORCL", "tiger")

    malformed = [
        b"XXXX\x01",  # 魔数错误
        _JG_MAGIC + b"\x01\x00",  # 用户名长度字段截断
        _JG_MAGIC + b"\x01\x00\x09ab",  # 用户名越界
        _JG_MAGIC + b"\x01\x00\x01a\x00\x01b",  # 缺口令长度字段
    ]
    for inner in malformed:
        with pytest.raises(OracleChannelError) as exc:
            _parse_auth_req(inner)
        assert _code(exc) == "ORACLE_PROTOCOL_INVALID"


def test_auth_response_status_and_magic_are_enforced() -> None:
    _parse_auth_resp(_build_auth_resp(ok=True))
    for inner in (_build_auth_resp(ok=False, message="ORA-01017"), b"JGOR\x02"):
        with pytest.raises(OracleChannelError) as exc:
            _parse_auth_resp(inner)
        assert _code(exc) == "ORACLE_AUTH_FAILED"


def test_query_frames_round_trip_and_truncation() -> None:
    assert _parse_query_req(_build_query_req("SELECT 1 FROM dual")) == "SELECT 1 FROM dual"
    with pytest.raises(OracleChannelError):
        _parse_query_req(b"JGOR\x04\x00\x00\x00\x00")

    resp = _build_query_resp(exit_code=1, stdout="", stderr="ORA-00942")
    assert _parse_query_resp(resp) == ("", "ORA-00942", 1)
    # stderr 长度字段缺失：只返回 stdout。
    no_stderr = _JG_MAGIC + bytes([0x04, 0]) + struct.pack("!I", 2) + b"ok"
    assert _parse_query_resp(no_stderr) == ("ok", "", 0)
    for inner in (b"JGOR\x03" + b"\x00" * 5, _JG_MAGIC + bytes([0x04, 0, 0, 0])):
        with pytest.raises(OracleChannelError) as exc:
            _parse_query_resp(inner)
        assert _code(exc) == "ORACLE_PROTOCOL_INVALID"


# ---------------------------------------------------------------------------
# 通道级异常路径：脚本化假 listener，按顺序回放 TNS 包。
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


async def _scripted_listener(replies: list[bytes]) -> AsyncIterator[int]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            for reply in replies:
                await _read_tns_message(reader)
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
    channel = await OracleQueryChannel.open(
        OracleTarget("127.0.0.1", port, "", "scott"),
        OracleCredential(password="tiger"),
        policy=_guard(),
        connect_timeout=2,
    )
    if ssl_target:
        # 跳过真实 CA：只验证 Accept 未提供 TLS 时在 start_tls 之前 fail-closed。
        channel._ssl = ssl.create_default_context()
    return await channel.run_query("SELECT 1 FROM dual", _Sink(), sequence=0)


_ACCEPT = _pack_tns(_TNS_ACCEPT, _build_accept_payload(offer_tls=False))
_AUTH_OK = _pack_tns(_TNS_DATA, _pack_data(_build_auth_resp(ok=True)))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("replies", "ssl_target", "expected"),
    [
        ([_pack_tns(_TNS_REFUSE, _build_refuse_payload())], False, "ORACLE_AUTH_FAILED"),
        ([_pack_tns(_TNS_ACK, b"")], False, "ORACLE_PROTOCOL_INVALID"),
        ([_ACCEPT], True, "ORACLE_TLS_NOT_AVAILABLE"),
        ([_ACCEPT, _pack_tns(_TNS_REFUSE, _build_refuse_payload())], False, "ORACLE_AUTH_FAILED"),
        ([_ACCEPT, _pack_tns(_TNS_ACK, b"")], False, "ORACLE_AUTH_FAILED"),
        ([_ACCEPT, _AUTH_OK, _pack_tns(_TNS_ACK, b"")], False, "ORACLE_PROTOCOL_INVALID"),
    ],
)
async def test_channel_fails_closed_on_unexpected_listener_packets(
    replies: list[bytes], ssl_target: bool, expected: str
) -> None:
    async for port in _scripted_listener(replies):
        with pytest.raises(OracleChannelError) as exc:
            await _run(port, ssl_target=ssl_target)
        assert _code(exc) == expected


@pytest.mark.asyncio
async def test_channel_maps_refused_connection_and_runs_script() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    with pytest.raises(OracleChannelError) as refused:
        await _run(closed_port)
    assert _code(refused) == "ORACLE_CONNECT_FAILED"

    query_resp = _pack_tns(_TNS_DATA, _pack_data(_build_query_resp(exit_code=0, stdout="1")))
    async for port in _scripted_listener([_ACCEPT, _AUTH_OK, query_resp]):
        channel = await OracleQueryChannel.open(
            OracleTarget("127.0.0.1", port, "ORCLPDB", "scott"),
            OracleCredential(password="tiger"),
            policy=_guard(),
        )
        sink = _Sink()
        events = await channel.run_script(["SELECT 1 FROM dual"], sink, start_sequence=3)
        await channel.close()
    assert [(e.sequence, e.exit_code, e.output_excerpt) for e in events] == [(3, 0, "1")]
    assert sink.events == events
