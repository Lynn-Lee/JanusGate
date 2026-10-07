"""#t70 浏览器 Guacamole WebSocket 到 guacd 的握手代理测试。"""

import asyncio

import pytest

from app.graphical.gateway import _encode_instruction, _read_instruction
from app.graphical.proxy import GuacamoleWebSocketProxy


class FakeWebSocket:
    def __init__(self, messages: list[bytes]) -> None:
        self._messages = list(messages)
        self.sent: list[bytes] = []

    async def receive_bytes(self) -> bytes:
        if not self._messages:
            raise ConnectionError("browser disconnected")
        return self._messages.pop(0)

    async def send_bytes(self, data: bytes) -> None:
        self.sent.append(data)


def _browser_handshake(protocol: str) -> list[bytes]:
    return [
        _encode_instruction("select", protocol),
        _encode_instruction("size", "1024", "768", "96"),
        _encode_instruction("audio"),
        _encode_instruction("video"),
        _encode_instruction("image", "image/png"),
        _encode_instruction("timezone", "UTC"),
        _encode_instruction("connect", "evil-host", "secret-from-browser"),
    ]


@pytest.mark.asyncio
async def test_proxy_replaces_browser_connect_parameters_and_forwards_ready() -> None:
    seen_connect: list[list[str]] = []

    async def guacd_handler(reader, writer) -> None:
        opcode, args = await _read_instruction(reader)
        assert opcode == "select"
        assert args == ["rdp"]
        writer.write(_encode_instruction("args", "VERSION_1_5_0", "hostname", "password"))
        await writer.drain()
        while True:
            opcode, args = await _read_instruction(reader)
            if opcode == "connect":
                seen_connect.append(args)
                writer.write(_encode_instruction("ready", "guacd-session-1"))
                writer.write(_encode_instruction("sync", "1"))
                await writer.drain()
                break
        await reader.read()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(guacd_handler, "127.0.0.1", 0)
    host, port = server.sockets[0].getsockname()[:2]
    websocket = FakeWebSocket(_browser_handshake("rdp"))
    ready: list[str] = []
    server_data: list[bytes] = []
    try:
        proxy = GuacamoleWebSocketProxy(host=host, port=port, timeout_seconds=1)
        await proxy.run(
            websocket,
            protocol="rdp",
            parameters={"hostname": "10.0.0.8", "password": "vault-secret"},
            on_ready=ready.append,
            on_server_data=server_data.append,
        )
    finally:
        server.close()
        await server.wait_closed()

    assert seen_connect == [["10.0.0.8", "vault-secret"]]
    assert ready == ["guacd-session-1"]
    sent = b"".join(websocket.sent)
    assert b"vault-secret" not in sent
    assert _encode_instruction("ready", "guacd-session-1") in sent
    assert _encode_instruction("sync", "1") in b"".join(server_data)


@pytest.mark.asyncio
async def test_proxy_rejects_protocol_mismatch_before_connecting() -> None:
    server_connected = asyncio.Event()

    async def guacd_handler(reader, writer) -> None:
        server_connected.set()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(guacd_handler, "127.0.0.1", 0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        proxy = GuacamoleWebSocketProxy(host=host, port=port, timeout_seconds=1)
        with pytest.raises(ValueError, match="GRAPHICAL_PROTOCOL_MISMATCH"):
            await proxy.run(
                FakeWebSocket(_browser_handshake("vnc")),
                protocol="rdp",
                parameters={"hostname": "10.0.0.8"},
            )
        assert not server_connected.is_set()
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_proxy_forces_rdp_nla_security_parameters() -> None:
    seen_connect: list[list[str]] = []

    async def guacd_handler(reader, writer) -> None:
        opcode, args = await _read_instruction(reader)
        assert opcode == "select"
        writer.write(
            _encode_instruction(
                "args",
                "VERSION_1_5_0",
                "hostname",
                "port",
                "username",
                "password",
                "security",
                "ignore-cert",
                "disable-auth",
            )
        )
        await writer.drain()
        while True:
            opcode, args = await _read_instruction(reader)
            if opcode == "connect":
                seen_connect.append(args)
                writer.write(_encode_instruction("ready", "guacd-session-nla"))
                await writer.drain()
                break
        await reader.read()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(guacd_handler, "127.0.0.1", 0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        proxy = GuacamoleWebSocketProxy(host=host, port=port, timeout_seconds=1)
        await proxy.run(
            FakeWebSocket(_browser_handshake("rdp")),
            protocol="rdp",
            parameters={
                "hostname": "10.0.0.8",
                "port": "3389",
                "username": "Administrator",
                "password": "vault-secret",
                "security": "rdp",
                "ignore-cert": "true",
            },
        )
        raise AssertionError("insecure RDP parameters must fail closed")
    except ValueError as exc:
        assert "GRAPHICAL_RDP_INSECURE" in str(exc)
    finally:
        server.close()
        await server.wait_closed()
    assert seen_connect == []


@pytest.mark.asyncio
async def test_proxy_injects_nla_when_guacd_requests_security_args() -> None:
    seen_connect: list[list[str]] = []

    async def guacd_handler(reader, writer) -> None:
        await _read_instruction(reader)
        writer.write(
            _encode_instruction(
                "args",
                "hostname",
                "password",
                "security",
                "ignore-cert",
                "disable-auth",
            )
        )
        await writer.drain()
        while True:
            opcode, args = await _read_instruction(reader)
            if opcode == "connect":
                seen_connect.append(args)
                writer.write(_encode_instruction("ready", "guacd-session-2"))
                await writer.drain()
                break
        await reader.read()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(guacd_handler, "127.0.0.1", 0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        proxy = GuacamoleWebSocketProxy(host=host, port=port, timeout_seconds=1)
        await proxy.run(
            FakeWebSocket(_browser_handshake("rdp")),
            protocol="rdp",
            parameters={"hostname": "10.0.0.8", "password": "vault-secret"},
        )
    finally:
        server.close()
        await server.wait_closed()

    assert seen_connect == [["10.0.0.8", "vault-secret", "nla", "false", "false"]]
