"""驱动系统自带的 OpenSSH 客户端；口令经 SSH_ASKPASS 提供，不依赖 sshpass。"""

from __future__ import annotations

import asyncio
import fcntl
import os
import pty
import shutil
import struct
import sys
import termios

SSH = shutil.which("ssh") or "/usr/bin/ssh"
SCP = shutil.which("scp") or "/usr/bin/scp"


class OpenSsh:
    """子类提供 ``port``。"""

    port: int

    def __init__(self, tmp, password):
        self.tmp = tmp
        self.password = password
        self.askpass = tmp / "askpass"
        self.askpass.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\n"
            "key = 'JG_CODE' if 'code' in sys.argv[1].lower() else 'JG_PASSWORD'\n"
            "print(os.environ.get(key, ''))\n"
        )
        self.askpass.chmod(0o700)

    def options(self, *, password=None, code="", methods="keyboard-interactive,password"):
        argv = [
            "-F", "/dev/null",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "PubkeyAuthentication=no",
            "-o", "NumberOfPasswordPrompts=1",
            "-o", "LogLevel=INFO",
            "-o", f"PreferredAuthentications={methods}",
        ]
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.tmp),
            "SSH_ASKPASS": str(self.askpass),
            "SSH_ASKPASS_REQUIRE": "force",
            "DISPLAY": "none",
            "JG_PASSWORD": self.password if password is None else password,
            "JG_CODE": code,
        }
        return argv, env

    async def run(self, *argv, env, input=b"", timeout=20):
        process = await asyncio.create_subprocess_exec(
            *argv, env=env, start_new_session=True,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(process.communicate(input), timeout)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        return process.returncode, out, err.decode(errors="replace")

    async def ssh(self, spec, command=None, *, flags=(), input=b"", **auth):
        argv, env = self.options(**auth)
        tail = [command] if command is not None else []
        return await self.run(
            SSH, *argv, *flags, "-p", str(self.port), "-l", spec, "127.0.0.1", *tail,
            env=env, input=input,
        )

    async def scp(self, spec, source, destination, *, legacy=False, **auth):
        argv, env = self.options(**auth)
        remote = f"{spec}@127.0.0.1:"
        source, destination = (
            remote + item[1:] if item.startswith(":") else item for item in (source, destination)
        )
        return await self.run(
            SCP, *argv, *(["-O"] if legacy else []), "-P", str(self.port),
            source, destination, env=env,
        )

    async def until(self, predicate, timeout=10):
        async with asyncio.timeout(timeout):
            while not await predicate():
                await asyncio.sleep(0.05)


class Terminal:
    """带控制终端的 ssh，窗口变化走真实的 SIGWINCH。"""

    def __init__(self, client, spec):
        self.client, self.spec, self.buffer = client, spec, b""

    async def __aenter__(self):
        argv, environment = self.client.options()
        self.master, slave = pty.openpty()
        self.resize(100, 30)

        def controlling():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        self.process = await asyncio.create_subprocess_exec(
            SSH, *argv, "-tt", "-p", str(self.client.port), "-l", self.spec, "127.0.0.1",
            stdin=slave, stdout=slave, stderr=slave, preexec_fn=controlling,
            env={**environment, "TERM": "xterm-256color"},
        )
        os.close(slave)
        os.set_blocking(self.master, False)
        asyncio.get_running_loop().add_reader(self.master, self._read)
        return self

    def _read(self):
        try:
            self.buffer += os.read(self.master, 4096)
        except OSError:
            asyncio.get_running_loop().remove_reader(self.master)

    def resize(self, cols, rows):
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def send(self, data: bytes):
        os.write(self.master, data)

    async def expect(self, text: bytes):
        async def seen():
            return text in self.buffer

        try:
            await self.client.until(seen)
        except TimeoutError:
            raise AssertionError(f"missing {text!r} in {self.buffer!r}") from None
        self.buffer = self.buffer.split(text, 1)[1]

    async def __aexit__(self, *_):
        if self.process.returncode is None:
            self.process.kill()
        await self.process.wait()
        asyncio.get_running_loop().remove_reader(self.master)
        os.close(self.master)
