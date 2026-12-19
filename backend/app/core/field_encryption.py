"""字段加密密钥环与版本化密文（C-4，基线 S-05）。

密文格式 ``v1:<key_id>:<base64url(nonce||ciphertext)>``，AES-256-GCM AEAD、随机
12 字节 nonce。加密固定用 active key；解密按密文里的 key_id 在密钥环中选密钥。
密钥环独立于 ``SECRET_KEY``：生产缺失/弱值/与 SECRET_KEY 相同或同源都启动失败。

存量兼容：无前缀的 legacy 密文（``base64url(nonce||ct)``，密钥 ``sha256(SECRET_KEY)``）
只在 ``FIELD_ENCRYPTION_LEGACY_ENABLED`` 打开时可读，用于升级过渡期；新写入永不使用
legacy 密钥。存量重加密见 ``python -m app.cli rotate-field-encryption``。

失败时：``decrypt_field`` 抛 :class:`FieldDecryptionError`（消息只有稳定码），绝不
返回输入密文、也不返回明文；``encrypt_field`` 在密钥环不可用时抛
:class:`FieldEncryptionError`。异常消息与日志不含密钥材料、明文或原始密文。
空字符串/None 语义与既有实现一致：原样返回，不算解密错误。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

FIELD_CIPHERTEXT_VERSION = "v1"
FIELD_KEY_BYTES = 32
# legacy 是保留 key_id，密钥环里不允许出现，避免与无前缀存量密文混淆。
LEGACY_KEY_ID = "legacy"
NONCE_BYTES = 12
TAG_BYTES = 16

# 开发/测试未显式配置密钥环时使用的确定性值（公开常量，非生产密钥）。
DEVELOPMENT_FIELD_ENCRYPTION_KEY_ID = "dev"
DEVELOPMENT_FIELD_ENCRYPTION_KEY = (  # nosec B105 - 开发环境确定性常量，非生产凭据
    "5699041f9ff8742e022b7cec2fb3ebad84c7846852459f3b9782988aac9d0608"
)

# 稳定码：配置/密钥环不可用（启动 fail-fast）。
FIELD_ENCRYPTION_KEYRING_INVALID = "FIELD_ENCRYPTION_KEYRING_INVALID"
FIELD_ENCRYPTION_KEY_INVALID = "FIELD_ENCRYPTION_KEY_INVALID"
FIELD_ENCRYPTION_KEY_WEAK = "FIELD_ENCRYPTION_KEY_WEAK"
FIELD_ENCRYPTION_KEY_REUSES_SECRET_KEY = "FIELD_ENCRYPTION_KEY_REUSES_SECRET_KEY"  # nosec B105 - 稳定错误码常量，非口令
FIELD_ENCRYPTION_ACTIVE_KEY_UNKNOWN = "FIELD_ENCRYPTION_ACTIVE_KEY_UNKNOWN"
# 稳定码：解密失败（fail-closed，对外只暴露这些码或异常类名）。
FIELD_CIPHERTEXT_MALFORMED = "FIELD_CIPHERTEXT_MALFORMED"
FIELD_KEY_UNKNOWN = "FIELD_KEY_UNKNOWN"
FIELD_DECRYPTION_FAILED = "FIELD_DECRYPTION_FAILED"
FIELD_LEGACY_DECRYPTION_DISABLED = "FIELD_LEGACY_DECRYPTION_DISABLED"

_KEY_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
_HEX_KEY_RE = re.compile(r"[0-9a-fA-F]{64}")
# 32 字节随机密钥的不同字节数期望约 28；低于 8 视为可枚举的弱值。
_MIN_DISTINCT_KEY_BYTES = 8


class FieldEncryptionError(RuntimeError):
    """字段加密密钥环不可用或配置非法。

    ``code`` 是稳定码，``str(exc)`` 只含稳定码与配置项名，不含密钥材料。
    """

    def __init__(self, code: str, *, config_item: str = "") -> None:
        self.code = code
        self.config_item = config_item
        super().__init__(f"{code}: {config_item}" if config_item else code)


class FieldDecryptionError(FieldEncryptionError):
    """密文无法解密：格式错误、未知 key、AEAD 认证失败或 legacy 读取已禁用。

    调用方必须按失败处理（拒绝认证/拒绝投递），不得把密文当秘密继续使用。
    """


@dataclass(frozen=True)
class FieldKeyring:
    """解析后的密钥环。``legacy_key`` 为 None 表示禁止读取 legacy 密文。"""

    keys: dict[str, bytes]
    active_key_id: str
    legacy_key: bytes | None


def development_keyring_entry() -> str:
    """开发/测试确定性密钥环条目（``id=64位hex``）。不构成生产保护。"""

    return f"{DEVELOPMENT_FIELD_ENCRYPTION_KEY_ID}={DEVELOPMENT_FIELD_ENCRYPTION_KEY}"


def _decode_key_material(material: str, *, config_item: str) -> bytes:
    """把 64 位 hex 或 base64/base64url 的 32 字节密钥材料解码。

    失败时抛 :class:`FieldEncryptionError`，消息只含稳定码与配置项名。
    """

    text = material.strip()
    if _HEX_KEY_RE.fullmatch(text):
        return bytes.fromhex(text)
    padded = text + "=" * (-len(text) % 4)
    try:
        raw = base64.b64decode(padded, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise FieldEncryptionError(
            FIELD_ENCRYPTION_KEY_INVALID, config_item=config_item
        ) from exc
    if len(raw) != FIELD_KEY_BYTES:
        raise FieldEncryptionError(FIELD_ENCRYPTION_KEY_INVALID, config_item=config_item)
    return raw


def _reject_weak_or_reused(key: bytes, *, secret_key: str, config_item: str) -> None:
    """拒绝可枚举弱值与 SECRET_KEY 同源密钥（sha256(SECRET_KEY)）。失败抛异常。"""

    if len(set(key)) < _MIN_DISTINCT_KEY_BYTES:
        raise FieldEncryptionError(FIELD_ENCRYPTION_KEY_WEAK, config_item=config_item)
    if key == hashlib.sha256(secret_key.encode()).digest():
        raise FieldEncryptionError(
            FIELD_ENCRYPTION_KEY_REUSES_SECRET_KEY, config_item=config_item
        )


def parse_field_keyring(raw: str, *, secret_key: str) -> dict[str, bytes]:
    """解析 ``key_id=密钥材料`` 逗号分隔的密钥环。

    key_id 限 ``[A-Za-z0-9_-]{1,32}`` 且不得为保留字 ``legacy``；密钥材料必须是
    32 字节（64 位 hex 或 base64/base64url），不得为弱值、不得与 SECRET_KEY 相同
    或同源。任何一项不合法都抛 :class:`FieldEncryptionError`，不静默跳过。
    空串返回空字典，由调用方决定开发回退或生产 fail-fast。
    """

    keys: dict[str, bytes] = {}
    for entry in raw.split(","):
        item = entry.strip()
        if not item:
            continue
        key_id, separator, material = item.partition("=")
        key_id = key_id.strip()
        if (
            not separator
            or not _KEY_ID_RE.fullmatch(key_id)
            or key_id == LEGACY_KEY_ID
            or key_id in keys
        ):
            raise FieldEncryptionError(
                FIELD_ENCRYPTION_KEYRING_INVALID, config_item="FIELD_ENCRYPTION_KEYS"
            )
        if material.strip() == secret_key.strip():
            raise FieldEncryptionError(
                FIELD_ENCRYPTION_KEY_REUSES_SECRET_KEY, config_item="FIELD_ENCRYPTION_KEYS"
            )
        key = _decode_key_material(material, config_item="FIELD_ENCRYPTION_KEYS")
        _reject_weak_or_reused(key, secret_key=secret_key, config_item="FIELD_ENCRYPTION_KEYS")
        keys[key_id] = key
    return keys


def resolve_field_keyring(
    *,
    keys_raw: str,
    active_key_id: str,
    secret_key: str,
    production: bool,
    legacy_enabled: bool,
    legacy_key_raw: str,
) -> FieldKeyring:
    """按配置解析密钥环并校验 active key 与 legacy 过渡策略。

    生产环境密钥环为空即抛 :class:`FieldEncryptionError`（启动失败）；开发/测试
    为空时用公开确定性常量，绝不回退到 SECRET_KEY 派生或无密钥。多密钥时
    ``FIELD_ENCRYPTION_ACTIVE_KEY_ID`` 必填且必须命中密钥环。
    """

    keys = parse_field_keyring(keys_raw, secret_key=secret_key)
    if not keys:
        if production:
            raise FieldEncryptionError(
                FIELD_ENCRYPTION_KEYRING_INVALID, config_item="FIELD_ENCRYPTION_KEYS"
            )
        keys = {
            DEVELOPMENT_FIELD_ENCRYPTION_KEY_ID: _decode_key_material(
                DEVELOPMENT_FIELD_ENCRYPTION_KEY, config_item="FIELD_ENCRYPTION_KEYS"
            )
        }
    active = active_key_id.strip()
    if not active and len(keys) == 1:
        active = next(iter(keys))
    if active not in keys:
        raise FieldEncryptionError(
            FIELD_ENCRYPTION_ACTIVE_KEY_UNKNOWN, config_item="FIELD_ENCRYPTION_ACTIVE_KEY_ID"
        )
    legacy_key: bytes | None = None
    if legacy_enabled:
        if legacy_key_raw.strip():
            legacy_key = _decode_key_material(
                legacy_key_raw, config_item="FIELD_ENCRYPTION_LEGACY_KEY"
            )
        else:
            # 存量密文的既有派生方式，只用于过渡期读取，不用于新写入。
            legacy_key = hashlib.sha256(secret_key.encode()).digest()
    return FieldKeyring(keys=keys, active_key_id=active, legacy_key=legacy_key)


def current_keyring() -> FieldKeyring:
    """读取当前进程配置解析密钥环。配置非法时抛 :class:`FieldEncryptionError`。"""

    from app.core.config import settings

    return resolve_field_keyring(
        keys_raw=settings.FIELD_ENCRYPTION_KEYS,
        active_key_id=settings.FIELD_ENCRYPTION_ACTIVE_KEY_ID,
        secret_key=settings.SECRET_KEY,
        production=settings.APP_ENV == "production",
        legacy_enabled=settings.FIELD_ENCRYPTION_LEGACY_ENABLED,
        legacy_key_raw=settings.FIELD_ENCRYPTION_LEGACY_KEY,
    )


def _seal(key: bytes, plaintext: str) -> bytes:
    nonce = os.urandom(NONCE_BYTES)
    return nonce + AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)


def _open(key: bytes, raw: bytes) -> str:
    """AEAD 解封。长度不足、认证失败或不是 UTF-8 都抛 FieldDecryptionError。"""

    if len(raw) < NONCE_BYTES + TAG_BYTES:
        raise FieldDecryptionError(FIELD_CIPHERTEXT_MALFORMED)
    try:
        plaintext = AESGCM(key).decrypt(raw[:NONCE_BYTES], raw[NONCE_BYTES:], None)
    except InvalidTag as exc:
        raise FieldDecryptionError(FIELD_DECRYPTION_FAILED) from exc
    try:
        return plaintext.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FieldDecryptionError(FIELD_DECRYPTION_FAILED) from exc


def _decode_payload(payload: str) -> bytes:
    try:
        return base64.b64decode(payload, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise FieldDecryptionError(FIELD_CIPHERTEXT_MALFORMED) from exc


def encrypt_field(value: str) -> str:
    """用 active key 加密为 ``v1:<key_id>:<base64url(nonce||ct)>``。

    空字符串原样返回（与既有语义一致）。密钥环缺失/非法时抛
    :class:`FieldEncryptionError`，不降级到 SECRET_KEY 派生密钥。
    """

    if not value:
        return value
    keyring = current_keyring()
    payload = base64.urlsafe_b64encode(_seal(keyring.keys[keyring.active_key_id], value))
    return f"{FIELD_CIPHERTEXT_VERSION}:{keyring.active_key_id}:{payload.decode('ascii')}"


def decrypt_field(value: str) -> str:
    """按密文自带的 key_id 解密；legacy 无前缀密文用过渡期 legacy 密钥。

    空字符串原样返回。格式错误、未知 key、密钥不匹配、AEAD 认证失败或 legacy
    读取已禁用时抛 :class:`FieldDecryptionError`（消息只有稳定码），既不返回
    输入密文也不返回部分明文。
    """

    if not value:
        return value
    keyring = current_keyring()
    prefix = f"{FIELD_CIPHERTEXT_VERSION}:"
    if value.startswith(prefix):
        parts = value.split(":")
        if len(parts) != 3 or not _KEY_ID_RE.fullmatch(parts[1]):
            raise FieldDecryptionError(FIELD_CIPHERTEXT_MALFORMED)
        key = keyring.keys.get(parts[1])
        if key is None:
            raise FieldDecryptionError(FIELD_KEY_UNKNOWN)
        return _open(key, _decode_payload(parts[2]))
    if keyring.legacy_key is None:
        raise FieldDecryptionError(FIELD_LEGACY_DECRYPTION_DISABLED)
    return _open(keyring.legacy_key, _decode_payload(value))


def ciphertext_key_id(value: str) -> str | None:
    """返回 v1 密文的 key_id；legacy/损坏/空值返回 None。不校验 payload。"""

    if not value.startswith(f"{FIELD_CIPHERTEXT_VERSION}:"):
        return None
    parts = value.split(":")
    if len(parts) != 3 or not _KEY_ID_RE.fullmatch(parts[1]):
        return None
    return parts[1]


def needs_reencryption(value: str, *, active_key_id: str) -> bool:
    """判断存量值是否需要处理（legacy、旧 key，或同 key 但解不开的损坏密文）。

    空值不需要处理。同 key 的值做一次**只验不改**的 AEAD 校验：解得开才算已是
    当前密钥（返回 False），解不开返回 True，让重加密流程按失败计数并保留原值，
    不静默跳过（否则损坏的 active 密文会骗过「dry-run rotated=0 且 failed=0」）。
    返回 True 不代表一定能解密，失败由调用方计数。
    """

    if not value:
        return False
    if ciphertext_key_id(value) != active_key_id:
        return True
    try:
        decrypt_field(value)
    except FieldDecryptionError:
        return True
    return False


def reencrypt_field(value: str) -> str:
    """解密后用当前 active key 重新加密。空值原样返回。

    解密失败时抛 :class:`FieldDecryptionError`，原值不被改写（调用方负责事务）。
    """

    if not value:
        return value
    return encrypt_field(decrypt_field(value))