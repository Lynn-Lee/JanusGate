"""把现有 handler 装进生产 worker。

不新增作业类型。账号探测、采集、删除和网关校验沿用各自的 fail-closed 默认实现。
推送使用已有的 SFTP 写入。轮换在本地 Vault 上直接拒绝。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.connectors.host_key_trust import HostKeyTrustStore
from app.core.config import Settings
from app.core.config import settings as app_settings
from app.core.database import AsyncSessionLocal
from app.services.account_backup import AccountBackupWorkerHandler
from app.services.account_check import AccountCheckWorkerHandler
from app.services.account_gateway_verify import AccountGatewayVerifyWorkerHandler
from app.services.account_gather import AccountGatherWorkerHandler
from app.services.account_push import (
    AccountPushWorkerHandler,
    HostKeyTrustApprovalLookup,
    SftpAuthorizedKeysPusher,
)
from app.services.account_remove import AccountRemoveWorkerHandler
from app.services.account_verify import AccountVerifyWorkerHandler
from app.services.ansible_adhoc import (
    AnsibleAdhocWorkerHandler,
    build_local_ansible_adhoc_runner,
)
from app.services.ansible_playbook import (
    AnsiblePlaybookWorkerHandler,
    build_local_ansible_playbook_runner,
)
from app.services.asset_scan import AssetScanTarget, AssetScanWorkerHandler
from app.services.automation_worker import AutomationJobHandler
from app.services.credential_rotation import (
    CredentialRotateWorkerHandler,
    VaultBoundCredentialRotator,
)
from app.vault.provider import (
    AsyncEnvelopeEncryptedSecretProvider,
    SqlAlchemySecretRecordStore,
    VaultHttpSecretUnwrapper,
    build_kms_key_provider,
)


class _UnconfiguredAssetScanner:
    """没有生产扫描器时失败关闭。异常不落库，消息按重试次数进死信。"""

    async def scan(
        self,
        *,
        target: AssetScanTarget,
        scan_profile: str,
        requested_by: str,
    ) -> None:
        del target, scan_profile, requested_by
        raise ValueError("ASSET_SCAN_NOT_CONFIGURED")


class _SessionSecretUnwrapper:
    """按当前 Vault 配置解开 secret_id。明文只返回给调用方，不写日志。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._http: VaultHttpSecretUnwrapper | None = None
        if settings.VAULT_PROVIDER == "http":
            self._http = VaultHttpSecretUnwrapper(
                address=settings.VAULT_HTTP_ADDR,
                token=settings.VAULT_TOKEN,
                mount=settings.VAULT_KV_MOUNT,
                path_prefix=settings.VAULT_KV_PATH_PREFIX,
                timeout_seconds=settings.VAULT_HTTP_TIMEOUT_SECONDS,
            )

    async def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
        if self._http is not None:
            return await self._http.unwrap(secret_id, tenant_id=tenant_id)
        kms = build_kms_key_provider(
            provider=self._settings.KMS_PROVIDER,
            key_id=self._settings.KMS_KEY_ID,
            region_name=self._settings.KMS_AWS_REGION,
            endpoint_url=self._settings.KMS_AWS_ENDPOINT_URL,
            http_addr=self._settings.KMS_HTTP_ADDR,
            token=self._settings.KMS_TOKEN,
            timeout_seconds=self._settings.KMS_HTTP_TIMEOUT_SECONDS,
            local_master_key_b64=self._settings.VAULT_LOCAL_KMS_MASTER_KEY,
            secret_key=self._settings.SECRET_KEY,
        )
        async with self._session_factory() as session:
            provider = AsyncEnvelopeEncryptedSecretProvider(
                kms_provider=kms,
                record_store=SqlAlchemySecretRecordStore(session),
            )
            return await provider.unwrap(secret_id, tenant_id=tenant_id)


def build_automation_handlers(
    *,
    settings: Settings = app_settings,
    session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
) -> dict[str, AutomationJobHandler]:
    """注册代码里已有的作业 handler。缺 handler 的类型不会出现在返回值里。

    本地 Vault 的轮换 handler 会在执行时拒绝。构造本函数不会连 Redis，也不会写文件。
    """

    secrets = _SessionSecretUnwrapper(session_factory=session_factory, settings=settings)
    host_keys = HostKeyTrustApprovalLookup(HostKeyTrustStore(session_factory))
    rotator = VaultBoundCredentialRotator(provider=settings.VAULT_PROVIDER)
    return {
        "asset.scan": AssetScanWorkerHandler(
            session_factory=session_factory,
            scanner=_UnconfiguredAssetScanner(),
        ),
        "credential.rotate": CredentialRotateWorkerHandler(
            session_factory=session_factory,
            rotator=rotator,
        ),
        "account.change_secret": CredentialRotateWorkerHandler(
            session_factory=session_factory,
            rotator=rotator,
            job_type="account.change_secret",
        ),
        "ansible.playbook": AnsiblePlaybookWorkerHandler(
            session_factory=session_factory,
            runner=build_local_ansible_playbook_runner(settings=settings),
        ),
        "job.adhoc": AnsibleAdhocWorkerHandler(
            session_factory=session_factory,
            runner=build_local_ansible_adhoc_runner(settings=settings),
        ),
        "account.verify": AccountVerifyWorkerHandler(
            session_factory=session_factory,
            secrets=secrets,
        ),
        "account.push": AccountPushWorkerHandler(
            session_factory=session_factory,
            secrets=secrets,
            host_keys=host_keys,
            pusher=SftpAuthorizedKeysPusher(),
        ),
        "account.check": AccountCheckWorkerHandler(session_factory=session_factory),
        "account.remove": AccountRemoveWorkerHandler(
            session_factory=session_factory,
            secrets=secrets,
            host_keys=host_keys,
        ),
        "account.gather": AccountGatherWorkerHandler(
            session_factory=session_factory,
            secrets=secrets,
            host_keys=host_keys,
        ),
        "account.verify_gateway": AccountGatewayVerifyWorkerHandler(
            session_factory=session_factory,
            secrets=secrets,
            host_keys=host_keys,
        ),
        "account.backup": AccountBackupWorkerHandler(
            session_factory=session_factory,
            secrets=secrets,
        ),
    }
