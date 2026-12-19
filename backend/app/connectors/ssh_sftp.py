"""SSH 上的 SFTP 文件传输通道与传输审计（#t69：SFTP 接入 #t78 文件传输审计）。

在 :mod:`app.connectors.ssh_channel` 的安全连接之上提供 SFTP 传输，并把每次上传/下载
产生一条 :class:`FileTransferEvent` 传输审计事件投递到下游 sink。安全约束继承自
:meth:`SshChannel.open`（P0#7/15/16/17），本模块不放宽任何一项。

事件携带 SHA-256 摘要与字节数，便于并入 #t61 的 hash chain 与 WORM 归档（#t78 约束）；
失败的传输同样产出一条 ``status=failed`` 的事件，保证失败传输在审计中可见。

说明：#t78 已提供入库端点 ``POST /api/v1/connectors/{connector_id}/file-transfers``，
事件经 :class:`HttpFileTransferEventSink` 或进程内 :class:`AuditServiceFileTransferSink`
并入 #t61 hash chain。本模块仍只负责传输通道与 :class:`FileTransferEventSink` 协议。
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

import asyncssh

from app.connectors.exception_detail import connector_failure_detail
from app.connectors.ssh_channel import (
    SshChannel,
    SshChannelError,
    SshCredential,
    SshTarget,
)
from app.core.config import settings

logger = logging.getLogger(__name__)

# 超过配置的最大传输字节数时的稳定错误码（fail-closed，不静默截断）。
TRANSFER_TOO_LARGE_CODE = "SSH_SFTP_TRANSFER_TOO_LARGE"
_TRANSFER_TOO_LARGE_DETAIL = "文件超过配置的最大传输字节数"


class FileTransferDirection(StrEnum):
    """文件传输方向。"""

    UPLOAD = "upload"
    DOWNLOAD = "download"


class FileTransferStatus(StrEnum):
    """文件传输结果状态。"""

    SUCCESS = "success"
    FAILED = "failed"


@dataclass(frozen=True)
class FileTransferEvent:
    """一次 SFTP 文件传输的审计事件。

    :param remote_path: 远端文件路径。
    :param direction: 传输方向（上传/下载）。
    :param size_bytes: 传输字节数；失败时为已知的部分大小或 ``0``。
    :param sha256: 传输内容的 SHA-256 十六进制摘要；失败时为空串。
    :param status: 传输结果状态。
    :param error_code: 失败时的错误分类（异常类型名）；成功时为空串。
    """

    remote_path: str
    direction: FileTransferDirection
    size_bytes: int
    sha256: str
    status: FileTransferStatus
    error_code: str = ""


class FileTransferEventSink(Protocol):
    """文件传输审计事件下游（#t78 文件传输日志的注入点）。"""

    async def emit(self, event: FileTransferEvent) -> None:
        """接收一条文件传输审计事件。"""
        ...


