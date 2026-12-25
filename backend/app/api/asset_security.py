"""资产连接安全：SSH 主机指纹探测 / 固定 / 重置。绝不 TOFU。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_reason
from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.api.audits.service import audit_service
from app.connectors.host_key_trust import (
    AsyncScanAdapter,
    HostKeyScanner,
    HostKeyTrustStore,
    classify_presented_key,
)
from app.connectors.ssh_channel import SshChannelError
from app.core.database import get_db
from app.core.deps import require_permission
from app.models.asset import Asset
from app.models.host_key import AssetHostKeyModel, HostKeyPresentation
from app.tenancy.scope import actor_scope_from_user, scoped_select

router = APIRouter(prefix="/assets", tags=["资产连接安全"])
_store = HostKeyTrustStore()
_writer = require_permission("assets:write")


def get_host_key_scanner() -> HostKeyScanner:
    return AsyncScanAdapter()


class HostKeyState(BaseModel):
    status: Literal["pinned", "unpinned", "changed"]
    fingerprint: str | None = None
    presented_fingerprint: str | None = None


class HostKeyPin(BaseModel):
    fingerprint: str = Field(pattern=r"^SHA256:[A-Za-z0-9+/]{20,64}=?$")


def _state(row: AssetHostKeyModel | None) -> HostKeyState:
    if row is None:
        return HostKeyState(status="unpinned")
    pending = row.pending_fingerprint if row.pending_status == "pending" else ""
    approved = row.approved_fingerprint if row.approved_public_key else ""
    changed = bool(approved and pending and row.pending_state == HostKeyPresentation.CHANGED.value)
    return HostKeyState(
        status="changed" if changed else "pinned" if approved else "unpinned",
        fingerprint=approved or None,
        presented_fingerprint=pending or None,
    )


async def _asset(db: AsyncSession, user: dict[str, Any], asset_id: int) -> Asset:
    asset = await db.scalar(
        scoped_select(Asset, actor_scope_from_user(user)).where(Asset.id == asset_id)
    )
    if asset is None:
        raise HTTPException(404, "ASSET_NOT_FOUND")
    return asset


async def _scan_and_record(
    db: AsyncSession, scanner: HostKeyScanner, asset: Asset
) -> AssetHostKeyModel:
    try:
        presented = await scanner.scan(asset.address, asset.port)
    except (SshChannelError, OSError) as exc:
        raise HTTPException(502, "SSH_HOST_KEY_SCAN_FAILED") from exc
    row = await _store.get(tenant_id=asset.tenant_id, asset_id=str(asset.id), db=db)
    classification = classify_presented_key(
        approved_public_key=row.approved_public_key if row else "", presented=presented
    )
    if classification.state is HostKeyPresentation.APPROVED and row is not None:
        row.pending_public_key = row.pending_fingerprint = ""
        row.pending_state = row.pending_status = ""
    else:
        await _store.record_pending(
            tenant_id=asset.tenant_id,
            asset_id=str(asset.id),
            host=asset.address,
            port=asset.port,
            classification=classification,
            db=db,
        )
    await db.flush()
    recorded = await _store.get(tenant_id=asset.tenant_id, asset_id=str(asset.id), db=db)
    if recorded is None:
        raise HTTPException(409, "HOST_KEY_STATE_CHANGED")
    return recorded


async def _audit(
    db: AsyncSession, user: dict[str, Any], asset: Asset, action: str,
    severity: AuditSeverity, metadata: dict[str, Any],
) -> None:
    await audit_service.stage_event(
        db,
        AuditEventCreate(
            event_type="asset.host_key." + action,
            category=AuditCategory.operate,
            action=action,
            resource_type="asset",
            resource_id=str(asset.id),
            severity=severity,
            metadata=metadata,
        ),
        user,
    )


@router.get("/{asset_id}/fingerprint", response_model=HostKeyState)
async def get_fingerprint(
    asset_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(_writer),
) -> HostKeyState:
    asset = await _asset(db, user, asset_id)
    return _state(await _store.get(tenant_id=asset.tenant_id, asset_id=str(asset.id), db=db))


@router.post("/{asset_id}/probe-fingerprint", response_model=HostKeyState)
async def probe_fingerprint(
    asset_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(_writer),
    scanner: HostKeyScanner = Depends(get_host_key_scanner),
) -> HostKeyState:
    asset = await _asset(db, user, asset_id)
    state = _state(await _scan_and_record(db, scanner, asset))
    await _audit(
        db, user, asset, "probed",
        AuditSeverity.high if state.status == "changed" else AuditSeverity.low,
        {"status": state.status, "presented_fingerprint": state.presented_fingerprint},
    )
    await db.commit()
    return state


@router.put("/{asset_id}/fingerprint", response_model=HostKeyState,
            dependencies=[Depends(audit_reason, scope="function")])
async def pin_fingerprint(
    asset_id: int,
    data: HostKeyPin,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(_writer),
    scanner: HostKeyScanner = Depends(get_host_key_scanner),
) -> HostKeyState:
    """只固定目标当前实际出示、且与操作者核对过的指纹一致的公钥。"""

    asset = await _asset(db, user, asset_id)
    row = await _scan_and_record(db, scanner, asset)
    previous = row.approved_fingerprint if row.approved_public_key else ""
    presented = row.pending_fingerprint or previous
    if data.fingerprint != presented:
        await db.commit()
        raise HTTPException(409, "HOST_KEY_FINGERPRINT_MISMATCH")
    if row.pending_public_key:
        await _store.approve_presented(
            tenant_id=asset.tenant_id,
            asset_id=str(asset.id),
            public_key=row.pending_public_key,
            fingerprint=presented,
            host=asset.address,
            port=asset.port,
            db=db,
        )
    await _audit(
        db, user, asset, "pinned", AuditSeverity.high,
        {"fingerprint": presented, "previous_fingerprint": previous},
    )
    await db.commit()
    return HostKeyState(status="pinned", fingerprint=presented)


@router.delete("/{asset_id}/fingerprint", response_model=HostKeyState,
               dependencies=[Depends(audit_reason, scope="function")])
async def reset_fingerprint(
    asset_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(_writer),
) -> HostKeyState:
    asset = await _asset(db, user, asset_id)
    row = await _store.get(tenant_id=asset.tenant_id, asset_id=str(asset.id), db=db)
    if row is not None:
        previous = row.approved_fingerprint
        await db.delete(row)
        await _audit(
            db, user, asset, "reset", AuditSeverity.high, {"previous_fingerprint": previous}
        )
        await db.commit()
    return HostKeyState(status="unpinned")
