"""
安全模块：JWT 签发/验证、密码哈希。
字段加密（AES-256-GCM、版本化密文与密钥环）在 ``app.core.field_encryption``，
这里按既有导入路径显式再导出，禁止 ECB。
"""
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
import jwt

from app.core.config import parse_jwt_keyring, settings
from app.core.field_encryption import decrypt_field as decrypt_field
from app.core.field_encryption import encrypt_field as encrypt_field

# ── 密码策略 ──
PASSWORD_MIN_LENGTH = 8
BCRYPT_ROUNDS = 12


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode()


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


def password_policy_violations(password: str, min_length: int | None = None) -> list[str]:
    """复杂度策略。租户 overlay 只能把最小长度抬高，不能低于全局下限。"""

    required_length = PASSWORD_MIN_LENGTH if min_length is None else max(PASSWORD_MIN_LENGTH, min_length)
    violations: list[str] = []
    if len(password) < required_length:
        violations.append(f"密码长度不能少于 {required_length} 位")
    if not re.search(r"[A-Z]", password):
        violations.append("必须包含至少 1 个大写字母")
    if not re.search(r"[a-z]", password):
        violations.append("必须包含至少 1 个小写字母")
    if not re.search(r"\d", password):
        violations.append("必须包含至少 1 个数字")
    if not re.search(r"[^A-Za-z0-9]", password):
        violations.append("必须包含至少 1 个特殊字符")
    return violations


# ── JWT ──

def _sign(payload: dict[str, Any]) -> str:
    keyring = parse_jwt_keyring(settings.JWT_SIGNING_KEYS)
    if not keyring:
        return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    kid = settings.JWT_ACTIVE_KID
    return jwt.encode(
        payload, keyring[kid], algorithm=settings.JWT_ALGORITHM, headers={"kid": kid}
    )


def _verification_key(token: str) -> str:
    """按 ``kid`` 选验签密钥。未知或已移除的 kid 直接拒绝，不回退到其它密钥。"""

    header = jwt.get_unverified_header(token)
    if "kid" not in header:
        if settings.JWT_ACCEPT_LEGACY_TOKENS:
            return settings.SECRET_KEY
        raise jwt.InvalidTokenError("JWT_KID_REQUIRED")
    key = parse_jwt_keyring(settings.JWT_SIGNING_KEYS).get(str(header["kid"]))
    if key is None:
        raise jwt.InvalidTokenError("JWT_KID_UNKNOWN")
    return key


def create_access_token(data: dict[str, Any]) -> str:
    payload = data.copy()
    payload.update({
        "exp": datetime.now(UTC) + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES),
        "iat": datetime.now(UTC),
        "jti": uuid.uuid4().hex,
        "type": "access",
    })
    return _sign(payload)


def create_refresh_token(data: dict[str, Any]) -> str:
    payload = data.copy()
    payload.update({
        "exp": datetime.now(UTC) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
        "iat": datetime.now(UTC),
        "jti": uuid.uuid4().hex,
        "type": "refresh",
    })
    return _sign(payload)


def bind_login_session(data: dict[str, Any]) -> dict[str, Any]:
    """给同一次登录的访问令牌和 refresh 写上同一个会话 id。

    ``jti`` 仍是每枚令牌自己的 id。``sid`` 才标识这一次登录会话。
    已经带有非空 ``sid`` 时保持不变，刷新令牌可以沿用原会话。
    """

    payload = data.copy()
    sid = payload.get("sid")
    if not isinstance(sid, str) or not sid.strip():
        payload["sid"] = uuid.uuid4().hex
    else:
        payload["sid"] = sid.strip()
    return payload


def create_mfa_token(data: dict[str, Any]) -> str:
    payload = data.copy()
    payload.update({
        "exp": datetime.now(UTC) + timedelta(minutes=5),
        "iat": datetime.now(UTC),
        "jti": uuid.uuid4().hex,
        "type": "mfa",
        "requires_2fa": True,
    })
    return _sign(payload)


def decode_token(token: str) -> dict[str, Any]:
    return jwt.decode(token, _verification_key(token), algorithms=[settings.JWT_ALGORITHM])


def decode_token_allow_expired(token: str) -> dict[str, Any]:
    """校验签名与算法后解码，仅放宽过期（exp）检查。登出提取 sid 专用。

    签名无效、算法不符或令牌畸形时抛出 jwt 异常，调用方应返回 401。
    其它声明（如 iat 不在未来）仍按 PyJWT 默认校验。不得用于业务鉴权。
    """

    return jwt.decode(
        token,
        _verification_key(token),
        algorithms=[settings.JWT_ALGORITHM],
        options={"verify_exp": False},
    )


# ── AES-256-GCM 字段加密：实现见 app.core.field_encryption（C-4 密钥环/版本化密文）──
