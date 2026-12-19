"""#t69：SFTP 文件传输通道与传输审计测试。

基于进程内 asyncssh SFTP 服务器（chroot 到临时目录），自包含、无外部依赖、确定性运行。
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

import asyncssh
import pytest

from app.connectors.ssh_channel import SshChannelError, SshCredential, SshTarget
from app.connectors.ssh_sftp import (
    FileTransferDirection,
    FileTransferEvent,
    FileTransferStatus,
    SftpChannel,
)


@dataclass
class _RecordingSink:
    events: list[FileTransferEvent] = field(default_factory=list)

    async def emit(self, event: FileTransferEvent) -> None:
        self.events.append(event)


@dataclass
class _RunningServer:
    acceptor: asyncssh.SSHAcceptor
    host: str
    port: int
    host_public_key: str
    client_private_key: bytes
    root: Path


@pytest.fixture
async def server(tmp_path: Path) -> AsyncIterator[_RunningServer]:
    host_key = asyncssh.generate_private_key("ssh-ed25519")
    client_key = asyncssh.generate_private_key("ssh-ed25519")
    authorized = asyncssh.import_authorized_keys(client_key.export_public_key().decode())
    root = tmp_path / "sftproot"
    root.mkdir()

    def sftp_factory(chan: asyncssh.SSHServerChannel) -> asyncssh.SFTPServer:
        return asyncssh.SFTPServer(chan, chroot=str(root).encode())

    acceptor = await asyncssh.listen(
        "127.0.0.1",
        0,
        server_host_keys=[host_key],
        authorized_client_keys=authorized,
        sftp_factory=sftp_factory,
    )
    running = _RunningServer(
        acceptor=acceptor,
        host="127.0.0.1",
        port=acceptor.get_port(),
        host_public_key=host_key.export_public_key().decode().strip(),
        client_private_key=client_key.export_private_key(),
        root=root,
    )
    try:
        yield running
    finally:
        running.acceptor.close()
        await running.acceptor.wait_closed()


def _target(running: _RunningServer, *, trusted_host_key: str | None = None) -> SshTarget:
    return SshTarget(
        host=running.host,
        port=running.port,
        username="janus",
        trusted_host_key=trusted_host_key or running.host_public_key,
    )


def _open(running: _RunningServer, sink: _RecordingSink) -> object:
    return SftpChannel.open(
        _target(running),
        SshCredential(private_key=running.client_private_key),
        sink,
    )


# --- 上传/下载端到端 + 传输审计事件 ----------------------------------------------


async def test_upload_writes_file_and_emits_audit_event(server: _RunningServer) -> None:
    sink = _RecordingSink()
    payload = b"uploaded content"

    async with await _open(server, sink) as sftp:
        event = await sftp.upload_bytes(payload, "/up.txt")

    # 文件确实落到 chroot 根下。
    assert (server.root / "up.txt").read_bytes() == payload
    # 审计事件字段正确，含 SHA-256 与字节数。
    assert event.direction == FileTransferDirection.UPLOAD
    assert event.status == FileTransferStatus.SUCCESS
    assert event.size_bytes == len(payload)
    assert event.sha256 == hashlib.sha256(payload).hexdigest()
    assert sink.events == [event]


async def test_download_reads_file_and_emits_audit_event(server: _RunningServer) -> None:
    sink = _RecordingSink()
    payload = b"downloadable content"
    (server.root / "down.txt").write_bytes(payload)

    async with await _open(server, sink) as sftp:
        data = await sftp.download_bytes("/down.txt")

    assert data == payload
    assert len(sink.events) == 1
    event = sink.events[0]
    assert event.direction == FileTransferDirection.DOWNLOAD
    assert event.status == FileTransferStatus.SUCCESS
    assert event.size_bytes == len(payload)
    assert event.sha256 == hashlib.sha256(payload).hexdigest()


async def test_upload_then_download_roundtrip_hash_matches(server: _RunningServer) -> None:
    sink = _RecordingSink()
    payload = b"roundtrip \x00\x01\x02 bytes"

    async with await _open(server, sink) as sftp:
        up = await sftp.upload_bytes(payload, "/rt.bin")
        data = await sftp.download_bytes("/rt.bin")

    assert data == payload
    # 上传与下载的 SHA-256 一致，可用于完整性核对。
    assert up.sha256 == sink.events[1].sha256


# --- 失败路径：失败传输产出 status=failed 审计事件并抛类型化错误 ------------------


async def test_download_missing_file_emits_failed_event(server: _RunningServer) -> None:
    sink = _RecordingSink()

    async with await _open(server, sink) as sftp:
        with pytest.raises(SshChannelError) as exc_info:
            await sftp.download_bytes("/does-not-exist.txt")

    assert exc_info.value.code == "SSH_SFTP_DOWNLOAD_FAILED"
    assert len(sink.events) == 1
    assert sink.events[0].status == FileTransferStatus.FAILED
    assert sink.events[0].direction == FileTransferDirection.DOWNLOAD
    assert sink.events[0].sha256 == ""
    assert sink.events[0].error_code != ""


# --- 安全约束继承：未知主机密钥拒绝 ----------------------------------------------


async def test_open_rejects_untrusted_host_key(server: _RunningServer) -> None:
    wrong_key = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
    sink = _RecordingSink()

    with pytest.raises(SshChannelError) as exc_info:
        await SftpChannel.open(
            _target(server, trusted_host_key=wrong_key),
            SshCredential(private_key=server.client_private_key),
            sink,
        )

    assert exc_info.value.code == "SSH_HOST_KEY_REJECTED"
    assert sink.events == []


# --- C-8（S-13）：分块流式读写、增量 SHA-256、大小上限 ------------------------------


def _open_chunked(
    server: _RunningServer, sink: _RecordingSink, *, chunk: int, max_bytes: int
) -> object:
    return SftpChannel.open(
        _target(server),
        SshCredential(private_key=server.client_private_key),
        sink,
        chunk_bytes=chunk,
        max_transfer_bytes=max_bytes,
    )


async def test_upload_download_chunked_hash_and_size(server: _RunningServer) -> None:
    sink = _RecordingSink()
    payload = bytes(range(256)) * 40  # 10240 字节，跨多个 7 字节块
    async with await _open_chunked(server, sink, chunk=7, max_bytes=1_000_000) as sftp:
        up = await sftp.upload_bytes(payload, "/chunked.bin")
        data = await sftp.download_bytes("/chunked.bin")
    assert data == payload
    assert (server.root / "chunked.bin").read_bytes() == payload
    assert up.size_bytes == len(payload)
    assert up.sha256 == hashlib.sha256(payload).hexdigest()
    down = sink.events[1]
    assert down.size_bytes == len(payload)
    assert down.sha256 == up.sha256


async def test_download_large_file_chunked(server: _RunningServer) -> None:
    sink = _RecordingSink()
    payload = b"A" * 100_000
    (server.root / "big.bin").write_bytes(payload)
    async with await _open_chunked(server, sink, chunk=1024, max_bytes=1_000_000) as sftp:
        data = await sftp.download_bytes("/big.bin")
    assert data == payload
    assert sink.events[0].sha256 == hashlib.sha256(payload).hexdigest()
    assert sink.events[0].size_bytes == len(payload)


async def test_upload_over_limit_fail_closed(server: _RunningServer) -> None:
    sink = _RecordingSink()
    async with await _open_chunked(server, sink, chunk=8, max_bytes=10) as sftp:
        with pytest.raises(SshChannelError) as exc_info:
            await sftp.upload_bytes(b"x" * 20, "/too-big.bin")
    assert exc_info.value.code == "SSH_SFTP_TRANSFER_TOO_LARGE"
    assert len(sink.events) == 1
    assert sink.events[0].status == FileTransferStatus.FAILED
    assert sink.events[0].sha256 == ""
    assert sink.events[0].error_code == "SSH_SFTP_TRANSFER_TOO_LARGE"
    # 超限不静默截断：不留下部分文件。
    assert not (server.root / "too-big.bin").exists()


async def test_download_over_limit_fail_closed(server: _RunningServer) -> None:
    sink = _RecordingSink()
    (server.root / "big.bin").write_bytes(b"y" * 50)
    async with await _open_chunked(server, sink, chunk=8, max_bytes=10) as sftp:
        with pytest.raises(SshChannelError) as exc_info:
            await sftp.download_bytes("/big.bin")
    assert exc_info.value.code == "SSH_SFTP_TRANSFER_TOO_LARGE"
    assert sink.events[0].status == FileTransferStatus.FAILED
    assert sink.events[0].sha256 == ""
    assert sink.events[0].error_code == "SSH_SFTP_TRANSFER_TOO_LARGE"


async def test_upload_stream_and_download_stream(server: _RunningServer) -> None:
    sink = _RecordingSink()
    payload = b"streamed content " * 100

    async def source() -> AsyncIterator[bytes]:
        for offset in range(0, len(payload), 13):
            yield payload[offset : offset + 13]

    async with await _open_chunked(server, sink, chunk=16, max_bytes=1_000_000) as sftp:
        up = await sftp.upload_stream("/stream.bin", source())
        collected = bytearray()
        async for chunk in sftp.download_stream("/stream.bin"):
            collected.extend(chunk)
    assert bytes(collected) == payload
    assert up.sha256 == hashlib.sha256(payload).hexdigest()
    assert up.size_bytes == len(payload)
    down = sink.events[1]
    assert down.status == FileTransferStatus.SUCCESS
    assert down.sha256 == up.sha256
    assert down.size_bytes == len(payload)


async def test_download_stream_over_limit_fail_closed(server: _RunningServer) -> None:
    sink = _RecordingSink()
    (server.root / "big.bin").write_bytes(b"z" * 100)
    async with await _open_chunked(server, sink, chunk=8, max_bytes=20) as sftp:
        with pytest.raises(SshChannelError) as exc_info:
            async for _chunk in sftp.download_stream("/big.bin"):
                pass
    assert exc_info.value.code == "SSH_SFTP_TRANSFER_TOO_LARGE"
    assert sink.events[0].status == FileTransferStatus.FAILED
    assert sink.events[0].error_code == "SSH_SFTP_TRANSFER_TOO_LARGE"


async def test_upload_midway_failure_emits_failed_event() -> None:
    # 用假 SFTP 句柄在第二块写入时抛 OSError，验证中途失败发 failed 事件、sha256 空串。
    sink = _RecordingSink()

    class _Handle:
        def __init__(self) -> None:
            self.writes = 0

        async def write(self, data: bytes) -> None:
            self.writes += 1
            if self.writes >= 2:
                raise OSError("disk full")

        async def __aenter__(self) -> _Handle:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

    class _Sftp:
        def open(self, path: str, mode: str) -> _Handle:
            return _Handle()

    class _Channel:
        async def close(self) -> None:
            return None

    channel = SftpChannel(_Channel(), _Sftp(), sink, chunk_bytes=4, max_transfer_bytes=1000)  # type: ignore[arg-type]
    with pytest.raises(SshChannelError) as exc_info:
        await channel.upload_bytes(b"abcdefghij", "/mid.bin")
    assert exc_info.value.code == "SSH_SFTP_UPLOAD_FAILED"
    assert len(sink.events) == 1
    assert sink.events[0].status == FileTransferStatus.FAILED
    assert sink.events[0].sha256 == ""
    assert sink.events[0].error_code == "OSError"
