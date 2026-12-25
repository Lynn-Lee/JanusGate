"""连接器侧会话运行时：会话网关 dispatch 的进程内实现（#t69 接线到 SessionGateway）。

:class:`~app.api.sessions.service.ConnectorScheduler` 这个 Protocol 是**连接器进程边界**：
生产环境 ``dispatch`` 是一次发往远端连接器进程的 RPC，凭据解析与真实通道建立都发生在
连接器侧。本模块提供该边界的**进程内实现**（dev / 单机 / 测试）：在同进程内把网关传来的
身份解析为目标 + 凭据并打开真实 SSH/SFTP/K8s/数据库通道。

关键约束：网关只传身份（asset/account/protocol），**不持有凭据**；凭据仅在本模块（代表
连接器侧）经 :class:`SessionConnectionResolver` 解析后出现。要换成远端形态，只需另写一个
实现 ``ConnectorScheduler`` 的传输类，网关无需改动。

生产装配用资产注册表 + Vault 的 :class:`~app.connectors.asset_vault_resolver.AssetVaultSessionConnectionResolver`
替换 :class:`~app.api.sessions.service.NoopConnectorScheduler`。测试可继续注入
:class:`InMemorySessionConnectionResolver` 或 Noop。主机密钥 fail-closed，须有已批准公钥，绝不 TOFU。
数据库协议（postgresql / mysql / mariadb / sqlserver / oracle）走同一 resolver，密码仅内存。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.sessions.service import ConnectorDispatchRequest
from app.connectors.command_policy import CommandPolicyGuard, default_command_policy_guard
from app.connectors.k8s_exec import K8sCredential, K8sExecChannel, K8sTarget, NamespaceScope
from app.connectors.k8s_interactive import (
    K8sAttachSession,
    K8sPtySession,
    K8sStreamingSession,
    K8sStreamMode,
    normalize_k8s_stream_mode,
)
from app.connectors.mysql_proxy import MysqlCredential, MysqlQueryChannel, MysqlTarget
from app.connectors.oracle_proxy import OracleCredential, OracleQueryChannel, OracleTarget
from app.connectors.postgres_proxy import PostgresCredential, PostgresQueryChannel, PostgresTarget
from app.connectors.sqlserver_proxy import (
    SqlServerCredential,
    SqlServerQueryChannel,
    SqlServerTarget,
)
from app.connectors.ssh_channel import (
    CommandEvent,
    CommandEventSink,
    SshChannel,
    SshChannelError,
    SshCredential,
    SshTarget,
)
from app.connectors.ssh_interactive import SshInteractiveSession
from app.connectors.ssh_sftp import FileTransferEventSink, SftpChannel
from app.policy.schemas import ResourceRef, SubjectRef

if TYPE_CHECKING:
    from app.connectors.asset_vault_resolver import (
        AssetVaultSessionConnectionResolver,
        SessionSecretUnwrapper,
    )
    from app.connectors.host_key_trust import HostKeyScanner, HostKeyTrustStore


class ConnectorSessionMode(StrEnum):
    """连接器为一个会话打开的通道形态。"""

    EXEC = "exec"
    INTERACTIVE = "interactive"
    SFTP = "sftp"
    K8S = "k8s"
    DB_POSTGRESQL = "db_postgresql"
    DB_MYSQL = "db_mysql"
    DB_SQLSERVER = "db_sqlserver"
    DB_ORACLE = "db_oracle"


@dataclass(frozen=True)
class SessionConnectionSpec:
    """打开一个连接器通道所需的完整参数（含凭据，仅存在于连接器侧）。

    :param mode: 通道形态。
    :param target: SSH 目标与可信主机公钥。
    :param credential: 内存凭据（私钥或密码）。
    :param jump_target: 可选网关（ProxyJump）目标。
    :param jump_credential: 网关凭据（Vault 解开，仅内存）。
    :param k8s_target: K8s API Server 目标（仅 K8S 模式）。
    :param k8s_credential: K8s Bearer token（仅内存，仅 K8S 模式）。
    :param k8s_scope: 授权的单一 namespace 作用域（仅 K8S 模式）。
    :param k8s_stream_mode: K8s 流形态（pty 默认 / attach / 一次性 exec）。
    :param k8s_allowed_containers: 可选；显式 container 时用于建连前校验。
    :param postgres_target: PostgreSQL 目标（仅 DB_POSTGRESQL 模式）。
    :param postgres_credential: PostgreSQL 密码（仅内存）。
    :param mysql_target: MySQL/MariaDB 目标（仅 DB_MYSQL 模式）。
    :param mysql_credential: MySQL 密码（仅内存）。
    :param sqlserver_target: SQL Server 目标（仅 DB_SQLSERVER 模式）。
    :param sqlserver_credential: SQL Server 密码（仅内存）。
    :param oracle_target: Oracle 目标（仅 DB_ORACLE 模式）。
    :param oracle_credential: Oracle 密码（仅内存）。
    """

    mode: ConnectorSessionMode
    target: SshTarget | None = None
    credential: SshCredential | None = None
    jump_target: SshTarget | None = None
    jump_credential: SshCredential | None = None
    k8s_target: K8sTarget | None = None
    k8s_credential: K8sCredential | None = None
    k8s_scope: NamespaceScope | None = None
    k8s_stream_mode: K8sStreamMode = K8sStreamMode.PTY
    k8s_allowed_containers: tuple[str, ...] | None = None
    postgres_target: PostgresTarget | None = None
    postgres_credential: PostgresCredential | None = None
    mysql_target: MysqlTarget | None = None
    mysql_credential: MysqlCredential | None = None
    sqlserver_target: SqlServerTarget | None = None
    sqlserver_credential: SqlServerCredential | None = None
    oracle_target: OracleTarget | None = None
    oracle_credential: OracleCredential | None = None


# 已打开通道的联合类型：均提供 async close()，故运行时可统一关闭。
OpenChannel = (
    SshChannel
    | SshInteractiveSession
    | SftpChannel
    | K8sExecChannel
    | K8sPtySession
    | K8sAttachSession
    | PostgresQueryChannel
    | MysqlQueryChannel
    | SqlServerQueryChannel
    | OracleQueryChannel
)


@dataclass
class ConnectorSessionRecord:
    """一条已建立的连接器侧会话。

    :param connector_session_id: 连接器分配的会话 ID（回传给网关）。
    :param gateway_session_id: 对应的网关会话 ID。
    :param mode: 通道形态。
    :param channel: 已打开的底层通道对象。
    """

    connector_session_id: str
    gateway_session_id: str
    mode: ConnectorSessionMode
    channel: OpenChannel


class SessionConnectionResolver(Protocol):
    """把网关身份解析为连接参数（代表连接器侧的资产注册表 + 凭据保险库）。"""

    async def resolve(self, request: ConnectorDispatchRequest) -> SessionConnectionSpec:
        """解析一次 dispatch 的连接参数。

        :raises SshChannelError: 无法解析目标/凭据（``CONNECTOR_TARGET_UNRESOLVED``）。
        """
        ...


class InMemorySessionConnectionResolver:
    """按 (tenant, asset, account, protocol) 预登记连接参数的内存 resolver（dev/测试）。"""

    def __init__(self) -> None:
        self._specs: dict[tuple[str, str, str, str], SessionConnectionSpec] = {}

    def register(
        self,
        *,
        tenant_id: str,
        asset_id: str,
        account_id: str,
        protocol: str,
        spec: SessionConnectionSpec,
    ) -> None:
        """登记一组身份到连接参数的映射。"""

        self._specs[(tenant_id, asset_id, account_id, protocol)] = spec

    async def resolve(self, request: ConnectorDispatchRequest) -> SessionConnectionSpec:
        key = (request.tenant_id, request.asset_id, request.account_id, request.protocol)
        spec = self._specs.get(key)
        if spec is None:
            raise SshChannelError(
                "CONNECTOR_TARGET_UNRESOLVED",
                f"no connection spec for asset={request.asset_id} account={request.account_id}",
            )
        return spec


class ConnectorSessionRuntime:
    """连接器侧会话运行时：解析参数、打开真实通道、登记与释放。

    :param resolver: 身份 → 连接参数解析器。
    :param command_sink: 交互式通道的命令事件下游（INTERACTIVE 模式必需）。
    :param transfer_sink: SFTP 通道的文件传输事件下游（SFTP 模式在无 factory 时必需）。
    :param transfer_sink_factory: 按 dispatch 请求构造 per-session sink（#t78 进程内账本）。
    """

    def __init__(
        self,
        resolver: SessionConnectionResolver,
        *,
        command_sink: CommandEventSink | None = None,
        transfer_sink: FileTransferEventSink | None = None,
        transfer_sink_factory: Callable[[ConnectorDispatchRequest], FileTransferEventSink]
        | None = None,
        command_policy: CommandPolicyGuard | None = None,
        session_factory: Callable[..., Any] | None = None,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._resolver = resolver
        self._command_sink = command_sink
        self._transfer_sink = transfer_sink
        self._transfer_sink_factory = transfer_sink_factory
        self._command_policy = command_policy
        self._session_factory = session_factory
        self._id_factory = id_factory or (lambda: f"cs_{uuid4().hex}")
        self._sessions: dict[str, ConnectorSessionRecord] = {}

    async def open(
        self, request: ConnectorDispatchRequest, *, mode: ConnectorSessionMode | None = None
    ) -> ConnectorSessionRecord:
        """解析并打开一条连接器会话，登记后返回其记录。

        :raises SshChannelError: 参数不可解析、缺少所需 sink，或建立通道失败。
        """

        spec = await self._resolver.resolve(request)
        if mode is not None:
            spec = replace(spec, mode=mode)
        channel = await self._open_channel(spec, request)
        connector_session_id = self._id_factory()
        record = ConnectorSessionRecord(
            connector_session_id=connector_session_id,
            gateway_session_id=request.session_id,
            mode=spec.mode,
            channel=channel,
        )
        self._sessions[connector_session_id] = record
        return record

    async def close(self, connector_session_id: str) -> None:
        """释放一条连接器会话；未知 ID 视为幂等无操作。"""

        record = self._sessions.pop(connector_session_id, None)
        if record is None:
            return
        await record.channel.close()

    def get(self, connector_session_id: str) -> ConnectorSessionRecord | None:
        """按 ID 获取已登记的连接器会话记录。"""

        return self._sessions.get(connector_session_id)

    def active_ids(self) -> list[str]:
        """当前活跃连接器会话 ID 列表。"""

        return list(self._sessions)

    async def _policy_for(self, request: ConnectorDispatchRequest) -> CommandPolicyGuard:
        if self._command_policy is not None:
            return self._command_policy
        return await default_command_policy_guard(
            subject=SubjectRef(id=request.subject_id, tenant_id=request.tenant_id),
            resource=ResourceRef(
                id=request.asset_id, type=request.protocol or "asset", tenant_id=request.tenant_id
            ),
            account_id=request.account_id,
            session_id=request.session_id,
            session_factory=self._session_factory,
        )

    async def _open_channel(
        self, spec: SessionConnectionSpec, request: ConnectorDispatchRequest
    ) -> OpenChannel:
        policy = await self._policy_for(request)
        if spec.mode is ConnectorSessionMode.K8S:
            return await self._open_k8s_channel(spec, request, policy)
        if spec.mode is ConnectorSessionMode.DB_POSTGRESQL:
            return await self._open_postgres_channel(spec, request, policy)
        if spec.mode is ConnectorSessionMode.DB_MYSQL:
            return await self._open_mysql_channel(spec, request, policy)
        if spec.mode is ConnectorSessionMode.DB_SQLSERVER:
            return await self._open_sqlserver_channel(spec, request, policy)
        if spec.mode is ConnectorSessionMode.DB_ORACLE:
            return await self._open_oracle_channel(spec, request, policy)
        if spec.target is None or spec.credential is None:
            raise SshChannelError(
                "CONNECTOR_TARGET_UNRESOLVED",
                f"no connection spec for asset={request.asset_id} account={request.account_id}",
            )
        if spec.mode is ConnectorSessionMode.EXEC:
            return await SshChannel.open(
                spec.target,
                spec.credential,
                jump_target=spec.jump_target,
                jump_credential=spec.jump_credential,
                policy=policy,
            )
        if spec.mode is ConnectorSessionMode.INTERACTIVE:
            if self._command_sink is None:
                raise SshChannelError(
                    "CONNECTOR_COMMAND_SINK_MISSING",
                    "interactive mode requires a command_sink",
                )
            return await SshInteractiveSession.open(
                spec.target,
                spec.credential,
                self._command_sink,
                jump_target=spec.jump_target,
                jump_credential=spec.jump_credential,
                policy=policy,
            )
        if spec.mode is ConnectorSessionMode.SFTP:
            transfer_sink = self._resolve_transfer_sink(request)
            return await SftpChannel.open(
                spec.target,
                spec.credential,
                transfer_sink,
                jump_target=spec.jump_target,
                jump_credential=spec.jump_credential,
            )
        raise SshChannelError("CONNECTOR_UNSUPPORTED_MODE", str(spec.mode))

    def _resolve_transfer_sink(self, request: ConnectorDispatchRequest) -> FileTransferEventSink:
        if self._transfer_sink_factory is not None:
            return self._transfer_sink_factory(request)
        if self._transfer_sink is not None:
            return self._transfer_sink
        raise SshChannelError(
            "CONNECTOR_TRANSFER_SINK_MISSING",
            "sftp mode requires a transfer_sink",
        )

    async def _open_k8s_channel(
        self,
        spec: SessionConnectionSpec,
        request: ConnectorDispatchRequest,
        policy: CommandPolicyGuard,
    ) -> OpenChannel:
        target = spec.k8s_target
        credential = spec.k8s_credential
        scope = spec.k8s_scope
        if (
            not isinstance(target, K8sTarget)
            or not isinstance(credential, K8sCredential)
            or not isinstance(scope, NamespaceScope)
        ):
            raise SshChannelError(
                "CONNECTOR_TARGET_UNRESOLVED",
                f"no connection spec for asset={request.asset_id} account={request.account_id}",
            )
        mode = spec.k8s_stream_mode
        subject = SubjectRef(id=request.subject_id, tenant_id=request.tenant_id)
        resource = ResourceRef(
            id=request.asset_id, type=request.protocol or "asset", tenant_id=request.tenant_id
        )
        if mode is K8sStreamMode.ATTACH:
            return await K8sAttachSession.open(
                target,
                credential,
                scope,
                sink=self._command_sink,
                allowed_containers=spec.k8s_allowed_containers,
                policy=policy,
                subject=subject,
                resource=resource,
                account_id=request.account_id,
                session_id=request.session_id,
                session_factory=self._session_factory,
            )
        if mode is K8sStreamMode.EXEC:
            return await K8sExecChannel.open(
                target,
                credential,
                scope,
                policy=policy,
                subject=subject,
                resource=resource,
                account_id=request.account_id,
                session_id=request.session_id,
                session_factory=self._session_factory,
            )
        # 默认交互终端 PTY
        return await K8sPtySession.open(
            target,
            credential,
            scope,
            sink=self._command_sink,
            allowed_containers=spec.k8s_allowed_containers,
            policy=policy,
            subject=subject,
            resource=resource,
            account_id=request.account_id,
            session_id=request.session_id,
            session_factory=self._session_factory,
        )

    async def _open_postgres_channel(
        self,
        spec: SessionConnectionSpec,
        request: ConnectorDispatchRequest,
        policy: CommandPolicyGuard,
    ) -> OpenChannel:
        target = spec.postgres_target
        credential = spec.postgres_credential
        if not isinstance(target, PostgresTarget) or not isinstance(credential, PostgresCredential):
            raise SshChannelError(
                "CONNECTOR_TARGET_UNRESOLVED",
                f"no connection spec for asset={request.asset_id} account={request.account_id}",
            )
        return await PostgresQueryChannel.open(
            target,
            credential,
            policy=policy,
            subject=SubjectRef(id=request.subject_id, tenant_id=request.tenant_id),
            resource=ResourceRef(
                id=request.asset_id, type=request.protocol or "asset", tenant_id=request.tenant_id
            ),
            account_id=request.account_id,
            session_id=request.session_id,
            session_factory=self._session_factory,
        )

    async def _open_mysql_channel(
        self,
        spec: SessionConnectionSpec,
        request: ConnectorDispatchRequest,
        policy: CommandPolicyGuard,
    ) -> OpenChannel:
        target = spec.mysql_target
        credential = spec.mysql_credential
        if not isinstance(target, MysqlTarget) or not isinstance(credential, MysqlCredential):
            raise SshChannelError(
                "CONNECTOR_TARGET_UNRESOLVED",
                f"no connection spec for asset={request.asset_id} account={request.account_id}",
            )
        return await MysqlQueryChannel.open(
            target,
            credential,
            policy=policy,
            subject=SubjectRef(id=request.subject_id, tenant_id=request.tenant_id),
            resource=ResourceRef(
                id=request.asset_id, type=request.protocol or "asset", tenant_id=request.tenant_id
            ),
            account_id=request.account_id,
            session_id=request.session_id,
            session_factory=self._session_factory,
        )

    async def _open_sqlserver_channel(
        self,
        spec: SessionConnectionSpec,
        request: ConnectorDispatchRequest,
        policy: CommandPolicyGuard,
    ) -> OpenChannel:
        target = spec.sqlserver_target
        credential = spec.sqlserver_credential
        if not isinstance(target, SqlServerTarget) or not isinstance(
            credential, SqlServerCredential
        ):
            raise SshChannelError(
                "CONNECTOR_TARGET_UNRESOLVED",
                f"no connection spec for asset={request.asset_id} account={request.account_id}",
            )
        return await SqlServerQueryChannel.open(
            target,
            credential,
            policy=policy,
            subject=SubjectRef(id=request.subject_id, tenant_id=request.tenant_id),
            resource=ResourceRef(
                id=request.asset_id, type=request.protocol or "asset", tenant_id=request.tenant_id
            ),
            account_id=request.account_id,
            session_id=request.session_id,
            session_factory=self._session_factory,
        )

    async def _open_oracle_channel(
        self,
        spec: SessionConnectionSpec,
        request: ConnectorDispatchRequest,
        policy: CommandPolicyGuard,
    ) -> OpenChannel:
        target = spec.oracle_target
        credential = spec.oracle_credential
        if not isinstance(target, OracleTarget) or not isinstance(credential, OracleCredential):
            raise SshChannelError(
                "CONNECTOR_TARGET_UNRESOLVED",
                f"no connection spec for asset={request.asset_id} account={request.account_id}",
            )
        return await OracleQueryChannel.open(
            target,
            credential,
            policy=policy,
            subject=SubjectRef(id=request.subject_id, tenant_id=request.tenant_id),
            resource=ResourceRef(
                id=request.asset_id, type=request.protocol or "asset", tenant_id=request.tenant_id
            ),
            account_id=request.account_id,
            session_id=request.session_id,
            session_factory=self._session_factory,
        )


class ConnectorRuntimeScheduler:
    """网关 ``ConnectorScheduler`` 的进程内实现，委托给 :class:`ConnectorSessionRuntime`。

    满足 :class:`~app.api.sessions.service.ConnectorScheduler` 协议：``dispatch`` 打开真实
    连接器会话并回传 ``connector_session_id``；``release`` 关闭它。
    """

    def __init__(self, runtime: ConnectorSessionRuntime) -> None:
        self._runtime = runtime

    async def dispatch(self, request: ConnectorDispatchRequest) -> dict[str, str]:
        record = await self._runtime.open(request)
        mode = ""
        if record.mode is ConnectorSessionMode.K8S:
            channel = record.channel
            mode_value = getattr(getattr(channel, "mode", None), "value", None)
            if mode_value:
                mode = f"?k8s_mode={mode_value}"
            else:
                mode = f"?k8s_mode={normalize_k8s_stream_mode(request.k8s_stream_mode).value}"
        return {
            "connector_session_id": record.connector_session_id,
            "connection_url": f"connector-runtime://{record.connector_session_id}{mode}",
        }

    async def dispatch_ssh_transport(
        self, request: ConnectorDispatchRequest
    ) -> tuple[str, SshChannel]:
        """只建立已认证的目标 SSH 连接，PTY / exec / SFTP 由原生网关按客户端请求打开。"""

        record = await self._runtime.open(request, mode=ConnectorSessionMode.EXEC)
        assert isinstance(record.channel, SshChannel)  # nosec B101
        return record.connector_session_id, record.channel

    def terminal_channel(
        self, connector_session_id: str, session_id: str
    ) -> SshInteractiveSession | K8sStreamingSession | None:
        record = self._runtime.get(connector_session_id)
        if (
            record
            and record.gateway_session_id == session_id
            and record.mode in (ConnectorSessionMode.INTERACTIVE, ConnectorSessionMode.K8S)
            and isinstance(record.channel, (SshInteractiveSession, K8sStreamingSession))
        ):
            return record.channel
        return None

    async def release(self, connector_session_id: str) -> None:
        await self._runtime.close(connector_session_id)


class _NoopCommandEventSink:
    async def emit(self, event: CommandEvent) -> None:
        return None


def build_production_session_resolver(
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    secrets: SessionSecretUnwrapper | None = None,
    host_keys: HostKeyTrustStore | None = None,
    scanner: HostKeyScanner | None = None,
) -> AssetVaultSessionConnectionResolver:
    """装配生产 SessionConnectionResolver：资产注册表 + Vault + 已批准主机密钥 / K8s CA。"""

    from app.connectors.asset_vault_resolver import (
        AssetVaultSessionConnectionResolver,
        CallableSecretUnwrapper,
    )
    from app.connectors.host_key_trust import AsyncScanAdapter, HostKeyTrustStore
    from app.core.config import settings
    from app.core.database import AsyncSessionLocal
    from app.vault.provider import (
        AsyncEnvelopeEncryptedSecretProvider,
        SqlAlchemySecretRecordStore,
        VaultHttpSecretUnwrapper,
        configured_kms,
    )

    factory = session_factory or AsyncSessionLocal
    trust_store = host_keys or HostKeyTrustStore(factory)
    scan = scanner or AsyncScanAdapter()

    if secrets is None and settings.VAULT_PROVIDER == "http":
        secrets = VaultHttpSecretUnwrapper(
            address=settings.VAULT_HTTP_ADDR,
            token=settings.VAULT_TOKEN,
            mount=settings.VAULT_KV_MOUNT,
            path_prefix=settings.VAULT_KV_PATH_PREFIX,
            timeout_seconds=settings.VAULT_HTTP_TIMEOUT_SECONDS,
        )
    if secrets is None:
        kms = configured_kms(settings)

        async def _unwrap(secret_id: str, tenant_id: str) -> str:
            async with factory() as session:
                provider = AsyncEnvelopeEncryptedSecretProvider(
                    kms_provider=kms,
                    record_store=SqlAlchemySecretRecordStore(session),
                )
                return await provider.unwrap(secret_id, tenant_id=tenant_id)

        secrets = CallableSecretUnwrapper(_unwrap)

    return AssetVaultSessionConnectionResolver(
        session_factory=factory,
        secrets=secrets,
        host_keys=trust_store,
        scanner=scan,
    )


def build_production_connector_scheduler(
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    secrets: SessionSecretUnwrapper | None = None,
    host_keys: HostKeyTrustStore | None = None,
    scanner: HostKeyScanner | None = None,
) -> ConnectorRuntimeScheduler:
    """装配生产连接器调度器：资产注册表 + Vault + 已批准主机密钥 / K8s CA。"""

    from app.core.database import AsyncSessionLocal

    factory = session_factory or AsyncSessionLocal
    resolver = build_production_session_resolver(
        session_factory=factory,
        secrets=secrets,
        host_keys=host_keys,
        scanner=scanner,
    )

    def transfer_sink_factory(request: ConnectorDispatchRequest) -> FileTransferEventSink:
        from app.connectors.file_transfer_sink import AuditServiceFileTransferSink

        connector_id = request.connector_id or "0"
        return AuditServiceFileTransferSink(
            actor={
                "id": request.subject_id,
                "username": request.subject_id,
                "tenant_id": request.tenant_id,
            },
            connector_id=connector_id,
            session_id=request.session_id,
            asset_id=request.asset_id,
            account_id=request.account_id,
        )

    runtime = ConnectorSessionRuntime(
        resolver,
        command_sink=_NoopCommandEventSink(),
        transfer_sink_factory=transfer_sink_factory,
        session_factory=factory,
    )
    return ConnectorRuntimeScheduler(runtime)
