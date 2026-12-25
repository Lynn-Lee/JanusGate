"""合规报表签章器与 WORM 归档存储（E-4a 拆分）。

含本地 HMAC / 外部 HMAC / AWS KMS MAC 签章路径、内存与 HTTPS 外部归档存储，
以及报表签章载荷、内容哈希、归档载荷与文件名辅助。C-5 生产护栏语义不变。
"""

import hashlib
import hmac
import json
import re
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import uuid4

import httpx

from app.api.audits.schemas import AuditComplianceReport
from app.core.config import Settings, settings


@dataclass(frozen=True)
class ComplianceReportArchiveRecord:
    id: str
    tenant_id: str
    template: str
    sequence_number: int
    content_hash: str
    report_signature: str
    created_at: datetime


class ComplianceReportSigner(Protocol):
    algorithm: str
    key_id: str

    def sign(self, report: AuditComplianceReport) -> str: ...

    def verify(self, report: AuditComplianceReport, signature: str) -> bool: ...


class ComplianceReportArchiveStore(Protocol):
    def append(
        self, report: AuditComplianceReport, *, content_hash: str
    ) -> ComplianceReportArchiveRecord: ...


class HmacComplianceReportSigner:
    algorithm = "hmac-sha256"
    key_id = "local-secret-key"

    def sign(self, report: AuditComplianceReport) -> str:
        return sign_compliance_report(report)

    def verify(self, report: AuditComplianceReport, signature: str) -> bool:
        if not signature:
            return False
        expected = self.sign(report)
        return hmac.compare_digest(expected, signature)


class ExternalHmacComplianceReportSigner:
    """进程内 HMAC；**不满足** #t54 云 KMS 签章要求（见 ``compliance_signer_meets_cloud_kms_requirement``）。"""

    algorithm = "external-hmac-sha256"

    def __init__(self, *, key_id: str, secret: str) -> None:
        self.key_id = key_id
        self._secret = secret

    def sign(self, report: AuditComplianceReport) -> str:
        return _sign_compliance_report_with_secret(report=report, secret=self._secret)

    def verify(self, report: AuditComplianceReport, signature: str) -> bool:
        if not signature:
            return False
        expected = self.sign(report)
        return hmac.compare_digest(expected, signature)


class AwsKmsMacComplianceReportSigner:
    """AWS KMS GenerateMac / VerifyMac — #t54 正式云签章路径（同账号 HMAC CMK）。

    ``COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET`` / ``external-hmac`` **不算**满足本要求。
    失败只抛稳定错误码，不把明文报表、MAC 材料或 AWS 响应体写入异常信息。
    """

    algorithm = "aws-kms-hmac-sha256"

    def __init__(
        self,
        *,
        key_id: str,
        region_name: str,
        mac_algorithm: str = "HMAC_SHA_256",
        endpoint_url: str | None = None,
        client: Any | None = None,
    ) -> None:
        if not key_id.strip():
            raise ValueError("COMPLIANCE_REPORT_AWS_KMS_KEY_ID must be set")
        if not region_name.strip():
            raise ValueError("COMPLIANCE_REPORT_AWS_KMS_REGION must be set")
        if not mac_algorithm.strip():
            raise ValueError("COMPLIANCE_REPORT_AWS_KMS_MAC_ALGORITHM must be set")
        self.key_id = key_id.strip()
        self._region_name = region_name.strip()
        self._mac_algorithm = mac_algorithm.strip()
        self._endpoint_url = endpoint_url.strip() if endpoint_url and endpoint_url.strip() else None
        self._client = client
        # algorithm label includes digest for audit export; keep stable for HMAC_SHA_256
        if self._mac_algorithm == "HMAC_SHA_256":
            self.algorithm = "aws-kms-hmac-sha256"
        else:
            self.algorithm = f"aws-kms-{self._mac_algorithm.lower().replace('_', '-')}"

    def sign(self, report: AuditComplianceReport) -> str:
        message = _compliance_report_signing_payload(report)
        try:
            response = self._kms_client().generate_mac(
                KeyId=self.key_id,
                Message=message,
                MacAlgorithm=self._mac_algorithm,
            )
            mac = response.get("Mac")
        except Exception as exc:
            raise ValueError("COMPLIANCE_REPORT_AWS_KMS_SIGN_FAILED") from exc
        if not isinstance(mac, (bytes, bytearray)) or not mac:
            raise ValueError("COMPLIANCE_REPORT_AWS_KMS_SIGN_INVALID")
        return mac.hex()

    def verify(self, report: AuditComplianceReport, signature: str) -> bool:
        if not signature.strip():
            return False
        try:
            mac = bytes.fromhex(signature)
        except ValueError:
            return False
        message = _compliance_report_signing_payload(report)
        try:
            response = self._kms_client().verify_mac(
                KeyId=self.key_id,
                Message=message,
                MacAlgorithm=self._mac_algorithm,
                Mac=mac,
            )
        except Exception:
            return False
        return bool(response.get("MacValid") is True)

    def _kms_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            import boto3
        except ImportError as exc:  # pragma: no cover
            raise ValueError("COMPLIANCE_REPORT_AWS_SDK_UNAVAILABLE") from exc
        from app.core.kms import sdk_config

        timeout = settings.KMS_HTTP_TIMEOUT_SECONDS
        kwargs: dict[str, Any] = {
            "region_name": self._region_name,
            "config": sdk_config(timeout),
        }
        if self._endpoint_url:
            kwargs["endpoint_url"] = self._endpoint_url
        self._client = boto3.client("kms", **kwargs)
        return self._client


