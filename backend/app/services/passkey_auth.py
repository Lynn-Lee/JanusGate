"""#t76 通行密钥：ES256 断言校验。

挑战码一次性使用。错误信息不包含签名、公钥或 clientData。
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.serialization import load_der_public_key

_UP_FLAG = 0x01


@dataclass(frozen=True)
class PasskeyAssertion:
    credential_id: bytes
    sign_count: int


def b64url_decode(value: str) -> bytes:
    padded = value + "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode())
    except Exception as exc:
        raise ValueError("PASSKEY_PAYLOAD_INVALID") from exc


def b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def check_registration(
    *,
    client_data_json: bytes,
    authenticator_data: bytes,
    challenge: bytes,
    origin: str,
    rp_id: str,
) -> int:
    """登记时校验挑战、来源和用户在场。不校验 attestation。"""

    return _binding(
        client_data_json=client_data_json,
        authenticator_data=authenticator_data,
        challenge=challenge,
        origin=origin,
        rp_id=rp_id,
        expected_type="webauthn.create",
        previous_sign_count=0,
    )


def verify_assertion(
    *,
    public_key_spki: bytes,
    client_data_json: bytes,
    authenticator_data: bytes,
    signature: bytes,
    challenge: bytes,
    origin: str,
    rp_id: str,
    expected_type: str,
    previous_sign_count: int,
) -> PasskeyAssertion:
    """校验 clientData、rpIdHash、用户在场标志、签名计数和 ES256 签名。"""

    sign_count = _binding(
        client_data_json=client_data_json,
        authenticator_data=authenticator_data,
        challenge=challenge,
        origin=origin,
        rp_id=rp_id,
        expected_type=expected_type,
        previous_sign_count=previous_sign_count,
    )
    message = authenticator_data + hashlib.sha256(client_data_json).digest()
    try:
        public_key = load_der_public_key(public_key_spki)
        if not isinstance(public_key, ec.EllipticCurvePublicKey):
            raise ValueError("PASSKEY_KEY_UNSUPPORTED")
        public_key.verify(_to_der_signature(signature), message, ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError) as exc:
        if str(exc) == "PASSKEY_KEY_UNSUPPORTED":
            raise
        raise ValueError("PASSKEY_SIGNATURE_INVALID") from exc
    return PasskeyAssertion(credential_id=b"", sign_count=sign_count)


def _binding(
    *,
    client_data_json: bytes,
    authenticator_data: bytes,
    challenge: bytes,
    origin: str,
    rp_id: str,
    expected_type: str,
    previous_sign_count: int,
) -> int:
    if not origin or not rp_id:
        raise ValueError("PASSKEY_ORIGIN_UNCONFIGURED")
    try:
        client_data = json.loads(client_data_json.decode())
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("PASSKEY_PAYLOAD_INVALID") from exc
    if not isinstance(client_data, dict):
        raise ValueError("PASSKEY_PAYLOAD_INVALID")
    if client_data.get("type") != expected_type:
        raise ValueError("PASSKEY_TYPE_INVALID")
    if client_data.get("challenge") != b64url_encode(challenge):
        raise ValueError("PASSKEY_CHALLENGE_INVALID")
    if client_data.get("origin") != origin or client_data.get("crossOrigin") is True:
        raise ValueError("PASSKEY_ORIGIN_INVALID")
    if len(authenticator_data) < 37:
        raise ValueError("PASSKEY_AUTHENTICATOR_DATA_INVALID")
    if authenticator_data[:32] != hashlib.sha256(rp_id.encode()).digest():
        raise ValueError("PASSKEY_RP_ID_INVALID")
    if authenticator_data[32] & _UP_FLAG == 0:
        raise ValueError("PASSKEY_USER_PRESENCE_REQUIRED")
    sign_count = int.from_bytes(authenticator_data[33:37], "big")
    # 已保存非 0 计数时拒绝回退到 0（克隆/重置的 authenticator 不应把计数清零）。
    # 已保存 0 时仍接受 0（部分 authenticator 恒返回 0）。
    if previous_sign_count > 0 and sign_count == 0:
        raise ValueError("PASSKEY_SIGN_COUNT_REGRESSED")
    if sign_count != 0 and sign_count <= previous_sign_count:
        raise ValueError("PASSKEY_SIGN_COUNT_REGRESSED")
    return sign_count


def _to_der_signature(signature: bytes) -> bytes:
    if len(signature) == 64:
        r = int.from_bytes(signature[:32], "big")
        s = int.from_bytes(signature[32:], "big")
        return encode_dss_signature(r, s)
    return signature
