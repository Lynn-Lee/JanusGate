"""#t70 浏览器 Guacamole WebSocket 到 guacd TCP 流的安全代理。"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from typing import Protocol

from app.graphical.gateway import (
    _MAX_INSTRUCTION_BYTES,
    GraphicalGatewayError,
    _encode_instruction,
    _read_instruction,
    _write_instruction,
)
from app.graphical.lease import GRAPHICAL_PROTOCOLS
from app.graphical.security import (
    GraphicalSecurityError,
    apply_graphical_connect_parameters,
)


class GraphicalWebSocket(Protocol):
    """FastAPI WebSocket 所需的最小接口，便于纯 asyncio 契约测试。"""

    async def receive_bytes(self) -> bytes: ...

    async def send_bytes(self, data: bytes) -> None: ...


class GuacamoleWebSocketProxy:
    """代理 Guacamole 握手，并阻断浏览器向 guacd 提交目标凭据。"""

    def __init__(self, *, host: str, port: int, timeout_seconds: float = 10.0) -> None:
        self._host = host
        self._port = port
        self._timeout_seconds = timeout_seconds

    async def run(
        self,
        websocket: GraphicalWebSocket,
        *,
        protocol: str,
        parameters: Mapping[str, str],
        on_ready: Callable[[str], Awaitable[None] | None] | None = None,
        on_server_data: Callable[[bytes], Awaitable[None] | None] | None = None,
    ) -> None:
        """完成握手并转发 ready 后的 Guacamole 二进制流。"""

        if protocol not in GRAPHICAL_PROTOCOLS:
            raise GraphicalGatewayError("GRAPHICAL_PROTOCOL_UNSUPPORTED")
        try:
            parameters = apply_graphical_connect_parameters(protocol, parameters)
        except GraphicalSecurityError as exc:
            raise GraphicalGatewayError(exc.code) from exc
        buffer = bytearray()
        client_opcode, client_args = await self._receive_instruction(websocket, buffer)
        if client_opcode != "select" or client_args != [protocol]:
            raise GraphicalGatewayError("GRAPHICAL_PROTOCOL_MISMATCH")
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self._host, self._port),
                timeout=self._timeout_seconds,
            )
        except TimeoutError as exc:
            raise GraphicalGatewayError("GRAPHICAL_GATEWAY_TIMEOUT") from exc
        except OSError as exc:
            raise GraphicalGatewayError("GRAPHICAL_GATEWAY_UNAVAILABLE") from exc

        try:
            await _write_instruction(writer, "select", protocol)
            server_opcode, server_args = await asyncio.wait_for(
                _read_instruction(reader), timeout=self._timeout_seconds
            )
            if server_opcode != "args":
                raise GraphicalGatewayError("GRAPHICAL_GATEWAY_PROTOCOL_ERROR")
            await websocket.send_bytes(_encode_instruction(server_opcode, *server_args))

            parameter_names = [
                value for value in server_args if not value.startswith("VERSION_")
            ]
            while True:
                opcode, args = await self._receive_instruction(websocket, buffer)
                if opcode == "connect":
                    await _write_instruction(
                        writer,
                        "connect",
                        *(parameters.get(name, "") for name in parameter_names),
                    )
                    break
                if opcode not in {"size", "audio", "video", "image", "timezone"}:
                    raise GraphicalGatewayError("GRAPHICAL_PROTOCOL_ERROR")
                await _write_instruction(writer, opcode, *args)

            ready_opcode, ready_args = await asyncio.wait_for(
                _read_instruction(reader), timeout=self._timeout_seconds
            )
            if ready_opcode == "error":
                raise GraphicalGatewayError("GRAPHICAL_GATEWAY_REJECTED")
            if ready_opcode != "ready" or not ready_args:
                raise GraphicalGatewayError("GRAPHICAL_GATEWAY_PROTOCOL_ERROR")
            if on_ready is not None:
                result = on_ready(ready_args[-1])
                if inspect.isawaitable(result):
                    await result
            await websocket.send_bytes(_encode_instruction(ready_opcode, *ready_args))

            await self._pump(websocket, reader, writer, on_server_data=on_server_data)
        except GraphicalGatewayError:
            raise
        except TimeoutError as exc:
            raise GraphicalGatewayError("GRAPHICAL_GATEWAY_TIMEOUT") from exc
        except (ConnectionError, OSError, asyncio.IncompleteReadError) as exc:
            raise GraphicalGatewayError("GRAPHICAL_GATEWAY_PROTOCOL_ERROR") from exc
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    async def _pump(
        self,
        websocket: GraphicalWebSocket,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        on_server_data: Callable[[bytes], Awaitable[None] | None] | None,
    ) -> None:
        async def tcp_to_websocket() -> None:
            while data := await reader.read(64 * 1024):
                if on_server_data is not None:
                    result = on_server_data(data)
                    if inspect.isawaitable(result):
                        await result
                await websocket.send_bytes(data)

        async def websocket_to_tcp() -> None:
            while True:
                data = await websocket.receive_bytes()
                if not data:
                    raise ConnectionError("empty WebSocket message")
                writer.write(data)
                await writer.drain()

        tasks = {
            asyncio.create_task(tcp_to_websocket()),
            asyncio.create_task(websocket_to_tcp()),
        }
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        for task in done:
            exception = task.exception()
            if exception is not None and not isinstance(exception, ConnectionError):
                raise exception

    @staticmethod
    async def _receive_instruction(
        websocket: GraphicalWebSocket, buffer: bytearray
    ) -> tuple[str, list[str]]:
        while b";" not in buffer:
            chunk = await websocket.receive_bytes()
            if not chunk:
                raise ConnectionError("empty WebSocket message")
            buffer.extend(chunk)
            if len(buffer) > _MAX_INSTRUCTION_BYTES:
                raise GraphicalGatewayError("GRAPHICAL_PROTOCOL_ERROR")
        raw, _, remainder = buffer.partition(b";")
        buffer.clear()
        buffer.extend(remainder)
        try:
            values = (raw + b";")[:-1].decode("utf-8").split(",")
            parsed: list[str] = []
            for value in values:
                length_text, separator, token = value.partition(".")
                if not separator or int(length_text) != len(token):
                    raise GraphicalGatewayError("GRAPHICAL_PROTOCOL_ERROR")
                parsed.append(token)
        except (UnicodeDecodeError, ValueError) as exc:
            raise GraphicalGatewayError("GRAPHICAL_PROTOCOL_ERROR") from exc
        if not parsed:
            raise GraphicalGatewayError("GRAPHICAL_PROTOCOL_ERROR")
        return parsed[0], parsed[1:]
