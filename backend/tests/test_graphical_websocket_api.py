"""#t70 graphical WebSocket route：ticket claim、resolver、proxy 生命周期联调。"""

from dataclasses import dataclass

from fastapi.testclient import TestClient

from app.api.sessions.routes import (
    get_graphical_lease_service,
    get_graphical_recording_coordinator,
    get_graphical_resolver,
    get_graphical_websocket_proxy,
)
from app.api.sessions.service import ConnectorDispatchRequest
from app.main import app


@dataclass
class FakeLease:
    id: str
    tenant_id: str
    subject_id: str
    session_id: str
    asset_id: str
    account_id: str
    protocol: str
    status: str = "issued"
    gateway_session_id: str = ""


class FakeLeaseService:
    def __init__(self) -> None:
        self.lease = FakeLease(
            id="glease-test",
            tenant_id="tenant-a",
            subject_id="user-a",
            session_id="graphical-glease-test",
            asset_id="asset-a",
            account_id="Administrator",
            protocol="rdp",
        )

    async def claim_gateway_ticket(self, lease_id: str, ticket: str) -> FakeLease:
        assert lease_id == self.lease.id
        assert ticket == "ticket-test"
        self.lease.status = "connecting"
        return self.lease

    async def activate(self, lease_id: str, *, tenant_id: str, gateway_session_id: str) -> FakeLease:
        assert lease_id == self.lease.id
        assert tenant_id == self.lease.tenant_id
        self.lease.status = "active"
        self.lease.gateway_session_id = gateway_session_id
        return self.lease

    async def close(self, lease_id: str, *, tenant_id: str) -> FakeLease:
        assert lease_id == self.lease.id
        assert tenant_id == self.lease.tenant_id
        self.lease.status = "closed"
        return self.lease

    async def attach_recording(
        self, lease_id: str, *, tenant_id: str, recording_id: int
    ) -> FakeLease:
        assert lease_id == self.lease.id
        assert tenant_id == self.lease.tenant_id
        return self.lease

    async def fail(self, lease_id: str, *, tenant_id: str, reason_code: str) -> FakeLease:
        self.lease.status = "failed"
        return self.lease


class FakeGraphicalResolver:
    async def resolve_graphical(self, request: ConnectorDispatchRequest) -> dict[str, str]:
        return {"hostname": request.asset_id, "port": "3389", "password": "vault-secret"}


class FakeGraphicalProxy:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def run(self, websocket, *, protocol, parameters, on_ready, on_server_data=None):  # noqa: ANN001
        self.calls.append({"protocol": protocol, "parameters": parameters})
        await on_ready("ws-gateway-1")


class FakeRecordingCoordinator:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def begin(self, **kwargs: object) -> tuple[int, object]:
        self.calls.append("begin")
        return 7, object()

    async def write(self, handle: object, data: bytes) -> None:
        return None

    async def finalize(self, recording_id: int, *, tenant_id: str, handle: object) -> None:
        self.calls.append("finalize")

    async def abort(
        self, recording_id: int, *, tenant_id: str, handle: object, reason: str
    ) -> None:
        self.calls.append("abort")


def test_graphical_websocket_route_claims_resolves_activates_and_closes() -> None:
    lease_service = FakeLeaseService()
    proxy = FakeGraphicalProxy()
    recording = FakeRecordingCoordinator()
    app.dependency_overrides[get_graphical_lease_service] = lambda: lease_service
    app.dependency_overrides[get_graphical_resolver] = lambda: FakeGraphicalResolver()
    app.dependency_overrides[get_graphical_websocket_proxy] = lambda: proxy
    app.dependency_overrides[get_graphical_recording_coordinator] = lambda: recording
    try:
        with TestClient(app) as client, client.websocket_connect(
            "/api/v1/sessions/graphical/glease-test/ws?ticket=ticket-test"
        ):
            pass
    finally:
        app.dependency_overrides.clear()

    assert lease_service.lease.status == "closed"
    assert lease_service.lease.gateway_session_id == "ws-gateway-1"
    assert recording.calls == ["begin", "finalize"]
    assert proxy.calls == [
        {
            "protocol": "rdp",
            "parameters": {
                "hostname": "asset-a",
                "port": "3389",
                "password": "vault-secret",
            },
        }
    ]
