"""#t76 租户 RADIUS 认证源设置。共享密钥只加密落库。"""

from __future__ import annotations

import logging
import re
import secrets
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db, get_read_db
from app.core.deps import current_user
from app.core.security import encrypt_field
from app.models.radius import RadiusProvider
from app.schemas.radius import RadiusSettingsResponse, RadiusSettingsUpdate
from app.services.http_public_error import logged_client_error
from app.tenancy.scope import actor_scope_from_user

router = APIRouter(prefix="/auth/radius", tags=["RADIUS"])
logger = logging.getLogger(__name__)

_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,253}[A-Za-z0-9]$|^[A-Za-z0-9]$")
_NAS_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _require_admin(user: dict[str, Any]) -> None:
    if "admin" not in user.get("permissions", []):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="缺少权限: admin")


def _response(provider: RadiusProvider | None) -> RadiusSettingsResponse:
    if provider is None:
        return RadiusSettingsResponse()
    return RadiusSettingsResponse(
        enabled=bool(provider.enabled),
        host=provider.host or "",
        port=int(provider.port or 1812),
        timeout_seconds=int(provider.timeout_seconds or 5),
        nas_identifier=provider.nas_identifier or "janusgate",
        secret_configured=bool((provider.secret_encrypted or "").strip()),
    )


@router.get("/settings", response_model=RadiusSettingsResponse)
async def get_radius_settings(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> RadiusSettingsResponse:
    """读取当前租户 RADIUS 配置。不返回共享密钥。"""

    _require_admin(user)
    provider = await _get_provider(db, actor_scope_from_user(user).tenant_id)
    return _response(provider)


@router.put("/settings", response_model=RadiusSettingsResponse)
async def update_radius_settings(
    data: RadiusSettingsUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> RadiusSettingsResponse:
    """更新 RADIUS 配置。空 shared_secret 表示保留原密钥。"""

    _require_admin(user)
    tenant_id = actor_scope_from_user(user).tenant_id
    try:
        host = _validate_host(data.host)
        nas_identifier = _validate_nas(data.nas_identifier)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=logged_client_error(logger, "radius settings rejected", exc)
        ) from exc

    provider = await _get_provider(db, tenant_id)
    if provider is None:
        provider = RadiusProvider(id=secrets.token_hex(16), tenant_id=tenant_id)
        db.add(provider)
    if data.shared_secret:
        if len(data.shared_secret) < 8:
            raise HTTPException(status_code=400, detail="RADIUS_SECRET_TOO_SHORT")
        provider.secret_encrypted = encrypt_field(data.shared_secret)
    if data.enabled and not (provider.secret_encrypted or "").strip():
        raise HTTPException(status_code=400, detail="RADIUS_SECRET_REQUIRED")
    if data.enabled and not host:
        raise HTTPException(status_code=400, detail="RADIUS_HOST_INVALID")
    provider.enabled = data.enabled
    provider.host = host
    provider.port = data.port
    provider.timeout_seconds = data.timeout_seconds
    provider.nas_identifier = nas_identifier
    await db.commit()
    await db.refresh(provider)
    return _response(provider)


async def _get_provider(db: AsyncSession, tenant_id: str) -> RadiusProvider | None:
    result = await db.execute(select(RadiusProvider).where(RadiusProvider.tenant_id == tenant_id))
    return result.scalar_one_or_none()


def _validate_host(host: str) -> str:
    cleaned = host.strip()
    if cleaned and _HOST_RE.fullmatch(cleaned) is None:
        raise ValueError("RADIUS_HOST_INVALID")
    return cleaned


def _validate_nas(value: str) -> str:
    cleaned = value.strip() or "janusgate"
    if _NAS_RE.fullmatch(cleaned) is None:
        raise ValueError("RADIUS_NAS_INVALID")
    return cleaned
