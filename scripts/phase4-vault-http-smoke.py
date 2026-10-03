#!/usr/bin/env python3
"""Phase 4 #t50：真实 Vault KV v2 HTTPS adapter smoke。"""

from __future__ import annotations

import asyncio
import os

import httpx

from app.vault.provider import VaultHttpSecretUnwrapper


async def main() -> None:
    endpoint = os.environ["VAULT_SMOKE_ENDPOINT"]
    ca_cert = os.environ["VAULT_SMOKE_CA_CERT"]
    token = os.environ["VAULT_SMOKE_TOKEN"]
    secret_id = os.environ.get("VAULT_SMOKE_SECRET_ID", "sec_smoke")
    expected = os.environ.get("VAULT_SMOKE_EXPECTED", "")

    async with httpx.AsyncClient(verify=ca_cert) as client:
        provider = VaultHttpSecretUnwrapper(
            address=endpoint,
            token=token,
            mount="secret",
            path_prefix="janusgate",
            http_client=client,
        )
        value = await provider.unwrap(secret_id)
    if value != expected:
        raise RuntimeError("Vault smoke returned an unexpected secret value")
    print("Vault KV v2 HTTPS smoke passed")


if __name__ == "__main__":
    asyncio.run(main())
