"""Phase 4 persistent connector management API routes.

C-6：受信任连接器只能凭一次性 enrollment token 注册（``POST /enroll``），
管理端不再能无 token 直建。enrollment token 只存 SHA-256 摘要，注册经条件
UPDATE 原子消费，绑定字段（name/environment/公钥/mTLS/attestation）强制匹配。
"""
import json
import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import CursorResult, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.schemas import AuditCategory, AuditSeverity, TypedAuditLogCreate
from app.api.audits.service import audit_service
from app.api.audits.typed import record_typed_event
from app.api.connector_schemas import (
    ConnectorCapability,
    ConnectorEnrollmentTokenCreate,
    ConnectorEnrollmentTokenResponse,
    ConnectorEnrollRequest,
    ConnectorKeyRotationRequest,
    ConnectorListResponse,
    ConnectorResponse,
    ConnectorStatus,
)
from app.connectors.registry import ConnectorEnrollmentToken
from app.connectors.schemas import ConnectorCapability as SdkConnectorCapability
from app.connectors.schemas import ConnectorRegistrationRequest
from app.core.database import get_db, get_read_db
from app.core.deps import current_user
from app.models.connector import Connector, ConnectorEnrollmentTokenRecord
from app.rbac.permissions import require_permission_or_403

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/connectors", tags=["连接器"])

# 稳定错误码到 HTTP 状态码的映射，对齐 registry.py 语义，不回显 token/秘密。
_ENROLLMENT_ERROR_STATUS: dict[str, int] = {
    "INVALID_ENROLLMENT_TOKEN": status.HTTP_401_UNAUTHORIZED,
    "ENROLLMENT_TOKEN_EXPIRED": status.HTTP_401_UNAUTHORIZED,
    "ENROLLMENT_TOKEN_ALREADY_USED": status.HTTP_409_CONFLICT,
    "ENROLLMENT_TOKEN_BINDING_MISMATCH": status.HTTP_403_FORBIDDEN,
    "CONNECTOR_ATTESTATION_REQUIRED": status.HTTP_400_BAD_REQUEST,
    "CONNECTOR_ATTESTATION_MISMATCH": status.HTTP_403_FORBIDDEN,
    "INVALID_CONNECTOR_FINGERPRINT": status.HTTP_400_BAD_REQUEST,
    "INVALID_CONNECTOR_MTLS_FINGERPRINT": status.HTTP_400_BAD_REQUEST,
}


