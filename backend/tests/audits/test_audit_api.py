from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.audits.schemas import AuditComplianceReport, AuditEvent, AuditEventCreate
from app.api.audits.service import (
    AuditEventRepository,
    ComplianceReportArchiveRecord,
    SiemDeliveryError,
    audit_service,
    build_compliance_report_archive_store,
    build_compliance_report_signer,
    calculate_compliance_report_content_hash,
)
from app.core.config import Settings
from app.core.deps import current_user
from app.main import app
from app.models.audit import AuditEventModel
from app.services.audit_siem_delivery_worker import AuditSiemDeliveryWorker


def _audit_user() -> dict:
    return {
        "id": "user-1",
        "username": "alice",
        "tenant_id": "tenant-a",
        "permissions": ["audit:write", "audit:read"],
    }


def _read_only_user() -> dict:
    return {
        "id": "user-2",
        "username": "bob",
        "tenant_id": "tenant-a",
        "permissions": ["audit:read"],
    }


class RecordingComplianceReportSigner:
    algorithm = "external-test-signature"
    key_id = "test-kms-key-1"

    def sign(self, report) -> str:
        assert report.tenant_id == "tenant-a"
        assert report.template == "soc2-access"
        return "external-signed-report"

    def verify(self, report, signature: str) -> bool:
        return signature == self.sign(report)


class RecordingComplianceReportArchiveStore:
    def __init__(self) -> None:
        self.payloads = []

    def append(self, report, *, content_hash: str) -> ComplianceReportArchiveRecord:
        self.payloads.append(report.model_dump(mode="json") | {"content_hash": content_hash})
        return ComplianceReportArchiveRecord(
            id="external-worm-record-1",
            tenant_id=report.tenant_id,
            template=report.template,
            sequence_number=42,
            content_hash=content_hash,
            report_signature=report.report_signature,
            created_at=report.generated_at,
        )


async def test_create_audit_event_persists_and_masks_sensitive_fields(audit_db):
    app.dependency_overrides[current_user] = _audit_user
    client = TestClient(app)

    event = await audit_service.create_event(
        AuditEventCreate(
            event_type="command.executed",
            action="run_command",
            resource_type="asset",
            resource_id="asset-1",
            session_id="session-1",
            severity="medium",
            message="operator ran command",
            metadata={"command": "cat /etc/passwd", "password": "secret-token"},
        ),
        _audit_user(),
    )

    assert event.id
    assert event.tenant_id == "tenant-a"
    assert event.actor_id == "user-1"
    assert event.metadata["command"] == "cat /etc/passwd"
    assert event.metadata["password"] == "***REDACTED***"

    list_response = client.get("/api/v1/audits/events?event_type=command.executed")
    assert list_response.status_code == 200
    items = list_response.json()["items"]
    assert any(item["id"] == event.id for item in items)


async def test_siem_delivery_failure_does_not_block_audit_event_creation(audit_db):
    class FailingSiemClient:
        async def deliver(self, event: AuditEvent) -> None:
            raise SiemDeliveryError("SIEM_DELIVERY_FAILED")

    original_siem_client = audit_service._siem_client
    audit_service._siem_client = FailingSiemClient()
    app.dependency_overrides[current_user] = _audit_user
    client = TestClient(app)

    try:
        event = await audit_service.create_event(
            AuditEventCreate(
                event_type="session.started",
                action="start_session",
                resource_type="asset",
                resource_id="asset-2",
                severity="low",
                message="session started",
            ),
            _audit_user(),
        )
        # C-3：创建不被投递阻塞（锁内无外呼）；失败发生在 outbox worker。
        assert event.siem_delivery_status.value == "pending"
        worker = AuditSiemDeliveryWorker(
            session_factory=audit_service._session_factory,
            siem_client=audit_service._siem_client,
        )
        result = await worker.run_due_once()
        assert result.failed == 1
    finally:
        audit_service._siem_client = original_siem_client

    async with audit_db() as db:
        model = await db.get(AuditEventModel, event.id)
    assert model is not None
    assert model.siem_delivery_status == "failed"
    assert model.siem_delivery_error == "SIEM_DELIVERY_FAILED"
    assert model.siem_delivery_attempts == 1
    assert model.siem_next_retry_at is not None

    listed = client.get("/api/v1/audits/events?event_type=session.started")
    assert listed.status_code == 200
    item = next(i for i in listed.json()["items"] if i["id"] == event.id)
    assert item["siem_delivery_status"] == "failed"
    assert item["siem_delivery_error"] == "SIEM_DELIVERY_FAILED"
    assert "SIEM delivery rejected" not in listed.text