def compliance_signer_meets_cloud_kms_requirement(provider: str) -> bool:
    """#t54 正式云签章仅认 ``aws-kms``；``external-hmac`` / 本地 HMAC 不算。"""

    return provider == "aws-kms"


def build_compliance_report_signer(
    config: Settings = settings,
    *,
    aws_client: Any | None = None,
) -> ComplianceReportSigner:
    if config.COMPLIANCE_REPORT_SIGNER_PROVIDER == "local-hmac":
        return HmacComplianceReportSigner()
    if config.COMPLIANCE_REPORT_SIGNER_PROVIDER == "aws-kms":
        key_id = config.COMPLIANCE_REPORT_AWS_KMS_KEY_ID.strip() or config.KMS_KEY_ID.strip()
        region = config.COMPLIANCE_REPORT_AWS_KMS_REGION.strip() or config.KMS_AWS_REGION.strip()
        endpoint = config.COMPLIANCE_REPORT_AWS_KMS_ENDPOINT_URL.strip() or None
        return AwsKmsMacComplianceReportSigner(
            key_id=key_id,
            region_name=region,
            mac_algorithm=config.COMPLIANCE_REPORT_AWS_KMS_MAC_ALGORITHM,
            endpoint_url=endpoint,
            client=aws_client,
        )
    if not config.COMPLIANCE_REPORT_EXTERNAL_SIGNING_KEY_ID.strip():
        raise ValueError(
            "COMPLIANCE_REPORT_EXTERNAL_SIGNING_KEY_ID must be set "
            "when COMPLIANCE_REPORT_SIGNER_PROVIDER=external-hmac"
        )
    if not config.COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET.strip():
        raise ValueError(
            "COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET must be set "
            "when COMPLIANCE_REPORT_SIGNER_PROVIDER=external-hmac"
        )
    return ExternalHmacComplianceReportSigner(
        key_id=config.COMPLIANCE_REPORT_EXTERNAL_SIGNING_KEY_ID,
        secret=config.COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET,
    )


class InMemoryComplianceReportArchiveStore:
    def __init__(self) -> None:
        self._records: list[ComplianceReportArchiveRecord] = []

    def append(
        self, report: AuditComplianceReport, *, content_hash: str
    ) -> ComplianceReportArchiveRecord:
        archive_record = ComplianceReportArchiveRecord(
            id=str(uuid4()),
            tenant_id=report.tenant_id,
            template=report.template,
            sequence_number=len(self._records) + 1,
            content_hash=content_hash,
            report_signature=report.report_signature,
            created_at=datetime.now(UTC),
        )
        self._records.append(archive_record)
        return archive_record

    def clear(self) -> None:
        self._records.clear()


