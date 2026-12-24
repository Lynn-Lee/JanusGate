"""Smoke test the imported realm through SP redirect, signed assertion and ACS exchange."""

import os
import ssl
import textwrap

import httpx
import pytest
from lxml import etree, html

from tests.security.test_saml_keycloak_acceptance import exchange
from tests.security.test_saml_keycloak_acceptance import sp as sp
from tests.test_saml_auth import session_factory as session_factory


@pytest.mark.real_targets
async def test_keycloak_signed_assertion_login(sp):
    issuer = os.getenv("JANUSGATE_REAL_IDP_URL", "https://localhost:8443") + "/realms/janusgate"
    endpoint = issuer + "/protocol/saml"
    ctx = ssl.create_default_context(cafile=os.environ["JANUSGATE_IDP_TLS_DIR"] + "/cert.pem")
    client, _ = sp
    async with httpx.AsyncClient(verify=ctx, trust_env=False, timeout=15) as idp:
        descriptor = (await idp.get(endpoint + "/descriptor")).raise_for_status()
        metadata = etree.fromstring(
            descriptor.content, parser=etree.XMLParser(resolve_entities=False)
        )
        key = metadata.find(
            ".//{*}KeyDescriptor[@use='signing']/{*}KeyInfo/{*}X509Data/{*}X509Certificate"
        )
        encoded = "\n".join(textwrap.wrap(key.text.strip(), 64))
        cert = f"-----BEGIN CERTIFICATE-----\n{encoded}\n-----END CERTIFICATE-----"
        settings = await client.put(
            "settings",
            json={
                "enabled": True,
                "display_name": "CI realm",
                "sso_url": endpoint,
                "certificate_pem": cert,
                "idp_entity_id": issuer,
            },
        )
        assert settings.status_code == 200
        start = await client.get("start", params={"tenant_id": "test"})
        login = (await idp.get(start.headers["location"])).raise_for_status()
        action = html.fromstring(login.content).get_element_by_id("kc-form-login").action
        assert action.startswith(issuer + "/login-actions/")
        response = (
            await idp.post(
                action,
                data={
                    "username": "jgtqa",
                    "password": os.environ["JANUSGATE_IDP_PASSWORD"],
                },
            )
        ).raise_for_status()
        form = html.fromstring(response.content).forms[0]
        assert form.action == "https://sp.test/api/v1/auth/saml/acs"
        callback = await client.post("acs", data=dict(form.form_values()))
        assert callback.status_code == 302
        result = await exchange(sp, callback.headers["location"])
        assert result.json()["access_token"]
