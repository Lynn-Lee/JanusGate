"""资产收藏的读写。

调用方必须先确认资产对当前用户可见。本模块不创建 AssetPermission，
也不按收藏放行任何连接。
"""

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.asset_favorite import AssetFavorite


def _tenant_id(user: dict[str, Any]) -> str:
    return str(user.get("tenant_id") or "default")


def _user_id(user: dict[str, Any]) -> str:
    return str(user["id"])


async def list_favorite_asset_ids(db: AsyncSession, user: dict[str, Any]) -> set[int]:
    """当前租户、当前用户的收藏资产 ID。不含授权判断。"""

    result = await db.execute(
        select(AssetFavorite.asset_id).where(
            AssetFavorite.tenant_id == _tenant_id(user),
            AssetFavorite.user_id == _user_id(user),
        )
    )
    return set(result.scalars().all())


async def put_favorite(db: AsyncSession, user: dict[str, Any], asset_id: int) -> None:
    """幂等收藏。已存在的行保持原样；并发插入撞上唯一约束时视为成功。"""

    tenant_id = _tenant_id(user)
    user_id = _user_id(user)
    existing = await db.execute(
        select(AssetFavorite.id).where(
            AssetFavorite.tenant_id == tenant_id,
            AssetFavorite.user_id == user_id,
            AssetFavorite.asset_id == asset_id,
        )
    )
    if existing.scalar_one_or_none() is not None:
        return
    db.add(AssetFavorite(tenant_id=tenant_id, user_id=user_id, asset_id=asset_id))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()


async def delete_favorite(db: AsyncSession, user: dict[str, Any], asset_id: int) -> None:
    """幂等取消。没有对应行时同样成功，且只删除当前用户在当前租户的行。"""

    await db.execute(
        delete(AssetFavorite).where(
            AssetFavorite.tenant_id == _tenant_id(user),
            AssetFavorite.user_id == _user_id(user),
            AssetFavorite.asset_id == asset_id,
        )
    )
    await db.commit()