class ExternalHttpComplianceReportArchiveStore:
    def __init__(
        self,
        *,
        url: str,
        token: str,
        timeout_seconds: float,
        verify: ssl.SSLContext | str | bool = True,
    ) -> None:
        if not url.startswith("https://"):
            raise ValueError("COMPLIANCE_REPORT_WORM_ARCHIVE_URL must be an HTTPS URL")
        if not token.strip():
            raise ValueError(
                "COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN must be set "
                "when COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER=external-http"
            )
        self._url = url
        self._token = token
        self._timeout_seconds = timeout_seconds
        self._verify = verify

    def append(
        self, report: AuditComplianceReport, *, content_hash: str
    ) -> ComplianceReportArchiveRecord:
        payload = build_compliance_report_archive_payload(
            report=report,
            content_hash=content_hash,
        )
        response = httpx.post(
            self._url,
            json=payload,
            headers={"Authorization": f"Bearer {self._token}"},
            timeout=self._timeout_seconds,
            verify=self._verify,
        )
        if response.status_code < 200 or response.status_code >= 300:
            raise ValueError("COMPLIANCE_REPORT_WORM_ARCHIVE_FAILED")
        body = response.json()
        record_id = str(body.get("record_id", "")).strip()
        sequence_number = body.get("sequence_number")
        if not record_id or not isinstance(sequence_number, int) or sequence_number < 1:
            raise ValueError("COMPLIANCE_REPORT_WORM_ARCHIVE_INVALID_RESPONSE")
        return ComplianceReportArchiveRecord(
            id=record_id,
            tenant_id=report.tenant_id,
            template=report.template,
            sequence_number=sequence_number,
            content_hash=content_hash,
            report_signature=report.report_signature,
            created_at=datetime.now(UTC),
        )


def build_compliance_report_archive_store(
    config: Settings = settings,
) -> ComplianceReportArchiveStore:
    if config.COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER == "memory":
        return InMemoryComplianceReportArchiveStore()
    return ExternalHttpComplianceReportArchiveStore(
        url=config.COMPLIANCE_REPORT_WORM_ARCHIVE_URL,
        token=config.COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN,
        timeout_seconds=config.COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS,
    )


def sign_compliance_report(report: AuditComplianceReport) -> str:
    return _sign_compliance_report_with_secret(report=report, secret=settings.SECRET_KEY)


def _compliance_report_signing_payload(report: AuditComplianceReport) -> bytes:
    """报表签章/验签的稳定字节串；不含签名与 WORM 元数据。"""

    canonical = report.model_dump(
        mode="json",
        exclude={
            "report_signature",
            "report_signature_algorithm",
            "report_signature_key_id",
            "worm_storage_status",
            "worm_record_id",
            "worm_sequence_number",
            "worm_content_hash",
        },
    )
    return json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sign_compliance_report_with_secret(*, report: AuditComplianceReport, secret: str) -> str:
    encoded = _compliance_report_signing_payload(report)
    return hmac.new(secret.encode("utf-8"), encoded, hashlib.sha256).hexdigest()


def calculate_compliance_report_content_hash(report: AuditComplianceReport) -> str:
    """同一批事件的内容哈希保持稳定。

    ``download_filename`` 含导出时刻的秒，和 ``generated_at`` 一样不参与哈希。
    否则连续导出跨过一秒时，WORM 内容哈希会变。
    """

    canonical = report.model_dump(
        mode="json",
        exclude={
            "generated_at",
            "download_filename",
            "report_signature",
            "report_signature_algorithm",
            "report_signature_key_id",
            "worm_storage_status",
            "worm_record_id",
            "worm_sequence_number",
            "worm_content_hash",
        },
    )
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_compliance_report_archive_payload(
    *, report: AuditComplianceReport, content_hash: str
) -> dict[str, Any]:
    return {
        "schema_version": "janusgate.audit-compliance-worm-archive.v1",
        "tenant_id": report.tenant_id,
        "template": report.template,
        "total": report.total,
        "event_ids": report.event_ids,
        "hash_chain_start": report.hash_chain_start,
        "hash_chain_end": report.hash_chain_end,
        "period_start": report.period_start.isoformat() if report.period_start else None,
        "period_end": report.period_end.isoformat() if report.period_end else None,
        "generated_at": report.generated_at.isoformat(),
        "report_signature": report.report_signature,
        "report_signature_algorithm": report.report_signature_algorithm,
        "report_signature_key_id": report.report_signature_key_id,
        "worm_content_hash": content_hash,
    }


def build_compliance_report_filename(
    *, tenant_id: str, template: str, generated_at: datetime
) -> str:
    date_part = generated_at.strftime("%Y%m%dT%H%M%SZ")
    return (
        f"janusgate-{_safe_filename_token(template)}-"
        f"{_safe_filename_token(tenant_id)}-{date_part}.json"
    )


def _safe_filename_token(value: str) -> str:
    token = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip().lower())
    token = token.strip(".-_")
    return token or "unknown"
