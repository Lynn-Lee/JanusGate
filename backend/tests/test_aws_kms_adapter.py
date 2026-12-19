"""#t50 / #t54 AWS KMS CMK adapter 契约测试（mock boto3；真实 CMK 现场另开 smoke）。"""

from __future__ import annotations

import hmac
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.api.audits.schemas import AuditComplianceReport
from app.api.audits.service import (
    AwsKmsMacComplianceReportSigner,
    build_compliance_report_signer,
    compliance_signer_meets_cloud_kms_requirement,
)
from app.core.config import Settings
from app.vault.provider import (
    AwsKmsEnvelopeKeyProvider,
    EnvelopeEncryptedSecretProvider,
    build_kms_key_provider,
)


class _FakeAwsKmsClient:
    def __init__(self, *, deny_decrypt: bool = False, deny_mac: bool = False) -> None:
        self.deny_decrypt = deny_decrypt
        self.deny_mac = deny_mac
        self.encrypt_calls: list[dict[str, object]] = []
        self.decrypt_calls: list[dict[str, object]] = []
        self.mac_calls: list[dict[str, object]] = []
        self.verify_calls: list[dict[str, object]] = []

    def encrypt(self, **kwargs: object) -> dict[str, object]:
        self.encrypt_calls.append(kwargs)
        plaintext = kwargs["Plaintext"]
        assert isinstance(plaintext, (bytes, bytearray))
        return {"CiphertextBlob": b"aws-cipher:" + bytes(plaintext)}

    def decrypt(self, **kwargs: object) -> dict[str, object]:
        self.decrypt_calls.append(kwargs)
        if self.deny_decrypt:
            raise RuntimeError("AccessDeniedException")
        blob = kwargs["CiphertextBlob"]
        assert isinstance(blob, (bytes, bytearray))
        prefix = b"aws-cipher:"
        if not bytes(blob).startswith(prefix):
            raise RuntimeError("InvalidCiphertextException")
        return {"Plaintext": bytes(blob)[len(prefix) :]}

    def generate_mac(self, **kwargs: object) -> dict[str, object]:
        self.mac_calls.append(kwargs)
        if self.deny_mac:
            raise RuntimeError("AccessDeniedException")
        message = kwargs["Message"]
        assert isinstance(message, (bytes, bytearray))
        return {"Mac": hmac.new(b"aws-mac-key", bytes(message), "sha256").digest()}

    def verify_mac(self, **kwargs: object) -> dict[str, object]:
        self.verify_calls.append(kwargs)
        message = kwargs["Message"]
        mac = kwargs["Mac"]
        assert isinstance(message, (bytes, bytearray))
        assert isinstance(mac, (bytes, bytearray))
        expected = hmac.new(b"aws-mac-key", bytes(message), "sha256").digest()
        return {"MacValid": hmac.compare_digest(expected, bytes(mac))}


def _sample_report() -> AuditComplianceReport:
    return AuditComplianceReport(
        download_filename="janusgate-soc2-access-tenant-a-20260101T000000Z.json",
        tenant_id="tenant-a",
        template="soc2-access",
        total=1,
        event_ids=["evt-1"],
        hash_chain_start="abc",
        hash_chain_end="abc",
        period_start=datetime(2026, 1, 1, tzinfo=UTC),
        period_end=datetime(2026, 1, 1, tzinfo=UTC),
        generated_at=datetime(2026, 1, 2, tzinfo=UTC),
        report_signature="",
        report_signature_algorithm="aws-kms-hmac-sha256",
        report_signature_key_id="alias/janusgate-compliance-mac",
        worm_storage_status="pending",
        worm_record_id="",
        worm_sequence_number=0,
        worm_content_hash="",
    )


def test_aws_kms_envelope_wrap_unwrap_and_fail_closed_without_plaintext_in_errors() -> None:
    client = _FakeAwsKmsClient()
    provider = AwsKmsEnvelopeKeyProvider(
        key_id="arn:aws:kms:ap-southeast-1:123456789012:key/example",
        region_name="ap-southeast-1",
        client=client,
    )
    dek = b"D" * 32
    wrapped = provider.wrap_key(dek)
    assert wrapped.startswith("aws-kms-v1:")
    assert dek.hex() not in wrapped
    assert provider.unwrap_key(wrapped) == dek
    assert client.encrypt_calls[0]["KeyId"].endswith("example")
    assert client.encrypt_calls[0]["EncryptionContext"] == {"janusgate": "vault-dek"}

    denied = _FakeAwsKmsClient(deny_decrypt=True)
    bad = AwsKmsEnvelopeKeyProvider(
        key_id="arn:aws:kms:ap-southeast-1:123456789012:key/example",
        region_name="ap-southeast-1",
        client=denied,
    )
    with pytest.raises(ValueError, match="KMS_UNWRAP_DENIED") as exc_info:
        bad.unwrap_key(wrapped)
    assert "AccessDenied" not in str(exc_info.value)
    assert "D" * 8 not in str(exc_info.value)
    assert b"D" * 8 not in repr(exc_info.value).encode()


