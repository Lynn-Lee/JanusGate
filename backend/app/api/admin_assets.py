"""Tenant inventory for asset administrators, independent of connect grants."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.assets import (
    _asset_response,
    _platform_response,
    delete_owned_asset,
    subtree_ids,
)
from app.api.audits.reason import audit_body_reason
from app.api.batch import MAX_BATCH_SIZE, BatchReason, BatchResult, run_batch
from app.core.database import get_db, get_read_db
from app.core.deps import require_permission
from app.models.asset import Asset, Platform
from app.models.asset_tree import NodeModel
from app.models.governance import ResourceLabel, ResourceLabelBinding
from app.protocols.validation import load_json_list
from app.schemas.asset import AdminAsset, AdminAssets, AssetLabel
from app.tenancy.scope import actor_scope_from_user, scoped_select

router = APIRouter(prefix="/admin/assets", tags=["资产管理"])


async def _inventory(db: AsyncSession, tenant: str, assets: list[Asset]) -> list[AdminAsset]:
    if not assets:
        return []
    platforms = {
        p.id: _platform_response(p)
        for p in await db.scalars(
            select(Platform).where(Platform.id.in_({a.platform_id for a in assets}))
        )
    }
    binding = ResourceLabelBinding
    rows = await db.execute(
        select(binding.resource_id, ResourceLabel)
        .join(ResourceLabel, binding.label_id == ResourceLabel.id)
        .where(
            binding.resource_type == "asset",
            binding.tenant_id == tenant,
            ResourceLabel.tenant_id == tenant,
            binding.resource_id.in_([str(a.id) for a in assets]),
        )
        .order_by(ResourceLabel.name)
    )
    labels: dict[str, list[AssetLabel]] = {}
    for key, label in rows:
        labels.setdefault(key, []).append(AssetLabel.model_validate(label, from_attributes=True))
    items = []
    for asset in assets:
        platform = platforms.get(asset.platform_id)
        protocols = load_json_list(platform.protocols) if platform else []
        items.append(
            AdminAsset(
                **_asset_response(asset, connect_protocols=protocols).model_dump(),
                node_id=asset.node_id,
                platform=platform,
                labels=labels.get(str(asset.id), []),
            )
        )
    return items


@router.get("/")
async def list_inventory(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(require_permission("assets:write")),
    q: str = Query("", max_length=200),
    zone_id: int | None = None,
    node_id: str | None = None,
    subtree: str | None = None,
    grouped: bool | None = None,
    ids: list[int] | None = Query(None, max_length=200),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> AdminAssets:
    scope = actor_scope_from_user(user)
    query = scoped_select(Asset, scope)
    if term := q.strip():
        folders = select(NodeModel.id).where(
            NodeModel.tenant_id == scope.tenant_id, NodeModel.name.icontains(term, autoescape=True)
        )
        query = query.where(
            or_(
                Asset.node_id.in_(folders),
                Asset.name.icontains(term, autoescape=True),
                Asset.address.icontains(term, autoescape=True),
                Asset.description.icontains(term, autoescape=True),
            )
        )
    if ids is not None:
        query = query.where(Asset.id.in_(ids))
    if zone_id is not None:
        query = query.where(Asset.zone_id == zone_id)
    if subtree is not None:
        query = query.where(Asset.node_id.in_(subtree_ids(scope, subtree)))
    if node_id is not None:
        query = query.where(Asset.node_id == node_id)
    if grouped is not None:
        query = query.where(Asset.node_id.is_not(None) if grouped else Asset.node_id.is_(None))
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    assets = list(await db.scalars(query.order_by(Asset.id).offset(offset).limit(limit)))
    return AdminAssets(
        items=await _inventory(db, scope.tenant_id, assets),
        total=total or 0,
        limit=limit,
        offset=offset,
    )


class BatchDelete(BatchReason):
    ids: list[int] = Field(min_length=1, max_length=MAX_BATCH_SIZE)


@router.post("/batch-delete", dependencies=[Depends(audit_body_reason, scope="function")])
async def batch_delete_assets(
    data: BatchDelete,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(require_permission("assets:write")),
) -> BatchResult[int]:
    async def delete(asset_id: int) -> str:
        await delete_owned_asset(db, user, asset_id)
        return "deleted"

    return await run_batch(
        db, user, data.ids, delete,
        action="asset.batch_delete", resource_type="asset", reason=data.reason,
    )


@router.get("/{asset_id}")
async def inventory_detail(
    asset_id: int,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(require_permission("assets:write")),
) -> AdminAsset:
    scope = actor_scope_from_user(user)
    asset = await db.scalar(scoped_select(Asset, scope).where(Asset.id == asset_id))
    if not asset:
        raise HTTPException(404, "ASSET_NOT_FOUND")
    return (await _inventory(db, scope.tenant_id, [asset]))[0]
