"""落库错误字段只保留白名单码或异常类名，原文不能从对应 API 读出。"""

from __future__ import annotations

import json
import logging
import re
import socket
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.audits.schemas import AuditEventCreate
from app.api.audits.service import SiemDeliveryError, audit_service
from app.core.config import settings
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.graphical.failure_reason import (
    GRAPHICAL_FAILURE_REASON_CODES,
    STORED_GRAPHICAL_FAILURE_CODES,
    coerce_graphical_failure_reason,
    graphical_failure_reason,
)
from app.graphical.gateway import GraphicalGatewayError, GraphicalGatewayService
from app.graphical.lease import GraphicalSessionLeaseService
from app.graphical.recording import GraphicalRecordingCoordinator, LocalGraphicalRecordingStore
from app.main import app
from app.models.asset import Asset, Platform
from app.models.automation import AutomationJobRun
from app.models.session_recording import SessionRecording
from app.models.webhook import NotificationDelivery, NotificationRule, WebhookEndpoint
from app.rbac.permissions import expand_legacy_admin_permissions
from app.services.ansible_playbook import AnsiblePlaybookWorkerHandler
from app.services.asset import ASSET_CONNECTIVITY_ERROR_CODES, AssetService
from app.services.audit_siem_delivery_worker import AuditSiemDeliveryWorker
from app.services.notification_delivery_worker import (
    NOTIFICATION_PUBLIC_ERROR_CODES,
    HttpWebhookNotificationSender,
    NotificationDeliverySender,
    NotificationDeliveryWorker,
)
from app.services.persisted_error_code import PERSISTED_ERROR_CODES, persisted_error_code
from app.services.session_public_error import JIT_GRANT_INACTIVE_CODES, SESSION_PUBLIC_ERROR_CODES

PEM = "-----BEGIN PRIVATE KEY-----\nMIIEFAKEKEY\n-----END PRIVATE KEY-----"
LONG_TEXT = "Y" * 500
DBAPI = "[parameters: ('SUP3RS3CRET',)]"
URL = "https://alice:SUP3RS3CRET@db.example/janus"
SECRETS = (
    "SUP3RS3CRET",
    "ACCOUNT_SUP3RS3CRET",
    "PASSWORD=SECRET",
    "PRIVATE KEY",
    "MIIEFAKEKEY",
    "Y" * 40,
    "[parameters:",
    "alice:",
)
_REPO_ROOT = Path(__file__).resolve().parents[2]
_JOB_SOURCES = (
    "backend/app/services/automation_worker.py",
    "backend/app/services/account_check.py",
    "backend/app/services/account_gather.py",
    "backend/app/services/account_gateway_verify.py",
    "backend/app/services/account_push.py",
    "backend/app/services/account_remove.py",
    "backend/app/services/account_verify.py",
    "backend/app/services/credential_rotation.py",
    "backend/app/services/ansible_playbook.py",
    "backend/app/services/ansible_adhoc.py",
    "backend/app/api/audits/typed.py",
)
_ACCOUNT_CHECK_CODES = (
    "ACCOUNT_NOT_FOUND",
    "ACCOUNT_INACTIVE",
    "ASSET_INACTIVE",
    "ACCOUNT_USERNAME_MISSING",
    "ACCOUNT_PROTOCOL_MISSING",
    "ACCOUNT_SECRET_REFERENCE_MISSING",
)


class PasswordStrError(Exception):
    """自定义 __str__ 返回全大写口令。"""

    def __str__(self) -> str:
        return "SUP3RS3CRET"


class PrefixedCodeError(Exception):
    """code 是带前缀的伪造码，__str__ 是带等号的口令。"""

    code = "ACCOUNT_SUP3RS3CRET"

    def __str__(self) -> str:
        return "PASSWORD=SECRET"


class LeakSiemError(SiemDeliveryError):
    """SIEM 投递失败，code 与原文都不在白名单里。"""

    def __init__(self, secret: str) -> None:
        RuntimeError.__init__(self, secret)
        self.code = secret


class CodedSiemError(SiemDeliveryError):
    """稳定码在白名单里，__str__ 仍是口令。"""

    def __init__(self) -> None:
        RuntimeError.__init__(self)
        self.code = "SIEM_DELIVERY_FAILED"

    def __str__(self) -> str:
        return "SUP3RS3CRET"


