#!/usr/bin/env python3
"""探测 #t50/#t54 AWS KMS 现场配置；无 CMK 权限时打印 blocker（不泄露密钥）。"""

from __future__ import annotations

import os
import sys


def _redact(value: str) -> str:
    value = value.strip()
    if not value:
        return "(unset)"
    if len(value) <= 8:
        return "***"
    return value[:4] + "…" + value[-4:]


def main() -> int:
    provider = os.getenv("KMS_PROVIDER", "local")
    signer = os.getenv("COMPLIANCE_REPORT_SIGNER_PROVIDER", "local-hmac")
    key_id = os.getenv("KMS_KEY_ID", "")
    region = os.getenv("KMS_AWS_REGION", "")
    mac_key = os.getenv("COMPLIANCE_REPORT_AWS_KMS_KEY_ID", "") or key_id
    mac_region = os.getenv("COMPLIANCE_REPORT_AWS_KMS_REGION", "") or region
    vault_http = os.getenv("VAULT_PROVIDER", "local")
    worm = os.getenv("COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER", "memory")

    print("JanusGate #t50/#t54 field smoke (redacted)")
    print(f"  KMS_PROVIDER={provider}")
    print(f"  KMS_KEY_ID={_redact(key_id)}")
    print(f"  KMS_AWS_REGION={region or '(unset)'}")
    print(f"  COMPLIANCE_REPORT_SIGNER_PROVIDER={signer}")
    print(f"  COMPLIANCE_REPORT_AWS_KMS_KEY_ID={_redact(mac_key)}")
    print(f"  COMPLIANCE_REPORT_AWS_KMS_REGION={mac_region or '(unset)'}")
    print(f"  VAULT_PROVIDER={vault_http}")
    print(f"  COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER={worm}")
    print(
        "  note: EXTERNAL_HMAC_SECRET / local AES do NOT meet cloud KMS requirements"
    )

    blockers: list[str] = []
    if provider != "aws-kms":
        blockers.append("KMS_PROVIDER is not aws-kms")
    if not key_id or not region:
        blockers.append("vault CMK key id / region missing")
    if signer != "aws-kms":
        blockers.append("compliance signer is not aws-kms (external-hmac does not count)")
    if not mac_key or not mac_region:
        blockers.append("compliance HMAC CMK key id / region missing")
    if vault_http == "http":
        addr = os.getenv("VAULT_HTTP_ADDR", "")
        if not addr.startswith("https://"):
            blockers.append("VAULT_HTTP_ADDR must be HTTPS for non-dev Vault")
    else:
        blockers.append("non-dev Vault HTTPS not configured (VAULT_PROVIDER!=http)")

    # Attempt live AWS call only when aws-kms + boto3 available
    live_ok = False
    if provider == "aws-kms" and key_id and region:
        try:
            import boto3
            from botocore.exceptions import BotoCoreError, ClientError

            client = boto3.client("kms", region_name=region)
            # DescribeKey is metadata-only; still proves reachability + permission shape
            client.describe_key(KeyId=key_id)
            live_ok = True
            print("  live DescribeKey: ok")
        except Exception as exc:  # noqa: BLE001 — field probe; print type only
            blockers.append(f"live AWS KMS probe failed: {type(exc).__name__}")
            print(f"  live DescribeKey: FAILED ({type(exc).__name__})")

    if blockers:
        print("BLOCKERS:")
        for item in blockers:
            print(f"  - {item}")
        return 2 if not live_ok else 1

    print("No configuration blockers detected.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
