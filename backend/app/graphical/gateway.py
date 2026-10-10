"""#t70 Guacamole gateway adapter 与图形租约接线。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Protocol

from app.graphical.failure_reason import (
    GRAPHICAL_LOG_ALLOWLIST,
    graphical_failure_reason,
)
from app.graphical.lease import GRAPHICAL_PROTOCOLS, GraphicalSessionLeaseService
from app.graphical.security import (
    GraphicalSecurityError,
    apply_graphical_connect_parameters,
)
from app.services.safe_exception import log_redacted_exception

logger = logging.getLogger(__name__)

_MAX_INSTRUCTION_BYTES = 64 * 1024


class GraphicalGatewayError(ValueError):
    """可安全返回给控制面的 gateway 错误，不携带目标凭据或原始参数。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class GraphicalGatewaySession:
    """已建立的 gateway 会话；网络流只存在于 gateway adapter 内存中。"""

    gateway_session_id: str
    protocol: str
    reader: asyncio.StreamReader | None = field(default=None, repr=False, compare=False)
    writer: asyncio.StreamWriter | None = field(default=None, repr=False, compare=False)


class GraphicalGatewayAdapter(Protocol):
    """外部图形 gateway 的最小异步契约。"""

    async def open(
        self, *, protocol: str, parameters: Mapping[str, str]
    ) -> GraphicalGatewaySession: ...

    async def close(self, session: GraphicalGatewaySession) -> None: ...


class GuacamoleGatewayAdapter:
    """通过 guacd 的 Guacamole TCP 协议建立和关闭图形会话。"""

    def __init__(self, *, host: str, port: int, timeout_seconds: float = 10.0) -> None:
        self._host = host
        self._port = port
        self._timeout_seconds = timeout_seconds

    async def open(
        self, *, protocol: str, parameters: Mapping[str, str]
    ) -> GraphicalGatewaySession:
        """完成 guacd 握手；超时或协议失败时不保留底层连接。"""

        if protocol not in GRAPHICAL_PROTOCOLS:
            raise GraphicalGatewayError("GRAPHICAL_PROTOCOL_UNSUPPORTED")
        try:
            parameters = apply_graphical_connect_parameters(protocol, parameters)
        except GraphicalSecurityError as exc:
            raise GraphicalGatewayError(exc.code) from exc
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
            gateway_session_id = await asyncio.wait_for(
                self._handshake(reader, writer, protocol, parameters),
                timeout=self._timeout_seconds,
            )
        except TimeoutError as exc:
            await self._close_writer(writer)
            raise GraphicalGatewayError("GRAPHICAL_GATEWAY_TIMEOUT") from exc
        except GraphicalGatewayError:
            await self._close_writer(writer)
            raise
        except (OSError, asyncio.IncompleteReadError, UnicodeError, ValueError) as exc:
            await self._close_writer(writer)
            raise GraphicalGatewayError("GRAPHICAL_GATEWAY_PROTOCOL_ERROR") from exc

        return GraphicalGatewaySession(
            gateway_session_id=gateway_session_id,
            protocol=protocol,
            reader=reader,
            writer=writer,
        )

    async def close(self, session: GraphicalGatewaySession) -> None:
        """发送 Guacamole disconnect 并释放底层 TCP 流。"""

        writer = session.writer
        if writer is None or writer.is_closing():
            return
        try:
            writer.write(_encode_instruction("disconnect"))
            await asyncio.wait_for(writer.drain(), timeout=self._timeout_seconds)
        except (OSError, TimeoutError):
            pass
        await self._close_writer(writer)

    async def _handshake(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        protocol: str,
        parameters: Mapping[str, str],
    ) -> str:
        await _write_instruction(writer, "select", protocol)
        opcode, args = await _read_instruction(reader)
        if opcode != "args":
            raise GraphicalGatewayError("GRAPHICAL_GATEWAY_PROTOCOL_ERROR")

        parameter_names = [value for value in args if not value.startswith("VERSION_")]
        for opcode_name, opcode_args in (
            ("size", ("1024", "768", "96")),
            ("audio", ()),
            ("video", ()),
            ("image", ("image/png", "image/jpeg")),
            ("timezone", ("UTC",)),
        ):
            await _write_instruction(writer, opcode_name, *opcode_args)
        await _write_instruction(
            writer,
            "connect",
            *(parameters.get(name, "") for name in parameter_names),
        )

        ready_opcode, ready_args = await _read_instruction(reader)
        if ready_opcode == "error":
            raise GraphicalGatewayError("GRAPHICAL_GATEWAY_REJECTED")
        if ready_opcode != "ready" or not ready_args:
            raise GraphicalGatewayError("GRAPHICAL_GATEWAY_PROTOCOL_ERROR")
        return ready_args[-1]

    @staticmethod
    async def _close_writer(writer: asyncio.StreamWriter) -> None:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()


