"""shell / exec 的原始字节双向透传。"""

from __future__ import annotations

import asyncio
import hashlib
import re
import shlex
from contextlib import suppress
from typing import Any

import asyncssh
from asyncssh.misc import SoftEOFReceived

from app.core.config import settings
from app.ssh_gateway.session import LiveSession, SessionRefusedError, uncancellable

_CHUNK = 32768
_EXCERPT = 16384
_SCP_FLAGS = frozenset("rpdvqtf")


def _is_scp(word: str) -> bool:
    # 首词在 shell 里到元字符或展开处就结束了：``scp;id``、``scp${IFS}-t`` 仍是 scp。
    return re.split(r"[;&|<>()$`]", word, maxsplit=1)[0].rsplit("/", 1)[-1] == "scp"


def _has_shell_syntax(command: str) -> bool:
    """是否含有让目标机 shell 做 argv 切分以外事情的语法（分隔、重定向、展开、注释）。"""

    if "\n" in command or "\r" in command:
        return True
    quote, escaped, word_start = "", False, True
    for char in command:
        at_start, word_start = word_start, False
        if escaped:
            escaped = False
        elif quote == "'":
            quote = "" if char == "'" else quote
        elif char == "\\":
            escaped = True
        elif char in "$`":
            return True
        elif quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char in ";&|<>()" or (char == "#" and at_start):
            return True
        else:
            word_start = char in " \t"
    return False


def scp_transfer(command: str) -> tuple[str, str] | None:
    """返回 ``(upload|download, 远端路径)``；非 scp 命令返回 ``None``。

    ``scp`` 开头但认不出是单一传输的命令一律拒绝，绝不降级为普通 exec，
    否则会绕过 sftp 权限、大小上限和文件审计。
    """

    refused = SessionRefusedError(
        "Unsupported scp command; only a single -t or -f transfer is allowed."
    )
    try:
        argv = shlex.split(command)
    except ValueError:
        words = command.split(maxsplit=1)
        if words and _is_scp(re.sub(r"[\"'\\]", "", words[0])):
            raise refused from None
        return None
    if not argv or not _is_scp(argv[0]):
        return None
    modes, index = "", 1
    while index < len(argv) and argv[index].startswith("-"):
        option = argv[index]
        index += 1
        if option == "--":
            break
        if len(option) < 2 or not _SCP_FLAGS.issuperset(option[1:]):
            raise refused
        modes += "".join(char for char in option if char in "tf")
    paths = argv[index:]
    if _has_shell_syntax(command) or modes not in ("t", "f") or len(paths) != 1 or not paths[0]:
        raise refused
    return ("upload" if modes == "t" else "download"), paths[0]


class ProcessPump:
    def __init__(
        self,
        client: asyncssh.SSHServerProcess[bytes],
        user: dict[str, Any],
        command: str | None,
    ) -> None:
        self.client = client
        self.user = user
        self.command = command
        self.pty = client.get_terminal_type() is not None
        self.transfer = scp_transfer(command) if command else None
        self.excerpt = bytearray()
        self.stdin_digest = hashlib.sha256()
        self.stdout_digest = hashlib.sha256()
        self.stdin_bytes = 0
        self.stdout_bytes = 0
        self.exit_status = 255
        self.exit_signal: tuple[str, bool, str, str] | None = None

    def _account(self, live: LiveSession, total: int) -> None:
        if self.command is not None:
            live.clock.touch()
        if self.transfer and total > settings.SFTP_MAX_TRANSFER_BYTES:
            raise SessionRefusedError("Transfer exceeds the size limit.")

    async def _input(self, live: LiveSession, upstream: asyncssh.SSHClientProcess[bytes]) -> None:
        while True:
            try:
                data = await self.client.stdin.read(_CHUNK)
            except asyncssh.TerminalSizeChanged as exc:
                await live.resize(exc.width, exc.height)
                upstream.change_terminal_size(exc.width, exc.height)
                continue
            except asyncssh.BreakReceived as exc:
                upstream.send_break(exc.msec)
                continue
            except asyncssh.SignalReceived as exc:
                upstream.send_signal(exc.signal)
                continue
            except SoftEOFReceived:
                continue
            except (asyncssh.Error, OSError):
                return  # 断开由通道关闭事件收尾
            if not data:
                with suppress(OSError):
                    upstream.stdin.write_eof()
                return
            if self.pty:
                live.clock.touch()
            self.stdin_bytes += len(data)
            self.stdin_digest.update(data)
            self._account(live, self.stdin_bytes)
            try:
                upstream.stdin.write(data)
                await upstream.stdin.drain()
            except OSError:
                return  # 远端命令已不再读输入，继续等它的输出和退出状态
            if self.pty:
                await live.typed(data)

    async def _output(
        self,
        live: LiveSession,
        source: asyncssh.SSHReader[bytes],
        sink: asyncssh.SSHWriter[bytes],
        *,
        main: bool,
    ) -> None:
        while data := await source.read(_CHUNK):
            if main:
                self.stdout_bytes += len(data)
                self.stdout_digest.update(data)
                self._account(live, self.stdout_bytes)
            elif self.command is not None:
                live.clock.touch()
            self.excerpt.extend(data[: _EXCERPT - len(self.excerpt)])
            await live.output(data)
            sink.write(data)
            await sink.drain()

    async def run(self, live: LiveSession, upstream: asyncssh.SSHClientProcess[bytes]) -> None:
        stdin = asyncio.create_task(self._input(live, upstream))
        outputs = [
            asyncio.create_task(self._output(live, upstream.stdout, self.client.stdout, main=True)),
            asyncio.create_task(self._output(live, upstream.stderr, self.client.stderr, main=False)),
        ]
        finished = False
        try:
            pending: set[asyncio.Task[None]] = {stdin, *outputs}
            while not all(task.done() for task in outputs):
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            await upstream.wait_closed()
            finished = True
        finally:
            for task in (stdin, *outputs):
                task.cancel()
            await asyncio.gather(stdin, *outputs, return_exceptions=True)
            if self.command is not None:
                await uncancellable(self._index(live, upstream, finished))
        self.exit_signal = upstream.exit_signal
        if upstream.exit_status is not None:
            self.exit_status = upstream.exit_status

    def finish(self) -> None:
        """录像封存之后才把退出状态交给客户端。"""

        if self.exit_signal:
            self.client.exit_with_signal(*self.exit_signal)
        else:
            self.client.exit(self.exit_status)

    async def _index(
        self, live: LiveSession, upstream: asyncssh.SSHClientProcess[bytes], finished: bool
    ) -> None:
        assert self.command is not None  # nosec B101
        status = upstream.exit_status
        excerpt = "" if self.transfer else self.excerpt.decode(errors="replace").replace("\0", "")
        if not self.pty and self.stdin_bytes:
            # 标准输入可能含口令或文件内容：只留长度和摘要。
            excerpt = (
                f"[stdin {self.stdin_bytes} bytes sha256={self.stdin_digest.hexdigest()}]\n"
                + excerpt
            )
        await live.note(self.command, excerpt, status)
        if self.transfer:
            direction, path = self.transfer
            upload = direction == "upload"
            await live.file_event(
                self.user,
                direction,
                path,
                protocol="scp",
                status="success" if finished and status == 0 else "failed",
                # scp 协议流（含协议头）的字节数与摘要，不是单个文件的摘要。
                stream_bytes=self.stdin_bytes if upload else self.stdout_bytes,
                stream_sha256=(self.stdin_digest if upload else self.stdout_digest).hexdigest(),
            )
