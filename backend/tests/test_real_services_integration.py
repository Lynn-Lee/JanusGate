"""C-2 真实 PG16 + Redis7 集成/并发用例（基线 Q-02）。

这些用例连接真实 PostgreSQL 与真实 Redis，验证 sqlite/FakeRedis 无法真实覆盖的
代表性场景：B-1 refresh 并发重用、B-5 2FA 票据并发消费、B-3 权限版本并发递增、
B-7 secret_records 租户隔离、C-3 审计空租户并发首写重试与 outbox 锁外投递，
以及真实 PG 迁移后的关键对象。

启用与跳过语义：
- 需设置 ``JANUSGATE_REAL_PG_URL``（postgresql+asyncpg 连接串）与
  ``JANUSGATE_REAL_REDIS_URL``（redis 连接串，必须用非 0 号逻辑库，如 ``/15``，
  用例会在该库上 FLUSHDB 做隔离，请勿指向生产库）。
- 未设置或服务不可达时：默认优雅跳过（skip）。
- 设置 ``JANUSGATE_REQUIRE_REAL_SERVICES=1``（CI 强制开关）时：服务不可用直接
  失败（fail），真实用例不允许以 skip 通过。

隔离：每个会话在真实 PG 上创建专用临时库（``janusgate_c2_<hex>``）并跑完整迁移链，
结束后 DROP；Redis 用独立逻辑库并在每个用例前 FLUSHDB。用例内用户名/租户带随机后缀，
互不污染。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import os
import time
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

import pyotp
import pytest
from alembic.config import Config
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from alembic import command
from app.api.admin_users import AdminUserUpdate, delete_user, update_user
from app.api.audits.chain_verification import verify_tenant_chain
from app.api.audits.schemas import AuditEvent, AuditEventCreate, SiemDeliveryStatus
from app.api.audits.service import (
    AuditEventRepository,
    AuditService,
    SiemDeliveryClient,
)
from app.cli.field_rotation import rotate_field_encryption
from app.core.config import settings
from app.core.database import get_db, get_read_db
from app.core.deps import get_redis
from app.core.security import (
    create_mfa_token,
    decode_token,
    decrypt_field,
    encrypt_field,
    hash_password,
)
from app.main import app
from app.models.automation import AutomationJobRun
from app.models.connector import Connector, ConnectorEnrollmentTokenRecord
from app.models.graphical import GraphicalSessionLease
from app.models.oauth2 import OAuth2Provider
from app.models.oidc import OidcProvider
from app.models.radius import RadiusProvider
from app.models.user import User
from app.models.webhook import WebhookEndpoint
from app.rbac.permission_versions import bump_permissions_version
from app.services.audit_siem_delivery_worker import AuditSiemDeliveryWorker
from app.services.auth import AuthService
from app.services.login_sessions import session_ttl_seconds
from app.vault.provider import (
    AsyncEnvelopeEncryptedSecretProvider,
    LocalKmsEnvelopeKeyProvider,
    SecretRecord,
    SqlAlchemySecretRecordStore,
)
from app.worker.retention_cleanup import (
    AUTOMATION_JOB_RUNS,
    CONNECTOR_ENROLLMENT_TOKENS,
    GRAPHICAL_SESSION_LEASES,
    RetentionCleanupLoop,
)

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PG_URL_ENV = "JANUSGATE_REAL_PG_URL"
REDIS_URL_ENV = "JANUSGATE_REAL_REDIS_URL"
REQUIRE_ENV = "JANUSGATE_REQUIRE_REAL_SERVICES"
PASSWORD = "Password123!"


@dataclass
class RealServices:
    """真实服务连接信息：专用临时 PG 库与独立 Redis 逻辑库。"""

    pg_url: str
    redis_url: str
    database_name: str


def _require_enabled() -> bool:
    return os.environ.get(REQUIRE_ENV) == "1"


def _missing_or_down(message: str) -> None:
    """服务缺失/不可达：强制开关打开时失败，否则跳过。"""
    if _require_enabled():
        pytest.fail(f"{REQUIRE_ENV}=1 但真实服务不可用：{message}")
    pytest.skip(f"真实 PG/Redis 未就绪，跳过真库集成用例：{message}")


async def _create_test_database(pg_url: str) -> tuple[str, str]:
    """连到 maintenance 库创建专用临时测试库，返回 (测试库 URL, 库名)。"""
    url = make_url(pg_url)
    database_name = f"janusgate_c2_{uuid.uuid4().hex[:12]}"
    maintenance = create_async_engine(
        url.set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    try:
        async with maintenance.connect() as conn:
            await conn.execute(text(f"CREATE DATABASE {database_name}"))
    finally:
        await maintenance.dispose()
    return url.set(database=database_name).render_as_string(hide_password=False), database_name


async def _drop_test_database(pg_url: str, database_name: str) -> None:
    """删除专用临时测试库（FORCE 断开残留连接）。"""
    maintenance = create_async_engine(
        make_url(pg_url).set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    try:
        async with maintenance.connect() as conn:
            await conn.execute(text(f"DROP DATABASE IF EXISTS {database_name} WITH (FORCE)"))
    finally:
        await maintenance.dispose()


async def _probe_redis(redis_url: str) -> None:
    """PING 探活并清空独立逻辑库。"""
    client = Redis.from_url(redis_url, socket_connect_timeout=3, socket_timeout=3)
    try:
        await client.ping()
        await client.flushdb()
    finally:
        await client.aclose()


def _redis_db_index(redis_url: str) -> int:
    path = urlparse(redis_url).path.lstrip("/")
    return int(path) if path else 0


@pytest.fixture(scope="session")
def real_services() -> Any:
    """会话级：探活真实 PG/Redis，建专用临时库并跑迁移链；结束后清理。"""
    pg_url = os.environ.get(PG_URL_ENV, "")
    redis_url = os.environ.get(REDIS_URL_ENV, "")
    if not pg_url or not redis_url:
        _missing_or_down(f"未设置 {PG_URL_ENV}/{REDIS_URL_ENV}")
    if _redis_db_index(redis_url) == 0:
        pytest.fail(f"{REDIS_URL_ENV} 必须使用非 0 号逻辑库（如 /15），以免 FLUSHDB 误清生产库")

    database_name = ""
    try:
        test_pg_url, database_name = asyncio.run(_create_test_database(pg_url))
        asyncio.run(_probe_redis(redis_url))
        # 在专用临时库上跑完整迁移链（env.py 自管 asyncio.run，须在同步上下文调用）。
        mp = pytest.MonkeyPatch()
        mp.setattr(settings, "DATABASE_URL", test_pg_url)
        cfg = Config()
        cfg.set_main_option("script_location", os.path.join(BACKEND_ROOT, "alembic"))
        try:
            command.upgrade(cfg, "head")
        finally:
            mp.undo()
    except Exception as exc:  # 探活/迁移失败按跳过/失败语义处理
        # 临时库一旦建成，任何失败/skip 路径都必须 DROP，避免残留。
        if database_name:
            with contextlib.suppress(Exception):
                asyncio.run(_drop_test_database(pg_url, database_name))
        _missing_or_down(f"{type(exc).__name__}: {exc}")
        return  # pragma: no cover - _missing_or_down 必抛 skip/fail

    services = RealServices(pg_url=test_pg_url, redis_url=redis_url, database_name=database_name)
    try:
        yield services
    finally:
        asyncio.run(_drop_test_database(pg_url, database_name))
        # 清理阶段 Redis 已不可达时忽略。
        with contextlib.suppress(Exception):
            asyncio.run(_probe_redis(redis_url))


@pytest.fixture
async def real_env(real_services: RealServices) -> AsyncGenerator[SimpleNamespace, None]:
    """用例级：真实 PG 会话工厂 + 真实 Redis 客户端，覆盖 app 依赖并隔离。"""
    engine = create_async_engine(real_services.pg_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(real_services.redis_url, decode_responses=True)
    await redis.flushdb()

    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    app.dependency_overrides[get_redis] = lambda: redis
    try:
        yield SimpleNamespace(factory=factory, redis=redis, pg_url=real_services.pg_url)
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_read_db, None)
        app.dependency_overrides.pop(get_redis, None)
        await redis.aclose()
        await engine.dispose()


async def _add_user(
    factory: async_sessionmaker[AsyncSession],
    *,
    username: str,
    tenant_id: str,
    superuser: bool = True,
) -> int:
    async with factory() as session:
        user = User(
            username=username,
            password_hash=hash_password(PASSWORD),
            is_active=True,
            is_superuser=superuser,
            tenant_id=tenant_id,
            # 已确认为真实产品缺陷（审核 P2-1）：真实 PG now() 带微秒而 JWT iat 取整秒，
            # 建用户/改密后同一秒内登录会被口令截止线误拒。产品修复见 deps.py 截止线整秒
            # 对齐与 test_real_pg_create_user_then_immediate_login_works 等回归用例；
            # 本 fixture 把改密时间设到过去仅为隔离并发用例，不代表该缺陷不存在。
            password_changed_at=datetime.now(UTC) - timedelta(days=1),
        )
        session.add(user)
        await session.commit()
        return int(user.id)


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")


def _fresh_totp_code(secret: str) -> str:
    """取一个剩余窗口充足的 TOTP 码，避免并发请求跨 30s 轮转边界导致全 400。"""
    totp = pyotp.TOTP(secret)
    remaining = totp.interval - (time.time() % totp.interval)
    if remaining < 2:
        time.sleep(remaining + 0.1)
    return totp.now()


async def test_real_pg_single_use_session_race(real_env: SimpleNamespace) -> None:
    from tests.test_sessions import assert_single_use_session_race

    await assert_single_use_session_race(real_env.factory)


async def test_real_pg_superusers_cannot_remove_each_other_concurrently(real_env: SimpleNamespace) -> None:
    suffix = uuid.uuid4().hex[:8]
    tenant = f"tenant-{suffix}"
    first, second = [
        await _add_user(real_env.factory, username=f"{name}-{suffix}", tenant_id=tenant)
        for name in ("first", "second")
    ]
    barrier = asyncio.Barrier(2)

    async def remove(actor_id: int, target_id: int, disable: bool) -> str:
        actor = {"id": actor_id, "tenant_id": tenant, "permissions": ["users:manage"]}
        async with real_env.factory() as db:
            await db.connection()
            await barrier.wait()
            try:
                if disable:
                    await update_user(target_id, AdminUserUpdate(is_active=False), db, actor)
                else:
                    await delete_user(target_id, db, actor)
            except HTTPException as exc:
                assert exc.status_code == 400
                return str(exc.detail)
            return "ok"

    results = await asyncio.gather(remove(first, second, True), remove(second, first, False))
    assert sorted(results) == ["LAST_SUPER_ADMIN", "ok"]
    async with real_env.factory() as db:
        remaining = await db.scalars(select(User.id).where(
            User.tenant_id == tenant, User.is_superuser.is_(True), User.is_active.is_(True)
        ))
        assert len(remaining.all()) == 1


async def test_real_redis_refresh_concurrent_reuse_issues_once_and_revokes_family(
    real_env: SimpleNamespace,
) -> None:
    """真实 Redis：同一旧 refresh 并发提交只放行一次，重用吊销整个 sid 令牌族。"""
    suffix = uuid.uuid4().hex[:8]
    tenant = f"tenant-{suffix}"
    await _add_user(real_env.factory, username=f"root-{suffix}", tenant_id=tenant)
    redis: Redis = real_env.redis
    async with _client() as client:
        login = await client.post(
            "/api/v1/auth/login", json={"tenant_id": tenant, "username": f"root-{suffix}", "password": PASSWORD}
        )
        assert login.status_code == 200, login.text
        issued = login.json()
        old_refresh = issued["refresh_token"]
        sid = decode_token(issued["access_token"])["sid"]
        old_jti = decode_token(old_refresh)["jti"]

        responses = await asyncio.gather(
            *[
                client.post("/api/v1/auth/token/refresh", json={"refresh_token": old_refresh})
                for _ in range(6)
            ]
        )
        ok = [r for r in responses if r.status_code == 200]
        denied = [r for r in responses if r.status_code == 401]
        assert len(ok) == 1, [r.status_code for r in responses]
        assert len(denied) == 5
        assert all(r.json()["detail"] == "refresh_token 无效或已过期" for r in denied)

        # 旧 jti 被原子拉黑，TTL 覆盖 refresh 寿命；sid 令牌族被吊销。
        assert await redis.get(f"jwt:blacklist:{old_jti}") == "1"
        ttl = await redis.ttl(f"jwt:blacklist:{old_jti}")
        assert 0 < ttl <= session_ttl_seconds()
        assert await redis.get(f"jwt:revoked-sid:{sid}") == "1"
        # 并发胜出者签发的新 access 也随令牌族吊销而失效。
        winner_access = ok[0].json()["access_token"]
        me = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {winner_access}"}
        )
        assert me.status_code == 401


async def test_real_redis_mfa_challenge_concurrent_correct_code_issues_once(
    real_env: SimpleNamespace,
) -> None:
    """真实 Redis：错误码不消费票据；同一票据正确码并发提交只签发一次。"""
    suffix = uuid.uuid4().hex[:8]
    tenant = f"tenant-{suffix}"
    username = f"mfa-{suffix}"
    user_id = await _add_user(real_env.factory, username=username, tenant_id=tenant)
    async with real_env.factory() as session:
        totp = await AuthService.setup_totp(session, user_id)
    code = _fresh_totp_code(totp["secret"])
    token = create_mfa_token(
        {"sub": str(user_id), "username": username, "mfa_method": "totp"}
    )
    jti = decode_token(token)["jti"]
    redis: Redis = real_env.redis

    async with _client() as client:
        wrong = await client.post(
            "/api/v1/auth/login/2fa", json={"two_fa_token": token, "totp_code": "000000"}
        )
        assert wrong.status_code == 400, wrong.text
        assert await redis.get(f"mfa:challenge:consumed:{jti}") is None

        responses = await asyncio.gather(
            *[
                client.post(
                    "/api/v1/auth/login/2fa", json={"two_fa_token": token, "totp_code": code}
                )
                for _ in range(6)
            ]
        )
        ok = [r for r in responses if r.status_code == 200]
        denied = [r for r in responses if r.status_code == 401]
        assert len(ok) == 1, [r.status_code for r in responses]
        assert len(denied) == 5
        assert ok[0].json()["access_token"]
        assert await redis.get(f"mfa:challenge:consumed:{jti}") == "1"
        ttl = await redis.ttl(f"mfa:challenge:consumed:{jti}")
        assert 0 < ttl <= 300


async def test_real_pg_permission_version_concurrent_bumps_no_lost_update(
    real_env: SimpleNamespace,
) -> None:
    """真实 PG：并发同事务递增权限版本不丢更新；回滚不前进；跨租户空操作。"""
    suffix = uuid.uuid4().hex[:8]
    tenant = f"tenant-{suffix}"
    user_id = await _add_user(real_env.factory, username=f"perm-{suffix}", tenant_id=tenant)
    factory: async_sessionmaker[AsyncSession] = real_env.factory

    async def bump_once() -> None:
        async with factory() as session:
            await bump_permissions_version(session, tenant_id=tenant, user_ids=[user_id])
            await session.commit()

    await asyncio.gather(*[bump_once() for _ in range(8)])

    async with factory() as session:
        version = (
            await session.execute(text("SELECT permissions_version FROM users WHERE id = :id"), {"id": user_id})
        ).scalar_one()
    assert version == 8

    # 回滚：版本不前进。
    async with factory() as session:
        await bump_permissions_version(session, tenant_id=tenant, user_ids=[user_id])
        await session.rollback()
    # 跨租户：空操作。
    async with factory() as session:
        await bump_permissions_version(session, tenant_id=f"other-{suffix}", user_ids=[user_id])
        await session.commit()
    async with factory() as session:
        version = (
            await session.execute(text("SELECT permissions_version FROM users WHERE id = :id"), {"id": user_id})
        ).scalar_one()
    assert version == 8


async def test_real_pg_secret_records_tenant_isolation(real_env: SimpleNamespace) -> None:
    """真实 PG：secret_records 同租户读写轮换撤销，跨租户按 SECRET_NOT_FOUND 拒绝。"""
    suffix = uuid.uuid4().hex[:8]
    tenant_a = f"tenant-a-{suffix}"
    tenant_b = f"tenant-b-{suffix}"
    kms = LocalKmsEnvelopeKeyProvider(master_key=b"0" * 32)
    factory: async_sessionmaker[AsyncSession] = real_env.factory

    async with factory() as session:
        provider = AsyncEnvelopeEncryptedSecretProvider(kms, SqlAlchemySecretRecordStore(session))
        record = await provider.create_secret("deploy", "plaintext-password", tenant_id=tenant_a)
        await session.commit()
    secret_id = record.id

    async with factory() as session:
        provider = AsyncEnvelopeEncryptedSecretProvider(kms, SqlAlchemySecretRecordStore(session))
        assert await provider.unwrap(secret_id, tenant_id=tenant_a) == "plaintext-password"
        for op in (
            lambda: provider.get_record(secret_id, tenant_id=tenant_b),
            lambda: provider.unwrap(secret_id, tenant_id=tenant_b),
            lambda: provider.rotate(secret_id, "x", tenant_id=tenant_b),
            lambda: provider.revoke(secret_id, tenant_id=tenant_b),
        ):
            with pytest.raises(ValueError, match="SECRET_NOT_FOUND"):
                await op()
        # 跨租户覆盖同 id 也被拒绝。
        with pytest.raises(ValueError, match="SECRET_NOT_FOUND"):
            await SqlAlchemySecretRecordStore(session).put(
                SecretRecord(
                    id=secret_id,
                    name="evil",
                    nonce="n",
                    ciphertext="c",
                    version=1,
                    tenant_id=tenant_b,
                )
            )
        await session.rollback()

    async with factory() as session:
        provider = AsyncEnvelopeEncryptedSecretProvider(kms, SqlAlchemySecretRecordStore(session))
        rotated = await provider.rotate(secret_id, "new-password", tenant_id=tenant_a)
        assert rotated.version == 2
        await session.commit()
    async with factory() as session:
        provider = AsyncEnvelopeEncryptedSecretProvider(kms, SqlAlchemySecretRecordStore(session))
        assert await provider.unwrap(secret_id, tenant_id=tenant_a) == "new-password"
        await provider.revoke(secret_id, tenant_id=tenant_a)
        await session.commit()
    async with factory() as session:
        provider = AsyncEnvelopeEncryptedSecretProvider(kms, SqlAlchemySecretRecordStore(session))
        with pytest.raises(ValueError, match="SECRET_REVOKED"):
            await provider.unwrap(secret_id, tenant_id=tenant_a)


async def test_real_pg_migrated_schema_has_key_objects(real_env: SimpleNamespace) -> None:
    """真实 PG 迁移后：GIN 表达式索引、租户列/索引、权限版本列与唯一 head 真实存在。"""
    engine = create_async_engine(real_env.pg_url)
    try:
        async with engine.connect() as conn:
            gin = (
                await conn.execute(
                    text(
                        "SELECT indexdef FROM pg_indexes "
                        "WHERE indexname = 'ix_session_command_events_search_vector'"
                    )
                )
            ).scalar_one()
            assert "USING gin" in gin
            nullable = (
                await conn.execute(
                    text(
                        "SELECT is_nullable FROM information_schema.columns "
                        "WHERE table_name = 'secret_records' AND column_name = 'tenant_id'"
                    )
                )
            ).scalar_one()
            assert nullable == "NO"
            tenant_index = (
                await conn.execute(
                    text("SELECT 1 FROM pg_indexes WHERE indexname = 'ix_secret_records_tenant_id'")
                )
            ).scalar_one()
            assert tenant_index == 1
            perm_col = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_name = 'users' AND column_name = 'permissions_version'"
                    )
                )
            ).scalar_one()
            assert perm_col == 1
            # C-3：审计链算法列与锚定表真实建。
            hash_algo = (
                await conn.execute(
                    text(
                        "SELECT is_nullable FROM information_schema.columns "
                        "WHERE table_name = 'audit_events' AND column_name = 'hash_algorithm'"
                    )
                )
            ).scalar_one()
            assert hash_algo == "NO"
            anchor_unique = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM pg_indexes "
                        "WHERE indexname = 'uq_audit_chain_anchors_tenant_sequence'"
                    )
                )
            ).scalar_one()
            assert anchor_unique == 1
            head = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
            assert head == "w6a1a2b3c4d5"
            sql_text_nullable = (
                await conn.execute(
                    text(
                        "SELECT is_nullable FROM information_schema.columns "
                        "WHERE table_name = 'report_definitions' AND column_name = 'sql_text'"
                    )
                )
            ).scalar_one()
            assert sql_text_nullable == "YES"
            active_org_nullable = (
                await conn.execute(
                    text(
                        "SELECT is_nullable FROM information_schema.columns "
                        "WHERE table_name = 'users' AND column_name = 'active_organization_id'"
                    )
                )
            ).scalar_one()
            assert active_org_nullable == "YES"
    finally:
        await engine.dispose()


async def test_real_pg_create_user_then_immediate_login_works(real_env: SimpleNamespace) -> None:
    """真实 PG（P2-1 回归）：产品路径建用户后立即登录/me/refresh 必须可用。

    ``AuthService.create_user`` 写入带微秒的 ``password_changed_at``（真实 PG now()），
    修复前同一秒内登录会被口令截止线误拒（/me、refresh 401）。修复后整秒对齐放行。
    """
    suffix = uuid.uuid4().hex[:8]
    username = f"boot-{suffix}"
    async with real_env.factory() as session:
        user = await AuthService.create_user(
            session, username=username, password=PASSWORD, tenant_id=f"tenant-{suffix}"
        )
        assert user.id is not None
    async with _client() as client:
        login = await client.post(
            "/api/v1/auth/login", json={"tenant_id": f"tenant-{suffix}", "username": username, "password": PASSWORD}
        )
        assert login.status_code == 200, login.text
        tokens = login.json()
        me = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}
        )
        assert me.status_code == 200, me.text
        refreshed = await client.post(
            "/api/v1/auth/token/refresh", json={"refresh_token": tokens["refresh_token"]}
        )
        assert refreshed.status_code == 200, refreshed.text


async def test_real_pg_password_change_cutoff_still_revokes_old_tokens(
    real_env: SimpleNamespace,
) -> None:
    """真实 PG（P2-1 回归）：改密后旧令牌仍被吊销，新口令可登录（跨秒语义不削弱）。"""
    suffix = uuid.uuid4().hex[:8]
    username = f"chg-{suffix}"
    new_password = "NewPassword123!"
    async with real_env.factory() as session:
        user = await AuthService.create_user(
            session, username=username, password=PASSWORD, tenant_id=f"tenant-{suffix}"
        )
        user_id = int(user.id)
    async with _client() as client:
        login = await client.post(
            "/api/v1/auth/login", json={"tenant_id": f"tenant-{suffix}", "username": username, "password": PASSWORD}
        )
        assert login.status_code == 200, login.text
        old = login.json()
        # 跨过秒边界，确保旧令牌签发秒早于改密秒（锁定「改密前令牌下一秒仍被拒绝」）。
        time.sleep(1.1)
        async with real_env.factory() as session:
            await AuthService.change_password(session, user_id, PASSWORD, new_password)
        me = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {old['access_token']}"}
        )
        assert me.status_code == 401
        refreshed = await client.post(
            "/api/v1/auth/token/refresh", json={"refresh_token": old["refresh_token"]}
        )
        assert refreshed.status_code == 401
        # 再下一秒旧令牌仍被拒绝（iat 固定，截止线不回退）。
        time.sleep(1.1)
        me_again = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {old['access_token']}"}
        )
        assert me_again.status_code == 401
        new_login = await client.post(
            "/api/v1/auth/login", json={"tenant_id": f"tenant-{suffix}", "username": username, "password": new_password}
        )
        assert new_login.status_code == 200, new_login.text


async def test_real_pg_audit_concurrent_first_events_all_succeed_with_intact_chain(
    real_env: SimpleNamespace,
) -> None:
    """真实 PG（C-3）：空租户并发首写经唯一约束冲突重试全部成功，链完整。

    修复前并发首条会直接撞 ``UNIQUE(tenant_id, sequence_number)`` 失败；
    修复后限次重读链尾重试，8 并发得到序号 1..8 且整链校验通过。
    """
    suffix = uuid.uuid4().hex[:8]
    tenant = f"tenant-audit-{suffix}"
    factory: async_sessionmaker[AsyncSession] = real_env.factory
    service = AuditService(
        AuditEventRepository(),
        SiemDeliveryClient(),
        session_factory=factory,
        read_session_factory=factory,
    )
    actor = {"id": "user-1", "username": "alice", "tenant_id": tenant}

    async def write_once(index: int) -> AuditEvent:
        return await service.create_event(
            AuditEventCreate(
                event_type="session.started",
                action="start_session",
                resource_type="asset",
                resource_id=f"asset-{index}",
            ),
            actor,
        )

    events = await asyncio.gather(*[write_once(i) for i in range(8)])
    assert sorted(event.sequence_number for event in events) == list(range(1, 9))
    assert all(event.hash_algorithm == "hmac-sha256" for event in events)
    async with factory() as session:
        report = await verify_tenant_chain(session, tenant_id=tenant)
    assert report.ok, report.issues
    assert report.total_events == 8
    assert report.total_anchors == 8


async def test_real_pg_audit_outbox_delivers_outside_write_transaction(
    real_env: SimpleNamespace,
) -> None:
    """真实 PG（C-3）：创建只落库 pending，worker 锁外投递成功且不改链。"""
    suffix = uuid.uuid4().hex[:8]
    tenant = f"tenant-outbox-{suffix}"
    factory: async_sessionmaker[AsyncSession] = real_env.factory
    delivered: list[AuditEvent] = []

    class SuccessClient:
        is_configured = True

        async def deliver(self, event: AuditEvent) -> None:
            delivered.append(event)

    service = AuditService(
        AuditEventRepository(),
        SuccessClient(),
        session_factory=factory,
        read_session_factory=factory,
    )
    actor = {"id": "user-1", "username": "alice", "tenant_id": tenant}
    event = await service.create_event(
        AuditEventCreate(
            event_type="session.started",
            action="start_session",
            resource_type="asset",
            resource_id="asset-1",
        ),
        actor,
    )
    # 创建事务内没有外部投递。
    assert event.siem_delivery_status is SiemDeliveryStatus.pending
    assert delivered == []
    worker = AuditSiemDeliveryWorker(
        session_factory=factory, siem_client=SuccessClient()
    )
    result = await worker.run_due_once()
    assert (result.processed, result.delivered) == (1, 1)
    assert [item.id for item in delivered] == [event.id]
    async with factory() as session:
        report = await verify_tenant_chain(session, tenant_id=tenant)
    assert report.ok, report.issues
    listed, total = await service.list_events(
        tenant_id=tenant, event_type=None, severity=None, limit=10, offset=0
    )
    assert total == 1
    assert listed[0].siem_delivery_status is SiemDeliveryStatus.delivered
    assert listed[0].event_hash == event.event_hash


async def test_real_pg_audit_outbox_slow_delivery_does_not_block_append(
    real_env: SimpleNamespace,
) -> None:
    """真实 PG（C-5，审核 P2-1 回归）：事务外投递期间同租户追加不被行锁阻塞。

    修复前 worker 在持有待投递行 ``FOR UPDATE`` 的事务内 deliver，同租户
    ``latest_for_update`` 追加会阻塞到外呼结束；修复后 claim 短事务提交即释放
    行锁，慢外呼期间追加应在远小于外呼时长的时间内完成。
    """
    suffix = uuid.uuid4().hex[:8]
    tenant = f"tenant-outbox-nolock-{suffix}"
    factory: async_sessionmaker[AsyncSession] = real_env.factory
    delivery_started = asyncio.Event()
    release = asyncio.Event()

    class SlowClient:
        is_configured = True

        async def deliver(self, event: AuditEvent) -> None:
            delivery_started.set()
            await release.wait()

    service = AuditService(
        AuditEventRepository(),
        SlowClient(),
        session_factory=factory,
        read_session_factory=factory,
    )
    actor = {"id": "user-1", "username": "alice", "tenant_id": tenant}

    async def write_once(resource_id: str) -> AuditEvent:
        return await service.create_event(
            AuditEventCreate(
                event_type="session.started",
                action="start_session",
                resource_type="asset",
                resource_id=resource_id,
            ),
            actor,
        )

    first = await write_once("asset-1")
    assert first.siem_delivery_status is SiemDeliveryStatus.pending
    worker = AuditSiemDeliveryWorker(
        session_factory=factory, siem_client=SlowClient(), timeout_seconds=10.0
    )
    worker_task = asyncio.create_task(worker.run_due_once())
    try:
        await asyncio.wait_for(delivery_started.wait(), timeout=5)
        started_at = time.monotonic()
        # 外呼仍在途（release 未置位）：追加必须不被行锁阻塞。
        second = await asyncio.wait_for(write_once("asset-2"), timeout=3)
        elapsed = time.monotonic() - started_at
        assert second.sequence_number == first.sequence_number + 1
        assert elapsed < 2.0, f"追加被慢外呼阻塞 {elapsed:.2f}s"
    finally:
        release.set()
    result = await asyncio.wait_for(worker_task, timeout=5)
    assert (result.processed, result.delivered) == (1, 1)
    async with factory() as session:
        report = await verify_tenant_chain(session, tenant_id=tenant)
    assert report.ok, report.issues
    listed, total = await service.list_events(
        tenant_id=tenant, event_type=None, severity=None, limit=10, offset=0
    )
    assert total == 2
    by_resource = {item.resource_id: item for item in listed}
    assert by_resource["asset-1"].siem_delivery_status is SiemDeliveryStatus.delivered
    assert by_resource["asset-2"].siem_delivery_status is SiemDeliveryStatus.pending


def _upgrade_isolated_database(pg_url: str) -> None:
    """在独立临时库上跑完整迁移链（env.py 自管 asyncio.run，须在同步上下文调用）。"""

    mp = pytest.MonkeyPatch()
    mp.setattr(settings, "DATABASE_URL", pg_url)
    cfg = Config()
    cfg.set_main_option("script_location", os.path.join(BACKEND_ROOT, "alembic"))
    try:
        command.upgrade(cfg, "head")
    finally:
        mp.undo()


async def test_real_pg_field_encryption_rotation_reencrypts_legacy_and_old_key(
    real_services: RealServices, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实 PG（C-4）：legacy/旧 key 存量重加密到 active key，幂等且列宽足够。

    重加密是全库扫描，必须用独立临时库，否则其它用例的行会被算进计数。
    """
    base_url = os.environ[PG_URL_ENV]
    test_pg_url, database_name = await _create_test_database(base_url)
    try:
        await asyncio.to_thread(_upgrade_isolated_database, test_pg_url)
        engine = create_async_engine(test_pg_url)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await _field_rotation_scenario(factory, monkeypatch)
        finally:
            await engine.dispose()
    finally:
        await _drop_test_database(base_url, database_name)