class GraphicalGatewayService:
    """把 graphical lease 与外部 gateway 的打开/关闭生命周期绑定。"""

    def __init__(
        self,
        lease_service: GraphicalSessionLeaseService,
        adapter: GraphicalGatewayAdapter,
    ) -> None:
        self._lease_service = lease_service
        self._adapter = adapter

    async def open(
        self,
        ticket: str,
        *,
        tenant_id: str,
        subject_id: str,
        asset_id: str,
        account_id: str,
        protocol: str,
        parameters: Mapping[str, str],
    ) -> GraphicalGatewaySession:
        """先原子 claim 租约，再打开 gateway；失败则 fail-closed。"""

        lease = await self._lease_service.claim(
            ticket,
            tenant_id=tenant_id,
            subject_id=subject_id,
            asset_id=asset_id,
            account_id=account_id,
            protocol=protocol,
        )
        session: GraphicalGatewaySession | None = None
        try:
            session = await self._adapter.open(protocol=protocol, parameters=parameters)
            await self._lease_service.activate(
                lease.id,
                tenant_id=tenant_id,
                gateway_session_id=session.gateway_session_id,
            )
            return session
        except GraphicalGatewayError as exc:
            if session is not None:
                await self._adapter.close(session)
            log_redacted_exception(
                logger,
                "graphical gateway open failed",
                exc,
                allowlist=GRAPHICAL_LOG_ALLOWLIST,
            )
            await self._lease_service.fail(
                lease.id,
                tenant_id=tenant_id,
                reason_code=graphical_failure_reason(exc),
            )
            raise
        except Exception as exc:
            if session is not None:
                await self._adapter.close(session)
            log_redacted_exception(
                logger,
                "graphical gateway open failed",
                exc,
                allowlist=GRAPHICAL_LOG_ALLOWLIST,
            )
            await self._lease_service.fail(
                lease.id,
                tenant_id=tenant_id,
                reason_code=graphical_failure_reason(exc),
            )
            raise GraphicalGatewayError("GRAPHICAL_GATEWAY_FAILED") from exc

    async def close(
        self,
        lease_id: str,
        *,
        tenant_id: str,
        session: GraphicalGatewaySession,
    ) -> None:
        """先释放 gateway，再幂等关闭服务端租约。"""

        await self._adapter.close(session)
        await self._lease_service.close(lease_id, tenant_id=tenant_id)


async def _write_instruction(
    writer: asyncio.StreamWriter, opcode: str, *args: str
) -> None:
    writer.write(_encode_instruction(opcode, *args))
    await writer.drain()


async def _read_instruction(reader: asyncio.StreamReader) -> tuple[str, list[str]]:
    raw = await reader.readuntil(b";")
    if len(raw) > _MAX_INSTRUCTION_BYTES:
        raise GraphicalGatewayError("GRAPHICAL_GATEWAY_PROTOCOL_ERROR")
    try:
        values = raw[:-1].decode("utf-8").split(",")
        parsed: list[str] = []
        for value in values:
            length_text, separator, token = value.partition(".")
            if not separator or int(length_text) != len(token):
                raise GraphicalGatewayError("GRAPHICAL_GATEWAY_PROTOCOL_ERROR")
            parsed.append(token)
    except (UnicodeDecodeError, ValueError) as exc:
        raise GraphicalGatewayError("GRAPHICAL_GATEWAY_PROTOCOL_ERROR") from exc
    if not parsed:
        raise GraphicalGatewayError("GRAPHICAL_GATEWAY_PROTOCOL_ERROR")
    return parsed[0], parsed[1:]


def _encode_instruction(opcode: str, *args: str) -> bytes:
    values = (opcode, *args)
    return (",".join(f"{len(value)}.{value}" for value in values) + ";").encode("utf-8")