_LEAKS: tuple[tuple[str, BaseException], ...] = (
    ("caps", ValueError("SUP3RS3CRET")),
    ("prefix", ValueError("ACCOUNT_SUP3RS3CRET")),
    ("pem", ValueError(PEM)),
    ("long", ValueError(LONG_TEXT)),
    ("custom", PasswordStrError()),
    ("prefixed-code", PrefixedCodeError()),
    ("dbapi", ValueError(DBAPI)),
    ("url", ValueError(URL)),
)


def _hidden(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text


def _log_hidden(text: str) -> None:
    """日志摘要可以留下 URL 用户名。口令、PEM 和参数不能留下。"""

    for secret in SECRETS:
        if secret == "alice:":
            continue
        assert secret not in text
    assert "alice:SUP3RS3CRET" not in text


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def _api_text(path: str, session_factory: async_sessionmaker[AsyncSession], permissions: list[str]) -> str:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": "tenant-a",
        "permissions": list(expand_legacy_admin_permissions(permissions)),
    }
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    try:
        with TestClient(app) as client:
            response = client.get(path)
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200
    return response.text


class _RaisingSender(NotificationDeliverySender):
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    async def send(
        self,
        *,
        endpoint: WebhookEndpoint,
        delivery: NotificationDelivery,
        payload: dict[str, object],
    ) -> None:
        del endpoint, delivery, payload
        raise self._exc


async def _seed_delivery(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    name: str,
) -> int:
    now = datetime(2026, 10, 10, 1, 0, tzinfo=UTC)
    async with session_factory() as session:
        endpoint = WebhookEndpoint(
            tenant_id="tenant-a",
            name=name,
            url="https://hooks.example.test/janus",
            event_types_json=json.dumps(["audit.event.created"]),
            status="active",
        )
        session.add(endpoint)
        await session.flush()
        rule = NotificationRule(
            tenant_id="tenant-a",
            name=f"rule-{name}",
            event_types_json=json.dumps(["audit.event.created"]),
            webhook_endpoint_id=endpoint.id,
            status="active",
        )
        session.add(rule)
        await session.flush()
        delivery = NotificationDelivery(
            tenant_id="tenant-a",
            notification_rule_id=rule.id,
            webhook_endpoint_id=endpoint.id,
            event_type="audit.event.created",
            payload_json=json.dumps({"audit_event_id": "evt-1"}),
            status="pending",
            attempts=0,
            next_attempt_at=now - timedelta(seconds=1),
        )
        session.add(delivery)
        await session.commit()
        return delivery.id


@pytest.mark.asyncio
async def test_notification_last_error_hides_leaks_from_row_and_api(
    session_factory: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR)
    now = datetime(2026, 10, 10, 1, 0, tzinfo=UTC)
    for _name, exc in _LEAKS:
        delivery_id = await _seed_delivery(session_factory, name=f"sink-{_name}")
        worker = NotificationDeliveryWorker(
            session_factory=session_factory,
            sender=_RaisingSender(exc),
        )
        await worker.run_due_once(now=now)
        async with session_factory() as session:
            delivery = await session.get(NotificationDelivery, delivery_id)
        assert delivery is not None
        assert delivery.last_error == type(exc).__name__
        _hidden(delivery.last_error)
    body = _api_text(
        "/api/v1/notification-deliveries/",
        session_factory,
        ["notifications:read"],
    )
    _hidden(body)
    _log_hidden(caplog.text)


