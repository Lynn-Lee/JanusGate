"""资产服务：CRUD + 连接测试。"""
import asyncio
import ipaddress
import logging
import socket
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.asset import Asset
from app.services.stored_public_error import stored_public_error

logger = logging.getLogger(__name__)

# 来源：本文件对私网地址抛出的 ValueError 原文，精确匹配，不是前缀。
ASSET_CONNECTIVITY_ERROR_CODES: frozenset[str] = frozenset(
    {"SSRF protection: private/internal IP blocked"}
)


def _is_private_ip(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
        return (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        )
    except ValueError:
        return False


def _resolve_public_targets(address: str, port: int) -> list[tuple[str, int]]:
    infos = socket.getaddrinfo(address, port, type=socket.SOCK_STREAM)
    targets: list[tuple[str, int]] = []
    for info in infos:
        resolved_ip = str(info[4][0])
        if _is_private_ip(resolved_ip):
            raise ValueError("SSRF protection: private/internal IP blocked")
        targets.append((resolved_ip, int(info[4][1])))
    return targets


def _connect_to_any_target(
    targets: list[tuple[str, int]], timeout: float
) -> socket.socket:
    last_error: Exception | None = None
    for target in targets:
        try:
            return socket.create_connection(target, timeout=timeout)
        except Exception as exc:  # pragma: no cover - exercised through final error path
            last_error = exc
    if last_error:
        raise last_error
    raise socket.gaierror("no address resolved")


class AssetService:

    @staticmethod
    async def list_assets(db: AsyncSession, skip: int = 0, limit: int = 50) -> list[Asset]:
        result = await db.execute(
            select(Asset).offset(skip).limit(limit).order_by(Asset.id)
        )
        return list(result.scalars().all())

    @staticmethod
    async def get_asset(db: AsyncSession, asset_id: int) -> Asset | None:
        result = await db.execute(select(Asset).where(Asset.id == asset_id))
        return result.scalar_one_or_none()

    @staticmethod
    async def create_asset(db: AsyncSession, data: dict[str, Any]) -> Asset:
        asset = Asset(**data)
        db.add(asset)
        await db.commit()
        await db.refresh(asset)
        return asset

    @staticmethod
    async def update_asset(
        db: AsyncSession, asset_id: int, data: dict[str, Any], *, tenant_id: str | None = None
    ) -> Asset | None:
        query = select(Asset).where(Asset.id == asset_id)
        if tenant_id is not None:
            query = query.where(Asset.tenant_id == tenant_id)
        result = await db.execute(query)
        asset = result.scalar_one_or_none()
        if not asset:
            return None
        for key, value in data.items():
            if not hasattr(asset, key):
                continue
            # zone_id 允许显式置空（直连）；其它字段仍跳过 None。
            if key == "zone_id" or value is not None:
                setattr(asset, key, value)
        await db.commit()
        await db.refresh(asset)
        return asset

    @staticmethod
    async def delete_asset(db: AsyncSession, asset_id: int) -> bool:
        result = await db.execute(select(Asset).where(Asset.id == asset_id))
        asset = result.scalar_one_or_none()
        if not asset:
            return False
        await db.delete(asset)
        await db.commit()
        return True

    @staticmethod
    async def test_connection(
        address: str, port: int, timeout: float = 5.0
    ) -> dict[str, Any]:
        """探测地址是否可连通。

        私网地址返回白名单中的固定文本。其它失败只返回白名单错误码或异常类名。
        套接字原文、口令和 URL 只进脱敏日志。这个结果没有独立数据列，由
        ``POST /api/v1/assets/test-connection`` 原样返回。
        """

        if _is_private_ip(address):
            return {"reachable": False, "error": "SSRF protection: private/internal IP blocked"}
        try:
            targets = await asyncio.to_thread(_resolve_public_targets, address, port)
            sock = await asyncio.to_thread(_connect_to_any_target, targets, timeout)
            sock.close()
            return {"reachable": True, "error": ""}
        except Exception as exc:
            return {
                "reachable": False,
                "error": stored_public_error(
                    exc,
                    allowlist=ASSET_CONNECTIVITY_ERROR_CODES,
                    logger=logger,
                    message="asset connectivity probe failed",
                ),
            }