@router.get("/", response_model=ConnectorListResponse)
async def list_connectors(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> ConnectorListResponse:
    _require_connector_permission(user, "connectors:read")
    tenant_id = str(user.get("tenant_id") or "default")
    result = await db.execute(
        select(Connector).where(Connector.tenant_id == tenant_id).order_by(Connector.id)
    )
    connectors = result.scalars().all()
    items = [_connector_response(connector) for connector in connectors]
    return ConnectorListResponse(items=items, total=len(items))


@router.post(
    "/enrollment-tokens",
    response_model=ConnectorEnrollmentTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
async def issue_enrollment_token(
    data: ConnectorEnrollmentTokenCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> ConnectorEnrollmentTokenResponse:
    """签发一次性 enrollment token（connectors:write/admin，按调用者租户）。

    明文 token 只在本次响应返回一次；DB 只存 SHA-256 摘要。校验失败返回稳定
    错误码，不回显秘密。审计写入失败只记异常类名，不回滚签发。
    """
    _require_connector_permission(user, "connectors:write")
    if data.public_key_fingerprint is not None:
        _validate_fingerprint(data.public_key_fingerprint, "INVALID_CONNECTOR_FINGERPRINT")
    if data.mtls_certificate_fingerprint is not None:
        _validate_fingerprint(
            data.mtls_certificate_fingerprint, "INVALID_CONNECTOR_MTLS_FINGERPRINT"
        )
    if (data.attestation_nonce is None) != (data.attestation_digest is None):
        raise HTTPException(
            status_code=400, detail="INVALID_CONNECTOR_ATTESTATION_BINDING"
        )

    tenant_id = str(user.get("tenant_id") or "default")
    plaintext = f"jge_{secrets.token_urlsafe(32)}"
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=data.ttl_seconds)
    record = ConnectorEnrollmentTokenRecord(
        tenant_id=tenant_id,
        token_digest=ConnectorEnrollmentToken.digest(plaintext),
        expires_at=expires_at,
        connector_name=data.connector_name,
        environment=data.environment,
        public_key_fingerprint=data.public_key_fingerprint,
        mtls_certificate_fingerprint=data.mtls_certificate_fingerprint,
        attestation_nonce=data.attestation_nonce,
        attestation_digest=data.attestation_digest,
        created_by=str(user.get("id") or "unknown"),
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)

    await _record_issuance_audit(record=record, user=user)

    return ConnectorEnrollmentTokenResponse(
        id=record.id,
        enrollment_token=plaintext,
        expires_at=_as_utc(record.expires_at) or expires_at,
        created_at=_as_utc(record.created_at) or now,
        ttl_seconds=data.ttl_seconds,
        connector_name=record.connector_name,
        environment=record.environment,
        public_key_bound=record.public_key_fingerprint is not None,
        mtls_bound=record.mtls_certificate_fingerprint is not None,
        attestation_bound=record.attestation_digest is not None,
    )


@router.post(
    "/enroll", response_model=ConnectorResponse, status_code=status.HTTP_201_CREATED
)
async def enroll_connector(
    data: ConnectorEnrollRequest,
    db: AsyncSession = Depends(get_db),
) -> ConnectorResponse:
    """凭一次性 enrollment token 注册受信任连接器（无需管理 JWT）。

    租户取自 token 记录而非请求体。token 不存在/过期/已用/绑定不匹配都拒绝；
    消费经条件 UPDATE（used_at IS NULL）原子完成，并发只放行一个；校验或写库
    失败回滚不消耗 token。响应不含 enrollment token、attestation digest 或私钥。
    """
    _validate_fingerprint(data.public_key_fingerprint, "INVALID_CONNECTOR_FINGERPRINT")
    if data.mtls_certificate_fingerprint is not None:
        _validate_fingerprint(
            data.mtls_certificate_fingerprint, "INVALID_CONNECTOR_MTLS_FINGERPRINT"
        )

    token_digest = ConnectorEnrollmentToken.digest(data.enrollment_token)
    result = await db.execute(
        select(ConnectorEnrollmentTokenRecord).where(
            ConnectorEnrollmentTokenRecord.token_digest == token_digest
        )
    )
    record = result.scalar_one_or_none()
    if record is None:
        raise HTTPException(status_code=401, detail="INVALID_ENROLLMENT_TOKEN")

    registration = ConnectorRegistrationRequest(
        name=data.name,
        environment=data.environment,
        public_key_fingerprint=data.public_key_fingerprint,
        mtls_certificate_fingerprint=data.mtls_certificate_fingerprint,
        attestation_nonce=data.attestation_nonce,
        attestation_digest=data.attestation_digest,
        capabilities=[SdkConnectorCapability(capability.value) for capability in data.capabilities],
        enrollment_token=data.enrollment_token,
    )
    binding = ConnectorEnrollmentToken(
        token_digest=record.token_digest,
        expires_at=_as_utc(record.expires_at) or record.expires_at,
        public_key_fingerprint=record.public_key_fingerprint,
        mtls_certificate_fingerprint=record.mtls_certificate_fingerprint,
        attestation_nonce=record.attestation_nonce,
        attestation_digest=record.attestation_digest,
        connector_name=record.connector_name,
        environment=record.environment,
        used_at=_as_utc(record.used_at),
    )
    try:
        binding.validate_for(registration)
    except ValueError as exc:
        raise _enrollment_http_error(str(exc)) from exc

    # token 未绑定的字段不允许客户端自报绑定（避免绕过绑定语义）。
    if (
        record.mtls_certificate_fingerprint is None
        and data.mtls_certificate_fingerprint is not None
    ) or (
        record.attestation_nonce is None and data.attestation_nonce is not None
    ) or (
        record.attestation_digest is None and data.attestation_digest is not None
    ):
        raise HTTPException(status_code=403, detail="ENROLLMENT_TOKEN_BINDING_MISMATCH")

    now = datetime.now(UTC)
    consumed = cast(
        CursorResult[Any],
        await db.execute(
            update(ConnectorEnrollmentTokenRecord)
            .where(
                ConnectorEnrollmentTokenRecord.id == record.id,
                ConnectorEnrollmentTokenRecord.used_at.is_(None),
                ConnectorEnrollmentTokenRecord.expires_at > now,
            )
            .values(used_at=now)
            .execution_options(synchronize_session=False)
        ),
    )
    if consumed.rowcount != 1:
        raise HTTPException(status_code=409, detail="ENROLLMENT_TOKEN_ALREADY_USED")

    connector = Connector(
        tenant_id=record.tenant_id,
        name=data.name,
        environment=data.environment,
        public_key_fingerprint=data.public_key_fingerprint,
        mtls_certificate_fingerprint=record.mtls_certificate_fingerprint,
        attestation_nonce=data.attestation_nonce,
        attestation_digest=data.attestation_digest,
        capabilities_json=json.dumps([capability.value for capability in data.capabilities]),
        status=ConnectorStatus.ACTIVE.value,
        last_heartbeat_at=now,
    )
    db.add(connector)
    try:
        await db.flush()
        record.used_by_connector_id = connector.id
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="CONNECTOR_ALREADY_EXISTS") from exc
    await db.refresh(connector)
    return _connector_response(connector)


async def _record_issuance_audit(
    *, record: ConnectorEnrollmentTokenRecord, user: dict[str, Any]
) -> None:
    """best-effort 记录签发审计；只记 ID/租户/绑定布尔/到期，不含 token/摘要。"""
    try:
        await record_typed_event(
            category=AuditCategory.connector,
            payload=TypedAuditLogCreate(
                event_type="connector.enrollment_token.issued",
                action="enrollment_token.issue",
                resource_type="connector_enrollment_token",
                resource_id=str(record.id),
                severity=AuditSeverity.low,
                message="connector enrollment token issued",
                metadata={
                    "tenant_id": record.tenant_id,
                    "expires_at": (_as_utc(record.expires_at) or record.expires_at).isoformat(),
                    "public_key_bound": record.public_key_fingerprint is not None,
                    "mtls_bound": record.mtls_certificate_fingerprint is not None,
                    "attestation_bound": record.attestation_digest is not None,
                },
            ),
            actor=user,
            service=audit_service,
        )
    except Exception as exc:  # noqa: BLE001 - 审计失败不阻断签发，只记类名
        logger.error("连接器 enrollment token 签发审计写入失败 (%s)", type(exc).__name__)


def _enrollment_http_error(code: str) -> HTTPException:
    return HTTPException(
        status_code=_ENROLLMENT_ERROR_STATUS.get(code, status.HTTP_400_BAD_REQUEST),
        detail=code,
    )


@router.post("/{connector_id}/heartbeat", response_model=ConnectorResponse)
async def record_connector_heartbeat(
    connector_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> ConnectorResponse:
    _require_connector_permission(user, "connectors:write")
    connector = await _get_scoped_connector(db=db, user=user, connector_id=connector_id)
    if connector.status != "active":
        raise HTTPException(status_code=403, detail="CONNECTOR_NOT_ACTIVE")
    connector.last_heartbeat_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(connector)
    return _connector_response(connector)


@router.post("/{connector_id}/rotate-key", response_model=ConnectorResponse)
async def rotate_connector_key(
    connector_id: int,
    data: ConnectorKeyRotationRequest,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> ConnectorResponse:
    _require_connector_permission(user, "connectors:write")
    connector = await _get_scoped_connector(db=db, user=user, connector_id=connector_id)
    if connector.status != "active":
        raise HTTPException(status_code=403, detail="CONNECTOR_NOT_ACTIVE")
    _validate_fingerprint(data.public_key_fingerprint, "INVALID_CONNECTOR_FINGERPRINT")
    connector.previous_public_key_fingerprint = connector.public_key_fingerprint
    connector.public_key_fingerprint = data.public_key_fingerprint
    connector.key_rotated_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(connector)
    return _connector_response(connector)


async def _get_scoped_connector(
    *, db: AsyncSession, user: dict[str, Any], connector_id: int
) -> Connector:
    tenant_id = str(user.get("tenant_id") or "default")
    result = await db.execute(
        select(Connector).where(Connector.id == connector_id).where(Connector.tenant_id == tenant_id)
    )
    connector = result.scalar_one_or_none()
    if connector is None:
        raise HTTPException(status_code=404, detail="CONNECTOR_NOT_FOUND")
    return connector


def _require_connector_permission(user: dict[str, Any], permission: str) -> None:
    require_permission_or_403(user, permission)


def _validate_fingerprint(value: str, error_code: str) -> None:
    if not value.startswith("sha256:"):
        raise HTTPException(status_code=400, detail=error_code)


def _connector_response(connector: Connector) -> ConnectorResponse:
    return ConnectorResponse(
        id=connector.id,
        tenant_id=connector.tenant_id,
        name=connector.name,
        environment=connector.environment,
        public_key_fingerprint=connector.public_key_fingerprint,
        previous_public_key_fingerprint=connector.previous_public_key_fingerprint,
        capabilities=_capabilities(connector.capabilities_json),
        status=ConnectorStatus(connector.status),
        mtls_bound=connector.mtls_certificate_fingerprint is not None,
        attestation_bound=connector.attestation_digest is not None,
        registered_at=_as_utc(connector.registered_at),
        last_heartbeat_at=_as_utc(connector.last_heartbeat_at),
        key_rotated_at=_as_utc(connector.key_rotated_at),
    )


def _capabilities(value: str) -> list[ConnectorCapability]:
    parsed = json.loads(value)
    if not isinstance(parsed, list):
        return []
    return [ConnectorCapability(str(item)) for item in parsed]


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)
