"""#t70 graphical gateway adapter 与租约接线测试。"""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base
from app.graphical.gateway import (
    GraphicalGatewayError,
    GraphicalGatewayService,
    GraphicalGatewaySession,
    GuacamoleGatewayAdapter,
)
from app.graphical.lease import GraphicalSessionLeaseService
from tests.test_graphical_lease import seed_graphical_session


def _encode_instruction(opcode: str, *args: str) -> bytes:
    values = (opcode, *args)
    return (
        ",".join(f"{len(value)}.{value}" for value in values) + ";"
    ).encode("utf-8")


async def _read_instruction(reader) -> tuple[str, list[str]]:
    raw = await reader.readuntil(b";")
    values = raw[:-1].decode("utf-8").split(",")
    parsed = [value.split(".", 1)[1] for value in values]
    return parsed[0], parsed[1:]


@pytest.fixture
async def session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.fixture
def graphical_lease(session_factory) -> GraphicalSessionLeaseService:
    return GraphicalSessionLeaseService(
        session_factory,
        clock=lambda: datetime(2026, 9, 28, 12, 0, tzinfo=UTC),
    )


@pytest.mark.asyncio
async def test_guacamole_adapter_handshakes_and_closes() -> None:
    seen: list[tuple[str, list[str]]] = []

    async def handler(reader, writer) -> None:
        while True:
            opcode, args = await _read_instruction(reader)
            seen.append((opcode, args))
            if opcode == "select":
                writer.write(
                    _encode_instruction(
                        "args",
                        "VERSION_1_5_0",
                        "hostname",
                        "port",
                        "username",
                        "password",
                    )
                )
                await writer.drain()
            elif opcode == "connect":
                writer.write(_encode_instruction("ready", "gateway-1"))
                await writer.drain()
            elif opcode == "disconnect":
                break
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        adapter = GuacamoleGatewayAdapter(host=host, port=port, timeout_seconds=1)
        session = await adapter.open(
            protocol="rdp",
            parameters={
                "hostname": "10.0.0.8",
                "port": "3389",
                "username": "admin",
                "password": "secret",
            },
        )
        assert session.gateway_session_id == "gateway-1"
        await adapter.close(session)
    finally:
        server.close()
        await server.wait_closed()

    assert [item[0] for item in seen] == [
        "select",
        "size",
        "audio",
        "video",
        "image",
        "timezone",
        "connect",
        "disconnect",
    ]
    connect = next(args for opcode, args in seen if opcode == "connect")
    assert connect == ["10.0.0.8", "3389", "admin", "secret"]


@pytest.mark.asyncio
async def test_guacamole_adapter_maps_handshake_timeout() -> None:
    async def hanging_handler(reader, writer) -> None:
        await asyncio.sleep(1)
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(hanging_handler, "127.0.0.1", 0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        adapter = GuacamoleGatewayAdapter(host=host, port=port, timeout_seconds=0.05)
        with pytest.raises(GraphicalGatewayError, match="GRAPHICAL_GATEWAY_TIMEOUT"):
            await adapter.open(protocol="vnc", parameters={"hostname": "10.0.0.9"})
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_gateway_service_activates_lease_after_gateway_open(
    graphical_lease: GraphicalSessionLeaseService,
) -> None:
    class FakeAdapter:
        async def open(self, *, protocol: str, parameters: dict[str, str]) -> GraphicalGatewaySession:
            return GraphicalGatewaySession(gateway_session_id="fake-1", protocol=protocol)

        async def close(self, session: GraphicalGatewaySession) -> None:
            return None

    await seed_graphical_session(graphical_lease.session_factory, "session-a", "rdp")
    issued = await graphical_lease.issue(
        tenant_id="tenant-a",
        subject_id="user-a",
        session_id="session-a",
        asset_id="asset-a",
        account_id="account-a",
        protocol="rdp",
    )
    service = GraphicalGatewayService(graphical_lease, FakeAdapter())
    handle = await service.open(
        issued.ticket,
        tenant_id="tenant-a",
        subject_id="user-a",
        asset_id="asset-a",
        account_id="account-a",
        protocol="rdp",
        parameters={"hostname": "10.0.0.8"},
    )

    assert handle.gateway_session_id == "fake-1"
    assert (await graphical_lease.get(issued.lease_id, tenant_id="tenant-a")).status == "active"


@pytest.mark.asyncio
async def test_gateway_failure_marks_lease_failed_without_leaking_parameters(
    graphical_lease: GraphicalSessionLeaseService,
) -> None:
    class FailingAdapter:
        async def open(self, *, protocol: str, parameters: dict[str, str]) -> GraphicalGatewaySession:
            raise GraphicalGatewayError("GRAPHICAL_GATEWAY_TIMEOUT")

        async def close(self, session: GraphicalGatewaySession) -> None:
            return None

    issued = await graphical_lease.issue(
        tenant_id="tenant-a",
        subject_id="user-a",
        session_id="session-a",
        asset_id="asset-a",
        account_id="account-a",
        protocol="vnc",
    )
    service = GraphicalGatewayService(graphical_lease, FailingAdapter())

    with pytest.raises(GraphicalGatewayError, match="GRAPHICAL_GATEWAY_TIMEOUT") as error:
        await service.open(
            issued.ticket,
            tenant_id="tenant-a",
            subject_id="user-a",
            asset_id="asset-a",
            account_id="account-a",
            protocol="vnc",
            parameters={"password": "do-not-leak"},
        )

    assert "do-not-leak" not in str(error.value)
    lease = await graphical_lease.get(issued.lease_id, tenant_id="tenant-a")
    assert lease.status == "failed"
    assert lease.failure_reason == "GRAPHICAL_GATEWAY_TIMEOUT"
