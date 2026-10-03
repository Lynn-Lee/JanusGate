"""#t78 连接端点路由选择器。

规则只决定连接器身份，不接触资产凭据；命中规则但端点或 Connector 不可用时返回
``matched=True, connector_id=None``，调用方必须 fail-closed，不得偷偷回退到默认连接器。
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.asset import Asset
from app.models.connector import Connector
from app.models.endpoint import EndpointModel, EndpointRuleModel


@dataclass(frozen=True)
class EndpointRouteDecision:
    """一次路由匹配结果；`matched` 区分无规则与规则不可用。"""

    matched: bool
    connector_id: str | None


class SqlAlchemyEndpointRouter:
    """从租户数据库按优先级选择 active Connector。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def route(
        self, *, tenant_id: str, asset_id: str, protocol: str
    ) -> EndpointRouteDecision:
        async with self._session_factory() as session:
            asset = await self._load_asset(session, tenant_id=tenant_id, asset_id=asset_id)
            if asset is None:
                return EndpointRouteDecision(matched=False, connector_id=None)
            result = await session.execute(
                select(EndpointRuleModel, EndpointModel, Connector)
                .join(EndpointModel, EndpointModel.id == EndpointRuleModel.endpoint_id)
                .outerjoin(Connector, Connector.id == EndpointModel.connector_id)
                .where(EndpointRuleModel.tenant_id == tenant_id)
                .where(EndpointRuleModel.enabled.is_(True))
                .order_by(EndpointRuleModel.priority.asc(), EndpointRuleModel.id.asc())
            )
            for rule, endpoint, connector in result.all():
                if not _rule_matches(rule, asset=asset, protocol=protocol):
                    continue
                if (
                    endpoint.status != "active"
                    or connector is None
                    or connector.tenant_id != tenant_id
                    or connector.status != "active"
                ):
                    return EndpointRouteDecision(matched=True, connector_id=None)
                return EndpointRouteDecision(matched=True, connector_id=str(connector.id))
            return EndpointRouteDecision(matched=False, connector_id=None)

    @staticmethod
    async def _load_asset(
        session: AsyncSession, *, tenant_id: str, asset_id: str
    ) -> Asset | None:
        try:
            numeric_id = int(asset_id)
        except (TypeError, ValueError):
            return None
        result = await session.execute(
            select(Asset)
            .where(Asset.id == numeric_id)
            .where(Asset.tenant_id == tenant_id)
            .where(Asset.is_active.is_(True))
        )
        return result.scalar_one_or_none()


def _rule_matches(rule: EndpointRuleModel, *, asset: Asset, protocol: str) -> bool:
    if rule.protocol and rule.protocol != protocol:
        return False
    asset_ids = _json_ints(rule.asset_ids_json)
    zone_ids = _json_ints(rule.zone_ids_json)
    if asset_ids and asset.id not in asset_ids:
        return False
    return not (zone_ids and asset.zone_id not in zone_ids)


def _json_ints(value: str) -> set[int]:
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return set()
    if not isinstance(parsed, list):
        return set()
    return {item for item in parsed if isinstance(item, int) and not isinstance(item, bool)}
