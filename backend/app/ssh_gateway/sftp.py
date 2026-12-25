"""SFTP 子系统代理（现代 ``scp`` / ``sftp`` 默认走这里）。

权限与 Web SFTP 一致：读需要 ``sftp:read`` 或 ``sftp:write``，改动需要 ``sftp:write``。
基类的默认实现会操作网关本机文件系统，所以每一个文件系统方法都必须在这里覆盖；
``test_sftp_proxy_never_touches_the_gateway_filesystem`` 守着这条约束。
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

import asyncssh

from app.core.config import settings
from app.rbac.permissions import has_any_permission, has_permission
from app.ssh_gateway.session import LiveSession, SessionRefusedError

_WRITE_FLAGS = (
    asyncssh.FXF_WRITE | asyncssh.FXF_APPEND | asyncssh.FXF_CREAT | asyncssh.FXF_TRUNC
)


_FINALIZE_TIMEOUT_SECONDS = 30.0


@dataclass
class _Handle:
    path: str
    file: asyncssh.SFTPClientFile
    writing: bool
    digest: Any = field(default_factory=hashlib.sha256)
    size: int = 0
    contiguous: bool = True
    failed: bool = False

    def account(self, offset: int, data: bytes) -> None:
        if not data:  # 客户端预读超出文件末尾
            return
        if offset != self.size:
            self.contiguous = False
        self.digest.update(data)
        self.size += len(data)


def _text(path: bytes) -> str:
    return path.decode("utf-8", errors="replace")


def _attrs_summary(attrs: asyncssh.SFTPAttrs) -> str:
    names = ("size", "uid", "gid", "owner", "group", "permissions", "atime", "mtime")
    values = {name: getattr(attrs, name, None) for name in names}
    return " ".join(
        f"{name}={oct(value) if name == 'permissions' else value}"
        for name, value in values.items()
        if value is not None
    )


class GovernedSFTPServer(asyncssh.SFTPServer):
    def __init__(
        self,
        chan: asyncssh.SSHServerChannel[bytes],
        user: dict[str, Any],
        live: LiveSession | None = None,
        upstream: asyncssh.SFTPClient | None = None,
    ) -> None:
        super().__init__(chan)
        self.user = user
        self.live = live
        self.upstream = upstream
        self.done = asyncio.Event()
        self.finalized = asyncio.Event()
        if live is None:
            self.finalized.set()
        self._open: set[int] = set()
        self._handles: dict[int, _Handle] = {}

    @staticmethod
    def require_transfer_permission(user: dict[str, Any], direction: str) -> None:
        permissions = user.get("permissions", ())
        allowed = (
            has_permission(permissions, "sftp:write")
            if direction == "upload"
            else has_any_permission(permissions, "sftp:read", "sftp:write")
        )
        if not allowed:
            raise SessionRefusedError("File transfer requires the sftp:read / sftp:write permission.")

    def _remote(self, *, write: bool) -> tuple[LiveSession, asyncssh.SFTPClient]:
        try:
            self.require_transfer_permission(self.user, "upload" if write else "download")
        except SessionRefusedError:
            raise asyncssh.SFTPPermissionDenied("SFTP access denied") from None
        live, upstream = self.live, self.upstream
        if live is None or upstream is None or live.ended:
            raise asyncssh.SFTPPermissionDenied("SFTP session is closed")
        live.clock.touch()
        return live, upstream

    async def _mutate(
        self, operation: str, path: str, attrs: str = ""
    ) -> asyncssh.SFTPClient:
        """先落录像再执行，录像写不进去就不改目标机。"""

        live, upstream = self._remote(write=True)
        await live.note(f"sftp {operation} {path} {attrs}".rstrip())
        extra = {"attrs": attrs} if attrs else {}
        await live.file_event(
            self.user, operation, path, protocol="sftp", status="requested", **extra
        )
        return upstream

    async def open(self, path: bytes, pflags: int, attrs: asyncssh.SFTPAttrs) -> object:
        writing = bool(pflags & _WRITE_FLAGS)
        live, upstream = self._remote(write=writing)
        await live.note(f"sftp {'open-write' if writing else 'open-read'} {_text(path)}")
        handle = _Handle(
            _text(path), await upstream.open(path, pflags, attrs, encoding=None), writing
        )
        self._handles[id(handle)] = handle
        return handle

    async def open56(
        self, path: bytes, desired_access: int, flags: int, attrs: asyncssh.SFTPAttrs
    ) -> object:
        raise asyncssh.SFTPOpUnsupported("Only SFTP version 3 is supported")

    async def read(self, file_obj: object, offset: int, size: int) -> bytes:
        handle = self._handle(file_obj)
        self._remote(write=False)
        # 客户端给的长度不可信；超出一块按短读返回，客户端会接着读。
        data = await handle.file.read(min(size, settings.SFTP_TRANSFER_CHUNK_BYTES), offset)
        assert isinstance(data, bytes)  # nosec B101
        if offset + len(data) > settings.SFTP_MAX_TRANSFER_BYTES:
            handle.failed = True
            raise asyncssh.SFTPFailure("Transfer exceeds the size limit")
        handle.account(offset, data)
        return data

    async def write(self, file_obj: object, offset: int, data: bytes) -> int:
        handle = self._handle(file_obj)
        self._remote(write=True)
        if not handle.writing or offset + len(data) > settings.SFTP_MAX_TRANSFER_BYTES:
            handle.failed = True
            raise asyncssh.SFTPFailure("Transfer exceeds the size limit")
        try:
            await handle.file.write(data, offset)
        except BaseException:
            handle.failed = True
            raise
        handle.account(offset, data)
        return len(data)

    def _handle(self, file_obj: object) -> _Handle:
        handle = self._handles.get(id(file_obj))
        if handle is None:
            raise asyncssh.SFTPInvalidHandle("Invalid file handle")
        return handle

    async def close(self, file_obj: object) -> None:
        handle = self._handle(file_obj)
        del self._handles[id(handle)]
        try:
            await handle.file.close()
        except BaseException:
            handle.failed = True
            raise
        finally:
            await self._finish(handle)

    async def _finish(self, handle: _Handle) -> None:
        live = self.live
        assert live is not None  # nosec B101
        direction = "upload" if handle.writing else "download"
        status = "failed" if handle.failed else "success"
        # 乱序或续传时摘要不代表整个文件，宁可留空。
        sha256 = handle.digest.hexdigest() if handle.contiguous else ""
        await live.note(
            f"sftp {direction} {handle.path}",
            f"{status} size={handle.size} sha256={sha256}",
        )
        await live.file_event(
            self.user,
            direction,
            handle.path,
            protocol="sftp",
            status=status,
            size_bytes=handle.size,
            sha256=sha256,
        )

    async def abandon(self) -> None:
        """会话结束时仍打开的文件按失败记账。"""

        for handle in list(self._handles.values()):
            handle.failed = True
            del self._handles[id(handle)]
            await self._finish(handle)

    async def stat(self, path: bytes) -> asyncssh.SFTPAttrs:
        return await self._remote(write=False)[1].stat(path)

    async def lstat(self, path: bytes) -> asyncssh.SFTPAttrs:
        return await self._remote(write=False)[1].lstat(path)

    async def fstat(self, file_obj: object) -> asyncssh.SFTPAttrs:
        self._remote(write=False)
        return await self._handle(file_obj).file.stat()

    @staticmethod
    def _check_size(attrs: asyncssh.SFTPAttrs) -> None:
        """改长度也能撑出超限文件，与写入走同一上限。"""

        if attrs.size is not None and attrs.size > settings.SFTP_MAX_TRANSFER_BYTES:
            raise asyncssh.SFTPFailure("Transfer exceeds the size limit")

    async def setstat(self, path: bytes, attrs: asyncssh.SFTPAttrs) -> None:
        self._check_size(attrs)
        await (await self._mutate("setstat", _text(path))).setstat(path, attrs)

    async def lsetstat(self, path: bytes, attrs: asyncssh.SFTPAttrs) -> None:
        self._check_size(attrs)
        await (await self._mutate("setstat", _text(path))).setstat(
            path, attrs, follow_symlinks=False
        )

    async def fsetstat(self, file_obj: object, attrs: asyncssh.SFTPAttrs) -> None:
        self._remote(write=True)
        handle = self._handle(file_obj)
        if not handle.writing:
            raise asyncssh.SFTPPermissionDenied("File is open for reading")
        try:
            self._check_size(attrs)
        except asyncssh.SFTPFailure:
            handle.failed = True
            raise
        await self._mutate("fsetstat", handle.path, _attrs_summary(attrs))
        if attrs.size is not None and attrs.size != handle.size:
            handle.contiguous = False  # 摘要不再代表整个文件
        await handle.file.setstat(attrs)

    async def scandir(self, path: bytes) -> AsyncIterator[asyncssh.SFTPName]:
        upstream = self._remote(write=False)[1]
        async for name in upstream.scandir(path):
            yield name

    async def realpath(self, path: bytes) -> bytes:
        return await self._remote(write=False)[1].realpath(path)

    async def mkdir(self, path: bytes, attrs: asyncssh.SFTPAttrs) -> None:
        await (await self._mutate("mkdir", _text(path))).mkdir(path, attrs)

    async def rmdir(self, path: bytes) -> None:
        await (await self._mutate("rmdir", _text(path))).rmdir(path)

    async def remove(self, path: bytes) -> None:
        await (await self._mutate("delete", _text(path))).remove(path)

    async def rename(self, oldpath: bytes, newpath: bytes) -> None:
        upstream = await self._mutate("rename", f"{_text(oldpath)} -> {_text(newpath)}")
        await upstream.rename(oldpath, newpath)

    async def posix_rename(self, oldpath: bytes, newpath: bytes) -> None:
        upstream = await self._mutate("rename", f"{_text(oldpath)} -> {_text(newpath)}")
        await upstream.posix_rename(oldpath, newpath)

    async def fsync(self, file_obj: object) -> None:
        self._remote(write=True)
        await self._handle(file_obj).file.fsync()

    def _unsupported(self) -> None:
        raise asyncssh.SFTPOpUnsupported("Operation is not available through JanusGate")

    def readlink(self, path: bytes) -> bytes:
        self._unsupported()
        return b""

    def symlink(self, oldpath: bytes, newpath: bytes) -> None:
        self._unsupported()

    def link(self, oldpath: bytes, newpath: bytes) -> None:
        self._unsupported()

    def lock(self, file_obj: object, offset: int, length: int, flags: int) -> None:
        self._unsupported()

    def unlock(self, file_obj: object, offset: int, length: int) -> None:
        self._unsupported()

    def statvfs(self, path: bytes) -> asyncssh.SFTPVFSAttrs:
        self._unsupported()
        return asyncssh.SFTPVFSAttrs()

    def fstatvfs(self, file_obj: object) -> asyncssh.SFTPVFSAttrs:
        self._unsupported()
        return asyncssh.SFTPVFSAttrs()

    def map_path(self, path: bytes) -> bytes:
        self._unsupported()
        return b""

    def reverse_map_path(self, path: bytes) -> bytes:
        self._unsupported()
        return b""

    def format_user(self, uid: int | None) -> str:
        return "" if uid is None else str(uid)

    def format_group(self, gid: int | None) -> str:
        return "" if gid is None else str(gid)

    async def exit(self) -> None:
        """AsyncSSH 等这里返回才关通道：先让录像封存、退出码发出。"""

        self.done.set()
        with suppress(TimeoutError):
            async with asyncio.timeout(_FINALIZE_TIMEOUT_SECONDS):
                await self.finalized.wait()