async def test_generic_audit_event_write_route_is_removed(audit_db):
    # B-6：通用审计写入口已删除，任何权限都不能经 API 注入审计事件。
    payload = {
        "event_type": "command.executed",
        "action": "run_command",
        "resource_type": "asset",
        "resource_id": "asset-1",
    }
    for user_factory in (_read_only_user, _audit_user):
        app.dependency_overrides[current_user] = user_factory
        client = TestClient(app)
        response = client.post("/api/v1/audits/events", json=payload)
        assert response.status_code in (404, 405)

    app.dependency_overrides[current_user] = _audit_user
    listed = TestClient(app).get("/api/v1/audits/events")
    assert listed.status_code == 200
    assert listed.json()["total"] == 0


async def test_audit_events_are_append_only_with_hash_chain_and_supported_categories(audit_db):
    first = await audit_service.create_event(
        AuditEventCreate(
            event_type="vault.secret.read",
            category="vault",
            action="read_secret",
            resource_type="credential",
            resource_id="cred-1",
            metadata={"nested": {"access_token": "plain-token"}},
        ),
        _audit_user(),
    )
    second = await audit_service.create_event(
        AuditEventCreate(
            event_type="workflow.approved",
            category="workflow",
            action="approve_jit",
            resource_type="workflow_request",
            resource_id="wf-1",
        ),
        _audit_user(),
    )

    assert first.category.value == "vault"
    assert first.sequence_number == 1
    assert first.previous_event_hash is None
    assert first.event_hash
    assert first.metadata["nested"]["access_token"] == "***REDACTED***"
    assert second.category.value == "workflow"
    assert second.sequence_number == 2
    assert second.previous_event_hash == first.event_hash
    assert second.event_hash != first.event_hash


async def test_unknown_audit_category_is_rejected(audit_db):
    with pytest.raises(ValidationError):
        AuditEventCreate(
            event_type="unknown.event",
            category="unknown",
            action="do_unknown",
            resource_type="asset",
            resource_id="asset-1",
        )


async def test_sensitive_metadata_redaction_covers_headers_credentials_and_siem_payload(audit_db):
    delivered_events: list[AuditEvent] = []

    class CaptureSiemClient:
        async def deliver(self, event: AuditEvent) -> None:
            delivered_events.append(event)

    original_siem_client = audit_service._siem_client
    audit_service._siem_client = CaptureSiemClient()
    app.dependency_overrides[current_user] = _audit_user
    client = TestClient(app)

    try:
        event = await audit_service.create_event(
            AuditEventCreate(
                event_type="connector.auth.failed",
                category="connector",
                action="authenticate",
                resource_type="connector",
                resource_id="connector-1",
                metadata={
                    "authorization": "Bearer plain-token",
                    "cookie": "sessionid=plain-cookie",
                    "credential": "plain-credential",
                    "credentials": {"ssh_key": "plain-key", "username": "safe-user"},
                    "headers": {
                        "Authorization": "Bearer nested-token",
                        "X-Request-ID": "req-123",
                    },
                },
            ),
            _audit_user(),
        )
        # C-3：投递由 outbox worker 异步完成，捕获客户端在 worker 轮收到事件。
        worker = AuditSiemDeliveryWorker(
            session_factory=audit_service._session_factory,
            siem_client=audit_service._siem_client,
        )
        await worker.run_due_once()
    finally:
        audit_service._siem_client = original_siem_client

    body = event.model_dump(mode="json")
    assert body["metadata"]["authorization"] == "***REDACTED***"
    assert body["metadata"]["cookie"] == "***REDACTED***"
    assert body["metadata"]["credential"] == "***REDACTED***"
    assert body["metadata"]["credentials"] == "***REDACTED***"
    assert body["metadata"]["headers"]["Authorization"] == "***REDACTED***"
    assert body["metadata"]["headers"]["X-Request-ID"] == "req-123"

    list_body = client.get("/api/v1/audits/events?event_type=connector.auth.failed").json()
    item = list_body["items"][0]
    assert item["metadata"] == body["metadata"]
    assert delivered_events[0].metadata == body["metadata"]

    serialized = str(body) + str(item) + str(delivered_events[0].metadata)
    assert "plain-token" not in serialized
    assert "plain-cookie" not in serialized
    assert "plain-credential" not in serialized
    assert "plain-key" not in serialized


