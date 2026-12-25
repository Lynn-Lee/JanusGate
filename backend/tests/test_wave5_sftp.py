import hashlib
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.connectors.session_runtime import ConnectorSessionMode, SessionConnectionSpec
from app.connectors.ssh_channel import SshCredential
from app.core.config import settings
from app.main import app
from app.models.audit import AuditEventModel
from app.models.session import SessionModel
from tests.connectors.test_ssh_sftp import _target
from tests.connectors.test_ssh_sftp import server as server
from tests.w4_grant_support import flow as flow


@pytest.fixture(params=["local", "ssh"])
def endpoint(request, tmp_path, monkeypatch):
    if request.param == "ssh":
        return request.getfixturevalue("server")
    import asyncio
    import socket
    from types import SimpleNamespace

    import asyncssh

    # Exercise the SSH and SFTP codecs without a listener or a shared TCP port.
    host_key = asyncssh.generate_private_key("ssh-ed25519")
    client_key = asyncssh.generate_private_key("ssh-ed25519")
    authorized = asyncssh.import_authorized_keys(client_key.export_public_key().decode())
    connect = asyncssh.connect

    async def local_connect(**options):
        client, peer = socket.socketpair()
        client.setblocking(False)
        peer.setblocking(False)
        server_task = asyncio.ensure_future(
            asyncssh.run_server(
                peer,
                server_host_keys=[host_key],
                authorized_client_keys=authorized,
                sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=bytes(tmp_path)),
            )
        )
        try:
            connection = await connect(sock=client, **options)
            await server_task
            return connection
        except BaseException:
            server_task.cancel()
            await asyncio.gather(server_task, return_exceptions=True)
            client.close()
            peer.close()
            raise

    monkeypatch.setattr(asyncssh, "connect", local_connect)
    return SimpleNamespace(
        root=tmp_path,
        host="localhost",
        port=22,
        host_public_key=host_key.export_public_key().decode().strip(),
        client_private_key=client_key.export_private_key(),
    )


@pytest.fixture
async def files(flow, endpoint, monkeypatch):
    from app.api.sessions.sftp import get_resolver

    async with flow.factory.begin() as db:
        db.add(
            SessionModel(
                id="owned",
                tenant_id="t",
                subject_id="1",
                asset_id="11",
                account_id="dev",
                protocol="ssh",
                status="active",
                connector_id="test",
            )
        )
    spec = SessionConnectionSpec(
        mode=ConnectorSessionMode.INTERACTIVE,
        target=_target(endpoint),
        credential=SshCredential(private_key=endpoint.client_private_key),
    )
    resolver = AsyncMock()
    resolver.resolve.return_value = spec
    app.dependency_overrides[get_resolver] = lambda: resolver
    flow.as_user("1", "sessions:connect", "sftp:write")
    monkeypatch.setattr(settings, "SFTP_MAX_TRANSFER_BYTES", 8)
    yield flow.client, "sessions/owned/sftp/"
    app.dependency_overrides.pop(get_resolver, None)


async def test_sftp_round_trip(files, flow, endpoint):
    client, base = files
    assert (await client.post(base + "mkdir", json={"path": "/docs"})).is_success
    data = b"abc"
    digest = hashlib.sha256(data).hexdigest()
    result = await client.post(base + "upload?path=/docs/a", files={"file": ("a", data)})
    assert result.json() == {"path": "/docs/a", "size": 3, "sha256": digest}
    assert (endpoint.root / "docs/a").read_bytes() == data
    listing = (await client.get(base + "list?path=/docs")).json()
    assert listing["entries"][0]["name"] == "a" and not listing["readonly"]
    response = await client.get(base + "download?path=/docs/a")
    assert response.content == data and "attachment" in response.headers["Content-Disposition"]
    assert (
        await client.post(base + "rename", json={"old_path": "/docs/a", "new_path": "/docs/b"})
    ).is_success
    for path in ("/docs/b", "/docs"):
        assert (
            await client.request(
                "DELETE",
                base + "entry",
                headers={"reason": "remove test data"},
                json={"path": path, "reason": "remove test data"},
            )
        ).is_success
    assert not (endpoint.root / "docs").exists()
    async with flow.ledger() as db:
        events = list(
            await db.scalars(select(AuditEventModel).where(AuditEventModel.session_id == "owned"))
        )
        assert len(events) == 7
        assert {e.action for e in events} == {
            "file." + a for a in ("list", "mkdir", "upload", "download", "delete", "rename")
        }
        assert sum(e.event_metadata.get("sha256") == digest for e in events) == 2
        assert any(e.event_metadata.get("reason") == "remove test data" for e in events)


async def test_sftp_denials(files, flow, endpoint):
    client, base = files
    (endpoint.root / "big").write_bytes(b"123456789")
    (endpoint.root / "link").symlink_to("big")
    assert (await client.get(base + "download?path=/big")).status_code == 413
    assert (
        await client.post(base + "upload?path=/over", files={"file": b"123456789"})
    ).status_code == 413
    assert not (endpoint.root / "over").exists()
    assert (await client.post(base + "upload?path=/big", files={"file": b"abc"})).status_code == 409
    assert (endpoint.root / "big").read_bytes() == b"123456789"
    assert (
        await client.post(base + "rename", json={"old_path": "/big", "new_path": "/../out"})
    ).status_code == 400
    assert (
        await client.request("DELETE", base + "entry", json={"path": "/big"})
    ).status_code == 422
    for path in ("/link", "/../outside", "/a/../../x", "/a\\b", "relative"):
        assert (await client.get(base + "download", params={"path": path})).status_code in (
            400,
            403,
        )
    flow.as_user("1", "sessions:connect")
    assert (await client.get(base + "list")).status_code == 403
    flow.as_user("1", "sessions:connect", "sftp:read")
    assert (await client.get(base + "list")).json()["readonly"]
    assert (await client.post(base + "upload?path=/f", files={"file": b"x"})).status_code == 403
    assert (await client.post(base + "mkdir", json={"path": "/docs"})).status_code == 403
    assert (
        await client.post(base + "rename", json={"old_path": "/big", "new_path": "/x"})
    ).status_code == 403
    assert (
        await client.request(
            "DELETE",
            base + "entry",
            headers={"reason": "test"},
            json={"path": "/big", "reason": "test"},
        )
    ).status_code == 403
    flow.as_user("2", "sessions:connect", "sftp:write", "sessions:manage")
    assert (await client.get(base + "list")).status_code == 403
    flow.as_user("1", "sessions:connect", "sftp:write")
    flow.actor["tenant_id"] = "other"
    assert (await client.get(base + "list")).status_code == 404
    flow.actor["tenant_id"] = "t"
    async with flow.factory.begin() as db:
        (await db.get(SessionModel, "owned")).status = "closed"
    assert (await client.get(base + "list")).status_code == 409