@pytest.mark.asyncio
@pytest.mark.usefixtures("webhook_dns")
async def test_http_webhook_failure_stores_stable_code(
    session_factory: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR)

    def reject(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(500, text=f"password=SUP3RS3CRET {URL} {DBAPI}")

    delivery_id = await _seed_delivery(session_factory, name="sink-http")
    sender = HttpWebhookNotificationSender(http_client=httpx.AsyncClient(transport=httpx.MockTransport(reject)))
    worker = NotificationDeliveryWorker(session_factory=session_factory, sender=sender)
    await worker.run_due_once(now=datetime(2026, 10, 10, 1, 0, tzinfo=UTC))
    async with session_factory() as session:
        delivery = await session.get(NotificationDelivery, delivery_id)
    assert delivery is not None
    assert delivery.last_error == "WEBHOOK_DELIVERY_HTTP_FAILED"
    body = _api_text(
        "/api/v1/notification-deliveries/",
        session_factory,
        ["notifications:read"],
    )
    _hidden(body)
    _log_hidden(caplog.text)
    assert "503" not in (delivery.last_error or "")


def _audit_user() -> dict[str, object]:
    return {
        "id": "user-1",
        "username": "alice",
        "tenant_id": "tenant-a",
        "permissions": ["audit:write", "audit:read"],
    }


async def _create_and_list_audit(metadata: dict[str, object] | None = None) -> str:
    # B-6：通用审计写 POST 路由已删除，改经内部服务写入，再从列表 API 读回。
    app.dependency_overrides[current_user] = _audit_user
    try:
        created = await audit_service.create_event(
            AuditEventCreate(
                event_type="session.started",
                action="start_session",
                resource_type="asset",
                resource_id="asset-1",
                severity="low",
                message="session started",
                metadata=metadata or {},
            ),
            _audit_user(),
        )
        # C-3：投递失败发生在 outbox worker（创建只落库 pending），先跑一轮再读回。
        worker = AuditSiemDeliveryWorker(
            session_factory=audit_service._session_factory,
            siem_client=audit_service._siem_client,
        )
        await worker.run_due_once()
        with TestClient(app) as client:
            listed = client.get("/api/v1/audits/events")
    finally:
        app.dependency_overrides.clear()
    assert listed.status_code == 200
    return created.model_dump_json() + listed.text


@pytest.mark.asyncio
async def test_siem_delivery_error_hides_leaks_from_event_api(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR)

    class _Client:
        def __init__(self, exc: BaseException) -> None:
            self._exc = exc

        async def deliver(self, event: object) -> None:
            del event
            raise self._exc

    for _name, exc in _LEAKS:
        monkeypatch.setattr(audit_service, "_siem_client", _Client(LeakSiemError(str(exc))))
        body = await _create_and_list_audit()
        assert "LeakSiem" in body or type(exc).__name__ in body
        _hidden(body)
    monkeypatch.setattr(audit_service, "_siem_client", _Client(CodedSiemError()))
    coded = await _create_and_list_audit()
    assert "SIEM_DELIVERY_FAILED" in coded
    _hidden(coded)
    _log_hidden(caplog.text)


def test_asset_connectivity_error_hides_leaks_from_api(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR)
    monkeypatch.setattr(
        settings,
        "ASSET_TEST_CONNECTION_ALLOWLIST",
        ["8.8.8.8", "10.1.1.1"],
    )

    def _addrinfo(host: str, port: int, *args: object, **kwargs: object) -> list[tuple[object, ...]]:
        del args, kwargs
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (host, port))]

    monkeypatch.setattr("app.services.asset.socket.getaddrinfo", _addrinfo)

    async def override_db() -> AsyncGenerator[None, None]:
        yield None

    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": "tenant-a",
        "permissions": ["assets:test"],
    }
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    try:
        with TestClient(app) as client:
            blocked = client.post(
                "/api/v1/assets/test-connection",
                params={"address": "10.1.1.1", "port": 22},
            )
            assert blocked.status_code == 200
            assert blocked.json()["error"] == "SSRF protection: private/internal IP blocked"
            for _name, exc in _LEAKS:

                def fail(
                    *_args: object,
                    _exc: BaseException = exc,
                    **_kwargs: object,
                ) -> None:
                    raise _exc

                monkeypatch.setattr("app.services.asset.socket.create_connection", fail)
                response = client.post(
                    "/api/v1/assets/test-connection",
                    params={"address": "8.8.8.8", "port": 22},
                )
                assert response.status_code == 200
                assert response.json()["error"] == type(exc).__name__
                _hidden(response.text)
    finally:
        app.dependency_overrides.clear()
    _log_hidden(caplog.text)


