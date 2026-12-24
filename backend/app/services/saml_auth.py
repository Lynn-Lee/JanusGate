"""#t76 SAML2 HTTP-Redirect / HTTP-POST。

IdP 必须是 HTTPS。断言必须用配置的证书做 RSA-SHA256 或 ECDSA-SHA256 验签。
错误信息不包含 SAMLResponse 或 NameID 以外的断言正文。
"""

from __future__ import annotations

import base64
import math
import zlib
from dataclasses import dataclass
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
    location="./",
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


@dataclass(frozen=True)
class VerifiedAssertion:
    username: str
    assertion_id: str
    ttl_seconds: int


def parse_verified_assertion(
    *,
    xml_bytes: bytes,
    certificate_pem: str,
    expected_issuer: str,
    expected_request_id: str,
    audience: str,
    recipient: str,
    now: datetime | None = None,
) -> VerifiedAssertion:
    try:
        parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
        root = etree.fromstring(xml_bytes, parser)
    except etree.XMLSyntaxError as exc:
        raise ValueError("SAML_RESPONSE_INVALID") from exc
    if root.getroottree().docinfo.doctype or root.tag != f"{{{SAML_PROTOCOL}}}Response":
        raise ValueError("SAML_RESPONSE_INVALID")
    assertions = root.findall(".//{*}Assertion")
    names = root.findall(".//{*}NameID")
    if (
        len(assertions) != 1
        or assertions[0].getparent() is not root
        or assertions[0].tag != f"{{{SAML_ASSERTION}}}Assertion"
        or len(names) != 1
    ):
        raise ValueError("SAML_RESPONSE_INVALID")
    # Canonicalization can discard comments. Reject mixed content before that happens.
    if len(names[0]):
        raise ValueError("SAML_NAME_ID_INVALID")
    status = root.find(f"{{{SAML_PROTOCOL}}}Status/{{{SAML_PROTOCOL}}}StatusCode")
    if status is None or status.get("Value") != SUCCESS:
        raise ValueError("SAML_STATUS_FAILED")
    # 外层只用于拒绝不一致的信封，不能证明请求关联或身份。
    if not expected_request_id or root.get("InResponseTo") != expected_request_id:
        raise ValueError("SAML_RESPONSE_MISMATCH")
    if not recipient or root.get("Destination") != recipient:
        raise ValueError("SAML_RECIPIENT_INVALID")
    issuers = root.findall(f"{{{SAML_ASSERTION}}}Issuer")
    if issuers and (len(issuers) != 1 or _text(issuers[0]) != expected_issuer):
        raise ValueError("SAML_ISSUER_INVALID")
    try:
        result = XMLVerifier().verify(
            assertions[0],
            x509_cert=certificate_pem,
            expect_config=_VERIFY_CONFIG,
            id_attribute="ID",
            uri_resolver=_reject_external_uri,
        )
    except Exception as exc:
        raise ValueError("SAML_SIGNATURE_INVALID") from exc
    if isinstance(result, list) or result.signed_xml is None:
        raise ValueError("SAML_SIGNATURE_INVALID")
    assertion = result.signed_xml
    assertion_id = assertion.get("ID")
    if assertion.tag != f"{{{SAML_ASSERTION}}}Assertion" or not assertion_id or not assertion_id.strip():
        raise ValueError("SAML_SIGNATURE_INVALID")
    if not expected_issuer or _text(_one(assertion, "Issuer")) != expected_issuer:
        raise ValueError("SAML_ISSUER_INVALID")

    subject = _one(assertion, "Subject")
    name_id = _one(subject, "NameID")
    username = _text(name_id)
    if len(name_id) or not username or any(char.isspace() for char in username):
        raise ValueError("SAML_NAME_ID_INVALID")
    confirmation = _one(subject, "SubjectConfirmation")
    data = _one(confirmation, "SubjectConfirmationData")
    if (
        confirmation.get("Method") != "urn:oasis:names:tc:SAML:2.0:cm:bearer"
        or data.get("Recipient") != recipient
    ):
        raise ValueError("SAML_RECIPIENT_INVALID")
    if data.get("InResponseTo") != expected_request_id:
        raise ValueError("SAML_RESPONSE_MISMATCH")

    conditions = _one(assertion, "Conditions")
    restrictions = conditions.findall(f"{{{SAML_ASSERTION}}}AudienceRestriction")
    if not restrictions or any(
        not any(_text(node) == audience for node in group.findall(f"{{{SAML_ASSERTION}}}Audience"))
        for group in restrictions
    ):
        raise ValueError("SAML_AUDIENCE_INVALID")
    current = now or datetime.now(UTC)
    expires = min(_deadline(conditions, current), _deadline(data, current))
    # 去重记录覆盖整个接受窗口，包含时钟偏差和不足一秒的尾部。
    return VerifiedAssertion(username, assertion_id, math.ceil((expires - current).total_seconds()))


def _text(node: etree._Element) -> str:
    return "".join(node.itertext()).strip()


def _one(parent: etree._Element, name: str) -> etree._Element:
    nodes = parent.findall(f"{{{SAML_ASSERTION}}}{name}")
    if len(nodes) != 1:
        raise ValueError("SAML_RESPONSE_INVALID")
    return nodes[0]


def _deadline(element: etree._Element, now: datetime) -> datetime:
    end = _parse_time(element.get("NotOnOrAfter"))
    if "NotBefore" in element.attrib:
        start = _parse_time(element.get("NotBefore"))
        if start >= end or now + _CLOCK_SKEW < start:
            raise ValueError("SAML_ASSERTION_EXPIRED")
    if now - _CLOCK_SKEW >= end:
        raise ValueError("SAML_ASSERTION_EXPIRED")
    return end + _CLOCK_SKEW


def _parse_time(value: str | None) -> datetime:
    if not value or (parsed := datetime.fromisoformat(value)).tzinfo is None:
        raise ValueError("SAML_CONDITIONS_INVALID")
    return parsed.astimezone(UTC)


def _reject_external_uri(uri: str) -> None:
    del uri
    raise ValueError("SAML_EXTERNAL_REFERENCE")