class SftpChannel:
    """SFTP 文件传输通道，逐次传输产出传输审计事件。

    通过 :meth:`open` 在安全连接上建立 SFTP 会话，:meth:`upload_bytes` /
    :meth:`download_bytes` 执行传输并向 sink 投递审计事件，:meth:`close` 释放会话。
    支持异步上下文管理器语义。
    """

    def __init__(
        self,
        channel: SshChannel,
        sftp: asyncssh.SFTPClient,
        sink: FileTransferEventSink,
        *,
        chunk_bytes: int | None = None,
        max_transfer_bytes: int | None = None,
    ) -> None:
        self._channel = channel
        self._sftp = sftp
        self._sink = sink
        self._chunk_bytes = (
            chunk_bytes if chunk_bytes is not None else settings.SFTP_TRANSFER_CHUNK_BYTES
        )
        self._max_transfer_bytes = (
            max_transfer_bytes
            if max_transfer_bytes is not None
            else settings.SFTP_MAX_TRANSFER_BYTES
        )

    @classmethod
    async def open(
        cls,
        target: SshTarget,
        credential: SshCredential,
        sink: FileTransferEventSink,
        *,
        connect_timeout: float = 10.0,
        jump_target: SshTarget | None = None,
        jump_credential: SshCredential | None = None,
        chunk_bytes: int | None = None,
        max_transfer_bytes: int | None = None,
    ) -> SftpChannel:
        """建立安全连接并打开 SFTP 会话。

        :raises SshChannelError: 建立连接或打开 SFTP 会话失败；失败时不遗留连接。
        """

        channel = await SshChannel.open(
            target,
            credential,
            connect_timeout=connect_timeout,
            jump_target=jump_target,
            jump_credential=jump_credential,
        )
        try:
            sftp = await channel.start_sftp()
        except BaseException:
            with contextlib.suppress(asyncssh.Error, OSError):
                await channel.close()
            raise
        return cls(
            channel,
            sftp,
            sink,
            chunk_bytes=chunk_bytes,
            max_transfer_bytes=max_transfer_bytes,
        )

    async def upload_bytes(self, data: bytes, remote_path: str) -> FileTransferEvent:
        """上传内存字节到远端路径，分块写入并投递传输审计事件。

        超过 ``SFTP_MAX_TRANSFER_BYTES`` 时 fail-closed（``SSH_SFTP_TRANSFER_TOO_LARGE``），
        不静默截断。内部按 ``SFTP_TRANSFER_CHUNK_BYTES`` 分块写入并增量计算 SHA-256。

        :raises SshChannelError: 传输失败（``SSH_SFTP_UPLOAD_FAILED``）或超限；失败前已投递
            一条 ``status=failed`` 审计事件。
        """

        if len(data) > self._max_transfer_bytes:
            await self._emit_failed(
                remote_path, FileTransferDirection.UPLOAD, len(data), TRANSFER_TOO_LARGE_CODE
            )
            raise SshChannelError(TRANSFER_TOO_LARGE_CODE, _TRANSFER_TOO_LARGE_DETAIL)
        return await self._upload_chunks(remote_path, _bytes_chunks(data, self._chunk_bytes))

    async def upload_stream(
        self, remote_path: str, chunks: AsyncIterable[bytes]
    ) -> FileTransferEvent:
        """从异步字节迭代器流式上传，分块写入、增量 SHA-256 与字节计数。

        工作内存只与块大小相关（调用方提供的单个块除外）。累计字节超过
        ``SFTP_MAX_TRANSFER_BYTES`` 时 fail-closed，不静默截断。
        """

        return await self._upload_chunks(remote_path, chunks)

    async def _upload_chunks(
        self, remote_path: str, chunks: AsyncIterable[bytes]
    ) -> FileTransferEvent:
        digest = hashlib.sha256()
        total = 0
        try:
            async with self._sftp.open(remote_path, "wb") as handle:
                async for chunk in chunks:
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > self._max_transfer_bytes:
                        await self._emit_failed(
                            remote_path,
                            FileTransferDirection.UPLOAD,
                            total,
                            TRANSFER_TOO_LARGE_CODE,
                        )
                        raise SshChannelError(TRANSFER_TOO_LARGE_CODE, _TRANSFER_TOO_LARGE_DETAIL)
                    digest.update(chunk)
                    for offset in range(0, len(chunk), self._chunk_bytes):
                        await handle.write(chunk[offset : offset + self._chunk_bytes])
        except SshChannelError:
            raise
        except (asyncssh.Error, OSError) as exc:
            await self._emit_failed(
                remote_path, FileTransferDirection.UPLOAD, total, type(exc).__name__
            )
            raise SshChannelError(
                "SSH_SFTP_UPLOAD_FAILED",
                connector_failure_detail(logger, "sftp upload failed", exc),
            ) from exc
        return await self._emit_success(
            remote_path, FileTransferDirection.UPLOAD, total, digest.hexdigest()
        )

    async def download_bytes(self, remote_path: str) -> bytes:
        """分块下载远端路径内容为内存字节，投递传输审计事件并返回内容。

        按 ``SFTP_TRANSFER_CHUNK_BYTES`` 分块读取并增量计算 SHA-256；累计超过
        ``SFTP_MAX_TRANSFER_BYTES`` 时 fail-closed（``SSH_SFTP_TRANSFER_TOO_LARGE``），
        不静默截断。需要避免整文件入内存时改用 :meth:`download_stream`。

        :raises SshChannelError: 传输失败（``SSH_SFTP_DOWNLOAD_FAILED``）或超限；失败前已投递
            一条 ``status=failed`` 审计事件。
        """

        digest = hashlib.sha256()
        total = 0
        buf = bytearray()
        try:
            async with self._sftp.open(remote_path, "rb") as handle:
                while True:
                    raw: bytes | str = await handle.read(self._chunk_bytes)
                    if not raw:
                        break
                    chunk = raw.encode("utf-8") if isinstance(raw, str) else raw
                    total += len(chunk)
                    if total > self._max_transfer_bytes:
                        await self._emit_failed(
                            remote_path,
                            FileTransferDirection.DOWNLOAD,
                            total,
                            TRANSFER_TOO_LARGE_CODE,
                        )
                        raise SshChannelError(TRANSFER_TOO_LARGE_CODE, _TRANSFER_TOO_LARGE_DETAIL)
                    digest.update(chunk)
                    buf.extend(chunk)
        except SshChannelError:
            raise
        except (asyncssh.Error, OSError) as exc:
            await self._emit_failed(
                remote_path, FileTransferDirection.DOWNLOAD, total, type(exc).__name__
            )
            raise SshChannelError(
                "SSH_SFTP_DOWNLOAD_FAILED",
                connector_failure_detail(logger, "sftp download failed", exc),
            ) from exc
        await self._emit_success(
            remote_path, FileTransferDirection.DOWNLOAD, total, digest.hexdigest()
        )
        return bytes(buf)

    async def download_stream(self, remote_path: str) -> AsyncIterator[bytes]:
        """流式下载：按块产出字节，增量 SHA-256 与字节计数，工作内存只与块大小相关。

        调用方应消费完整个迭代器；正常结束时投递 ``status=success`` 审计事件，中途失败
        投递 ``status=failed`` 事件并抛出 ``SshChannelError``。累计超过
        ``SFTP_MAX_TRANSFER_BYTES`` 时 fail-closed，不静默截断。
        """

        digest = hashlib.sha256()
        total = 0
        try:
            async with self._sftp.open(remote_path, "rb") as handle:
                while True:
                    raw: bytes | str = await handle.read(self._chunk_bytes)
                    if not raw:
                        break
                    chunk = raw.encode("utf-8") if isinstance(raw, str) else raw
                    total += len(chunk)
                    if total > self._max_transfer_bytes:
                        await self._emit_failed(
                            remote_path,
                            FileTransferDirection.DOWNLOAD,
                            total,
                            TRANSFER_TOO_LARGE_CODE,
                        )
                        raise SshChannelError(TRANSFER_TOO_LARGE_CODE, _TRANSFER_TOO_LARGE_DETAIL)
                    digest.update(chunk)
                    yield chunk
        except SshChannelError:
            raise
        except (asyncssh.Error, OSError) as exc:
            await self._emit_failed(
                remote_path, FileTransferDirection.DOWNLOAD, total, type(exc).__name__
            )
            raise SshChannelError(
                "SSH_SFTP_DOWNLOAD_FAILED",
                connector_failure_detail(logger, "sftp download failed", exc),
            ) from exc
        else:
            await self._emit_success(
                remote_path, FileTransferDirection.DOWNLOAD, total, digest.hexdigest()
            )

    async def close(self) -> None:
        """关闭 SFTP 会话与底层连接；SFTP 退出属最佳努力，不掩盖在飞的异常。"""

        with contextlib.suppress(asyncssh.Error, OSError):
            self._sftp.exit()
        await self._channel.close()

    async def __aenter__(self) -> SftpChannel:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def _emit_success(
        self,
        remote_path: str,
        direction: FileTransferDirection,
        size_bytes: int,
        sha256: str,
    ) -> FileTransferEvent:
        event = FileTransferEvent(
            remote_path=remote_path,
            direction=direction,
            size_bytes=size_bytes,
            sha256=sha256,
            status=FileTransferStatus.SUCCESS,
        )
        await self._sink.emit(event)
        return event

    async def _emit_failed(
        self,
        remote_path: str,
        direction: FileTransferDirection,
        size_bytes: int,
        error_code: str,
    ) -> None:
        event = FileTransferEvent(
            remote_path=remote_path,
            direction=direction,
            size_bytes=size_bytes,
            sha256="",
            status=FileTransferStatus.FAILED,
            error_code=error_code,
        )
        await self._sink.emit(event)


async def _bytes_chunks(data: bytes, chunk_bytes: int) -> AsyncIterator[bytes]:
    for offset in range(0, len(data), chunk_bytes):
        yield data[offset : offset + chunk_bytes]