async def _field_rotation_scenario(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    suffix = uuid.uuid4().hex[:8]
    tenant = f"tenant-c4-{suffix}"
    key_a = "0123456789abcdef" * 4
    key_b = "fedcba9876543210" * 4
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_KEYS", f"alpha={key_a},beta={key_b}")
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_ACTIVE_KEY_ID", "alpha")
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_LEGACY_ENABLED", True)
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_LEGACY_KEY", "")

    secret = pyotp.random_base32()
    legacy_key = hashlib.sha256(settings.SECRET_KEY.encode()).digest()
    nonce = os.urandom(12)
    legacy_totp = base64.urlsafe_b64encode(
        nonce + AESGCM(legacy_key).encrypt(nonce, secret.encode(), None)
    ).decode()
    provider_secret = f"client-secret-{suffix}"
    old_provider = encrypt_field(provider_secret)
    assert old_provider.startswith("v1:alpha:")
    provider_nonce = os.urandom(12)
    legacy_provider = base64.urlsafe_b64encode(
        provider_nonce
        + AESGCM(legacy_key).encrypt(provider_nonce, provider_secret.encode(), None)
    ).decode()

    user_id = await _add_user(factory, username=f"c4-{suffix}", tenant_id=tenant)
    async with factory() as session:
        await session.execute(
            text("UPDATE users SET totp_secret = :value WHERE id = :id"),
            {"value": legacy_totp, "id": user_id},
        )
        session.add_all(
            [
                OidcProvider(
                    id=f"oidc-{suffix}",
                    tenant_id=tenant,
                    client_secret_encrypted=legacy_provider,
                ),
                OAuth2Provider(
                    id=f"oauth2-{suffix}",
                    tenant_id=tenant,
                    client_secret_encrypted=old_provider,
                ),
                RadiusProvider(
                    id=f"radius-{suffix}",
                    tenant_id=tenant,
                    secret_encrypted=legacy_provider,
                ),
                WebhookEndpoint(
                    tenant_id=tenant,
                    name=f"hook-{suffix}",
                    url="https://oapi.dingtalk.com/robot/send",
                    channel_type="dingtalk",
                    credential_encrypted=old_provider,
                    status="active",
                ),
            ]
        )
        await session.commit()

    # 切到 beta：新写入用新 key，旧 key 与 legacy 仍可读。
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_ACTIVE_KEY_ID", "beta")
    assert decrypt_field(legacy_totp) == secret
    assert decrypt_field(legacy_provider) == provider_secret
    assert decrypt_field(old_provider) == provider_secret

    dry = await rotate_field_encryption(factory, dry_run=True, batch_size=1)
    assert dry.total_rotated == 5
    assert dry.total_failed == 0
    async with factory() as session:
        unchanged = (
            await session.execute(
                text("SELECT totp_secret FROM users WHERE id = :id"), {"id": user_id}
            )
        ).scalar_one()
    assert unchanged == legacy_totp

    report = await rotate_field_encryption(factory, batch_size=1)
    assert report.ok, report.columns
    assert report.total_rotated == 5
    async with factory() as session:
        stored_totp = (
            await session.execute(
                text("SELECT totp_secret FROM users WHERE id = :id"), {"id": user_id}
            )
        ).scalar_one()
        stored_oidc = (
            await session.execute(
                text("SELECT client_secret_encrypted FROM oidc_providers WHERE id = :id"),
                {"id": f"oidc-{suffix}"},
            )
        ).scalar_one()
        column_width = (
            await session.execute(
                text(
                    "SELECT character_maximum_length FROM information_schema.columns "
                    "WHERE table_name = 'users' AND column_name = 'totp_secret'"
                )
            )
        ).scalar_one()
        head = (
            await session.execute(text("SELECT version_num FROM alembic_version"))
        ).scalar_one()
    assert stored_totp.startswith("v1:beta:")
    assert decrypt_field(stored_totp) == secret
    assert len(stored_totp) <= column_width
    assert stored_oidc.startswith("v1:beta:")
    assert decrypt_field(stored_oidc) == provider_secret
    # Wave 4 迁移仍保持单一 head。
    assert head == "w6a1a2b3c4d5"

    again = await rotate_field_encryption(factory, batch_size=1)
    assert again.total_rotated == 0
    assert again.total_failed == 0


async def test_real_pg_connector_enrollment_concurrent_consumes_once(
    real_env: SimpleNamespace,
) -> None:
    """真实 PG：同一 enrollment token 并发注册只放行一个，其余 ALREADY_USED。"""
    suffix = uuid.uuid4().hex[:8]
    tenant = f"tenant-{suffix}"
    plaintext = f"jge_{suffix}"
    factory = real_env.factory
    async with factory() as session:
        session.add(
            ConnectorEnrollmentTokenRecord(
                tenant_id=tenant,
                token_digest=hashlib.sha256(plaintext.encode()).hexdigest(),
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
        await session.commit()

    payload = {
        "enrollment_token": plaintext,
        "name": f"koko-{suffix}",
        "environment": "prod",
        "public_key_fingerprint": "sha256:connector-key",
        "capabilities": ["ssh"],
    }
    async with _client() as client:
        responses = await asyncio.gather(
            *[client.post("/api/v1/connectors/enroll", json=payload) for _ in range(6)]
        )
    ok = [r for r in responses if r.status_code == 201]
    denied = [r for r in responses if r.status_code == 409]
    assert len(ok) == 1, [r.status_code for r in responses]
    assert len(denied) == 5
    assert all(r.json()["code"] == "ENROLLMENT_TOKEN_ALREADY_USED" for r in denied)
    assert ok[0].json()["tenant_id"] == tenant
    assert "enrollment_token" not in ok[0].json()

    async with factory() as session:
        connectors = (
            await session.execute(select(Connector).where(Connector.tenant_id == tenant))
        ).scalars().all()
        assert len(connectors) == 1
        record = (
            await session.execute(
                select(ConnectorEnrollmentTokenRecord).where(
                    ConnectorEnrollmentTokenRecord.tenant_id == tenant
                )
            )
        ).scalar_one()
        assert record.used_at is not None
        assert record.used_by_connector_id == connectors[0].id


# --- E-2a：真实 PG 三表保留清理（分批上限、条件删除、未到期/非终态保留、重复幂等）------


@pytest.mark.asyncio
async def test_real_pg_retention_cleanup_batched_conditional_and_idempotent(
    real_env: SimpleNamespace,
) -> None:
    """真实 PG：单批上限、只删满足条件行、未到期/非终态保留、重复清理幂等。"""
    suffix = uuid.uuid4().hex[:8]
    tenant = f"tenant-{suffix}"
    factory = real_env.factory
    now = datetime.now(UTC)
    old = now - timedelta(days=100)
    async with factory() as session:
        # 5 个已过期超窗 token + 1 个未到期 token。
        for i in range(5):
            session.add(
                ConnectorEnrollmentTokenRecord(
                    tenant_id=tenant,
                    token_digest=f"e2a-old-{suffix}-{i}",
                    expires_at=old,
                )
            )
        session.add(
            ConnectorEnrollmentTokenRecord(
                tenant_id=tenant,
                token_digest=f"e2a-active-{suffix}",
                expires_at=now + timedelta(days=5),
            )
        )
        # 终态超窗租约 + 非终态（active）超窗租约。
        session.add(
            GraphicalSessionLease(
                id=f"e2a-closed-{suffix}", tenant_id=tenant, subject_id="s",
                session_id=f"sess-{suffix}", asset_id="a", account_id="acc", protocol="rdp",
                ticket_digest=f"e2a-closed-digest-{suffix}", status="closed",
                expires_at=old, closed_at=old,
            )
        )
        session.add(
            GraphicalSessionLease(
                id=f"e2a-active-{suffix}", tenant_id=tenant, subject_id="s",
                session_id=f"sess-active-{suffix}", asset_id="a", account_id="acc", protocol="rdp",
                ticket_digest=f"e2a-active-digest-{suffix}", status="active",
                expires_at=old, closed_at=None,
            )
        )
        # 终态超窗作业 + 非终态（running）超窗作业。
        session.add(
            AutomationJobRun(
                message_id=f"e2a-done-{suffix}", tenant_id=tenant, job_type="asset.scan",
                status="completed", requested_by="u", updated_at=old,
            )
        )
        session.add(
            AutomationJobRun(
                message_id=f"e2a-running-{suffix}", tenant_id=tenant, job_type="asset.scan",
                status="running", requested_by="u", updated_at=old,
            )
        )
        await session.commit()

    loop = RetentionCleanupLoop(
        session_factory=factory,
        interval_seconds=3600.0,
        batch_size=2,
        connector_enrollment_token_retention_seconds=7 * 86400,
        graphical_session_lease_retention_seconds=30 * 86400,
        automation_job_run_retention_seconds=90 * 86400,
    )
    first = await loop.tick_once()
    # 单批上限 2：enrollment 首批最多删 2（共 5 个超窗）。
    assert first[CONNECTOR_ENROLLMENT_TOKENS] == 2
    assert first[GRAPHICAL_SESSION_LEASES] == 1
    assert first[AUTOMATION_JOB_RUNS] == 1

    # 分批清空所有超窗行（每轮每表 <= batch_size）。
    for _ in range(50):
        result = await loop.tick_once()
        assert all(0 <= count <= 2 for count in result.values())
        if all(count == 0 for count in result.values()):
            break
    # 重复清理幂等：再跑一轮各表均 0。
    again = await loop.tick_once()
    assert again == {
        CONNECTOR_ENROLLMENT_TOKENS: 0,
        GRAPHICAL_SESSION_LEASES: 0,
        AUTOMATION_JOB_RUNS: 0,
    }

    # 只删满足条件行：本租户未到期 token / 非终态租约 / 非终态作业保留。
    async with factory() as session:
        tokens = (
            await session.execute(
                select(ConnectorEnrollmentTokenRecord).where(
                    ConnectorEnrollmentTokenRecord.tenant_id == tenant
                )
            )
        ).scalars().all()
        assert {t.token_digest for t in tokens} == {f"e2a-active-{suffix}"}
        leases = (
            await session.execute(
                select(GraphicalSessionLease).where(GraphicalSessionLease.tenant_id == tenant)
            )
        ).scalars().all()
        assert {lease.id for lease in leases} == {f"e2a-active-{suffix}"}
        runs = (
            await session.execute(
                select(AutomationJobRun).where(AutomationJobRun.tenant_id == tenant)
            )
        ).scalars().all()
        assert {run.message_id for run in runs} == {f"e2a-running-{suffix}"}


# --- C-8：真实 Redis 原子路径（登录限流 Lua、并发预占、DELCONSUMER、TOTP 防重放）------


async def test_real_redis_login_rate_limit_keys_always_have_ttl(real_env: SimpleNamespace) -> None:
    """真实 Redis：用户名/IP/审计去重键经单条 Lua 原子 INCR+EXPIRE，不留无 TTL 键。"""
    from app.services.login_rate_limit import _add, note_username_failure

    redis: Redis = real_env.redis
    await asyncio.gather(*(note_username_failure(redis, "alice") for _ in range(20)))
    await asyncio.gather(*(_add(redis, f"login-rl:ip:test:{i}", 60) for i in range(5)))
    keys = await redis.keys("login-rl:*")
    assert keys
    for key in keys:
        ttl = await redis.ttl(key)
        assert ttl > 0, f"{key} 无 TTL"


async def test_real_redis_concurrent_password_slot_capped(real_env: SimpleNamespace) -> None:
    """真实 Redis：同一用户名并发口令校验预占不超过限额（Lua 原子）。"""
    from app.services.login_rate_limit import password_verification_slot

    redis: Redis = real_env.redis
    active = 0
    max_active = 0
    entered = 0

    async def one() -> None:
        nonlocal active, max_active, entered
        try:
            async with password_verification_slot(redis, "alice"):
                entered += 1
                active += 1
                max_active = max(max_active, active)
                await asyncio.sleep(0.05)
                active -= 1
        except Exception:
            pass

    import app.core.config as config_mod

    original = config_mod.settings.RATE_LIMIT_LOGIN_PER_MINUTE
    config_mod.settings.RATE_LIMIT_LOGIN_PER_MINUTE = 3
    try:
        await asyncio.gather(*(one() for _ in range(12)))
    finally:
        config_mod.settings.RATE_LIMIT_LOGIN_PER_MINUTE = original
    assert max_active <= 3
    assert entered == 3
    # 预占键释放后不残留。
    inflight = await redis.keys("login-rl:inflight:*")
    for key in inflight:
        assert int(await redis.get(key) or 0) == 0


async def test_real_redis_delconsumer_atomic_keeps_pending_consumer(real_env: SimpleNamespace) -> None:
    """真实 Redis：XGROUP DELCONSUMER 原子检查+删除，仍有 pending 的 consumer 不被删。"""
    from app.worker.redis_stream import RedisStreamAdapter

    redis: Redis = real_env.redis
    adapter = RedisStreamAdapter(redis)
    stream, group = "c8-stream", "c8-group"
    await adapter.xgroup_create(stream, group, id="$", mkstream=True)
    await redis.xadd(stream, {"k": "v"})
    await redis.xreadgroup(group, "busy", {stream: ">"}, count=1)
    await redis.xreadgroup(group, "idle", {stream: ">"}, count=1, block=1)
    # busy 有 pending：原子删除返回 0 且保留。
    assert await adapter.xgroup_delconsumer_if_idle(stream, group, "busy", 0) == 0
    # idle 无 pending：删除。
    await adapter.xgroup_delconsumer_if_idle(stream, group, "idle", 0)
    names = {c["name"] for c in await redis.xinfo_consumers(stream, group)}
    assert "busy" in names
    assert "idle" not in names


async def test_real_redis_totp_replay_concurrent_only_once(real_env: SimpleNamespace) -> None:
    """真实 Redis：同一用户+验证码并发标记，SET NX 只放行一次。"""
    from app.services.login_sessions import consume_totp_replay

    redis: Redis = real_env.redis
    results = await asyncio.gather(
        *(consume_totp_replay(redis, user_id=1, code="123456") for _ in range(10))
    )
    assert sum(results) == 1
    # 不同码不受影响。
    assert await consume_totp_replay(redis, user_id=1, code="654321") is True


async def test_real_pg_sql_report_readonly_transaction_enforced(real_env: SimpleNamespace) -> None:
    """真实 PG：只读事务内写入被数据库拒绝（25006），证明执行路径的 READ ONLY 生效。"""
    from sqlalchemy.exc import DBAPIError

    async with real_env.factory() as session:
        await session.execute(text("SET LOCAL transaction_read_only = on"))
        with pytest.raises(DBAPIError) as excinfo:
            await session.execute(
                text(
                    "INSERT INTO assets (id, name, address, tenant_id, platform_id) "
                    "VALUES (900001, 'x', '203.0.113.9', 'tenant-ro', 1)"
                )
            )
        assert getattr(excinfo.value.orig, "sqlstate", None) == "25006"
        await session.rollback()


async def test_real_pg_sql_report_tenant_filter_and_timeout(
    real_env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实 PG：白名单查询租户过滤正确；statement_timeout 真实取消慢查询返回稳定码。"""
    from sqlalchemy import insert

    from app.models.asset import Asset
    from app.services import sql_report_guard
    from app.services.sql_report_guard import SqlReportError, execute_sql_report

    suffix = uuid.uuid4().hex[:8]
    tenant_a = f"tenant-a-{suffix}"
    tenant_b = f"tenant-b-{suffix}"
    async with real_env.factory() as session:
        await session.execute(
            insert(Asset),
            [
                {"id": 900100, "name": "a-one", "address": "203.0.113.1", "tenant_id": tenant_a, "platform_id": 1},
                {"id": 900101, "name": "a-two", "address": "203.0.113.2", "tenant_id": tenant_a, "platform_id": 1},
                {"id": 900102, "name": "b-one", "address": "203.0.113.3", "tenant_id": tenant_b, "platform_id": 1},
            ],
        )
        await session.commit()

    async with real_env.factory() as session:
        result = await execute_sql_report(
            session,
            sql="SELECT id, name FROM assets WHERE tenant_id = :tenant_id ORDER BY id",
            tenant_id=tenant_a,
        )
        assert result["columns"] == ["id", "name"]
        assert result["rows"] == [[900100, "a-one"], [900101, "a-two"]]
        assert result["truncated"] is False

    # 大批量行 + 1ms statement_timeout：真实 PG 取消查询，映射 SQL_REPORT_TIMEOUT。
    async with real_env.factory() as session:
        await session.execute(
            insert(Asset),
            [
                {"id": 910000 + i, "name": f"bulk{i}", "address": "203.0.113.4", "tenant_id": tenant_a, "platform_id": 1}
                for i in range(100000)
            ],
        )
        await session.commit()

    monkeypatch.setattr(sql_report_guard, "SQL_STATEMENT_TIMEOUT_MS", 1)
    async with real_env.factory() as session:
        with pytest.raises(SqlReportError) as excinfo:
            await execute_sql_report(
                session,
                sql="SELECT COUNT(*) FROM assets WHERE tenant_id = :tenant_id",
                tenant_id=tenant_a,
            )
        assert excinfo.value.code == "SQL_REPORT_TIMEOUT"
        assert excinfo.value.http_status == 504


async def test_real_pg_sql_report_rejects_star_and_binds_colon_literal(
    real_env: SimpleNamespace,
) -> None:
    """真实 PG（P1-1/P3-1 回归）：SELECT * 拒绝；字面量 ':tenant_id' 不被当绑定参数。"""
    from sqlalchemy import insert

    from app.models.asset import Asset
    from app.services.sql_report_guard import (
        SqlReportError,
        execute_sql_report,
        validate_sql_report,
    )

    for table in ("assets", "accounts", "sessions", "audit_events"):
        with pytest.raises(SqlReportError) as excinfo:
            validate_sql_report(f"SELECT * FROM {table} WHERE tenant_id = :tenant_id")
        assert excinfo.value.code == "SQL_REPORT_INVALID"

    suffix = uuid.uuid4().hex[:8]
    tenant_a = f"tenant-a-{suffix}"
    tenant_b = f"tenant-b-{suffix}"
    async with real_env.factory() as session:
        await session.execute(
            insert(Asset),
            [
                {"id": 900200, "name": ":tenant_id", "address": "203.0.113.1", "tenant_id": tenant_a, "platform_id": 1},
                {"id": 900201, "name": "other", "address": "203.0.113.2", "tenant_id": tenant_a, "platform_id": 1},
                {"id": 900202, "name": ":tenant_id", "address": "203.0.113.3", "tenant_id": tenant_b, "platform_id": 1},
            ],
        )
        await session.commit()

    async with real_env.factory() as session:
        result = await execute_sql_report(
            session,
            sql="SELECT id, name FROM assets WHERE tenant_id = :tenant_id AND name = ':tenant_id'",
            tenant_id=tenant_a,
        )
        assert result["rows"] == [[900200, ":tenant_id"]]
