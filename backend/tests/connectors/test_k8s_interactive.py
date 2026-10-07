# ruff: noqa: E402, I001
"""#t72：K8s 交互式 PTY + attach 长连接契约与 fail-closed 回归。"""

from __future__ import annotations

import datetime
import ipaddress
import ssl
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from websockets import Subprotocol
from websockets.asyncio.server import Server, ServerConnection, serve

from app.connectors.k8s_exec import (
    V4_CHANNEL_SUBPROTOCOL,
    K8sChannelError,
    K8sCredential,
    K8sTarget,
    NamespaceScope,
)
from app.connectors.k8s_interactive import (
    K8sAttachSession,
    K8sPtySession,
    K8sStreamMode,
    assert_container_allowed,
    normalize_k8s_stream_mode,
)
from app.connectors.ssh_channel import CommandEvent


@dataclass
class _RecordingSink:
    events: list[CommandEvent] = field(default_factory=list)

    async def emit(self, event: CommandEvent) -> None:
        self.events.append(event)


def _self_signed_cert() -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                    x509.DNSName("localhost"),
                ]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return cert_pem, key_pem


@dataclass
class _CapturedRequest:
    path: str
    authorization: str | None
    subprotocol: str | None


@dataclass
class _RunningServer:
    server: Server
    host: str
    port: int
    ca_pem: str
    captured: list[_CapturedRequest]
    frames: list[bytes]


async def _stream_handler(connection: ServerConnection, frames: list[bytes]) -> None:
    """模拟长连接：回 banner，再泵取客户端帧直至关闭。"""

    await connection.send(bytes([1]) + b"ready-shell\n")
    try:
        while True:
            message = await connection.recv()
            frame = message if isinstance(message, bytes) else message.encode("utf-8")
            frames.append(frame)
            if not frame:
                continue
            channel, data = frame[0], frame[1:]
            if channel == 0:  # stdin echo
                await connection.send(bytes([1]) + b"echo:" + data)
            elif channel == 4:  # resize ack on stdout
                await connection.send(bytes([1]) + b"resized:" + data)
    except Exception:
        return


@pytest.fixture
async def k8s_stream_server(
    tmp_path_factory: pytest.TempPathFactory,
) -> AsyncIterator[_RunningServer]:
    cert_pem, key_pem = _self_signed_cert()
    cert_dir = tmp_path_factory.mktemp("k8s-stream-tls")
    cert_path = cert_dir / "server.crt"
    key_path = cert_dir / "server.key"
    cert_path.write_text(cert_pem)
    key_path.write_text(key_pem)
    ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_context.load_cert_chain(str(cert_path), str(key_path))
    captured: list[_CapturedRequest] = []
    frames: list[bytes] = []

    async def _tracking(connection: ServerConnection) -> None:
        request = connection.request
        assert request is not None
        captured.append(
            _CapturedRequest(
                path=request.path,
                authorization=request.headers.get("Authorization"),
                subprotocol=connection.subprotocol,
            )
        )
        await _stream_handler(connection, frames)

    server = await serve(
        _tracking,
        "127.0.0.1",
        0,
        ssl=ssl_context,
        subprotocols=[Subprotocol(V4_CHANNEL_SUBPROTOCOL)],
    )
    port = server.sockets[0].getsockname()[1]
    try:
        yield _RunningServer(
            server=server,
            host="127.0.0.1",
            port=port,
            ca_pem=cert_pem,
            captured=captured,
            frames=frames,
        )
    finally:
        server.close()
        await server.wait_closed()


def _target(running: _RunningServer, *, namespace: str = "team-a", ca: str | None = "__ca__") -> K8sTarget:
    return K8sTarget(
        api_server=f"https://{running.host}:{running.port}",
        namespace=namespace,
        pod="web-0",
        container="app",
        server_ca=running.ca_pem if ca == "__ca__" else ca,
    )


def _scope(*namespaces: str) -> NamespaceScope:
    return NamespaceScope(namespaces=frozenset(namespaces))


def test_normalize_stream_mode_defaults_to_pty() -> None:
    assert normalize_k8s_stream_mode(None) is K8sStreamMode.PTY
    assert normalize_k8s_stream_mode("") is K8sStreamMode.PTY
    assert normalize_k8s_stream_mode("attach") is K8sStreamMode.ATTACH
    assert normalize_k8s_stream_mode("exec") is K8sStreamMode.EXEC


def test_assert_container_allowed_rejects_wrong_name() -> None:
    with pytest.raises(K8sChannelError) as excinfo:
        assert_container_allowed("evil", ["app", "sidecar"])
    assert excinfo.value.code == "K8S_CONTAINER_FORBIDDEN"
    assert assert_container_allowed(None, ["app"]) is None
    assert assert_container_allowed("app", ["app"]) == "app"


