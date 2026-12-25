"""#t70 RDP/VNC 目标参数解析：Asset/Account + Vault，禁止跨租户。"""

from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.sessions.service import ConnectorDispatchRequest
from app.connectors.asset_vault_resolver import (
    AssetVaultSessionConnectionResolver,
    MappingSecretUnwrapper,
)
from app.connectors.host_key_trust import HostKeyTrustStore
from app.core.database import Base
from app.models.account import Account
from app.models.asset import Asset, Platform


@pytest.fixture
async def session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


async def _seed_graphical_asset(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    protocol: str,
    port: int,
) -> Asset:
    async with session_factory() as session:
        platform = Platform(
            name=f"{protocol}-platform",
            category="host",
            asset_type="host",
            protocols=f'["{protocol}"]',
        )
        session.add(platform)
        await session.flush()
        asset = Asset(
            name=f"desktop-{protocol}",
            address="10.0.0.50",
            tenant_id="tenant-a",
            asset_type="host",
            platform_id=platform.id,
            port=port,
            is_active=True,
        )
        session.add(asset)
        await session.flush()
        session.add(
            Account(
                tenant_id="tenant-a",
                asset_id=asset.id,
                username="Administrator",
                protocol=protocol,
                secret_id=f"sec_{protocol}",
                status="active",
            )
        )
        await session.commit()
        await session.refresh(asset)
        return asset


def _request(asset_id: int, *, tenant_id: str = "tenant-a", protocol: str = "rdp") -> ConnectorDispatchRequest:
    return ConnectorDispatchRequest(
        session_id="session-graphical",
        connector_id="connector-1",
        tenant_id=tenant_id,
        subject_id="user-1",
        asset_id=str(asset_id),
        account_id="Administrator",
        protocol=protocol,
    )


def _resolver(session_factory: async_sessionmaker[AsyncSession]) -> AssetVaultSessionConnectionResolver:
    return AssetVaultSessionConnectionResolver(
        session_factory=session_factory,
        secrets=MappingSecretUnwrapper({"sec_rdp": "rdp-secret", "sec_vnc": "vnc-secret"}),
        host_keys=HostKeyTrustStore(session_factory),
        scanner=object(),  # graphical resolution never scans SSH host keys
    )


@pytest.mark.asyncio
async def test_resolver_builds_rdp_parameters_from_asset_account_and_vault(session_factory) -> None:
    asset = await _seed_graphical_asset(session_factory, protocol="rdp", port=3389)

    params = await _resolver(session_factory).resolve_graphical(_request(asset.id))

    assert params == {
        "hostname": "10.0.0.50",
        "port": "3389",
        "username": "Administrator",
        "password": "rdp-secret",
        "disable-copy": "false",
        "disable-paste": "false",
        "security": "nla",
        "ignore-cert": "false",
        "disable-auth": "false",
    }


@pytest.mark.asyncio
async def test_resolver_builds_vnc_parameters_and_rejects_cross_tenant(session_factory) -> None:
    asset = await _seed_graphical_asset(session_factory, protocol="vnc", port=5900)
    resolver = _resolver(session_factory)

    params = await resolver.resolve_graphical(_request(asset.id, protocol="vnc"))
    assert params["port"] == "5900"
    assert params["password"] == "vnc-secret"

    with pytest.raises(Exception, match="CONNECTOR_TARGET_UNRESOLVED"):
        await resolver.resolve_graphical(_request(asset.id, tenant_id="tenant-b", protocol="vnc"))
