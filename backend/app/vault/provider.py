"""SecretProvider abstraction and local encrypted development provider."""
from __future__ import annotations

import asyncio
import base64
import binascii
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.vault import SecretRecordModel
from app.policy.schemas import ApprovalState

if TYPE_CHECKING:
    from app.core.config import Settings


class SecretStatus(StrEnum):
    ACTIVE = "active"
    REVOKED = "revoked"


@dataclass
class SecretRecord:
    id: str
    name: str
    nonce: str
    ciphertext: str
    version: int
    tenant_id: str
    encrypted_data_key: str | None = None
    status: SecretStatus = SecretStatus.ACTIVE


def _require_tenant_id(tenant_id: str) -> str:
    """租户上下文缺失时 fail-closed，不允许无租户读写 secret。"""

    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise ValueError("SECRET_TENANT_REQUIRED")
    return tenant_id


class KmsKeyProvider(Protocol):
    def wrap_key(self, plaintext_key: bytes) -> str: ...

    def unwrap_key(self, wrapped_key: str) -> bytes: ...


class ExternalHttpKmsKeyProvider:
    """HTTPS KMS/HSM gateway adapter with opaque wrap/unwrap responses."""

    def __init__(
        self,
        *,
        endpoint: str,
        token: str,
        key_id: str,
        timeout_seconds: float = 5.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        parsed = urlsplit(endpoint.rstrip("/"))
        if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment:
            raise ValueError("KMS_HTTP_ADDR must be an HTTPS origin")
        if not token.strip():
            raise ValueError("KMS_TOKEN must be set when KMS_PROVIDER=external-http")
        if not key_id.strip():
            raise ValueError("KMS_KEY_ID must be set when KMS_PROVIDER=external-http")
        self._endpoint = endpoint.rstrip("/")
        self._token = token
        self._key_id = key_id.strip()
        self.timeout_seconds = timeout_seconds
        self._http_client = http_client

    def wrap_key(self, plaintext_key: bytes) -> str:
        if len(plaintext_key) != 32:
            raise ValueError("SECRET_DATA_KEY_INVALID")
        body = self._request(
            "/wrap",
            {"key_id": self._key_id, "plaintext_key_b64": base64.urlsafe_b64encode(plaintext_key).decode()},
            error_code="KMS_WRAP_FAILED",
        )
        wrapped = body.get("wrapped_key")
        if not isinstance(wrapped, str) or not wrapped:
            raise ValueError("KMS_WRAP_RESPONSE_INVALID")
        return wrapped

    def unwrap_key(self, wrapped_key: str) -> bytes:
        if not wrapped_key.strip():
            raise ValueError("KMS_UNWRAP_DENIED")
        body = self._request(
            "/unwrap",
            {"key_id": self._key_id, "wrapped_key": wrapped_key},
            error_code="KMS_UNWRAP_DENIED",
        )
        encoded = body.get("plaintext_key_b64")
        if not isinstance(encoded, str) or not encoded:
            raise ValueError("KMS_UNWRAP_RESPONSE_INVALID")
        try:
            plaintext = base64.urlsafe_b64decode(encoded.encode())
        except (ValueError, binascii.Error) as exc:
            raise ValueError("KMS_UNWRAP_RESPONSE_INVALID") from exc
        if len(plaintext) != 32:
            raise ValueError("SECRET_DATA_KEY_INVALID")
        return plaintext

    def _request(self, path: str, payload: dict[str, str], *, error_code: str) -> dict[str, object]:
        client = self._http_client or httpx.Client(timeout=self.timeout_seconds)
        owns_client = self._http_client is None
        try:
            try:
                response = client.post(
                    f"{self._endpoint}{path}",
                    json=payload,
                    headers={
                        "authorization": f"Bearer {self._token}",
                        "content-type": "application/json",
                    },
                )
            except httpx.HTTPError as exc:
                raise ValueError(error_code) from exc
        finally:
            if owns_client:
                client.close()
        if response.status_code < 200 or response.status_code >= 300:
            raise ValueError(error_code)
        try:
            body = response.json()
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{error_code}_RESPONSE_INVALID") from exc
        if not isinstance(body, dict):
            raise ValueError(f"{error_code}_RESPONSE_INVALID")
        return body



class AwsKmsEnvelopeKeyProvider:
    """AWS KMS CMK envelope adapter：用真实云 CMK Encrypt/Decrypt 包装 DEK。

    本地 AES（``LocalKmsEnvelopeKeyProvider``）仅供开发/测试，不满足 #t50 云 KMS 要求。
    凭证走标准 AWS 解析链（环境变量 / 共享配置 / IAM 角色），禁止把本地主密钥伪装成云 KMS。
    失败只抛出稳定错误码，不把明文 DEK、密文原文或 AWS 响应体写入异常信息。
    """

    _WRAPPED_KEY_PREFIX = "aws-kms-v1"

    def __init__(
        self,
        *,
        key_id: str,
        region_name: str,
        endpoint_url: str | None = None,
        client: Any | None = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        if not key_id.strip():
            raise ValueError("KMS_KEY_ID must be set when KMS_PROVIDER=aws-kms")
        if not region_name.strip():
            raise ValueError("KMS_AWS_REGION must be set when KMS_PROVIDER=aws-kms")
        self._key_id = key_id.strip()
        self._region_name = region_name.strip()
        self._endpoint_url = endpoint_url.strip() if endpoint_url and endpoint_url.strip() else None
        self.timeout_seconds = timeout_seconds
        self._client = client

    def wrap_key(self, plaintext_key: bytes) -> str:
        if len(plaintext_key) != 32:
            raise ValueError("SECRET_DATA_KEY_INVALID")
        try:
            response = self._kms_client().encrypt(
                KeyId=self._key_id,
                Plaintext=plaintext_key,
                EncryptionContext={"janusgate": "vault-dek"},
            )
            ciphertext = response.get("CiphertextBlob")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("KMS_WRAP_FAILED") from exc
        if not isinstance(ciphertext, (bytes, bytearray)) or not ciphertext:
            raise ValueError("KMS_WRAP_RESPONSE_INVALID")
        return ":".join(
            [
                self._WRAPPED_KEY_PREFIX,
                base64.urlsafe_b64encode(bytes(ciphertext)).decode(),
            ]
        )

    def unwrap_key(self, wrapped_key: str) -> bytes:
        if not wrapped_key.strip():
            raise ValueError("KMS_UNWRAP_DENIED")
        try:
            prefix, encoded = wrapped_key.split(":", maxsplit=1)
            if prefix != self._WRAPPED_KEY_PREFIX:
                raise ValueError("UNSUPPORTED_KMS_WRAPPED_KEY")
            ciphertext = base64.urlsafe_b64decode(encoded.encode())
            response = self._kms_client().decrypt(
                CiphertextBlob=ciphertext,
                EncryptionContext={"janusgate": "vault-dek"},
            )
            plaintext = response.get("Plaintext")
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001 — opaque fail-closed
            raise ValueError("KMS_UNWRAP_DENIED") from exc
        if not isinstance(plaintext, (bytes, bytearray)) or len(plaintext) != 32:
            raise ValueError("SECRET_DATA_KEY_INVALID")
        return bytes(plaintext)

    def _kms_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            import boto3
        except ImportError as exc:  # pragma: no cover
            raise ValueError("KMS_AWS_SDK_UNAVAILABLE") from exc
        from app.core.kms import sdk_config

        kwargs: dict[str, Any] = {
            "region_name": self._region_name,
            "config": sdk_config(self.timeout_seconds),
        }
        if self._endpoint_url:
            kwargs["endpoint_url"] = self._endpoint_url
        self._client = boto3.client("kms", **kwargs)
        return self._client



class VaultHttpSecretUnwrapper:
    """通过 Vault KV v2 HTTPS 读写 secret，响应正文不进入异常或日志。"""

    def __init__(
        self,
        *,
        address: str,
        token: str,
        mount: str = "secret",
        path_prefix: str = "janusgate",
        timeout_seconds: float = 5.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        parsed = urlsplit(address.rstrip("/"))
        if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment:
            raise ValueError("VAULT_HTTP_ADDR must be an HTTPS origin")
        if not token.strip():
            raise ValueError("VAULT_TOKEN must be set when VAULT_PROVIDER=http")
        if not mount.strip() or not path_prefix.strip():
            raise ValueError("VAULT KV mount and path prefix must be set")
        self._address = address.rstrip("/")
        self._token = token
        self._mount = mount.strip("/")
        self._path_prefix = path_prefix.strip("/")
        self._timeout_seconds = timeout_seconds
        self._http_client = http_client

    async def create_secret(self, plaintext: str, *, tenant_id: str) -> str:
        _require_tenant_id(tenant_id)
        secret_id = f"sec_{uuid4().hex}"
        await self._request(secret_id, plaintext=plaintext)
        return secret_id

    async def _request(self, secret_id: str, *, plaintext: str | None = None) -> httpx.Response:
        path = "/v1/" + "/".join(
            quote(part, safe="-_.~") for part in (self._mount, "data", self._path_prefix, secret_id)
        )
        client = self._http_client or httpx.AsyncClient(timeout=self._timeout_seconds)
        headers = {"X-Vault-Token": self._token}
        try:
            if plaintext is None:
                response = await client.get(f"{self._address}{path}", headers=headers)
            else:
                response = await client.post(
                    f"{self._address}{path}", headers=headers,
                    json={"data": {"value": plaintext}, "options": {"cas": 0}},
                )
        except httpx.HTTPError as exc:
            raise ValueError("VAULT_SECRET_UNAVAILABLE") from exc
        finally:
            if self._http_client is None:
                await client.aclose()
        if not response.is_success:
            raise ValueError("VAULT_SECRET_UNAVAILABLE")
        return response

    async def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
        """按 secret_id 读取外部 Vault KV 明文。

        租户上下文缺失时 fail-closed。外部 Vault 的租户隔离由部署侧 mount/path
        前缀与令牌策略承担，本适配器不改写既有 secret 路径。
        """

        _require_tenant_id(tenant_id)
        if not secret_id or ".." in secret_id or "\x00" in secret_id:
            raise ValueError("VAULT_SECRET_ID_INVALID")
        response = await self._request(secret_id)
        try:
            body = response.json()
            data = body["data"]["data"]
            value = data.get("value") if isinstance(data, Mapping) else None
            if not isinstance(value, str):
                raise ValueError("VAULT_SECRET_RESPONSE_INVALID")
            return value
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, ValueError) and str(exc) == "VAULT_SECRET_RESPONSE_INVALID":
                raise
            raise ValueError("VAULT_SECRET_RESPONSE_INVALID") from exc

    async def unwrap_after_approval(
        self,
        secret_id: str,
        approval: ApprovalState | None,
        *,
        tenant_id: str,
    ) -> str:
        """仅在当前有效审批绑定目标 secret 时读取 Vault 明文。"""

        _validate_secret_unwrap_approval(secret_id, approval)
        return await self.unwrap(secret_id, tenant_id=tenant_id)


class LocalKmsEnvelopeKeyProvider:
    """AES-GCM KMS adapter for self-hosted or development deployments."""

    _WRAPPED_KEY_PREFIX = "local-aesgcm-v1"

    def __init__(self, master_key: bytes, previous: tuple[bytes, ...] = ()) -> None:
        if len(master_key) != 32:
            raise ValueError("KMS_MASTER_KEY_MUST_BE_32_BYTES")
        self._master_key = master_key
        self._previous = previous

    @classmethod
    def from_base64_master_key(cls, encoded_master_key: str) -> LocalKmsEnvelopeKeyProvider:
        try:
            master_key = base64.urlsafe_b64decode(encoded_master_key.encode())
        except ValueError as exc:
            raise ValueError("KMS_MASTER_KEY_INVALID") from exc
        return cls(master_key=master_key)

    def wrap_key(self, plaintext_key: bytes) -> str:
        if len(plaintext_key) != 32:
            raise ValueError("SECRET_DATA_KEY_INVALID")
        nonce = os.urandom(12)
        ciphertext = AESGCM(self._master_key).encrypt(
            nonce,
            plaintext_key,
            self._WRAPPED_KEY_PREFIX.encode(),
        )
        return ":".join(
            [
                self._WRAPPED_KEY_PREFIX,
                base64.urlsafe_b64encode(nonce).decode(),
                base64.urlsafe_b64encode(ciphertext).decode(),
            ]
        )

    def unwrap_key(self, wrapped_key: str) -> bytes:
        try:
            prefix, encoded_nonce, encoded_ciphertext = wrapped_key.split(":", maxsplit=2)
            if prefix != self._WRAPPED_KEY_PREFIX:
                raise ValueError("UNSUPPORTED_KMS_WRAPPED_KEY")
            nonce = base64.urlsafe_b64decode(encoded_nonce.encode())
            ciphertext = base64.urlsafe_b64decode(encoded_ciphertext.encode())
            for key in (self._master_key, *self._previous):
                try:
                    data_key = AESGCM(key).decrypt(nonce, ciphertext, self._WRAPPED_KEY_PREFIX.encode())
                    break
                except InvalidTag:
                    continue
            else:
                raise ValueError("KMS_UNWRAP_DENIED")
        except (InvalidTag, ValueError) as exc:
            raise ValueError("KMS_UNWRAP_DENIED") from exc
        if len(data_key) != 32:
            raise ValueError("SECRET_DATA_KEY_INVALID")
        return data_key


def configured_kms(settings: Settings) -> KmsKeyProvider:
    if settings.KMS_PROVIDER == "local":
        primary = settings.VAULT_LOCAL_KMS_MASTER_KEY.strip()
        if settings.APP_ENV == "production" and not primary:
            raise ValueError("VAULT_LOCAL_KMS_MASTER_KEY is required in production")
        if primary:
            previous = tuple(
                base64.urlsafe_b64decode(key.strip())
                for key in settings.VAULT_LOCAL_KMS_PREVIOUS_KEYS.split(",") if key.strip()
            )
            return LocalKmsEnvelopeKeyProvider(base64.urlsafe_b64decode(primary), previous)
    return build_kms_key_provider(
        provider=settings.KMS_PROVIDER,
        key_id=settings.KMS_KEY_ID,
        region_name=settings.KMS_AWS_REGION,
        endpoint_url=settings.KMS_AWS_ENDPOINT_URL,
        http_addr=settings.KMS_HTTP_ADDR,
        token=settings.KMS_TOKEN,
        timeout_seconds=settings.KMS_HTTP_TIMEOUT_SECONDS,
        local_master_key_b64=settings.VAULT_LOCAL_KMS_MASTER_KEY,
        secret_key=settings.SECRET_KEY,
    )


def build_kms_key_provider(
    *,
    provider: str,
    key_id: str = "",
    region_name: str = "",
    endpoint_url: str = "",
    http_addr: str = "",
    token: str = "",
    timeout_seconds: float = 5.0,
    local_master_key_b64: str = "",
    secret_key: str = "",
    http_client: httpx.Client | None = None,
    aws_client: Any | None = None,
) -> KmsKeyProvider:
    """按配置装配 KMS adapter；``local`` 仅开发，``aws-kms`` / ``external-http`` 才是云路径。"""

    if provider == "aws-kms":
        return AwsKmsEnvelopeKeyProvider(
            key_id=key_id,
            region_name=region_name,
            endpoint_url=endpoint_url or None,
            client=aws_client,
            timeout_seconds=timeout_seconds,
        )
    if provider == "external-http":
        return ExternalHttpKmsKeyProvider(
            endpoint=http_addr,
            token=token,
            key_id=key_id,
            timeout_seconds=timeout_seconds,
            http_client=http_client,
        )
    master_key = local_master_key_b64.strip()
    if master_key:
        return LocalKmsEnvelopeKeyProvider.from_base64_master_key(master_key)
    if not secret_key:
        raise ValueError("SECRET_KEY must be set for local KMS fallback")
    from hashlib import sha256

    return LocalKmsEnvelopeKeyProvider(master_key=sha256(secret_key.encode()).digest())


class SecretRecordStore(Protocol):
    def put(self, record: SecretRecord) -> None: ...

    def get(self, secret_id: str, *, tenant_id: str) -> SecretRecord | None: ...


class AsyncSecretRecordStore(Protocol):
    async def put(self, record: SecretRecord) -> None: ...

    async def get(self, secret_id: str, *, tenant_id: str) -> SecretRecord | None: ...


class InMemorySecretRecordStore:
    def __init__(self) -> None:
        self._records: dict[str, SecretRecord] = {}

    def put(self, record: SecretRecord) -> None:
        _require_tenant_id(record.tenant_id)
        existing = self._records.get(record.id)
        if existing is not None and existing.tenant_id != record.tenant_id:
            # 跨租户覆盖按不存在处理，不泄露其他租户的记录。
            raise ValueError("SECRET_NOT_FOUND")
        self._records[record.id] = record

    def get(self, secret_id: str, *, tenant_id: str) -> SecretRecord | None:
        _require_tenant_id(tenant_id)
        record = self._records.get(secret_id)
        if record is None or record.tenant_id != tenant_id:
            return None
        return record


class SqlAlchemySecretRecordStore:
    """AsyncSession-backed store for envelope-encrypted secret records."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def put(self, record: SecretRecord) -> None:
        _require_tenant_id(record.tenant_id)
        model = await self._session.get(SecretRecordModel, record.id)
        if model is None:
            model = SecretRecordModel(id=record.id, tenant_id=record.tenant_id)
            self._session.add(model)
        elif model.tenant_id != record.tenant_id:
            # 跨租户覆盖按不存在处理，不修改也不泄露其他租户的行。
            raise ValueError("SECRET_NOT_FOUND")

        model.name = record.name
        model.nonce = record.nonce
        model.ciphertext = record.ciphertext
        model.version = record.version
        model.encrypted_data_key = record.encrypted_data_key
        model.status = record.status.value
        await self._session.flush()

    async def get(self, secret_id: str, *, tenant_id: str) -> SecretRecord | None:
        _require_tenant_id(tenant_id)
        result = await self._session.execute(
            select(SecretRecordModel)
            .where(SecretRecordModel.id == secret_id)
            .where(SecretRecordModel.tenant_id == tenant_id)
        )
        model = result.scalar_one_or_none()
        if model is None:
            return None
        return SecretRecord(
            id=model.id,
            name=model.name,
            nonce=model.nonce,
            ciphertext=model.ciphertext,
            version=model.version,
            tenant_id=model.tenant_id,
            encrypted_data_key=model.encrypted_data_key,
            status=SecretStatus(model.status),
        )


def _validate_secret_unwrap_approval(secret_id: str, approval: ApprovalState | None) -> None:
    if approval is None or not approval.is_approved_now():
        raise ValueError("SECRET_UNWRAP_APPROVAL_REQUIRED")
    if not approval.grant_id or not approval.workflow_request_id:
        raise ValueError("SECRET_UNWRAP_APPROVAL_IDENTITY_REQUIRED")
    if not _approval_scope_includes_secret(secret_id, approval):
        raise ValueError("SECRET_UNWRAP_APPROVAL_SCOPE_MISMATCH")


def _approval_scope_includes_secret(secret_id: str, approval: ApprovalState) -> bool:
    constraints = approval.constraints
    if constraints.get("vault_secret_id") == secret_id:
        return True

    vault_secret_ids = constraints.get("vault_secret_ids")
    return isinstance(vault_secret_ids, list) and secret_id in vault_secret_ids


class LocalEncryptedSecretProvider:
    """Development SecretProvider backed by in-memory AES-GCM records.

    This provider is intentionally simple and non-persistent. Production should
    use a KMS or Vault-backed provider implementing the same semantics.
    """

    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != 32:
            raise ValueError("MASTER_KEY_MUST_BE_32_BYTES")
        self._master_key = master_key
        self._records: dict[str, SecretRecord] = {}

    def create_secret(self, name: str, plaintext: str, *, tenant_id: str) -> SecretRecord:
        _require_tenant_id(tenant_id)
        secret_id = f"sec_{uuid4().hex}"
        record = self._encrypt_record(
            secret_id=secret_id, name=name, plaintext=plaintext, version=1, tenant_id=tenant_id
        )
        self._records[secret_id] = record
        return record

    def get_record(self, secret_id: str, *, tenant_id: str) -> SecretRecord:
        _require_tenant_id(tenant_id)
        record = self._records.get(secret_id)
        if record is None or record.tenant_id != tenant_id:
            raise ValueError("SECRET_NOT_FOUND")
        return record

    def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
        record = self.get_record(secret_id, tenant_id=tenant_id)
        if record.status == SecretStatus.REVOKED:
            raise ValueError("SECRET_REVOKED")
        return self._decrypt_record(record)

    def unwrap_after_approval(
        self, secret_id: str, approval: ApprovalState | None, *, tenant_id: str
    ) -> str:
        _validate_secret_unwrap_approval(secret_id, approval)
        return self.unwrap(secret_id, tenant_id=tenant_id)

    def rotate(self, secret_id: str, new_plaintext: str, *, tenant_id: str) -> SecretRecord:
        current = self.get_record(secret_id, tenant_id=tenant_id)
        if current.status == SecretStatus.REVOKED:
            raise ValueError("SECRET_REVOKED")
        rotated = self._encrypt_record(
            secret_id=secret_id,
            name=current.name,
            plaintext=new_plaintext,
            version=current.version + 1,
            tenant_id=current.tenant_id,
        )
        self._records[secret_id] = rotated
        return rotated

    def revoke(self, secret_id: str, *, tenant_id: str) -> None:
        current = self.get_record(secret_id, tenant_id=tenant_id)
        current.status = SecretStatus.REVOKED

    def _encrypt_record(
        self, secret_id: str, name: str, plaintext: str, version: int, tenant_id: str
    ) -> SecretRecord:
        nonce = os.urandom(12)
        ciphertext = AESGCM(self._master_key).encrypt(nonce, plaintext.encode(), secret_id.encode())
        return SecretRecord(
            id=secret_id,
            name=name,
            nonce=base64.urlsafe_b64encode(nonce).decode(),
            ciphertext=base64.urlsafe_b64encode(ciphertext).decode(),
            version=version,
            tenant_id=tenant_id,
        )

    def _decrypt_record(self, record: SecretRecord) -> str:
        try:
            nonce = base64.urlsafe_b64decode(record.nonce.encode())
            ciphertext = base64.urlsafe_b64decode(record.ciphertext.encode())
            return AESGCM(self._master_key).decrypt(nonce, ciphertext, record.id.encode()).decode()
        except (InvalidTag, ValueError) as exc:
            raise ValueError("SECRET_DECRYPT_FAILED") from exc


class EnvelopeEncryptedSecretProvider:
    """Envelope-encrypted provider backed by an external KMS contract."""

    def __init__(
        self,
        kms_provider: KmsKeyProvider,
        record_store: SecretRecordStore | None = None,
    ) -> None:
        self._kms_provider = kms_provider
        self._record_store = record_store or InMemorySecretRecordStore()

    def create_secret(self, name: str, plaintext: str, *, tenant_id: str) -> SecretRecord:
        _require_tenant_id(tenant_id)
        secret_id = f"sec_{uuid4().hex}"
        record = self._encrypt_record(
            secret_id=secret_id, name=name, plaintext=plaintext, version=1, tenant_id=tenant_id
        )
        self._record_store.put(record)
        return record

    def get_record(self, secret_id: str, *, tenant_id: str) -> SecretRecord:
        record = self._record_store.get(secret_id, tenant_id=tenant_id)
        if record is None:
            raise ValueError("SECRET_NOT_FOUND")
        return record

    def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
        record = self.get_record(secret_id, tenant_id=tenant_id)
        if record.status == SecretStatus.REVOKED:
            raise ValueError("SECRET_REVOKED")
        return self._decrypt_record(record)

    def unwrap_after_approval(
        self, secret_id: str, approval: ApprovalState | None, *, tenant_id: str
    ) -> str:
        _validate_secret_unwrap_approval(secret_id, approval)
        return self.unwrap(secret_id, tenant_id=tenant_id)

    def rotate(self, secret_id: str, new_plaintext: str, *, tenant_id: str) -> SecretRecord:
        current = self.get_record(secret_id, tenant_id=tenant_id)
        if current.status == SecretStatus.REVOKED:
            raise ValueError("SECRET_REVOKED")
        rotated = self._encrypt_record(
            secret_id=secret_id,
            name=current.name,
            plaintext=new_plaintext,
            version=current.version + 1,
            tenant_id=current.tenant_id,
        )
        self._record_store.put(rotated)
        return rotated

    def revoke(self, secret_id: str, *, tenant_id: str) -> None:
        current = self.get_record(secret_id, tenant_id=tenant_id)
        current.status = SecretStatus.REVOKED
        self._record_store.put(current)

    def _encrypt_record(
        self, secret_id: str, name: str, plaintext: str, version: int, tenant_id: str
    ) -> SecretRecord:
        data_key = os.urandom(32)
        nonce = os.urandom(12)
        ciphertext = AESGCM(data_key).encrypt(nonce, plaintext.encode(), secret_id.encode())
        return SecretRecord(
            id=secret_id,
            name=name,
            nonce=base64.urlsafe_b64encode(nonce).decode(),
            ciphertext=base64.urlsafe_b64encode(ciphertext).decode(),
            version=version,
            tenant_id=tenant_id,
            encrypted_data_key=self._kms_provider.wrap_key(data_key),
        )

    def _decrypt_record(self, record: SecretRecord) -> str:
        if record.encrypted_data_key is None:
            raise ValueError("SECRET_DATA_KEY_MISSING")
        data_key = self._kms_provider.unwrap_key(record.encrypted_data_key)
        if len(data_key) != 32:
            raise ValueError("SECRET_DATA_KEY_INVALID")
        try:
            nonce = base64.urlsafe_b64decode(record.nonce.encode())
            ciphertext = base64.urlsafe_b64decode(record.ciphertext.encode())
            return AESGCM(data_key).decrypt(nonce, ciphertext, record.id.encode()).decode()
        except (InvalidTag, ValueError) as exc:
            raise ValueError("SECRET_DECRYPT_FAILED") from exc


class AsyncEnvelopeEncryptedSecretProvider:
    """Envelope-encrypted provider backed by an async record store."""

    def __init__(
        self,
        kms_provider: KmsKeyProvider,
        record_store: AsyncSecretRecordStore,
    ) -> None:
        self._kms_provider = kms_provider
        self._record_store = record_store

    async def create_secret(self, name: str, plaintext: str, *, tenant_id: str) -> SecretRecord:
        _require_tenant_id(tenant_id)
        secret_id = f"sec_{uuid4().hex}"
        record = await self._encrypt_record(
            secret_id=secret_id, name=name, plaintext=plaintext, version=1, tenant_id=tenant_id
        )
        await self._record_store.put(record)
        return record

    async def get_record(self, secret_id: str, *, tenant_id: str) -> SecretRecord:
        record = await self._record_store.get(secret_id, tenant_id=tenant_id)
        if record is None:
            raise ValueError("SECRET_NOT_FOUND")
        return record

    async def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
        record = await self.get_record(secret_id, tenant_id=tenant_id)
        if record.status == SecretStatus.REVOKED:
            raise ValueError("SECRET_REVOKED")
        return await self._decrypt_record(record)

    async def unwrap_after_approval(
        self,
        secret_id: str,
        approval: ApprovalState | None,
        *,
        tenant_id: str,
    ) -> str:
        _validate_secret_unwrap_approval(secret_id, approval)
        return await self.unwrap(secret_id, tenant_id=tenant_id)

    async def rotate(self, secret_id: str, new_plaintext: str, *, tenant_id: str) -> SecretRecord:
        current = await self.get_record(secret_id, tenant_id=tenant_id)
        if current.status == SecretStatus.REVOKED:
            raise ValueError("SECRET_REVOKED")
        rotated = await self._encrypt_record(
            secret_id=secret_id,
            name=current.name,
            plaintext=new_plaintext,
            version=current.version + 1,
            tenant_id=current.tenant_id,
        )
        await self._record_store.put(rotated)
        return rotated

    async def revoke(self, secret_id: str, *, tenant_id: str) -> None:
        current = await self.get_record(secret_id, tenant_id=tenant_id)
        current.status = SecretStatus.REVOKED
        await self._record_store.put(current)

    async def _encrypt_record(
        self, secret_id: str, name: str, plaintext: str, version: int, tenant_id: str
    ) -> SecretRecord:
        data_key = os.urandom(32)
        nonce = os.urandom(12)
        ciphertext = AESGCM(data_key).encrypt(nonce, plaintext.encode(), secret_id.encode())
        return SecretRecord(
            id=secret_id,
            name=name,
            nonce=base64.urlsafe_b64encode(nonce).decode(),
            ciphertext=base64.urlsafe_b64encode(ciphertext).decode(),
            version=version,
            tenant_id=tenant_id,
            encrypted_data_key=await self._call(self._kms_provider.wrap_key, data_key),
        )

    async def _decrypt_record(self, record: SecretRecord) -> str:
        if record.encrypted_data_key is None:
            raise ValueError("SECRET_DATA_KEY_MISSING")
        data_key = await self._call(self._kms_provider.unwrap_key, record.encrypted_data_key)
        if len(data_key) != 32:
            raise ValueError("SECRET_DATA_KEY_INVALID")
        try:
            nonce = base64.urlsafe_b64decode(record.nonce.encode())
            ciphertext = base64.urlsafe_b64decode(record.ciphertext.encode())
            return AESGCM(data_key).decrypt(nonce, ciphertext, record.id.encode()).decode()
        except (InvalidTag, ValueError) as exc:
            raise ValueError("SECRET_DECRYPT_FAILED") from exc

    async def _call[T, R](self, method: Callable[[T], R], arg: T) -> R:
        try:
            async with asyncio.timeout(getattr(self._kms_provider, "timeout_seconds", 5.0)):
                return await asyncio.to_thread(method, arg)
        except TimeoutError:
            raise ValueError("KMS_TIMEOUT") from None
