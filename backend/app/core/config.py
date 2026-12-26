"""
JanusGate 应用配置 — pydantic-settings，类型安全，fail-closed 默认值。
"""
import base64
import hashlib
import re
import tempfile
from pathlib import Path
from typing import Final, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.field_encryption import (
    DEVELOPMENT_FIELD_ENCRYPTION_KEY_ID,
    FieldEncryptionError,
    development_keyring_entry,
    resolve_field_keyring,
)

# 开发/测试环境未显式配置审计链 HMAC 密钥时使用的确定性值（公开常量，非生产密钥）。
# 生产环境必须显式设置 AUDIT_CHAIN_HMAC_SECRET，不允许回退到本值或无密钥 SHA-256。
DEVELOPMENT_AUDIT_CHAIN_HMAC_SECRET = "janusgate-dev-audit-chain-hmac-secret-0001"  # nosec B105 - 开发环境确定性常量，非生产凭据


_REDIS_STORE: Final = "redis"


_JWT_KID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}")


def parse_jwt_keyring(raw: str) -> dict[str, str]:
    """解析 ``kid:secret`` 列表。错误信息只含固定文本，不回显密钥。"""

    keyring: dict[str, str] = {}
    for entry in filter(None, (item.strip() for item in raw.split(","))):
        kid, _, secret = entry.partition(":")
        if not _JWT_KID_PATTERN.fullmatch(kid) or len(secret) < 32 or kid in keyring:
            raise ValueError(
                "JWT_SIGNING_KEYS entries must be unique kid:secret pairs with secrets of 32+ characters"
            )
        keyring[kid] = secret
    return keyring


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        # 启动校验失败时 pydantic 默认把整个输入字典（含 SECRET_KEY / 字段加密密钥材料）
        # 回显进异常文本与 stderr。这里只保留错误码与配置项名，不泄露密钥。
        hide_input_in_errors=True,
    )

    APP_ENV: Literal["development", "production"] = "development"
    LOG_LEVEL: str = "INFO"
    # ── 结构化日志与 OpenTelemetry（E-2c，基线 Q-06/§4 第 8 项）──
    # text=人类可读（默认，行为兼容）；json=每行固定字段 JSON（含 trace 关联）。
    LOG_FORMAT: Literal["text", "json"] = "text"
    # OTLP HTTP collector 基地址（如 http://otel-collector:4318），空=关闭追踪：
    # 不创建 exporter/provider、不外发。生产设置时必须 https://。
    OTEL_EXPORTER_OTLP_ENDPOINT: str = ""
    OTEL_SERVICE_NAME: str = "janusgate"
    # 采样比例 0..1（TraceIdRatioBased，ParentBased 包裹）。
    OTEL_TRACES_SAMPLER_RATIO: float = 1.0
    # OTLP 导出超时（秒），必须 >0。导出失败不影响业务请求。
    OTEL_TRACES_EXPORT_TIMEOUT_SECONDS: float = 10.0

    # ── Database ──
    DATABASE_URL: str = "postgresql+asyncpg://janusgate:janusgate@localhost:5432/janusgate"
    DATABASE_READ_REPLICA_URL: str = ""
    DB_POOL_SIZE: int = 20
    DB_MAX_OVERFLOW: int = 10
    DB_POOL_TIMEOUT: int = 30

    # ── Redis ──
    SERVICE_ROLE: Literal["all", "control_plane", "gateway"] = "all"
    INSTANCE_ID: str = Field(default_factory=lambda: uuid4().hex, pattern=r"^[a-zA-Z0-9_.-]{1,128}$")
    SESSION_ATTACH_LOCK_STORE: Literal["auto", "memory", "redis"] = "auto"
    SESSION_ATTACH_LEASE_TTL_SECONDS: int = Field(default=30, gt=0)
    SESSION_ATTACH_RENEW_INTERVAL_SECONDS: int = Field(default=10, gt=0)
    INSTANCE_HEARTBEAT_TTL_SECONDS: int = Field(default=30, gt=0)
    INSTANCE_HEARTBEAT_INTERVAL_SECONDS: int = Field(default=10, gt=0)
    ZOMBIE_REAPER_INTERVAL_SECONDS: int = Field(default=15, gt=0)
    ZOMBIE_SESSION_GRACE_SECONDS: int = Field(default=30, ge=0)

    REDIS_URL: str = "redis://localhost:6379/0"
    REDIS_MODE: Literal["single", "sentinel", "cluster"] = "single"
    REDIS_SENTINEL_URLS: str = ""
    REDIS_SENTINEL_MASTER_NAME: str = "mymaster"
    REDIS_CLUSTER_URLS: str = ""
    REDIS_SOCKET_TIMEOUT_SECONDS: float = 5.0
    SESSION_CONNECTION_TOKEN_STORE: Literal["memory", "redis"] = "memory"
    SESSION_CONNECTION_TOKEN_REDIS_KEY_PREFIX: str = "janusgate:session:connection-token:"

    # ── Graphical gateway (#t70) ──
    GRAPHICAL_GATEWAY_ENABLED: bool = False
    GRAPHICAL_GATEWAY_HOST: str = "localhost"
    GRAPHICAL_GATEWAY_PORT: int = 4822
    GRAPHICAL_GATEWAY_TIMEOUT_SECONDS: float = 10.0
    # 默认落系统临时目录（遵循 TMPDIR）；生产经 Helm / compose 显式配置。
    GRAPHICAL_RECORDING_ROOT: str = Field(
        default_factory=lambda data: "/var/lib/janusgate/recordings"
        if data["APP_ENV"] == "production"
        else str(Path(tempfile.gettempdir()) / "janusgate-recordings")
    )
    GRAPHICAL_RECORDING_STORE: Literal["local", "s3"] = "local"
    GRAPHICAL_RECORDING_S3_ENDPOINT: str = ""
    GRAPHICAL_RECORDING_S3_REGION: str = "us-east-1"
    GRAPHICAL_RECORDING_S3_BUCKET: str = ""
    GRAPHICAL_RECORDING_S3_PREFIX: str = "graphical"
    GRAPHICAL_RECORDING_S3_ACCESS_KEY: str = ""
    GRAPHICAL_RECORDING_S3_SECRET_KEY: str = ""
    GRAPHICAL_RECORDING_S3_SESSION_TOKEN: str = ""

    # ── Native SSH proxy gateway（W6-01）──
    # 默认关闭；开启后 gateway / all 角色监听原生 SSH。
    SSH_GATEWAY_ENABLED: bool = False
    SSH_GATEWAY_HOST: str = "0.0.0.0"  # nosec B104
    SSH_GATEWAY_PORT: int = Field(default=2222, ge=0, le=65535)
    # PEM / OpenSSH 私钥文件。所有网关副本必须用同一把；开发环境留空时每次启动临时生成。
    SSH_GATEWAY_HOST_KEY_PATH: str | None = None
    SSH_GATEWAY_BANNER: str = ""
    SSH_GATEWAY_MAX_CONNECTIONS: int = Field(default=100, ge=1)
    SSH_GATEWAY_LOGIN_GRACE_SECONDS: int = Field(default=60, gt=0)

    # ── Command search storage (#t78) ──
    COMMAND_SEARCH_BACKEND: Literal["database", "elasticsearch"] = "database"
    COMMAND_SEARCH_ENDPOINT: str = ""
    COMMAND_SEARCH_INDEX: str = "janusgate-command-events"
    COMMAND_SEARCH_BEARER_TOKEN: str = ""
    COMMAND_SEARCH_TIMEOUT_SECONDS: float = 5.0

    # ── Session observation (#t78) ──
    SESSION_OBSERVATION_BROKER: Literal["memory", "redis"] = "memory"
    SESSION_OBSERVATION_CHANNEL_PREFIX: str = "janusgate:session-observation:"

    # ── Vault / KMS ──
    VAULT_PROVIDER: Literal["local", "http"] = "local"
    VAULT_HTTP_ADDR: str = ""
    VAULT_TOKEN: str = ""
    VAULT_KV_MOUNT: str = "secret"
    VAULT_KV_PATH_PREFIX: str = "janusgate"
    VAULT_HTTP_TIMEOUT_SECONDS: float = 5.0
    VAULT_LOCAL_KMS_MASTER_KEY: str = ""
    VAULT_LOCAL_KMS_PREVIOUS_KEYS: str = ""
    KMS_PROVIDER: Literal["local", "external-http", "aws-kms"] = "local"
    KMS_HTTP_ADDR: str = ""
    KMS_TOKEN: str = ""
    KMS_KEY_ID: str = ""
    KMS_HTTP_TIMEOUT_SECONDS: float = Field(default=5.0, gt=0, le=120)
    KMS_AWS_REGION: str = ""
    KMS_AWS_ENDPOINT_URL: str = ""

    # ── LDAP auth source (#t76) ──
    LDAP_ENABLED: bool = False
    LDAP_URL: str = ""
    LDAP_BIND_DN: str = ""
    LDAP_BIND_PASSWORD: str = ""
    LDAP_BASE_DN: str = ""
    LDAP_TENANT_ID: str = "default"
    LDAP_USER_FILTER: str = "(uid={username})"
    LDAP_TIMEOUT_SECONDS: float = 5.0
    # #t76-A：首登自动开户（零权限、auth_type=ldap）；默认关闭＝只绑定已有用户。
    LDAP_AUTO_PROVISION: bool = False
    BREAK_GLASS_TOKEN_STORE: Literal["memory", "redis"] = "memory"
    BREAK_GLASS_TOKEN_REDIS_KEY_PREFIX: str = "janusgate:break-glass:"

    # ── Audit compliance report signing ──
    COMPLIANCE_REPORT_SIGNER_PROVIDER: Literal["local-hmac", "external-hmac", "aws-kms"] = "local-hmac"
    COMPLIANCE_REPORT_EXTERNAL_SIGNING_KEY_ID: str = ""
    COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET: str = ""
    COMPLIANCE_REPORT_AWS_KMS_KEY_ID: str = ""
    COMPLIANCE_REPORT_AWS_KMS_REGION: str = ""
    COMPLIANCE_REPORT_AWS_KMS_ENDPOINT_URL: str = ""
    COMPLIANCE_REPORT_AWS_KMS_MAC_ALGORITHM: str = "HMAC_SHA_256"
    COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER: Literal["memory", "external-http"] = "memory"
    COMPLIANCE_REPORT_WORM_ARCHIVE_URL: str = ""
    COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN: str = ""
    COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS: float = 5.0

    # ── Audit chain hardening / SIEM outbox（C-3）──
    # 审计链专用 HMAC 密钥，独立于 SECRET_KEY。生产必须显式设置（≥32 字符且不同于
    # SECRET_KEY）；开发/测试未设置时用上方确定性常量，不静默降级为无密钥 SHA-256。
    AUDIT_CHAIN_HMAC_SECRET: str = ""
    # 每 N 条事件在同事务写一条链头锚定（1 = 每条都锚定）。
    AUDIT_CHAIN_ANCHOR_EVERY_N_EVENTS: int = 1
    # SIEM 投递 outbox 循环（worker 进程内独立定时循环，锁内不做外部投递）。
    AUDIT_SIEM_DELIVERY_ENABLED: bool = True
    AUDIT_SIEM_DELIVERY_INTERVAL_SECONDS: float = 30.0
    AUDIT_SIEM_DELIVERY_BATCH_SIZE: int = 20
    AUDIT_SIEM_DELIVERY_TIMEOUT_SECONDS: float = 5.0
    AUDIT_SIEM_DELIVERY_MAX_ATTEMPTS: int = 3
    AUDIT_SIEM_DELIVERY_RETRY_DELAY_SECONDS: float = 300.0
    # 锁 TTL 必须大于一批的最坏耗时（batch_size × timeout），否则批处理中途锁会过期。
    AUDIT_SIEM_DELIVERY_LOCK_TTL_MS: int = 120_000

    # ── Security ──
    SECRET_KEY: str = ""
    SESSION_STATUS_POLL_INTERVAL_SECONDS: float = Field(default=20.0, gt=0, le=60)
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    # JWT 密钥环，格式 ``kid:secret,kid2:secret2``。留空时沿用 SECRET_KEY 签发且不带 kid。
    JWT_SIGNING_KEYS: str = ""
    JWT_ACTIVE_KID: str = ""
    # 是否仍接受无 kid、由 SECRET_KEY 签发的令牌；轮换完成后可关闭。
    JWT_ACCEPT_LEGACY_TOKENS: bool = True

    # ── Field encryption keyring（C-4）──
    # 字段加密（TOTP/OIDC/OAuth2/RADIUS/通知渠道凭据）专用密钥环，独立于 SECRET_KEY。
    # 格式 `key_id=密钥材料` 逗号分隔；密钥材料为 64 位 hex 或 base64/base64url 的 32 字节。
    # 生产必须显式设置（缺失/弱值/与 SECRET_KEY 相同或同源都启动失败）；开发/测试留空时
    # 用下方确定性常量，不静默降级为 SECRET_KEY 派生或无密钥。
    FIELD_ENCRYPTION_KEYS: str = ""
    # 新密文使用的 key_id。单密钥可留空（自动取唯一 key）；多密钥必填且必须命中密钥环。
    FIELD_ENCRYPTION_ACTIVE_KEY_ID: str = ""
    # 过渡期是否允许读取无前缀 legacy 密文（密钥 sha256(SECRET_KEY)）。存量重加密完成后
    # 设为 false 即废除 legacy 读取，此时 legacy 密文按解密失败 fail-closed。
    FIELD_ENCRYPTION_LEGACY_ENABLED: bool = True
    # 可选：显式指定 legacy 密钥材料（32 字节）。留空时按既有派生方式 sha256(SECRET_KEY)。
    FIELD_ENCRYPTION_LEGACY_KEY: str = ""

    # ── CORS / public URLs ──
    CORS_ORIGINS: list[str] = ["http://localhost:5173", "http://localhost:3000"]
    FRONTEND_BASE_URL: str = "http://localhost:5173"
    PUBLIC_API_BASE_URL: str = ""
    WEBAUTHN_RP_ID: str = "localhost"
    WEBAUTHN_ORIGIN: str = "http://localhost:5173"
    SAML_SP_ENTITY_ID: str = "janusgate"

    # ── Rate Limiting ──
    RATE_LIMIT_LOGIN_PER_MINUTE: int = 5
    RATE_LIMIT_LOGIN_IP_PER_MINUTE: int = 30
    # 逗号分隔的 CIDR。空字符串表示不信任 X-Forwarded-For，沿用连接对端地址。
    TRUSTED_PROXY_CIDRS: str = ""

    # ── Assets ──
    ASSET_TEST_CONNECTION_ALLOWLIST: list[str] = []

    # ── Automation / Ansible ──
    ANSIBLE_PLAYBOOK_ROOT: str = "deploy/ansible/playbooks"
    ANSIBLE_RUNTIME_ROOT: str = "/var/lib/janusgate/ansible-runtime"
    ANSIBLE_PLAYBOOK_EXECUTABLE: str = "ansible-playbook"
    ANSIBLE_PLAYBOOK_TIMEOUT_SECONDS: float = 300.0
    ANSIBLE_PLAYBOOK_MEMORY_LIMIT_MB: int = 0
    ANSIBLE_PLAYBOOK_CPU_LIMIT_SECONDS: int = 0
    # 作业级硬超时必须严格小于取回最小空闲（playbook 超时 + 60 秒，默认 360 秒）。
    # 未单独设置的类型用 AUTOMATION_JOB_TIMEOUT_SECONDS。
    AUTOMATION_JOB_TIMEOUT_SECONDS: float = 300.0
    AUTOMATION_TIMEOUT_ASSET_SCAN_SECONDS: float | None = None
    AUTOMATION_TIMEOUT_CREDENTIAL_ROTATE_SECONDS: float | None = None
    AUTOMATION_TIMEOUT_ACCOUNT_CHANGE_SECRET_SECONDS: float | None = None
    AUTOMATION_TIMEOUT_PLAYBOOK_SECONDS: float | None = None
    AUTOMATION_TIMEOUT_ADHOC_SECONDS: float | None = None
    AUTOMATION_TIMEOUT_ACCOUNT_VERIFY_SECONDS: float | None = None
    AUTOMATION_TIMEOUT_ACCOUNT_PUSH_SECONDS: float | None = None
    AUTOMATION_TIMEOUT_ACCOUNT_CHECK_SECONDS: float | None = None
    AUTOMATION_TIMEOUT_ACCOUNT_REMOVE_SECONDS: float | None = None
    AUTOMATION_TIMEOUT_ACCOUNT_GATHER_SECONDS: float | None = None
    AUTOMATION_TIMEOUT_ACCOUNT_GATEWAY_VERIFY_SECONDS: float | None = None
    AUTOMATION_TIMEOUT_ACCOUNT_BACKUP_SECONDS: float | None = None
    # 距上次续约成功的安全窗口。与循环片长、停机宽限之和必须严格小于取回最小空闲。
    # 默认 240 秒：240 + 15 + 45 = 300 < 360。
    AUTOMATION_RENEW_SAFETY_SECONDS: float = 240.0
    # 取消在途作业的宽限。到点任务仍在跑时进程以非 0 退出，不把任务交回 asyncio.run。
    # 每种作业超时加这个宽限也必须严格小于取回最小空闲。默认 45 秒。
    AUTOMATION_SHUTDOWN_GRACE_SECONDS: float = 45.0
    AUTOMATION_SCHEDULER_LOCK_TTL_MS: int = 30_000
    AUTOMATION_CONSUMER_IDLE_CLEANUP_MS: int = 3_600_000
    # ── automation_job_audit_keys 保留窗口清理（C-8 第 22 条）──
    # 终态作业审计去重键按 created_at 保留窗口 periodic 分批清理；不在 worker 启动时扫表。
    AUTOMATION_JOB_AUDIT_KEY_RETENTION_SECONDS: int = 604_800
    AUTOMATION_JOB_AUDIT_KEY_CLEANUP_INTERVAL_SECONDS: float = 3_600.0
    AUTOMATION_JOB_AUDIT_KEY_CLEANUP_BATCH_SIZE: int = 500
    # ── 三表数据保留清理（E-2a，基线 Q-07）──
    # worker 内周期分批清理；不在启动时扫表，多副本幂等无单例锁。每表独立保留窗口，
    # 0=禁用该表清理。audit_events/audit_chain_anchors 不自动删（破坏 hash chain），见 runbooks。
    RETENTION_CLEANUP_INTERVAL_SECONDS: float = 3_600.0
    RETENTION_CLEANUP_BATCH_SIZE: int = 500
    CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS: int = 604_800  # 7 天
    GRAPHICAL_SESSION_LEASE_RETENTION_SECONDS: int = 2_592_000  # 30 天
    AUTOMATION_JOB_RUN_RETENTION_SECONDS: int = 7_776_000  # 90 天
    # account.push 的 SFTP 读写和 SSH run_command 的 asyncssh 操作超时。
    SSH_OPERATION_TIMEOUT_SECONDS: float = 30.0
    # ── SFTP 文件传输（C-8：分块流式读写，避免整文件入内存）──
    # 单次读/写的块大小（字节）。内部工作内存只与块大小相关。
    SFTP_TRANSFER_CHUNK_BYTES: int = 262_144
    # 单次传输允许的最大字节数。超限 fail-closed（稳定错误码），不静默截断。
    SFTP_MAX_TRANSFER_BYTES: int = 104_857_600
    # 只加在 worker 自己的连接上，不加在 API 引擎上。
    WORKER_STATEMENT_TIMEOUT_MS: int = 30_000
    WORKER_LOCK_TIMEOUT_MS: int = 5_000
    # ── worker /metrics 端点（C-8，S-12/Q-06）──
    # 默认 0=关闭。显式配置 1..65535 才在 WORKER_METRICS_HOST 上监听 GET/HEAD /metrics。
    WORKER_METRICS_PORT: int = 0
    WORKER_METRICS_HOST: str = "127.0.0.1"

    # ── Notification delivery（worker 进程内的独立定时循环）──
    NOTIFICATION_DELIVERY_ENABLED: bool = True
    NOTIFICATION_WEBHOOK_ALLOW_PRIVATE_NETWORKS: bool = False
    NOTIFICATION_DELIVERY_INTERVAL_SECONDS: float = 30.0
    NOTIFICATION_DELIVERY_BATCH_SIZE: int = 20
    NOTIFICATION_DELIVERY_TIMEOUT_SECONDS: float = 5.0
    NOTIFICATION_DELIVERY_MAX_ATTEMPTS: int = 3
    NOTIFICATION_DELIVERY_RETRY_DELAY_SECONDS: float = 300.0
    # 锁 TTL 必须大于一批的最坏耗时（batch_size × timeout），否则批处理中途锁会过期。
    NOTIFICATION_DELIVERY_LOCK_TTL_MS: int = 120_000

    def automation_job_timeouts(self) -> dict[str, float]:
        """每个作业类型的硬超时（秒）。单独配置优先于共享默认值。"""

        default = self.AUTOMATION_JOB_TIMEOUT_SECONDS
        overrides = {
            "asset.scan": self.AUTOMATION_TIMEOUT_ASSET_SCAN_SECONDS,
            "credential.rotate": self.AUTOMATION_TIMEOUT_CREDENTIAL_ROTATE_SECONDS,
            "account.change_secret": self.AUTOMATION_TIMEOUT_ACCOUNT_CHANGE_SECRET_SECONDS,
            "ansible.playbook": self.AUTOMATION_TIMEOUT_PLAYBOOK_SECONDS,
            "job.adhoc": self.AUTOMATION_TIMEOUT_ADHOC_SECONDS,
            "account.verify": self.AUTOMATION_TIMEOUT_ACCOUNT_VERIFY_SECONDS,
            "account.push": self.AUTOMATION_TIMEOUT_ACCOUNT_PUSH_SECONDS,
            "account.check": self.AUTOMATION_TIMEOUT_ACCOUNT_CHECK_SECONDS,
            "account.remove": self.AUTOMATION_TIMEOUT_ACCOUNT_REMOVE_SECONDS,
            "account.gather": self.AUTOMATION_TIMEOUT_ACCOUNT_GATHER_SECONDS,
            "account.verify_gateway": self.AUTOMATION_TIMEOUT_ACCOUNT_GATEWAY_VERIFY_SECONDS,
            "account.backup": self.AUTOMATION_TIMEOUT_ACCOUNT_BACKUP_SECONDS,
        }
        resolved: dict[str, float] = {}
        for job_type, value in overrides.items():
            resolved[job_type] = default if value is None else value
        return resolved

    @model_validator(mode="after")
    def gateway_settings(self) -> "Settings":
        shared = self.SERVICE_ROLE != "all" or self.SESSION_CONNECTION_TOKEN_STORE == _REDIS_STORE
        if self.SESSION_ATTACH_LOCK_STORE == "auto":
            self.SESSION_ATTACH_LOCK_STORE = "redis" if shared else "memory"
        if shared and self.SESSION_ATTACH_LOCK_STORE == "memory":
            raise ValueError("Shared sessions cannot use memory attach locks")
        if self.SESSION_ATTACH_LOCK_STORE == "redis":
            self.SESSION_CONNECTION_TOKEN_STORE = _REDIS_STORE
            self.SESSION_OBSERVATION_BROKER = "redis"
            if self.REDIS_MODE == "single":
                try:
                    url = urlsplit(self.REDIS_URL)
                    valid = url.scheme in {"redis", "rediss"} and bool(url.hostname) and url.port != 0
                except ValueError:
                    valid = False
                if not valid:
                    raise ValueError("A valid REDIS_URL is required for shared sessions")
        if self.SESSION_ATTACH_RENEW_INTERVAL_SECONDS >= self.SESSION_ATTACH_LEASE_TTL_SECONDS:
            raise ValueError("SESSION_ATTACH_RENEW_INTERVAL_SECONDS must be below lease TTL")
        if self.INSTANCE_HEARTBEAT_INTERVAL_SECONDS >= self.INSTANCE_HEARTBEAT_TTL_SECONDS:
            raise ValueError("INSTANCE_HEARTBEAT_INTERVAL_SECONDS must be below heartbeat TTL")
        return self

    @model_validator(mode="after")
    def enforce_secrets(self) -> "Settings":
        if self.LOG_LEVEL.upper() not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL")
        if not self.OTEL_SERVICE_NAME.strip():
            raise ValueError("OTEL_SERVICE_NAME must not be empty")
        if not 0.0 <= self.OTEL_TRACES_SAMPLER_RATIO <= 1.0:
            raise ValueError("OTEL_TRACES_SAMPLER_RATIO must be between 0 and 1")
        if self.OTEL_TRACES_EXPORT_TIMEOUT_SECONDS <= 0:
            raise ValueError("OTEL_TRACES_EXPORT_TIMEOUT_SECONDS must be positive")
        if self.OTEL_EXPORTER_OTLP_ENDPOINT:
            if not self.OTEL_EXPORTER_OTLP_ENDPOINT.startswith(("http://", "https://")):
                raise ValueError("OTEL_EXPORTER_OTLP_ENDPOINT must be an http:// or https:// URL")
            if self.APP_ENV == "production" and not self.OTEL_EXPORTER_OTLP_ENDPOINT.startswith(
                "https://"
            ):
                raise ValueError("OTEL_EXPORTER_OTLP_ENDPOINT must be HTTPS in production")
        if not self.SECRET_KEY or len(self.SECRET_KEY) < 32:
            raise ValueError(
                "SECRET_KEY 必须设置且长度不少于 32 字符。"
                "生成命令: python -c 'import secrets; print(secrets.token_hex(32))'"
            )
        keyring = parse_jwt_keyring(self.JWT_SIGNING_KEYS)
        if keyring and self.JWT_ACTIVE_KID not in keyring:
            raise ValueError("JWT_ACTIVE_KID must name a key in JWT_SIGNING_KEYS")
        if not keyring and (self.JWT_ACTIVE_KID or not self.JWT_ACCEPT_LEGACY_TOKENS):
            raise ValueError("JWT_SIGNING_KEYS must be set to use a kid or reject legacy tokens")
        if self.APP_ENV == "production":
            if not self.AUDIT_CHAIN_HMAC_SECRET or len(self.AUDIT_CHAIN_HMAC_SECRET) < 32:
                raise ValueError(
                    "AUDIT_CHAIN_HMAC_SECRET 必须设置且长度不少于 32 字符（生产环境）。"
                    "生成命令: python -c 'import secrets; print(secrets.token_hex(32))'"
                )
            if self.AUDIT_CHAIN_HMAC_SECRET == self.SECRET_KEY:
                raise ValueError("AUDIT_CHAIN_HMAC_SECRET 不得与 SECRET_KEY 相同（审计链密钥须独立）")
        elif not self.AUDIT_CHAIN_HMAC_SECRET:
            self.AUDIT_CHAIN_HMAC_SECRET = DEVELOPMENT_AUDIT_CHAIN_HMAC_SECRET
        if self.APP_ENV != "production" and not self.FIELD_ENCRYPTION_KEYS.strip():
            self.FIELD_ENCRYPTION_KEYS = development_keyring_entry()
            self.FIELD_ENCRYPTION_ACTIVE_KEY_ID = DEVELOPMENT_FIELD_ENCRYPTION_KEY_ID
        try:
            resolve_field_keyring(
                keys_raw=self.FIELD_ENCRYPTION_KEYS,
                active_key_id=self.FIELD_ENCRYPTION_ACTIVE_KEY_ID,
                secret_key=self.SECRET_KEY,
                production=self.APP_ENV == "production",
                legacy_enabled=self.FIELD_ENCRYPTION_LEGACY_ENABLED,
                legacy_key_raw=self.FIELD_ENCRYPTION_LEGACY_KEY,
            )
        except FieldEncryptionError as exc:
            raise ValueError(str(exc)) from exc
        if self.AUDIT_CHAIN_ANCHOR_EVERY_N_EVENTS < 1:
            raise ValueError("AUDIT_CHAIN_ANCHOR_EVERY_N_EVENTS must be >= 1")
        if self.AUDIT_SIEM_DELIVERY_INTERVAL_SECONDS <= 0:
            raise ValueError("AUDIT_SIEM_DELIVERY_INTERVAL_SECONDS must be positive")
        if self.AUDIT_SIEM_DELIVERY_BATCH_SIZE < 1:
            raise ValueError("AUDIT_SIEM_DELIVERY_BATCH_SIZE must be >= 1")
        if self.AUDIT_SIEM_DELIVERY_TIMEOUT_SECONDS <= 0:
            raise ValueError("AUDIT_SIEM_DELIVERY_TIMEOUT_SECONDS must be positive")
        if self.AUDIT_SIEM_DELIVERY_MAX_ATTEMPTS < 1:
            raise ValueError("AUDIT_SIEM_DELIVERY_MAX_ATTEMPTS must be >= 1")
        if self.AUDIT_SIEM_DELIVERY_RETRY_DELAY_SECONDS <= 0:
            raise ValueError("AUDIT_SIEM_DELIVERY_RETRY_DELAY_SECONDS must be positive")
        if self.AUDIT_SIEM_DELIVERY_LOCK_TTL_MS <= (
            self.AUDIT_SIEM_DELIVERY_BATCH_SIZE
            * self.AUDIT_SIEM_DELIVERY_TIMEOUT_SECONDS
            * 1000
        ):
            raise ValueError(
                "AUDIT_SIEM_DELIVERY_LOCK_TTL_MS must exceed "
                "AUDIT_SIEM_DELIVERY_BATCH_SIZE * AUDIT_SIEM_DELIVERY_TIMEOUT_SECONDS * 1000"
            )
        if self.REDIS_MODE == "sentinel" and not self.REDIS_SENTINEL_URLS.strip():
            raise ValueError("REDIS_SENTINEL_URLS must be set when REDIS_MODE=sentinel")
        if self.REDIS_MODE == "sentinel" and not self.REDIS_SENTINEL_MASTER_NAME.strip():
            raise ValueError("REDIS_SENTINEL_MASTER_NAME must be set when REDIS_MODE=sentinel")
        if self.REDIS_MODE == "cluster" and not self.REDIS_CLUSTER_URLS.strip():
            raise ValueError("REDIS_CLUSTER_URLS must be set when REDIS_MODE=cluster")
        if (
            self.APP_ENV == "production"
            and self.SSH_GATEWAY_ENABLED
            and self.SERVICE_ROLE != "control_plane"
            and not self.SSH_GATEWAY_HOST_KEY_PATH
        ):
            raise ValueError("SSH_GATEWAY_HOST_KEY_PATH is required in production")
        if self.APP_ENV == "production":
            root = Path(self.GRAPHICAL_RECORDING_ROOT)
            temporary = (Path("/tmp"), Path("/var/tmp"))  # nosec B108 - prohibited roots
            if not root.is_absolute() or any(root.resolve().is_relative_to(p.resolve()) for p in temporary):
                raise ValueError("GRAPHICAL_RECORDING_ROOT must be an absolute non-temporary path")
        if self.GRAPHICAL_RECORDING_STORE == "s3":
            if not self.GRAPHICAL_RECORDING_S3_ENDPOINT.startswith("https://"):
                raise ValueError("GRAPHICAL_RECORDING_S3_ENDPOINT must be HTTPS when store=s3")
            if not all(
                (
                    self.GRAPHICAL_RECORDING_S3_REGION.strip(),
                    self.GRAPHICAL_RECORDING_S3_BUCKET.strip(),
                    self.GRAPHICAL_RECORDING_S3_ACCESS_KEY.strip(),
                    self.GRAPHICAL_RECORDING_S3_SECRET_KEY.strip(),
                )
            ):
                raise ValueError("S3 recording store requires endpoint, region, bucket, and credentials")
        if self.COMMAND_SEARCH_BACKEND == "elasticsearch":
            if not self.COMMAND_SEARCH_ENDPOINT.startswith("https://"):
                raise ValueError("COMMAND_SEARCH_ENDPOINT must be HTTPS when backend=elasticsearch")
            if not self.COMMAND_SEARCH_INDEX.strip():
                raise ValueError("COMMAND_SEARCH_INDEX must be set when backend=elasticsearch")
            if not self.COMMAND_SEARCH_BEARER_TOKEN.strip():
                raise ValueError("COMMAND_SEARCH_BEARER_TOKEN must be set when backend=elasticsearch")
        if self.VAULT_PROVIDER == "http":
            if not self.VAULT_HTTP_ADDR.startswith("https://"):
                raise ValueError("VAULT_HTTP_ADDR must be HTTPS when VAULT_PROVIDER=http")
            if not self.VAULT_TOKEN.strip():
                raise ValueError("VAULT_TOKEN must be set when VAULT_PROVIDER=http")
            if not self.VAULT_KV_MOUNT.strip() or not self.VAULT_KV_PATH_PREFIX.strip():
                raise ValueError("VAULT KV mount and path prefix must be set")
        if self.KMS_PROVIDER == "external-http":
            if not self.KMS_HTTP_ADDR.startswith("https://"):
                raise ValueError("KMS_HTTP_ADDR must be HTTPS when KMS_PROVIDER=external-http")
            if not self.KMS_TOKEN.strip():
                raise ValueError("KMS_TOKEN must be set when KMS_PROVIDER=external-http")
            if not self.KMS_KEY_ID.strip():
                raise ValueError("KMS_KEY_ID must be set when KMS_PROVIDER=external-http")
        if self.KMS_PROVIDER == "aws-kms":
            if not self.KMS_KEY_ID.strip():
                raise ValueError("KMS_KEY_ID must be set when KMS_PROVIDER=aws-kms")
            if not self.KMS_AWS_REGION.strip():
                raise ValueError("KMS_AWS_REGION must be set when KMS_PROVIDER=aws-kms")
            if self.KMS_AWS_ENDPOINT_URL and not self.KMS_AWS_ENDPOINT_URL.startswith("https://"):
                raise ValueError("KMS_AWS_ENDPOINT_URL must be HTTPS when set")
        # C-5 生产护栏：合规报表签章必须走云 KMS，WORM 归档必须外部只读存储。
        # local-hmac/external-hmac/memory 仅开发/测试边界，不构成生产合规保护。
        if self.APP_ENV == "production":
            if self.COMPLIANCE_REPORT_SIGNER_PROVIDER != "aws-kms":
                raise ValueError(
                    "COMPLIANCE_REPORT_SIGNER_PROVIDER must be aws-kms in production; "
                    "local-hmac/external-hmac are development/test-only boundaries "
                    "and do not constitute cloud KMS signing"
                )
            if self.COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER != "external-http":
                raise ValueError(
                    "COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER must be external-http "
                    "in production; the memory archive provides no WORM protection"
                )
        if self.COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER == "external-http":
            if not self.COMPLIANCE_REPORT_WORM_ARCHIVE_URL.startswith("https://"):
                raise ValueError(
                    "COMPLIANCE_REPORT_WORM_ARCHIVE_URL must be HTTPS "
                    "when COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER=external-http"
                )
            if not self.COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN.strip():
                raise ValueError(
                    "COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN must be set "
                    "when COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER=external-http"
                )
            if self.COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS <= 0:
                raise ValueError(
                    "COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS must be positive "
                    "when COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER=external-http"
                )
        if self.COMPLIANCE_REPORT_SIGNER_PROVIDER == "aws-kms":
            key_id = (
                self.COMPLIANCE_REPORT_AWS_KMS_KEY_ID.strip()
                or self.KMS_KEY_ID.strip()
            )
            region = (
                self.COMPLIANCE_REPORT_AWS_KMS_REGION.strip()
                or self.KMS_AWS_REGION.strip()
            )
            if not key_id:
                raise ValueError(
                    "COMPLIANCE_REPORT_AWS_KMS_KEY_ID or KMS_KEY_ID must be set "
                    "when COMPLIANCE_REPORT_SIGNER_PROVIDER=aws-kms"
                )
            if not region:
                raise ValueError(
                    "COMPLIANCE_REPORT_AWS_KMS_REGION or KMS_AWS_REGION must be set "
                    "when COMPLIANCE_REPORT_SIGNER_PROVIDER=aws-kms"
                )
            endpoint = self.COMPLIANCE_REPORT_AWS_KMS_ENDPOINT_URL.strip()
            if endpoint and not endpoint.startswith("https://"):
                raise ValueError("COMPLIANCE_REPORT_AWS_KMS_ENDPOINT_URL must be HTTPS when set")
            if not self.COMPLIANCE_REPORT_AWS_KMS_MAC_ALGORITHM.strip():
                raise ValueError("COMPLIANCE_REPORT_AWS_KMS_MAC_ALGORITHM must be set")
        if self.LDAP_ENABLED:
            if not self.LDAP_URL.startswith("ldaps://"):
                raise ValueError("LDAP_URL must use ldaps:// when LDAP_ENABLED=true")
            if not self.LDAP_BIND_DN.strip() or not self.LDAP_BIND_PASSWORD:
                raise ValueError("LDAP bind credentials must be set when LDAP_ENABLED=true")
            if not self.LDAP_BASE_DN.strip():
                raise ValueError("LDAP_BASE_DN must be set when LDAP_ENABLED=true")
            if "{username}" not in self.LDAP_USER_FILTER:
                raise ValueError("LDAP_USER_FILTER must contain {username}")
        if self.NOTIFICATION_DELIVERY_INTERVAL_SECONDS <= 0:
            raise ValueError("NOTIFICATION_DELIVERY_INTERVAL_SECONDS must be positive")
        if self.NOTIFICATION_DELIVERY_BATCH_SIZE < 1:
            raise ValueError("NOTIFICATION_DELIVERY_BATCH_SIZE must be >= 1")
        if self.NOTIFICATION_DELIVERY_TIMEOUT_SECONDS <= 0:
            raise ValueError("NOTIFICATION_DELIVERY_TIMEOUT_SECONDS must be positive")
        if self.NOTIFICATION_DELIVERY_MAX_ATTEMPTS < 1:
            raise ValueError("NOTIFICATION_DELIVERY_MAX_ATTEMPTS must be >= 1")
        if self.NOTIFICATION_DELIVERY_RETRY_DELAY_SECONDS <= 0:
            raise ValueError("NOTIFICATION_DELIVERY_RETRY_DELAY_SECONDS must be positive")
        if self.NOTIFICATION_DELIVERY_LOCK_TTL_MS <= (
            self.NOTIFICATION_DELIVERY_BATCH_SIZE
            * self.NOTIFICATION_DELIVERY_TIMEOUT_SECONDS
            * 1000
        ):
            raise ValueError(
                "NOTIFICATION_DELIVERY_LOCK_TTL_MS must exceed "
                "NOTIFICATION_DELIVERY_BATCH_SIZE * NOTIFICATION_DELIVERY_TIMEOUT_SECONDS * 1000"
            )
        if self.SFTP_TRANSFER_CHUNK_BYTES <= 0:
            raise ValueError("SFTP_TRANSFER_CHUNK_BYTES must be positive")
        if self.SFTP_MAX_TRANSFER_BYTES <= 0:
            raise ValueError("SFTP_MAX_TRANSFER_BYTES must be positive")
        if self.RATE_LIMIT_LOGIN_PER_MINUTE <= 0:
            raise ValueError("RATE_LIMIT_LOGIN_PER_MINUTE must be positive")
        if self.RATE_LIMIT_LOGIN_IP_PER_MINUTE <= 0:
            raise ValueError("RATE_LIMIT_LOGIN_IP_PER_MINUTE must be positive")
        if self.AUTOMATION_JOB_AUDIT_KEY_RETENTION_SECONDS <= 0:
            raise ValueError("AUTOMATION_JOB_AUDIT_KEY_RETENTION_SECONDS must be positive")
        if self.AUTOMATION_JOB_AUDIT_KEY_CLEANUP_INTERVAL_SECONDS <= 0:
            raise ValueError("AUTOMATION_JOB_AUDIT_KEY_CLEANUP_INTERVAL_SECONDS must be positive")
        if self.AUTOMATION_JOB_AUDIT_KEY_CLEANUP_BATCH_SIZE < 1:
            raise ValueError("AUTOMATION_JOB_AUDIT_KEY_CLEANUP_BATCH_SIZE must be >= 1")
        if self.RETENTION_CLEANUP_INTERVAL_SECONDS <= 0:
            raise ValueError("RETENTION_CLEANUP_INTERVAL_SECONDS must be positive")
        if self.RETENTION_CLEANUP_BATCH_SIZE < 1:
            raise ValueError("RETENTION_CLEANUP_BATCH_SIZE must be >= 1")
        if self.CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS < 0:
            raise ValueError("CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS must be >= 0")
        if self.GRAPHICAL_SESSION_LEASE_RETENTION_SECONDS < 0:
            raise ValueError("GRAPHICAL_SESSION_LEASE_RETENTION_SECONDS must be >= 0")
        if self.AUTOMATION_JOB_RUN_RETENTION_SECONDS < 0:
            raise ValueError("AUTOMATION_JOB_RUN_RETENTION_SECONDS must be >= 0")
        if self.WORKER_METRICS_PORT < 0 or self.WORKER_METRICS_PORT > 65535:
            raise ValueError("WORKER_METRICS_PORT must be 0 (disabled) or 1..65535")
        if not self.WORKER_METRICS_HOST.strip():
            raise ValueError("WORKER_METRICS_HOST must not be empty")
        from app.services.client_address import parse_trusted_proxy_cidrs

        parse_trusted_proxy_cidrs(self.TRUSTED_PROXY_CIDRS)
        if self.KMS_PROVIDER == "local":
            primary = self.VAULT_LOCAL_KMS_MASTER_KEY.strip()
            if self.APP_ENV == "production" and not primary:
                raise ValueError("VAULT_LOCAL_KMS_MASTER_KEY is required in production")
            keys = self.VAULT_LOCAL_KMS_PREVIOUS_KEYS.strip()
            for key in ([primary] if primary else []) + (keys.split(",") if keys else []):
                try:
                    decoded = base64.b64decode(key.strip(), altchars=b"-_", validate=True)
                except ValueError:
                    raise ValueError("KMS_MASTER_KEY_INVALID") from None
                if len(decoded) != 32:
                    raise ValueError("KMS_MASTER_KEY_MUST_BE_32_BYTES")
                if (self.APP_ENV == "production" and key == primary
                        and decoded == hashlib.sha256(self.SECRET_KEY.encode()).digest()):
                    raise ValueError("VAULT_LOCAL_KMS_MASTER_KEY must be independent of SECRET_KEY")
        return self


settings = Settings()