async def test_audit_report_summary_counts_current_tenant_without_metadata_leak(audit_db):
    app.dependency_overrides[current_user] = _audit_user
    client = TestClient(app)

    await audit_service.create_event(
        AuditEventCreate(
            event_type="session.started",
            category="session",
            action="start_session",
            resource_type="asset",
            resource_id="asset-1",
            severity="high",
            metadata={"token": "raw-session-token"},
        ),
        _audit_user(),
    )
    await audit_service.create_event(
        AuditEventCreate(
            event_type="connector.auth.failed",
            category="connector",
            action="authenticate",
            resource_type="connector",
            resource_id="connector-1",
            severity="critical",
            # B-6：force_siem_failure 不再是投递触发键，只是普通 metadata。
            metadata={"force_siem_failure": True, "password": "raw-password"},
        ),
        _audit_user(),
    )
    await audit_service.create_event(
        AuditEventCreate(
            event_type="session.started",
            category="session",
            action="start_session",
            resource_type="asset",
            resource_id="asset-2",
            severity="low",
        ),
        {**_audit_user(), "tenant_id": "tenant-b"},
    )

    response = client.get("/api/v1/audits/reports/summary")

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "tenant_id": "tenant-a",
        "total": 2,
        "high_or_critical_total": 2,
        "by_severity": {"high": 1, "critical": 1},
        "by_category": {"session": 1, "connector": 1},
        "by_siem_delivery_status": {"not_configured": 2},
    }
    assert "raw-session-token" not in str(body)
    assert "raw-password" not in str(body)


async def test_compliance_report_export_returns_signed_tenant_scoped_event_hashes_without_details(
    audit_db,
):
    app.dependency_overrides[current_user] = _audit_user
    client = TestClient(app)

    first = await audit_service.create_event(
        AuditEventCreate(
            event_type="session.started",
            category="session",
            action="start_session",
            resource_type="asset",
            resource_id="asset-1",
            severity="high",
            message="operator session started",
            metadata={"token": "raw-session-token"},
        ),
        _audit_user(),
    )
    second = await audit_service.create_event(
        AuditEventCreate(
            event_type="workflow.approved",
            category="workflow",
            action="approve_jit",
            resource_type="workflow_request",
            resource_id="wf-1",
            severity="medium",
            metadata={"password": "raw-password"},
        ),
        _audit_user(),
    )
    await audit_service.create_event(
        AuditEventCreate(
            event_type="session.started",
            category="session",
            action="start_session",
            resource_type="asset",
            resource_id="asset-2",
        ),
        {**_audit_user(), "tenant_id": "tenant-b"},
    )

    response = client.get("/api/v1/audits/reports/compliance?template=soc2-access")

    assert response.status_code == 200
    body = response.json()
    assert body["tenant_id"] == "tenant-a"
    assert body["template"] == "soc2-access"
    assert body["total"] == 2
    assert body["event_ids"] == [first.id, second.id]
    assert body["hash_chain_start"] == first.event_hash
    assert body["hash_chain_end"] == second.event_hash
    assert body["report_signature"]
    assert body["generated_at"]
    assert body["period_start"] == first.created_at.isoformat().replace("+00:00", "Z")
    assert body["period_end"] == second.created_at.isoformat().replace("+00:00", "Z")
    assert "metadata" not in body
    assert "message" not in body
    assert "resource_id" not in body
    assert "session_id" not in body

    serialized = str(body)
    assert "raw-session-token" not in serialized
    assert "raw-password" not in serialized


def test_compliance_report_content_hash_ignores_filename_second() -> None:
    first = _compliance_report(filename="janusgate-soc2-access-tenant-a-20261010T110000Z.json")
    second = _compliance_report(filename="janusgate-soc2-access-tenant-a-20261010T110001Z.json")
    changed = _compliance_report(
        filename="janusgate-soc2-access-tenant-a-20261010T110000Z.json",
        event_ids=["event-2"],
    )

    assert calculate_compliance_report_content_hash(first) == calculate_compliance_report_content_hash(
        second
    )
    assert calculate_compliance_report_content_hash(first) != calculate_compliance_report_content_hash(
        changed
    )