def test_aws_kms_envelope_integrates_with_secret_provider_and_rejects_wrong_key_length() -> None:
    client = _FakeAwsKmsClient()
    kms = AwsKmsEnvelopeKeyProvider(
        key_id="alias/janusgate-vault",
        region_name="ap-southeast-1",
        client=client,
    )
    provider = EnvelopeEncryptedSecretProvider(kms_provider=kms)
    secret = provider.create_secret(name="db-root", plaintext="S3cret!", tenant_id="tenant-a")
    stored = provider.get_record(secret.id, tenant_id="tenant-a")
    assert stored.encrypted_data_key is not None
    assert stored.encrypted_data_key.startswith("aws-kms-v1:")
    assert "S3cret!" not in stored.ciphertext
    assert provider.unwrap(secret.id, tenant_id="tenant-a") == "S3cret!"

    with pytest.raises(ValueError, match="SECRET_DATA_KEY_INVALID"):
        kms.wrap_key(b"short")


def test_build_kms_key_provider_selects_aws_kms() -> None:
    client = _FakeAwsKmsClient()
    provider = build_kms_key_provider(
        provider="aws-kms",
        key_id="alias/janusgate-vault",
        region_name="ap-southeast-1",
        aws_client=client,
    )
    assert isinstance(provider, AwsKmsEnvelopeKeyProvider)
    assert provider.wrap_key(b"k" * 32).startswith("aws-kms-v1:")


def test_aws_kms_settings_require_key_and_region() -> None:
    with pytest.raises(ValidationError, match="KMS_KEY_ID"):
        Settings(
            SECRET_KEY="test-secret-key-test-secret-key-32",
            KMS_PROVIDER="aws-kms",
            KMS_AWS_REGION="ap-southeast-1",
            _env_file=None,
        )
    with pytest.raises(ValidationError, match="KMS_AWS_REGION"):
        Settings(
            SECRET_KEY="test-secret-key-test-secret-key-32",
            KMS_PROVIDER="aws-kms",
            KMS_KEY_ID="alias/janusgate-vault",
            _env_file=None,
        )


def test_external_hmac_does_not_meet_cloud_kms_compliance_requirement() -> None:
    assert compliance_signer_meets_cloud_kms_requirement("aws-kms") is True
    assert compliance_signer_meets_cloud_kms_requirement("external-hmac") is False
    assert compliance_signer_meets_cloud_kms_requirement("local-hmac") is False


def test_aws_kms_compliance_signer_signs_and_tamper_fails_verify() -> None:
    client = _FakeAwsKmsClient()
    signer = AwsKmsMacComplianceReportSigner(
        key_id="alias/janusgate-compliance-mac",
        region_name="ap-southeast-1",
        client=client,
    )
    report = _sample_report()
    signature = signer.sign(report)
    assert signature
    assert signer.algorithm == "aws-kms-hmac-sha256"
    assert signer.key_id == "alias/janusgate-compliance-mac"
    assert signer.verify(report, signature) is True

    tampered = report.model_copy(update={"total": 999})
    assert signer.verify(tampered, signature) is False
    assert signer.verify(report, "00" + signature[2:]) is False


def test_build_compliance_report_signer_aws_kms_path_and_settings() -> None:
    client = _FakeAwsKmsClient()
    settings = Settings(
        SECRET_KEY="test-secret-key-test-secret-key-32",
        COMPLIANCE_REPORT_SIGNER_PROVIDER="aws-kms",
        COMPLIANCE_REPORT_AWS_KMS_KEY_ID="alias/janusgate-compliance-mac",
        COMPLIANCE_REPORT_AWS_KMS_REGION="ap-southeast-1",
        _env_file=None,
    )
    signer = build_compliance_report_signer(settings, aws_client=client)
    assert isinstance(signer, AwsKmsMacComplianceReportSigner)
    report = _sample_report()
    signature = signer.sign(report)
    assert signer.verify(report, signature) is True
    assert compliance_signer_meets_cloud_kms_requirement(
        settings.COMPLIANCE_REPORT_SIGNER_PROVIDER
    )

    with pytest.raises(ValidationError, match="COMPLIANCE_REPORT_AWS_KMS"):
        Settings(
            SECRET_KEY="test-secret-key-test-secret-key-32",
            COMPLIANCE_REPORT_SIGNER_PROVIDER="aws-kms",
            _env_file=None,
        )


def test_aws_kms_compliance_sign_fails_closed_without_aws_body_leak() -> None:
    client = _FakeAwsKmsClient(deny_mac=True)
    signer = AwsKmsMacComplianceReportSigner(
        key_id="alias/janusgate-compliance-mac",
        region_name="ap-southeast-1",
        client=client,
    )
    with pytest.raises(ValueError, match="COMPLIANCE_REPORT_AWS_KMS_SIGN_FAILED") as exc_info:
        signer.sign(_sample_report())
    assert "AccessDenied" not in str(exc_info.value)