async def test_pty_long_lived_interactive_and_resize(k8s_stream_server: _RunningServer) -> None:
    sink = _RecordingSink()
    session = await K8sPtySession.open(
        _target(k8s_stream_server),
        K8sCredential(token="super-secret-token"),
        _scope("team-a"),
        sink=sink,
        allowed_containers=("app", "sidecar"),
    )
    async with session:
        banner = await session.read_output(timeout=2.0)
        assert b"ready-shell" in banner
        await session.write_stdin("whoami\n")
        echoed = await session.read_output(timeout=2.0)
        assert b"echo:whoami" in echoed
        await session.resize(120, 40)
        resized = await session.read_output(timeout=2.0)
        assert b"resized:" in resized

    captured = k8s_stream_server.captured[-1]
    assert captured.authorization == "Bearer super-secret-token"
    assert "super-secret-token" not in captured.path
    query = parse_qs(urlparse(captured.path).query)
    assert query.get("stdin") == ["true"]
    assert query.get("tty") == ["true"]
    assert "/pods/web-0/exec?" in captured.path or captured.path.endswith("/exec") or "/exec?" in captured.path
    assert query.get("command") == ["/bin/sh"]
    # resize frame received by server
    assert any(frame[:1] == bytes([4]) for frame in k8s_stream_server.frames)
    assert sink.events[0].command == "k8s.pty.session_start"
    assert sink.events[-1].command == "k8s.pty.session_end"
    assert "ready-shell" in sink.events[-1].output_excerpt


async def test_attach_positive_path(k8s_stream_server: _RunningServer) -> None:
    sink = _RecordingSink()
    session = await K8sAttachSession.open(
        _target(k8s_stream_server),
        K8sCredential(token="sa-token"),
        _scope("team-a"),
        sink=sink,
        allowed_containers=("app",),
    )
    async with session:
        assert b"ready-shell" in await session.read_output(timeout=2.0)
    captured = k8s_stream_server.captured[-1]
    assert "/attach?" in captured.path
    query = parse_qs(urlparse(captured.path).query)
    assert query.get("stdin") == ["true"]
    assert query.get("tty") == ["true"]
    assert "command" not in query
    assert sink.events[0].command == "k8s.attach.session_start"
    assert sink.events[-1].command == "k8s.attach.session_end"


async def test_attach_wrong_container_rejected_before_connect(
    k8s_stream_server: _RunningServer,
) -> None:
    sink = _RecordingSink()
    with pytest.raises(K8sChannelError) as excinfo:
        await K8sAttachSession.open(
            K8sTarget(
                api_server=_target(k8s_stream_server).api_server,
                namespace="team-a",
                pod="web-0",
                container="not-real",
                server_ca=k8s_stream_server.ca_pem,
            ),
            K8sCredential(token="sa-token"),
            _scope("team-a"),
            sink=sink,
            allowed_containers=("app",),
        )
    assert excinfo.value.code == "K8S_CONTAINER_FORBIDDEN"
    assert k8s_stream_server.captured == []
    assert any(e.command == "k8s.attach.session_fail" for e in sink.events)


async def test_attach_namespace_overreach_before_connect(
    k8s_stream_server: _RunningServer,
) -> None:
    with pytest.raises(K8sChannelError) as excinfo:
        await K8sAttachSession.open(
            _target(k8s_stream_server, namespace="kube-system"),
            K8sCredential(token="sa-token"),
            _scope("team-a"),
        )
    assert excinfo.value.code == "K8S_NAMESPACE_FORBIDDEN"
    assert k8s_stream_server.captured == []


async def test_pty_missing_ca_fail_closed(k8s_stream_server: _RunningServer) -> None:
    with pytest.raises(K8sChannelError) as excinfo:
        await K8sPtySession.open(
            _target(k8s_stream_server, ca=None),
            K8sCredential(token="sa-token"),
            _scope("team-a"),
        )
    assert excinfo.value.code == "K8S_TLS_CA_MISSING"
    assert k8s_stream_server.captured == []


async def test_pty_http_fail_closed() -> None:
    target = K8sTarget(
        api_server="http://127.0.0.1:6443",
        namespace="team-a",
        pod="web-0",
        server_ca="dummy",
    )
    with pytest.raises(K8sChannelError) as excinfo:
        await K8sPtySession.open(target, K8sCredential(token="sa-token"), _scope("team-a"))
    assert excinfo.value.code == "K8S_INSECURE_TRANSPORT"


async def test_pty_token_not_in_url(k8s_stream_server: _RunningServer) -> None:
    session = await K8sPtySession.open(
        _target(k8s_stream_server),
        K8sCredential(token="leak-me-token"),
        _scope("team-a"),
        allowed_containers=("app",),
    )
    await session.close()
    captured = k8s_stream_server.captured[-1]
    assert "leak-me-token" not in captured.path
    assert captured.authorization == "Bearer leak-me-token"