def _compliance_report(
    *, filename: str, event_ids: list[str] | None = None
) -> AuditComplianceReport:
    return AuditComplianceReport(
        download_filename=filename,
        tenant_id="tenant-a",
        template="soc2-access",
        total=1,
        event_ids=event_ids or ["event-1"],
        hash_chain_start="hash-1",
        hash_chain_end="hash-1",
        period_start=datetime(2026, 10, 10, 11, 0, tzinfo=UTC),
        period_end=datetime(2026, 10, 10, 11, 0, tzinfo=UTC),
        generated_at=datetime(2026, 10, 10, 11, 0, 1, tzinfo=UTC),
        report_signature="sig",
        report_signature_algorithm="hmac-sha256",
        report_signature_key_id="local-secret-key",
        worm_storage_status="pending",
        worm_record_id="",
        worm_sequence_number=0,
        worm_content_hash="",
    )


async def test_compliance_report_export_records_append_only_worm_archive_metadata(audit_db):
    app.dependency_overrides[current_user] = _audit_user
    client = TestClient(app)

    await audit_service.create_event(
        AuditEventCreate(
            event_type="session.started",
            category="session",
            action="start_session",
            resource_type="asset",
            resource_id="asset-1",
            severity="high",
            metadata={"token": "raw-session-token"},
        ),
        _audit_user(),
    )

    first = client.get("/api/v1/audits/reports/compliance?template=soc2-access").json()
    second = client.get("/api/v1/audits/reports/compliance?template=soc2-access").json()

    assert first["worm_storage_status"] == "recorded"
    assert second["worm_storage_status"] == "recorded"
    assert first["worm_record_id"]
    assert second["worm_record_id"]
    assert first["worm_record_id"] != second["worm_record_id"]
    assert first["worm_sequence_number"] == 1
    assert second["worm_sequence_number"] == 2
    assert first["worm_content_hash"]
    assert second["worm_content_hash"]
    assert first["worm_content_hash"] == second["worm_content_hash"]

    serialized = str(first) + str(second)
    assert "raw-session-token" not in serialized
    assert "metadata" not in first
    assert "resource_id" not in first


async def test_compliance_report_export_includes_formal_file_metadata(audit_db):
    app.dependency_overrides[current_user] = _audit_user
    client = TestClient(app)

    await audit_service.create_event(
        AuditEventCreate(
            event_type="session.started",
            category="session",
            action="start_session",
            resource_type="asset",
            resource_id="asset-1",
            severity="high",
            metadata={"token": "raw-session-token"},
        ),
        _audit_user(),
    )

    body = client.get("/api/v1/audits/reports/compliance?template=soc2-access").json()

    assert body["schema_version"] == "janusgate.audit-compliance.v1"
    assert body["export_format"] == "json"
    assert body["content_type"] == "application/vnd.janusgate.audit-compliance+json;version=1"
    assert body["download_filename"].startswith("janusgate-soc2-access-tenant-a-")
    assert body["download_filename"].endswith(".json")
    assert "/" not in body["download_filename"]
    assert "raw-session-token" not in str(body)


async def test_compliance_report_export_uses_injected_signer_metadata_for_external_signing_boundary(
    audit_db,
):
    repository = AuditEventRepository(compliance_report_signer=RecordingComplianceReportSigner())
    event = AuditEvent(
        tenant_id="tenant-a",
        actor_id="user-1",
        actor_username="alice",
        event_type="session.started",
        category="session",
        action="start_session",
        resource_type="asset",
        resource_id="asset-1",
        severity="high",
        metadata={"token": "***REDACTED***"},
        sequence_number=1,
        event_hash="event-hash-1",
    )
    async with audit_db() as db:
        repository.add(db, event)
        await db.commit()
        report = await repository.compliance_report(db, tenant_id="tenant-a", template="soc2-access")

    assert report.report_signature == "external-signed-report"
    assert report.report_signature_algorithm == "external-test-signature"
    assert report.report_signature_key_id == "test-kms-key-1"
    assert report.worm_storage_status == "recorded"
    assert report.worm_content_hash


