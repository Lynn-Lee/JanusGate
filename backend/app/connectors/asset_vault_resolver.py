"""生产 SessionConnectionResolver：资产注册表 + Vault + 已批准主机密钥 / K8s CA。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from secrets import choice
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.api.audits.service import audit_service
from app.api.sessions.service import ConnectorDispatchRequest
from app.connectors.host_key_trust import (
    SSH_CONNECT_PROTOCOLS,
    HostKeyClassification,
    HostKeyScanner,
    HostKeyTrustStore,
    classify_presented_key,
)
from app.connectors.k8s_exec import (
    K8sChannelError,
    K8sCredential,
    K8sPodInfo,
    K8sTarget,
    NamespaceScope,
    assert_k8s_https_ca,
    assert_single_namespace,
    clamp_token_ttl_seconds,
    list_namespaced_pods,
    request_service_account_token,
)
from app.connectors.k8s_interactive import (
    assert_container_allowed,
    normalize_k8s_stream_mode,
)
from app.connectors.mysql_proxy import MysqlCredential, MysqlTarget
from app.connectors.oracle_proxy import OracleCredential, OracleTarget
from app.connectors.postgres_proxy import PostgresCredential, PostgresTarget
from app.connectors.session_runtime import ConnectorSessionMode, SessionConnectionSpec
from app.connectors.sqlserver_proxy import SqlServerCredential, SqlServerTarget
from app.connectors.ssh_channel import SshChannelError, SshCredential, SshTarget
from app.connectors.ssh_hostkey import HostKeyScan
from app.graphical.security import (
    apply_graphical_connect_parameters,
    clipboard_parameters,
    rdp_tls_parameters,
)
from app.models.account import Account
from app.models.asset import Asset
from app.models.host_key import HostKeyPresentation
from app.models.zone import Zone, ZoneGateway
from app.protocols.catalog import PROTOCOL_CATALOG
from app.services.windows_account import WindowsAccountError, split_windows_account

K8S_CONNECT_PROTOCOLS = frozenset({"k8s", "kubernetes"})
DB_CONNECT_PROTOCOLS = frozenset({"postgresql", "mysql", "mariadb", "sqlserver", "oracle"})
GRAPHICAL_CONNECT_PROTOCOLS = frozenset({"rdp", "vnc"})
K8S_HTTPS_CA_DENIED_COPY = "无法连接（需要 HTTPS 和 CA）"
K8S_CONNECT_DENIED_COPY = "无法连接"
ZONE_GATEWAY_UNAVAILABLE = "ZONE_GATEWAY_UNAVAILABLE"
HOST_CLASS_ASSET_TYPES: frozenset[str] = frozenset(
    asset_type
    for definition in PROTOCOL_CATALOG
    if definition.id == "ssh"
    for asset_type in definition.asset_types
)

PROTOCOL_MODES: dict[str, ConnectorSessionMode] = {
    "ssh": ConnectorSessionMode.INTERACTIVE,
    "interactive": ConnectorSessionMode.INTERACTIVE,
    "exec": ConnectorSessionMode.EXEC,
    "sftp": ConnectorSessionMode.SFTP,
    "k8s": ConnectorSessionMode.K8S,
    "kubernetes": ConnectorSessionMode.K8S,
    "postgresql": ConnectorSessionMode.DB_POSTGRESQL,
    "mysql": ConnectorSessionMode.DB_MYSQL,
    "mariadb": ConnectorSessionMode.DB_MYSQL,
    "sqlserver": ConnectorSessionMode.DB_SQLSERVER,
    "oracle": ConnectorSessionMode.DB_ORACLE,
}


class SessionSecretUnwrapper(Protocol):
    async def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
        """按 secret_id 在指定租户内解开账号凭据明文（仅内存）。"""


class MappingSecretUnwrapper:
    """测试/开发用静态映射：调用方须预先按租户准备好 secret 集合。"""

    def __init__(self, secrets: dict[str, str]) -> None:
        self._secrets = secrets

    async def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ValueError("SECRET_TENANT_REQUIRED")
        if secret_id not in self._secrets:
            raise ValueError("SECRET_NOT_FOUND")
        return self._secrets[secret_id]


class CallableSecretUnwrapper:
    def __init__(self, unwrap: Callable[[str, str], Awaitable[str] | str]) -> None:
        self._unwrap = unwrap

    async def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
        value = self._unwrap(secret_id, tenant_id)
        if isinstance(value, str):
            return value
        return await value


class AssetVaultSessionConnectionResolver:
    """把网关身份解析为 SSH/K8s/数据库连接参数：资产表 + 账号 Vault。

    SSH 走已批准主机密钥（fail-closed，禁止 TOFU）。K8s 走 API URL + 预置 CA +
    单一 namespace（建连前强制，仅资产上的 ns），Bearer token 仅内存持有。
    数据库（postgresql / mysql / mariadb / sqlserver / oracle）走地址 + 端口 + Vault 密码；资产
    ``namespace`` 复用为默认库名（空则 ``postgres`` / ``mysql`` / ``master`` / ``ORCL``）；预置 ``server_ca``
    时强制 TLS 且拒绝 TOFU。
    账号 ``use_token_request`` 开启时：Vault 仅提供 bootstrap，经 K8s TokenRequest
    签发短期会话令牌；失败 fail-closed「无法连接」，不回退长期 Vault token。
    Pod 由建连弹层传入，不落库。
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        secrets: SessionSecretUnwrapper,
        host_keys: HostKeyTrustStore,
        scanner: HostKeyScanner,
        k8s_pod_lister: Callable[..., Awaitable[list[K8sPodInfo]]] = list_namespaced_pods,
        k8s_token_requester: Callable[..., Awaitable[str]] = request_service_account_token,
    ) -> None:
        self._session_factory = session_factory
        self._secrets = secrets
        self._host_keys = host_keys
        self._scanner = scanner
        self._k8s_pod_lister = k8s_pod_lister
        self._k8s_token_requester = k8s_token_requester

    async def resolve(self, request: ConnectorDispatchRequest) -> SessionConnectionSpec:
        protocol = request.protocol.lower()
        async with self._session_factory() as session:
            asset = await _load_asset(session, tenant_id=request.tenant_id, asset_id=request.asset_id)
            if asset is None or not asset.is_active:
                raise SshChannelError(
                    "CONNECTOR_TARGET_UNRESOLVED",
                    f"no connection spec for asset={request.asset_id} account={request.account_id}",
                )
            account = await _load_account(
                session,
                tenant_id=request.tenant_id,
                asset_id=asset.id,
                account_id=request.account_id,
                protocol=request.protocol,
            )
            if account is None or account.status != "active":
                raise SshChannelError(
                    "CONNECTOR_TARGET_UNRESOLVED",
                    f"no connection spec for asset={request.asset_id} account={request.account_id}",
                )

        if protocol in K8S_CONNECT_PROTOCOLS:
            return await self._resolve_k8s(request, asset, account)
        if protocol in DB_CONNECT_PROTOCOLS:
            return await self._resolve_db(request, asset, account, protocol)
        if protocol not in SSH_CONNECT_PROTOCOLS:
            raise SshChannelError("CONNECTOR_PROTOCOL_UNSUPPORTED", protocol)
        return await self._resolve_ssh(request, asset, account, protocol)

    async def resolve_graphical(self, request: ConnectorDispatchRequest) -> dict[str, str]:
        """解析 RDP/VNC gateway 参数；密码只在 gateway 侧内存中出现。"""

        protocol = request.protocol.lower()
        if protocol not in GRAPHICAL_CONNECT_PROTOCOLS:
            raise SshChannelError("CONNECTOR_PROTOCOL_UNSUPPORTED", protocol)

        async with self._session_factory() as session:
            asset = await _load_asset(session, tenant_id=request.tenant_id, asset_id=request.asset_id)
            if asset is None or not asset.is_active:
                raise SshChannelError(
                    "CONNECTOR_TARGET_UNRESOLVED",
                    f"no connection spec for asset={request.asset_id} account={request.account_id}",
                )
            account = await _load_account(
                session,
                tenant_id=request.tenant_id,
                asset_id=asset.id,
                account_id=request.account_id,
                protocol=protocol,
            )
            if account is None or account.status != "active":
                raise SshChannelError(
                    "CONNECTOR_TARGET_UNRESOLVED",
                    f"no connection spec for asset={request.asset_id} account={request.account_id}",
                )

        try:
            password = await self._secrets.unwrap(account.secret_id, tenant_id=request.tenant_id)
        except Exception as exc:
            raise SshChannelError(
                "CONNECTOR_TARGET_UNRESOLVED",
                f"no connection spec for asset={request.asset_id} account={request.account_id}",
            ) from exc
        if not password.strip():
            raise SshChannelError(
                "CONNECTOR_TARGET_UNRESOLVED",
                f"no connection spec for asset={request.asset_id} account={request.account_id}",
            )
        parameters = {
            "hostname": asset.address,
            "port": str(asset.port),
            "username": account.username,
            "password": password,
            **clipboard_parameters(asset.clipboard_policy),
        }
        if protocol == "rdp":
            try:
                parameters["username"], domain = split_windows_account(
                    account.username, account.domain
                )
            except WindowsAccountError as exc:
                raise SshChannelError("CONNECTOR_TARGET_UNRESOLVED", exc.code) from exc
            if domain:
                parameters["domain"] = domain
            parameters.update(rdp_tls_parameters(asset.rdp_tls_mode, asset.rdp_cert_fingerprint))
        return apply_graphical_connect_parameters(protocol, parameters)

    async def list_k8s_pods(self, request: ConnectorDispatchRequest) -> tuple[str, list[K8sPodInfo]]:
        """列出资产单一 namespace 内可 exec 的 Pod；越权/缺 HTTPS+CA/缺 ns 在打开弹层前失败。"""

        async with self._session_factory() as session:
            asset = await _load_asset(session, tenant_id=request.tenant_id, asset_id=request.asset_id)
            if asset is None or not asset.is_active:
                raise SshChannelError(
                    "CONNECTOR_TARGET_UNRESOLVED",
                    f"no connection spec for asset={request.asset_id} account={request.account_id}",
                )
            account = await _load_account(
                session,
                tenant_id=request.tenant_id,
                asset_id=asset.id,
                account_id=request.account_id,
                protocol=request.protocol or "k8s",
            )
            if account is None or account.status != "active":
                raise SshChannelError(
                    "CONNECTOR_TARGET_UNRESOLVED",
                    f"no connection spec for asset={request.asset_id} account={request.account_id}",
                )

        api_server, server_ca, namespace, scope = self._prepare_k8s_target(asset)
        token = await self._k8s_session_token(
            request, account=account,
            api_server=api_server, server_ca=server_ca, namespace=namespace,
        )
        pods = await self._k8s_pod_lister(
            api_server=api_server,
            namespace=namespace,
            server_ca=server_ca,
            credential=K8sCredential(token=token),
            scope=scope,
        )
        return namespace, pods

    async def _resolve_db(
        self,
        request: ConnectorDispatchRequest,
        asset: Asset,
        account: Account,
        protocol: str,
    ) -> SessionConnectionSpec:
        """解析数据库资产：Vault 密码仅内存；有 ``server_ca`` 时强制 TLS。"""

        try:
            password = await self._secrets.unwrap(account.secret_id, tenant_id=request.tenant_id)
        except Exception as exc:
            raise SshChannelError(
                "CONNECTOR_TARGET_UNRESOLVED",
                f"no connection spec for asset={request.asset_id} account={request.account_id}",
            ) from exc
        if not (password or "").strip():
            raise SshChannelError(
                "CONNECTOR_TARGET_UNRESOLVED",
                f"no connection spec for asset={request.asset_id} account={request.account_id}",
            )

        if protocol in {"mysql", "mariadb"}:
            engine = "mysql"
        elif protocol == "sqlserver":
            engine = "sqlserver"
        elif protocol == "oracle":
            engine = "oracle"
        else:
            engine = "postgresql"
        default_db = {
            "mysql": "mysql",
            "sqlserver": "master",
            "oracle": "ORCL",
            "postgresql": "postgres",
        }[engine]
        default_port = {
            "mysql": 3306,
            "sqlserver": 1433,
            "oracle": 1521,
            "postgresql": 5432,
        }[engine]
        database = (getattr(asset, "namespace", None) or "").strip() or default_db
        server_ca = (getattr(asset, "server_ca", None) or "").strip() or None
        require_tls = bool(server_ca)
        host = (asset.address or "").strip()
        port = int(asset.port or default_port)
        username = account.username
        if engine == "mysql":
            return SessionConnectionSpec(
                mode=ConnectorSessionMode.DB_MYSQL,
                mysql_target=MysqlTarget(
                    host=host,
                    port=port,
                    database=database,
                    username=username,
                    require_tls=require_tls,
                    server_ca=server_ca,
                ),
                mysql_credential=MysqlCredential(password=password),
            )
        if engine == "sqlserver":
            return SessionConnectionSpec(
                mode=ConnectorSessionMode.DB_SQLSERVER,
                sqlserver_target=SqlServerTarget(
                    host=host,
                    port=port,
                    database=database,
                    username=username,
                    require_tls=require_tls,
                    server_ca=server_ca,
                ),
                sqlserver_credential=SqlServerCredential(password=password),
            )
        if engine == "oracle":
            return SessionConnectionSpec(
                mode=ConnectorSessionMode.DB_ORACLE,
                oracle_target=OracleTarget(
                    host=host,
                    port=port,
                    service=database,
                    username=username,
                    require_tls=require_tls,
                    server_ca=server_ca,
                ),
                oracle_credential=OracleCredential(password=password),
            )
        return SessionConnectionSpec(
            mode=ConnectorSessionMode.DB_POSTGRESQL,
            postgres_target=PostgresTarget(
                host=host,
                port=port,
                database=database,
                username=username,
                require_tls=require_tls,
                server_ca=server_ca,
            ),
            postgres_credential=PostgresCredential(password=password),
        )

    async def _resolve_ssh(
        self,
        request: ConnectorDispatchRequest,
        asset: Asset,
        account: Account,
        protocol: str,
    ) -> SessionConnectionSpec:
        jump_target: SshTarget | None = None
        jump_credential: SshCredential | None = None
        zone_id = getattr(asset, "zone_id", None)
        if zone_id is not None:
            jump_target, jump_credential = await self._resolve_zone_jump(
                request, zone_id=int(zone_id)
            )
            # 经网关时目标可能不可直连：跳过直连扫描，仅用已批准主机密钥 fail-closed。
            trust = await self._host_keys.get(tenant_id=request.tenant_id, asset_id=str(asset.id))
            approved_key = trust.approved_public_key if trust is not None else ""
            if not approved_key.strip():
                raise PermissionError("HOST_KEY_UNAPPROVED")
        else:
            presented = await self._scan_or_deny(asset)
            trust = await self._host_keys.get(tenant_id=request.tenant_id, asset_id=str(asset.id))
            approved_key = trust.approved_public_key if trust is not None else ""
            classification = classify_presented_key(
                approved_public_key=approved_key, presented=presented
            )
            if classification.state is HostKeyPresentation.CHANGED:
                await self._record_mismatch(request, asset, classification)
                raise PermissionError("HOST_KEY_CHANGED")
            if classification.state is not HostKeyPresentation.APPROVED:
                raise PermissionError("HOST_KEY_UNAPPROVED")

        plaintext = await self._unwrap_secret(request, account)
        return SessionConnectionSpec(
            mode=PROTOCOL_MODES.get(protocol, ConnectorSessionMode.INTERACTIVE),
            target=SshTarget(
                host=asset.address,
                port=asset.port,
                username=account.username,
                trusted_host_key=approved_key,
            ),
            credential=_credential_from_plaintext(plaintext),
            jump_target=jump_target,
            jump_credential=jump_credential,
        )

    async def _record_mismatch(
        self,
        request: ConnectorDispatchRequest,
        asset: Asset,
        classification: HostKeyClassification,
    ) -> None:
        """指纹与固定值不符（疑似中间人）：记为待处置并写高危审计，连接保持拒绝。"""

        async with self._session_factory() as session:
            row = await self._host_keys.get(
                tenant_id=request.tenant_id, asset_id=str(asset.id), db=session
            )
            previous = row.approved_fingerprint if row else ""
            await self._host_keys.record_pending(
                tenant_id=request.tenant_id,
                asset_id=str(asset.id),
                host=asset.address,
                port=asset.port,
                classification=classification,
                db=session,
            )
            await audit_service.stage_event(
                session,
                AuditEventCreate(
                    event_type="asset.host_key.mismatch",
                    category=AuditCategory.policy,
                    action="reject",
                    resource_type="asset",
                    resource_id=str(asset.id),
                    session_id=request.session_id,
                    severity=AuditSeverity.high,
                    metadata={
                        "previous_fingerprint": previous,
                        "presented_fingerprint": classification.fingerprint,
                    },
                ),
                {"id": request.subject_id, "tenant_id": request.tenant_id},
            )
            await session.commit()

    async def _resolve_zone_jump(
        self,
        request: ConnectorDispatchRequest,
        *,
        zone_id: int,
    ) -> tuple[SshTarget, SshCredential]:
        """按网域选取可用网关；无可用成员则 fail-closed「无法连接」。"""

        from app.connectors.host_key_trust import CONNECT_DENIED_COPY

        async with self._session_factory() as session:
            zone = await session.execute(
                select(Zone)
                .where(Zone.id == zone_id)
                .where(Zone.tenant_id == request.tenant_id)
            )
            if zone.scalar_one_or_none() is None:
                raise SshChannelError(ZONE_GATEWAY_UNAVAILABLE, CONNECT_DENIED_COPY)

            member_rows = await session.execute(
                select(ZoneGateway)
                .where(ZoneGateway.zone_id == zone_id)
                .where(ZoneGateway.tenant_id == request.tenant_id)
                .order_by(ZoneGateway.id.asc())
            )
            member_ids = [row.asset_id for row in member_rows.scalars().all()]
            if not member_ids:
                raise SshChannelError(ZONE_GATEWAY_UNAVAILABLE, CONNECT_DENIED_COPY)

            assets_result = await session.execute(
                select(Asset)
                .where(Asset.tenant_id == request.tenant_id)
                .where(Asset.id.in_(member_ids))
            )
            assets_by_id = {asset.id: asset for asset in assets_result.scalars().all()}

            usable: list[tuple[Asset, Account, str]] = []
            for asset_id in member_ids:
                gateway = assets_by_id.get(asset_id)
                if gateway is None or not gateway.is_active:
                    continue
                asset_type = getattr(gateway, "asset_type", None) or "host"
                if asset_type not in HOST_CLASS_ASSET_TYPES:
                    continue
                account = await _load_gateway_ssh_account(
                    session,
                    tenant_id=request.tenant_id,
                    asset_id=gateway.id,
                )
                if account is None:
                    continue
                trust = await self._host_keys.get(
                    tenant_id=request.tenant_id, asset_id=str(gateway.id)
                )
                approved_key = trust.approved_public_key if trust is not None else ""
                if not approved_key.strip():
                    continue
                # 连通性探测：对网关做主机密钥扫描且须与已批准密钥一致。
                try:
                    presented = await self._scanner.scan(gateway.address, gateway.port)
                except Exception:  # nosec B112
                    continue
                classification = classify_presented_key(
                    approved_public_key=approved_key, presented=presented
                )
                if classification.state is not HostKeyPresentation.APPROVED:
                    continue
                usable.append((gateway, account, approved_key))

            if not usable:
                raise SshChannelError(ZONE_GATEWAY_UNAVAILABLE, CONNECT_DENIED_COPY)

            gateway, account, approved_key = choice(usable)
            gateway_address = gateway.address
            gateway_port = gateway.port
            gateway_username = account.username
            secret_id = account.secret_id

        try:
            plaintext = await self._secrets.unwrap(secret_id, tenant_id=request.tenant_id)
        except Exception as exc:
            raise SshChannelError(ZONE_GATEWAY_UNAVAILABLE, CONNECT_DENIED_COPY) from exc

        return (
            SshTarget(
                host=gateway_address,
                port=gateway_port,
                username=gateway_username,
                trusted_host_key=approved_key,
            ),
            _credential_from_plaintext(plaintext),
        )

    def _prepare_k8s_target(self, asset: Asset) -> tuple[str, str, str, NamespaceScope]:
        api_server = _k8s_api_server(asset)
        server_ca = (getattr(asset, "server_ca", None) or "").strip()
        try:
            api_server = assert_k8s_https_ca(api_server, server_ca)
        except K8sChannelError as exc:
            if exc.code in {"K8S_INSECURE_TRANSPORT", "K8S_TLS_CA_MISSING"}:
                raise K8sChannelError("K8S_HTTPS_CA_REQUIRED", K8S_HTTPS_CA_DENIED_COPY) from exc
            raise
        # Namespace lives only on the asset. Do not read account.namespace
        # even if that column exists from a previous one-click pass.
        namespace = (getattr(asset, "namespace", None) or "").strip()
        if not namespace:
            raise K8sChannelError("K8S_NAMESPACE_MISSING", K8S_CONNECT_DENIED_COPY)
        scope = NamespaceScope(namespaces=frozenset({namespace}))
        assert_single_namespace(scope, namespace)
        return api_server, server_ca, namespace, scope

    async def _resolve_k8s(
        self,
        request: ConnectorDispatchRequest,
        asset: Asset,
        account: Account,
    ) -> SessionConnectionSpec:
        api_server, server_ca, namespace, scope = self._prepare_k8s_target(asset)
        pod = (request.pod or "").strip()
        if not pod:
            raise K8sChannelError("K8S_POD_REQUIRED", K8S_CONNECT_DENIED_COPY)
        stream_mode = normalize_k8s_stream_mode(getattr(request, "k8s_stream_mode", None))
        token = await self._k8s_session_token(
            request, account=account,
            api_server=api_server, server_ca=server_ca, namespace=namespace,
        )
        credential = K8sCredential(token=token)
        pods = await self._k8s_pod_lister(
            api_server=api_server,
            namespace=namespace,
            server_ca=server_ca,
            credential=credential,
            scope=scope,
        )
        matched = next((item for item in pods if item.name == pod), None)
        if matched is None:
            # 建连前拒绝：列表中无此 Running Pod（含越权/错误名），不发起流式 WS。
            raise K8sChannelError("K8S_POD_REQUIRED", K8S_CONNECT_DENIED_COPY)
        allowed = tuple(matched.containers)
        try:
            container = assert_container_allowed(
                (request.container or "").strip() or None,
                allowed,
            )
        except K8sChannelError as exc:
            if exc.code == "K8S_CONTAINER_FORBIDDEN":
                raise K8sChannelError("K8S_CONTAINER_FORBIDDEN", K8S_CONNECT_DENIED_COPY) from exc
            raise
        return SessionConnectionSpec(
            mode=ConnectorSessionMode.K8S,
            k8s_target=K8sTarget(
                api_server=api_server,
                namespace=namespace,
                pod=pod,
                container=container,
                server_ca=server_ca,
            ),
            k8s_credential=credential,
            k8s_scope=scope,
            k8s_stream_mode=stream_mode,
            k8s_allowed_containers=allowed,
        )


    async def _k8s_session_token(
        self,
        request: ConnectorDispatchRequest,
        *,
        account: Account,
        api_server: str,
        server_ca: str,
        namespace: str,
    ) -> str:
        """解析本会话 K8s Bearer：默认 Vault 长期 token；开启 TokenRequest 则只发短期令牌。"""

        bootstrap = await self._unwrap_secret(request, account)
        if not bool(getattr(account, "use_token_request", False)):
            return bootstrap
        ttl = clamp_token_ttl_seconds(getattr(account, "token_ttl_seconds", None))
        try:
            return await self._k8s_token_requester(
                api_server=api_server,
                namespace=namespace,
                service_account=account.username,
                server_ca=server_ca,
                bootstrap_credential=K8sCredential(token=bootstrap),
                expiration_seconds=ttl,
            )
        except K8sChannelError as exc:
            # fail-closed：不回退长期 Vault token；用户侧仅「无法连接」。
            raise K8sChannelError("K8S_TOKEN_REQUEST_FAILED", K8S_CONNECT_DENIED_COPY) from exc
        except Exception as exc:
            raise K8sChannelError("K8S_TOKEN_REQUEST_FAILED", K8S_CONNECT_DENIED_COPY) from exc

    async def _unwrap_secret(self, request: ConnectorDispatchRequest, account: Account) -> str:
        try:
            return await self._secrets.unwrap(account.secret_id, tenant_id=request.tenant_id)
        except K8sChannelError:
            raise
        except Exception as exc:
            raise SshChannelError(
                "CONNECTOR_TARGET_UNRESOLVED",
                f"no connection spec for asset={request.asset_id} account={request.account_id}",
            ) from exc

    async def _scan_or_deny(self, asset: Asset) -> HostKeyScan:
        try:
            return await self._scanner.scan(asset.address, asset.port)
        except SshChannelError as exc:
            if exc.code in {"SSH_HOST_KEY_SCAN_FAILED", "SSH_HOST_KEY_SCAN_TIMEOUT"}:
                code = "SSH_CONNECT_TIMEOUT" if exc.code.endswith("TIMEOUT") else "SSH_CONNECT_FAILED"
                raise SshChannelError(code, "host key exchange failed") from exc
            raise PermissionError("HOST_KEY_UNAPPROVED") from exc
        except Exception as exc:
            raise PermissionError("HOST_KEY_UNAPPROVED") from exc


