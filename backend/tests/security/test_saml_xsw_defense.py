"""S1. Exercise the local verifier with ephemeral signatures and inert structural markers."""

import base64
from datetime import UTC, datetime

import pytest
from lxml import etree
from signxml import XMLSigner
from signxml.algorithms import DigestAlgorithm, SignatureMethod

from app.services.saml_auth import (
    _VERIFY_CONFIG,
    SAML_ASSERTION,
    SAML_PROTOCOL,
    parse_verified_assertion,
)
from tests.test_saml_auth import ISSUER, _material, _signed_response

ACS = "https://sp.test/acs"
NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
DS = "{http://www.w3.org/2000/09/xmldsig#}"
SAML = f"{{{SAML_ASSERTION}}}"
PROTOCOL = f"{{{SAML_PROTOCOL}}}"


@pytest.fixture(scope="module")
def material():
    return _material()


def signed(material, **options):
    cert, key = material
    encoded = _signed_response(
        key_pem=key, cert_pem=cert, request_id="_request", username="jgtqa",
        recipient=ACS, now=NOW, **options,
    )
    return etree.fromstring(base64.b64decode(encoded))


def verify(root, cert, **options):
    return parse_verified_assertion(
        xml_bytes=etree.tostring(root, **options), certificate_pem=cert,
        expected_issuer=ISSUER, expected_request_id="_request", audience="janusgate",
        recipient=ACS, now=NOW,
    )


@pytest.mark.parametrize("case", [f"S1-X{i}" for i in range(1, 9)])
def test_reject_ambiguous_assertion_location(material, case):
    root = signed(material)
    if case in ("S1-X1", "S1-X2"):
        cert, key = material
        root = XMLSigner(signature_algorithm="rsa-sha256", digest_algorithm="sha256").sign(
            root, key=key, cert=cert.encode(), reference_uri="#_response1", id_attribute="ID",
        )
    assert verify(root, material[0]).username == "jgtqa"
    assertion = root.find(SAML + "Assertion")
    marker = etree.Element(SAML + "Assertion")
    if case == "S1-X1":
        outer = etree.Element(PROTOCOL + "Response")
        etree.SubElement(outer, DS + "Object").append(root)
        root = outer
    elif case == "S1-X2":
        root.insert(0, marker)
    elif case == "S1-X3":
        assertion.addprevious(marker)
    elif case == "S1-X4":
        root.append(marker)
        marker.append(assertion)
    elif case == "S1-X5":
        etree.SubElement(assertion, SAML + "Advice").append(marker)
    elif case == "S1-X6":
        etree.SubElement(assertion.find(DS + "Signature"), DS + "Object").append(marker)
    elif case == "S1-X7":
        etree.SubElement(root, PROTOCOL + "Extensions").append(marker)
    else:
        etree.SubElement(root, DS + "Object").append(assertion)
    with pytest.raises(ValueError, match="^SAML_RESPONSE_INVALID$"):
        verify(root, material[0])


@pytest.mark.parametrize("case", ["S1-S0", "S1-C1", "S1-K3-signature", "S1-K3-digest", "S1-E0-reference"])
def test_invalid_signature_rejected(material, case):
    root = signed(material)
    assertion = root.find(SAML + "Assertion")
    if case == "S1-S0":
        assertion.remove(assertion.find(DS + "Signature"))
    elif case == "S1-C1":
        assertion.find(f"{SAML}Subject/{SAML}NameID").text = "changed"
    elif case == "S1-E0-reference":
        root.find(".//" + DS + "Reference").set("URI", "https://invalid.test/")
    else:
        method, algorithm = (("SignatureMethod", "rsa-sha1") if case.endswith("signature")
                             else ("DigestMethod", "sha1"))
        root.find(".//" + DS + method).set("Algorithm", DS[1:-1] + algorithm)
    with pytest.raises(ValueError, match="^SAML_SIGNATURE_INVALID$"):
        verify(root, material[0])


def test_s1_c0_nameid_must_be_plain_text(material):
    root = signed(material)
    name = root.find(".//" + SAML + "NameID")
    name.text = "jg"
    comment = etree.Comment("test")
    comment.tail = "tqa"
    name.append(comment)
    with pytest.raises(ValueError, match="^SAML_NAME_ID_INVALID$"):
        verify(root, material[0])


def test_s1_e0_forbid_doctype(material):
    with pytest.raises(ValueError, match="^SAML_RESPONSE_INVALID$"):
        verify(signed(material), material[0], doctype="<!DOCTYPE Response>")


def test_s1_k2_certificate_mismatch(material):
    with pytest.raises(ValueError, match="^SAML_SIGNATURE_INVALID$"):
        verify(signed(material), _material()[0])


def test_s1_k3_verification_policy_excludes_weak_methods():
    # Changing a signed method also invalidates the signature, so check the policy independently.
    assert _VERIFY_CONFIG.signature_methods == {SignatureMethod.RSA_SHA256, SignatureMethod.ECDSA_SHA256}
    assert _VERIFY_CONFIG.digest_algorithms == {DigestAlgorithm.SHA256}


@pytest.mark.parametrize(("case", "error"), [
    ("S1-K4-outer", "ISSUER_INVALID"), ("S1-K4-signed", "ISSUER_INVALID"),
    ("S1-K5", "RECIPIENT_INVALID"), ("S1-K5-missing", "RECIPIENT_INVALID"),
    ("S1-K6", "AUDIENCE_INVALID"), ("S1-K9-outer", "RESPONSE_MISMATCH"),
    ("S1-K9-signed", "RESPONSE_MISMATCH"), ("S1-K10", "RECIPIENT_INVALID"),
    ("S1-K11", "STATUS_FAILED"),
])
def test_response_and_signed_assertion_constraints(material, case, error):
    invalid = {"S1-K4-signed": "issuer", "S1-K6": "audience", "S1-K9-signed": "request", "S1-K10": "recipient"}
    root = signed(material, invalid=invalid.get(case, ""))
    if case == "S1-K4-outer":
        root.find(SAML + "Issuer").text = "other"
    elif case == "S1-K5":
        root.set("Destination", ACS + "/other")
    elif case == "S1-K5-missing":
        del root.attrib["Destination"]
    elif case == "S1-K9-outer":
        root.set("InResponseTo", "_other")
    elif case == "S1-K11":
        root.find(".//" + PROTOCOL + "StatusCode").set("Value", "denied")
    with pytest.raises(ValueError, match=f"^SAML_{error}$"):
        verify(root, material[0])


@pytest.mark.parametrize(("field", "seconds", "accepted"), [
    ("start_seconds", 60, True), ("start_seconds", 61, False),
    ("end_seconds", -59, True), ("end_seconds", -60, False),
    ("confirmation_seconds", -59, True), ("confirmation_seconds", -60, False),
])
def test_s1_k7_k8_skew_inclusive_start_exclusive_end(material, field, seconds, accepted):
    root = signed(material, **{field: seconds})
    if accepted:
        assert verify(root, material[0]).ttl_seconds == (1 if seconds < 0 else 360)
    else:
        with pytest.raises(ValueError, match="^SAML_ASSERTION_EXPIRED$"):
            verify(root, material[0])