async def test_compliance_report_export_can_use_injected_external_worm_archive_store(audit_db):
    archive_store = RecordingComplianceReportArchiveStore()
    repository = AuditEventRepository(
        compliance_report_signer=RecordingComplianceReportSigner(),
        compliance_report_archive_store=archive_store,
    )
    event = AuditEvent(
        tenant_id="tenant-a",
        actor_id="user-1",
        actor_username="alice",
        event_type="session.started",
        category="session",
        action="start_session",
        resource_type="asset",
        resource_id="asset-1",
        severity="high",
        metadata={"token": "***REDACTED***"},
        sequence_number=1,
        event_hash="event-hash-1",
    )
    async with audit_db() as db:
        repository.add(db, event)
        await db.commit()
        report = await repository.compliance_report(db, tenant_id="tenant-a", template="soc2-access")

    assert report.worm_storage_status == "recorded"
    assert report.worm_record_id == "external-worm-record-1"
    assert report.worm_sequence_number == 42
    assert archive_store.payloads[0]["tenant_id"] == "tenant-a"
    assert archive_store.payloads[0]["event_ids"] == [event.id]
    serialized_payload = str(archive_store.payloads[0])
    assert "metadata" not in serialized_payload
    assert "resource_id" not in serialized_payload
    assert "raw-session-token" not in serialized_payload


async def test_compliance_report_signer_can_use_configured_external_hmac_adapter(audit_db):
    signer = build_compliance_report_signer(
        Settings(
            SECRET_KEY="local-signing-secret-with-enough-length",
            COMPLIANCE_REPORT_SIGNER_PROVIDER="external-hmac",
            COMPLIANCE_REPORT_EXTERNAL_SIGNING_KEY_ID="kms-key-prod-1",
            COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET="external-signing-secret-with-enough-length",
        )
    )
    repository = AuditEventRepository(compliance_report_signer=signer)
    event = AuditEvent(
        tenant_id="tenant-a",
        actor_id="user-1",
        actor_username="alice",
        event_type="session.started",
        category="session",
        action="start_session",
        resource_type="asset",
        resource_id="asset-1",
        severity="high",
        metadata={"token": "***REDACTED***"},
        sequence_number=1,
        event_hash="event-hash-1",
    )
    async with audit_db() as db:
        repository.add(db, event)
        await db.commit()
        report = await repository.compliance_report(db, tenant_id="tenant-a", template="soc2-access")

    assert report.report_signature
    assert report.report_signature_algorithm == "external-hmac-sha256"
    assert report.report_signature_key_id == "kms-key-prod-1"
    assert "external-signing-secret" not in report.model_dump_json()


def test_compliance_report_external_hmac_signer_fails_closed_without_secret():
    settings = Settings(
        SECRET_KEY="local-signing-secret-with-enough-length",
        COMPLIANCE_REPORT_SIGNER_PROVIDER="external-hmac",
        COMPLIANCE_REPORT_EXTERNAL_SIGNING_KEY_ID="kms-key-prod-1",
    )

    try:
        build_compliance_report_signer(settings)
    except ValueError as exc:
        assert "COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET" in str(exc)
    else:
        raise AssertionError("external signer without secret must fail closed")


def test_compliance_report_external_worm_archive_store_fails_closed_without_https_url():
    # C-5：非 HTTPS URL 在 Settings 启动校验即 fail-closed，不再懒到构造归档存储。
    with pytest.raises(ValidationError, match="COMPLIANCE_REPORT_WORM_ARCHIVE_URL"):
        Settings(
            SECRET_KEY="local-signing-secret-with-enough-length",
            COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER="external-http",
            COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN="worm-token",
        )
    # 归档存储构造校验保留：绕过启动校验直接传非 HTTPS URL 仍 fail-closed。
    config = Settings(
        SECRET_KEY="local-signing-secret-with-enough-length",
        COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER="external-http",
        COMPLIANCE_REPORT_WORM_ARCHIVE_URL="https://worm.example.internal/archive",
        COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN="worm-token",
    )
    config.COMPLIANCE_REPORT_WORM_ARCHIVE_URL = "http://worm.example.internal/archive"
    with pytest.raises(ValueError, match="COMPLIANCE_REPORT_WORM_ARCHIVE_URL"):
        build_compliance_report_archive_store(config)