async def _load_asset(
    session: AsyncSession, *, tenant_id: str, asset_id: str
) -> Asset | None:
    try:
        numeric_id = int(asset_id)
    except ValueError:
        return None
    result = await session.execute(
        select(Asset).where(Asset.id == numeric_id).where(Asset.tenant_id == tenant_id)
    )
    return result.scalar_one_or_none()


async def _load_account(
    session: AsyncSession,
    *,
    tenant_id: str,
    asset_id: int,
    account_id: str,
    protocol: str,
) -> Account | None:
    stmt = select(Account).where(Account.tenant_id == tenant_id).where(Account.asset_id == asset_id)
    if account_id.isdigit():
        result = await session.execute(stmt.where(Account.id == int(account_id)))
        return result.scalar_one_or_none()
    named = stmt.where(Account.username == account_id)
    if protocol:
        typed = await session.execute(named.where(Account.protocol == protocol))
        account = typed.scalar_one_or_none()
        if account is not None:
            return account
    result = await session.execute(named)
    return result.scalars().first()



async def _load_gateway_ssh_account(
    session: AsyncSession,
    *,
    tenant_id: str,
    asset_id: int,
) -> Account | None:
    """选取网关资产上第一个活跃 SSH 账号（凭据走 Vault）。"""

    result = await session.execute(
        select(Account)
        .where(Account.tenant_id == tenant_id)
        .where(Account.asset_id == asset_id)
        .where(Account.status == "active")
        .where(Account.protocol == "ssh")
        .order_by(Account.id.asc())
    )
    return result.scalars().first()


def _credential_from_plaintext(plaintext: str) -> SshCredential:
    stripped = plaintext.strip()
    if stripped.startswith("-----BEGIN") or "OPENSSH PRIVATE KEY" in stripped:
        return SshCredential(private_key=plaintext)
    return SshCredential(password=plaintext)


def _k8s_api_server(asset: Asset) -> str:
    address = (asset.address or "").strip()
    if not address:
        return ""
    lowered = address.lower()
    if lowered.startswith("http://"):
        return address
    if lowered.startswith("https://"):
        return address
    port = asset.port or 443
    return f"https://{address}:{port}"