@pytest.mark.asyncio
async def test_graphical_failure_reason_drops_raw_text(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR)
    leases = GraphicalSessionLeaseService(session_factory)
    for _name, exc in _LEAKS:
        assert graphical_failure_reason(exc) == type(exc).__name__
        assert coerce_graphical_failure_reason(str(exc)) == "GRAPHICAL_GATEWAY_FAILED"
        issued = await leases.issue(
            tenant_id="tenant-a",
            subject_id="user-a",
            session_id=f"session-{type(exc).__name__}-{_name}",
            asset_id="asset-a",
            account_id="account-a",
            protocol="rdp",
        )
        failed = await leases.fail(
            issued.lease_id,
            tenant_id="tenant-a",
            reason_code=str(exc),
        )
        assert failed.failure_reason == "GRAPHICAL_GATEWAY_FAILED"
        _hidden(failed.failure_reason)

    class_name_lease = await leases.issue(
        tenant_id="tenant-a",
        subject_id="user-a",
        session_id="session-class",
        asset_id="asset-a",
        account_id="account-a",
        protocol="rdp",
    )
    kept = await leases.fail(
        class_name_lease.lease_id,
        tenant_id="tenant-a",
        reason_code="TimeoutError",
    )
    assert kept.failure_reason == "TimeoutError"

    store = LocalGraphicalRecordingStore(tmp_path)
    coordinator = GraphicalRecordingCoordinator(session_factory=session_factory, store=store)
    for _name, exc in _LEAKS:
        recording_id, handle = await coordinator.begin(
            tenant_id="tenant-a",
            session_id=f"rec-{_name}",
            subject_id="user-1",
            asset_id="asset-1",
            account_id="Administrator",
            protocol="rdp",
        )
        await coordinator.abort(
            recording_id,
            tenant_id="tenant-a",
            handle=handle,
            reason=str(exc),
        )
        async with session_factory() as session:
            recording = await session.get(SessionRecording, recording_id)
        assert recording is not None
        assert recording.failure_reason == "GRAPHICAL_GATEWAY_FAILED"
        _hidden(recording.failure_reason)

    class _Adapter:
        async def open(self, *, protocol: str, parameters: dict[str, str]) -> object:
            del protocol, parameters
            raise RuntimeError(URL)

        async def close(self, session: object) -> None:
            del session

    issued = await leases.issue(
        tenant_id="tenant-a",
        subject_id="user-a",
        session_id="session-gateway",
        asset_id="asset-a",
        account_id="account-a",
        protocol="vnc",
    )
    gateway = GraphicalGatewayService(leases, _Adapter())
    with pytest.raises(GraphicalGatewayError, match="GRAPHICAL_GATEWAY_FAILED") as raised:
        await gateway.open(
            issued.ticket,
            tenant_id="tenant-a",
            subject_id="user-a",
            asset_id="asset-a",
            account_id="account-a",
            protocol="vnc",
            parameters={"password": "SUP3RS3CRET"},
        )
    stored = await leases.get(issued.lease_id, tenant_id="tenant-a")
    assert stored.failure_reason == "RuntimeError"
    _hidden(str(raised.value))
    _hidden(stored.failure_reason)
    _log_hidden(caplog.text)


