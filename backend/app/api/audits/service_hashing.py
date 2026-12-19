"""审计链哈希/锚定计算与校验辅助（E-4a 拆分，C-3 语义不变）。"""

import hashlib
import hmac
import json

from sqlalchemy.exc import IntegrityError

from app.api.audits.schemas import AuditEvent
from app.core.config import settings

# C-3：链哈希算法标识。新事件用带密钥 HMAC-SHA256；存量行按无密钥 SHA-256 校验。
HASH_ALGORITHM_HMAC_SHA256 = "hmac-sha256"
HASH_ALGORITHM_LEGACY_SHA256 = "sha256"


def _canonical_event_payload(event: AuditEvent) -> bytes:
    """链哈希的稳定字节串载荷。

    排除 ``event_hash`` 自身、全部 ``siem_delivery_*``/重试字段（B-6 锁定：投递
    状态变化不得破坏链）与 ``hash_algorithm``（算法标识不参与载荷，保证存量
    无密钥 SHA-256 行与新 HMAC 行的规范化载荷完全一致，legacy 链可原样校验）。
    """
    canonical = event.model_dump(
        mode="json",
        exclude={
            "event_hash",
            "hash_algorithm",
            "siem_delivery_status",
            "siem_delivery_error",
            "siem_delivery_attempts",
            "siem_next_retry_at",
        },
    )
    return json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")


def calculate_event_hash(event: AuditEvent, *, secret: str | None = None) -> str:
    """C-3：带密钥 HMAC-SHA256 计算新事件链哈希。

    密钥默认取 ``settings.AUDIT_CHAIN_HMAC_SECRET``（独立于 SECRET_KEY；生产
    缺省/弱值在 Settings 校验即拒绝，不静默降级为无密钥 SHA-256）。``secret``
    参数仅供校验/测试显式传入。失败（密钥为空）抛 ValueError，不回退 legacy。
    """
    key = settings.AUDIT_CHAIN_HMAC_SECRET if secret is None else secret
    if not key:
        raise ValueError("AUDIT_CHAIN_HMAC_SECRET must be set")
    return hmac.new(
        key.encode("utf-8"), _canonical_event_payload(event), hashlib.sha256
    ).hexdigest()


def calculate_legacy_event_hash(event: AuditEvent) -> str:
    """存量行（C-3 之前）的无密钥 SHA-256 链哈希，仅用于 legacy 校验/迁移比对。"""
    return hashlib.sha256(_canonical_event_payload(event)).hexdigest()


def verify_event_hash(event: AuditEvent, *, secret: str | None = None) -> bool:
    """按 ``event.hash_algorithm`` 分派重算并恒定时间比对；未知算法返回 False。"""
    if event.hash_algorithm == HASH_ALGORITHM_HMAC_SHA256:
        expected = calculate_event_hash(event, secret=secret)
    elif event.hash_algorithm == HASH_ALGORITHM_LEGACY_SHA256:
        expected = calculate_legacy_event_hash(event)
    else:
        return False
    return hmac.compare_digest(expected, event.event_hash)


def calculate_anchor_hash(
    *,
    tenant_id: str,
    sequence_number: int,
    event_hash: str,
    previous_anchor_hash: str | None,
    secret: str | None = None,
) -> str:
    """C-3：链头锚定哈希（HMAC-SHA256），把上一条锚定哈希纳入载荷使锚定自身成链。"""
    key = settings.AUDIT_CHAIN_HMAC_SECRET if secret is None else secret
    if not key:
        raise ValueError("AUDIT_CHAIN_HMAC_SECRET must be set")
    payload = json.dumps(
        {
            "tenant_id": tenant_id,
            "sequence_number": sequence_number,
            "event_hash": event_hash,
            "previous_anchor_hash": previous_anchor_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hmac.new(key.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def _is_chain_sequence_conflict(exc: IntegrityError) -> bool:
    """只认租户序号唯一约束冲突（事件或锚定），其它完整性错误不重试不吞掉。"""
    message = str(exc.orig)
    return (
        "uq_audit_events_tenant_sequence" in message
        or "uq_audit_chain_anchors_tenant_sequence" in message
        or ("audit_events.tenant_id" in message and "audit_events.sequence_number" in message)
        or (
            "audit_chain_anchors.tenant_id" in message
            and "audit_chain_anchors.sequence_number" in message
        )
    )
