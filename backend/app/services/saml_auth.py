"""#t76 SAML2 HTTP-Redirect / HTTP-POST。

IdP 必须是 HTTPS。断言必须用配置的证书做 RSA-SHA256 或 ECDSA-SHA256 验签。
错误信息不包含 SAMLResponse 或 NameID 以外的断言正文。
"""

from __future__ import annotations

import base64
import zlib
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode, urlparse

from cryptography import x509
from lxml import etree
from signxml.algorithms import DigestAlgorithm, SignatureMethod
from signxml.verifier import SignatureConfiguration, XMLVerifier

SAML_PROTOCOL = "urn:oasis:names:tc:SAML:2.0:protocol"
SAML_ASSERTION = "urn:oasis:names:tc:SAML:2.0:assertion"
SUCCESS = "urn:oasis:names:tc:SAML:2.0:status:Success"
_CLOCK_SKEW = timedelta(seconds=60)
_VERIFY_CONFIG = SignatureConfiguration(
    require_x509=True,
    signature_methods=frozenset({SignatureMethod.RSA_SHA256, SignatureMethod.ECDSA_SHA256}),
    digest_algorithms=frozenset({DigestAlgorithm.SHA256}),
)


def validate_sso_url(sso_url: str) -> str:
    cleaned = (sso_url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("SAML_SSO_MUST_BE_HTTPS")
    if parsed.query or parsed.fragment:
        raise ValueError("SAML_SSO_MUST_BE_HTTPS")
    return cleaned


def validate_idp_certificate(pem: str) -> str:
    text = (pem or "").strip()
    if "PRIVATE KEY" in text:
        raise ValueError("SAML_CERTIFICATE_INVALID")
    try:
        x509.load_pem_x509_certificate(text.encode())
    except ValueError as exc:
        raise ValueError("SAML_CERTIFICATE_INVALID") from exc
    return text


def build_redirect_url(*, sso_url: str, request_id: str, acs_url: str, issuer: str, relay_state: str) -> str:
    destination = validate_sso_url(sso_url)
    instant = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    xml = (
        f'<samlp:AuthnRequest xmlns:samlp="{SAML_PROTOCOL}" xmlns:saml="{SAML_ASSERTION}" '
        f'ID="{request_id}" Version="2.0" IssueInstant="{instant}" '
        f'Destination="{destination}" AssertionConsumerServiceURL="{acs_url}">'
        f"<saml:Issuer>{issuer}</saml:Issuer></samlp:AuthnRequest>"
    )
    compressor = zlib.compressobj(zlib.Z_DEFAULT_COMPRESSION, zlib.DEFLATED, -15)
    deflated = compressor.compress(xml.encode()) + compressor.flush()
    saml_request = base64.b64encode(deflated).decode()
    return f"{destination}?{urlencode({'SAMLRequest': saml_request, 'RelayState': relay_state})}"


def parse_verified_username(
    *,
    xml_bytes: bytes,
    certificate_pem: str,
    expected_request_id: str,
    audience: str,
    recipient: str,
    now: datetime | None = None,
) -> str:
    """验签后读取 NameID。未签名、证书不符、过期或受众不对都拒绝。"""

    if b"<!DOCTYPE" in xml_bytes.upper() or b"<!ENTITY" in xml_bytes.upper():
        raise ValueError("SAML_RESPONSE_INVALID")
    try:
        root = etree.fromstring(xml_bytes)
    except etree.XMLSyntaxError as exc:
        raise ValueError("SAML_RESPONSE_INVALID") from exc
    assertion = root.find(f".//{{{SAML_ASSERTION}}}Assertion")
    if assertion is None or assertion.find(".//{http://www.w3.org/2000/09/xmldsig#}Signature") is None:
        raise ValueError("SAML_SIGNATURE_INVALID")
    try:
        XMLVerifier().verify(
            assertion,
            x509_cert=certificate_pem,
            expect_config=_VERIFY_CONFIG,
            id_attribute="ID",
            uri_resolver=_reject_external_uri,
        )
    except Exception as exc:
        raise ValueError("SAML_SIGNATURE_INVALID") from exc
    status = root.find(f".//{{{SAML_PROTOCOL}}}StatusCode")
    if status is None or status.get("Value") != SUCCESS:
        raise ValueError("SAML_STATUS_FAILED")
    if root.get("InResponseTo") != expected_request_id:
        raise ValueError("SAML_RESPONSE_MISMATCH")
    current = now or datetime.now(UTC)
    _check_conditions(assertion, audience=audience, now=current)
    _check_recipient(assertion, recipient=recipient, now=current)
    name_id = assertion.find(f"{{{SAML_ASSERTION}}}NameID")
    username = (name_id.text or "").strip() if name_id is not None else ""
    if not username or any(char.isspace() for char in username):
        raise ValueError("SAML_NAME_ID_INVALID")
    return username


def _check_conditions(assertion: etree._Element, *, audience: str, now: datetime) -> None:
    conditions = assertion.find(f"{{{SAML_ASSERTION}}}Conditions")
    if conditions is None:
        raise ValueError("SAML_CONDITIONS_INVALID")
    not_before = _parse_time(conditions.get("NotBefore"))
    not_on_or_after = _parse_time(conditions.get("NotOnOrAfter"))
    if not_before is not None and now + _CLOCK_SKEW < not_before:
        raise ValueError("SAML_ASSERTION_EXPIRED")
    if not_on_or_after is None or now - _CLOCK_SKEW >= not_on_or_after:
        raise ValueError("SAML_ASSERTION_EXPIRED")
    audiences = [node.text or "" for node in conditions.findall(f".//{{{SAML_ASSERTION}}}Audience")]
    if audience not in audiences:
        raise ValueError("SAML_AUDIENCE_INVALID")


def _check_recipient(assertion: etree._Element, *, recipient: str, now: datetime) -> None:
    data = assertion.find(f".//{{{SAML_ASSERTION}}}SubjectConfirmationData")
    if data is None:
        raise ValueError("SAML_RECIPIENT_INVALID")
    if data.get("Recipient") != recipient:
        raise ValueError("SAML_RECIPIENT_INVALID")
    deadline = _parse_time(data.get("NotOnOrAfter"))
    if deadline is not None and now - _CLOCK_SKEW >= deadline:
        raise ValueError("SAML_ASSERTION_EXPIRED")


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _reject_external_uri(uri: str) -> None:
    del uri
    raise ValueError("SAML_EXTERNAL_REFERENCE")
