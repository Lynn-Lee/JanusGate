"""#t54 WORM external-http：一次真实 TLS HTTPS 成功往返（本地自签证书）。"""

from __future__ import annotations

import ssl
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from ipaddress import IPv4Address
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from app.api.audits.schemas import AuditComplianceReport
from app.api.audits.service import ExternalHttpComplianceReportArchiveStore


def _write_self_signed_cert(directory: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime(2026, 1, 1, tzinfo=UTC))
        .not_valid_after(datetime(2027, 1, 1, tzinfo=UTC))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(IPv4Address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    key_path = directory / "worm-test.key"
    cert_path = directory / "worm-test.crt"
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


class _WormHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        auth = self.headers.get("Authorization", "")
        if auth != "Bearer worm-token" or b"janusgate.audit-compliance-worm-archive.v1" not in body:
            self.send_response(401)
            self.end_headers()
            return
        payload = b'{"record_id":"worm-https-1","sequence_number":7}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A003
        return


@pytest.fixture()
def https_worm_server(tmp_path: Path):
    cert_path, key_path = _write_self_signed_cert(tmp_path)
    server = HTTPServer(("127.0.0.1", 0), _WormHandler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    url = f"https://{host}:{port}/archive"
    try:
        yield url, cert_path
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_worm_external_http_real_https_success_round(https_worm_server) -> None:
    url, cert_path = https_worm_server
    import ssl

    tls = ssl.create_default_context(cafile=str(cert_path))
    store = ExternalHttpComplianceReportArchiveStore(
        url=url,
        token="worm-token",
        timeout_seconds=5.0,
        verify=tls,
    )
    report = AuditComplianceReport(
        download_filename="janusgate-soc2-access-tenant-a-20260101T000000Z.json",
        tenant_id="tenant-a",
        template="soc2-access",
        total=0,
        event_ids=[],
        hash_chain_start=None,
        hash_chain_end=None,
        period_start=None,
        period_end=None,
        generated_at=datetime(2026, 1, 2, tzinfo=UTC),
        report_signature="sig",
        report_signature_algorithm="aws-kms-hmac-sha256",
        report_signature_key_id="alias/janusgate-compliance-mac",
        worm_storage_status="pending",
        worm_record_id="",
        worm_sequence_number=0,
        worm_content_hash="",
    )
    record = store.append(report, content_hash="abc123")
    assert record.id == "worm-https-1"
    assert record.sequence_number == 7
    assert record.content_hash == "abc123"