@pytest.mark.asyncio
async def test_playbook_error_code_and_job_audit_hide_dbapi_and_url(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(
            Asset(
                id=1,
                tenant_id="tenant-a",
                name="prod",
                address="203.0.113.10",
                platform_id=1,
                port=22,
                is_active=True,
            )
        )
        await session.commit()

    for index, (name, exc) in enumerate(_LEAKS):
        class Runner:
            def __init__(self, error: BaseException) -> None:
                self._error = error

            async def run(self, playbook: object) -> None:
                del playbook
                raise self._error

        handler = AnsiblePlaybookWorkerHandler(session_factory=session_factory, runner=Runner(exc))
        message_id = f"msg-{index}-{name}"
        with pytest.raises(type(exc)):
            await handler(
                tenant_id="tenant-a",
                requested_by="user-1",
                payload={
                    "playbook_name": "linux-baseline.yml",
                    "target_asset_ids": [1],
                    "check_mode": False,
                },
                message_id=message_id,
            )
        async with session_factory() as session:
            run = await session.get(AutomationJobRun, message_id)
        assert run is not None
        assert run.error_code == type(exc).__name__
        _hidden(run.error_code or "")

    runs = _api_text("/api/v1/automation/jobs/runs", session_factory, ["automation:read", "audit:read"])
    logs = _api_text("/api/v1/audits/job-logs", session_factory, ["automation:read", "audit:read"])
    _hidden(runs)
    _hidden(logs)
    for _name, exc in _LEAKS:
        assert type(exc).__name__ in logs


def test_job_paths_delegate_to_persisted_error_code() -> None:
    for secret in ("SUP3RS3CRET", "ACCOUNT_SUP3RS3CRET", PEM, LONG_TEXT, DBAPI, URL, "PASSWORD=SECRET"):
        stored = persisted_error_code(ValueError(secret))
        assert stored == "ValueError"
        assert secret not in stored
    assert persisted_error_code(PasswordStrError()) == "PasswordStrError"
    assert persisted_error_code(PrefixedCodeError()) == "PrefixedCodeError"
    for relative in _JOB_SOURCES:
        text = (_REPO_ROOT / relative).read_text(encoding="utf-8")
        assert "error_code = str(" not in text
        assert "error_code=str(" not in text
    typed = (_REPO_ROOT / "backend/app/api/audits/typed.py").read_text(encoding="utf-8")
    assert "logger.exception(" not in typed
    assert "type(exc).__name__" in typed
    check = (_REPO_ROOT / "backend/app/services/account_check.py").read_text(encoding="utf-8")
    for code in _ACCOUNT_CHECK_CODES:
        assert code in PERSISTED_ERROR_CODES
        assert f'"{code}"' in check
    for relative in _JOB_SOURCES:
        if relative.endswith(("account_check.py", "typed.py", "ansible_adhoc.py")):
            continue
        text = (_REPO_ROOT / relative).read_text(encoding="utf-8")
        assert "persisted_error_code" in text
    adhoc = (_REPO_ROOT / "backend/app/services/ansible_adhoc.py").read_text(encoding="utf-8")
    assert "_safe_error_code" in adhoc


def test_graphical_codes_have_real_sources_and_cleanup_sql_matches() -> None:
    blob = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (_REPO_ROOT / "backend/app").rglob("*.py")
        if path.name != "failure_reason.py"
    )
    for code in GRAPHICAL_FAILURE_REASON_CODES:
        assert f'"{code}"' in blob or f"'{code}'" in blob
    assert "WEBHOOK_DELIVERY_HTTP_FAILED" not in PERSISTED_ERROR_CODES
    assert "SIEM_DELIVERY_FAILED" not in PERSISTED_ERROR_CODES
    assert frozenset({"SSRF protection: private/internal IP blocked"}) == ASSET_CONNECTIVITY_ERROR_CODES
    kept = SESSION_PUBLIC_ERROR_CODES | JIT_GRANT_INACTIVE_CODES | PERSISTED_ERROR_CODES
    assert kept | GRAPHICAL_FAILURE_REASON_CODES == STORED_GRAPHICAL_FAILURE_CODES
    for relative in ("docs/site/admin.md", "docs/site/runbooks.md"):
        text = (_REPO_ROOT / relative).read_text(encoding="utf-8")
        assert "幂等" in text
        assert "LEGACY_DELIVERY_ERROR" in text
        assert "LEGACY_SIEM_DELIVERY_ERROR" in text
        assert "LEGACY_GRAPHICAL_FAILURE" in text
        assert "没有独立数据列" in text
        assert "!~" not in text
        assert len(re.findall(r"error_code NOT IN \(", text)) == 2
        last_error = _sql_sets(text, "last_error")
        siem = _sql_sets(text, "siem_delivery_error")
        reasons = _sql_sets(text, "failure_reason")
        assert last_error == [set(NOTIFICATION_PUBLIC_ERROR_CODES)]
        assert siem == [set(frozenset({"SIEM_DELIVERY_FAILED"}))]
        assert len(reasons) == 3
        assert reasons[0] == kept
        assert reasons[1] == set(STORED_GRAPHICAL_FAILURE_CODES)
        assert reasons[2] == set(STORED_GRAPHICAL_FAILURE_CODES)


def _sql_sets(text: str, column: str) -> list[set[str]]:
    found: list[set[str]] = []
    for match in re.finditer(rf"{column} NOT IN \((.*?)\)", text, re.S):
        found.append(set(re.findall(r"'([^']+)'", match.group(1))))
    return found


@pytest.mark.asyncio
async def test_direct_service_connectivity_keeps_ssrf_sentence() -> None:
    result = await AssetService.test_connection("169.254.169.254", 80)
    assert result["error"] == "SSRF protection: private/internal IP blocked"
