"""K8s 交互式 PTY 与 attach 长连接通道（#t72）。

在 :mod:`app.connectors.k8s_exec` 的安全边界之上提供：

- :class:`K8sPtySession`：``pods/exec`` + ``stdin/tty`` 长连接交互壳（默认 ``/bin/sh``），
  支持 resize（``v4.channel.k8s.io`` channel 4）。
- :class:`K8sAttachSession`：``pods/attach`` 最小流式接入已有容器进程。

一次性 ``K8sExecChannel.run_command`` 仍保留在 ``k8s_exec``（非本模块默认）；控制台默认
走 PTY。会话级审计：建立成功 / 结束 / 失败经 :class:`CommandEventSink` 投递摘要事件
（输出摘要，不含 token）。安全约束与 ``k8s_exec`` 一致：HTTPS+CA、namespace 建连前强制、
token 仅 Authorization 头、TokenRequest fail-closed 由 resolver 保证。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import ssl
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from urllib.parse import quote, urlencode

from websockets import Subprotocol
from websockets.asyncio.client import ClientConnection
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed, ConnectionClosedOK, InvalidHandshake

from app.connectors.command_policy import CommandPolicyGuard, default_command_policy_guard
from app.connectors.exception_detail import connector_failure_detail
from app.connectors.k8s_exec import (
    V4_CHANNEL_SUBPROTOCOL,
    K8sChannelError,
    K8sCredential,
    K8sTarget,
    NamespaceScope,
    _build_ssl_context,
    _excerpt,
    assert_k8s_https_ca,
    assert_single_namespace,
)
from app.connectors.ssh_channel import CommandEvent, CommandEventSink
from app.policy.schemas import ResourceRef, SubjectRef

_CHANNEL_STDIN = 0
_CHANNEL_STDOUT = 1
_CHANNEL_STDERR = 2
_CHANNEL_ERROR = 3
_CHANNEL_RESIZE = 4

_DEFAULT_PTY_SHELL = "/bin/sh"
_OUTPUT_EXCERPT_LIMIT = 4096
logger = logging.getLogger(__name__)


class K8sStreamMode(StrEnum):
    """K8s 会话流形态；控制台默认 ``pty``，一次性 exec 非默认。"""

    PTY = "pty"
    ATTACH = "attach"
    EXEC = "exec"  # 一次性 run_command；控制台不作为默认入口


def normalize_k8s_stream_mode(value: str | None) -> K8sStreamMode:
    """将请求中的流模式规范为枚举；空/未知回落为 ``pty``（控制台默认交互终端）。"""

    raw = (value or "").strip().lower()
    if raw in {"attach", "pods/attach"}:
        return K8sStreamMode.ATTACH
    if raw in {"exec", "run_command", "oneshot"}:
        return K8sStreamMode.EXEC
    return K8sStreamMode.PTY


def assert_container_allowed(
    container: str | None,
    allowed_containers: Sequence[str] | None,
) -> str | None:
    """建连前校验容器名；显式指定且不在 Pod 容器集合内则拒绝（不发起 WS）。

    :returns: 规范化后的容器名（``None`` 表示默认容器）。
    :raises K8sChannelError: ``K8S_CONTAINER_FORBIDDEN``。
    """

    name = (container or "").strip() or None
    if name is None:
        return None
    if allowed_containers is None:
        return name
    allowed = {item.strip() for item in allowed_containers if item and item.strip()}
    if allowed and name not in allowed:
        raise K8sChannelError(
            "K8S_CONTAINER_FORBIDDEN",
            f"container {name!r} is not on the target pod",
        )
    return name


@dataclass
class _StreamAudit:
    """会话级审计状态：累计输出摘要，结束时投递一条 CommandEvent。"""

    mode: K8sStreamMode
    sink: CommandEventSink | None
    sequence: int
    stdout: bytearray
    stderr: bytearray
    started: bool = False
    closed: bool = False

    async def mark_started(self) -> None:
        if self.sink is None or self.started:
            return
        self.started = True
        await self.sink.emit(
            CommandEvent(
                sequence=self.sequence,
                command=f"k8s.{self.mode.value}.session_start",
                exit_code=None,
                output_excerpt="",
            )
        )
        self.sequence += 1

    async def mark_failed(self, code: str) -> None:
        if self.sink is None or self.closed:
            return
        self.closed = True
        await self.sink.emit(
            CommandEvent(
                sequence=self.sequence,
                command=f"k8s.{self.mode.value}.session_fail",
                exit_code=1,
                output_excerpt=code[:_OUTPUT_EXCERPT_LIMIT],
            )
        )

    async def mark_ended(self) -> None:
        if self.sink is None or self.closed:
            return
        self.closed = True
        excerpt = _excerpt(bytes(self.stdout), bytes(self.stderr))
        await self.sink.emit(
            CommandEvent(
                sequence=self.sequence,
                command=f"k8s.{self.mode.value}.session_end",
                exit_code=None,
                output_excerpt=excerpt,
            )
        )


class K8sStreamingSession:
    """``v4.channel.k8s.io`` 长连接会话基类（PTY / attach 共用）。

    建连后保持同一 WebSocket；:meth:`write_stdin` / :meth:`resize` / :meth:`read_output`
    在同一连接上复用。:meth:`close` 关闭连接并投递会话结束摘要。
    """

    def __init__(
        self,
        *,
        mode: K8sStreamMode,
        target: K8sTarget,
        credential: K8sCredential,
        connection: ClientConnection,
        audit: _StreamAudit,
        policy: CommandPolicyGuard,
    ) -> None:
        self.mode = mode
        self._target = target
        self._credential = credential
        self._connection = connection
        self._audit = audit
        self._policy = policy
        self._closed = False
        self._recv_lock = asyncio.Lock()

    @property
    def target(self) -> K8sTarget:
        return self._target

    @classmethod
    async def _prepare(
        cls,
        target: K8sTarget,
        scope: NamespaceScope,
        *,
        allowed_containers: Sequence[str] | None,
    ) -> tuple[K8sTarget, ssl.SSLContext]:
        assert_single_namespace(scope, target.namespace)
        assert_k8s_https_ca(target.api_server, target.server_ca)
        container = assert_container_allowed(target.container, allowed_containers)
        if container != target.container:
            target = K8sTarget(
                api_server=target.api_server,
                namespace=target.namespace,
                pod=target.pod,
                container=container,
                server_ca=target.server_ca,
            )
        return target, _build_ssl_context(target)

    @staticmethod
    def _stream_url(
        target: K8sTarget,
        *,
        kind: str,
        command_argv: Sequence[str] | None = None,
    ) -> str:
        base = target.api_server.rstrip("/")
        wss_base = "wss://" + base[len("https://") :]
        namespace = quote(target.namespace, safe="")
        pod = quote(target.pod, safe="")
        params: list[tuple[str, str]] = [
            ("stdin", "true"),
            ("stdout", "true"),
            ("stderr", "true"),
            ("tty", "true"),
        ]
        if target.container is not None:
            params.append(("container", target.container))
        if command_argv:
            for arg in command_argv:
                params.append(("command", arg))
        return f"{wss_base}/api/v1/namespaces/{namespace}/pods/{pod}/{kind}?{urlencode(params)}"

    @classmethod
    async def _connect(
        cls,
        url: str,
        credential: K8sCredential,
        ssl_context: ssl.SSLContext,
        *,
        connect_timeout: float,
    ) -> ClientConnection:
        headers = {"Authorization": f"Bearer {credential.token}"}
        try:
            return await ws_connect(
                url,
                additional_headers=headers,
                subprotocols=[Subprotocol(V4_CHANNEL_SUBPROTOCOL)],
                ssl=ssl_context,
                open_timeout=connect_timeout,
            )
        except ssl.SSLError as exc:
            raise K8sChannelError(
                "K8S_TLS_HANDSHAKE_FAILED",
                connector_failure_detail(logger, "k8s stream handshake failed", exc),
            ) from exc
        except InvalidHandshake as exc:
            raise K8sChannelError(
                "K8S_EXEC_REJECTED",
                connector_failure_detail(logger, "k8s stream rejected", exc),
            ) from exc
        except TimeoutError as exc:
            raise K8sChannelError("K8S_CONNECT_TIMEOUT", "connection timed out") from exc
        except OSError as exc:
            raise K8sChannelError(
                "K8S_CONNECT_FAILED",
                connector_failure_detail(logger, "k8s stream connect failed", exc),
            ) from exc

    async def write_stdin(self, data: bytes | str) -> None:
        """向容器 stdin 写入数据（channel 0）。"""

        if self._closed:
            raise K8sChannelError("K8S_SESSION_CLOSED", "streaming session is closed")
        payload = data.encode("utf-8") if isinstance(data, str) else data
        try:
            await self._connection.send(bytes([_CHANNEL_STDIN]) + payload)
        except ConnectionClosed as exc:
            raise K8sChannelError("K8S_SESSION_CLOSED", "streaming session closed by peer") from exc

    async def resize(self, columns: int, rows: int) -> None:
        """发送 TTY resize（channel 4，``{"Width","Height"}``）。"""

        if self._closed:
            raise K8sChannelError("K8S_SESSION_CLOSED", "streaming session is closed")
        cols = max(1, int(columns))
        rows_n = max(1, int(rows))
        body = json.dumps({"Width": cols, "Height": rows_n}).encode("utf-8")
        try:
            await self._connection.send(bytes([_CHANNEL_RESIZE]) + body)
        except ConnectionClosed as exc:
            raise K8sChannelError("K8S_SESSION_CLOSED", "streaming session closed by peer") from exc

    async def read_output(self, *, timeout: float | None = None) -> bytes:
        while not self._closed:
            data = await self._read_frame(timeout)
            if data or timeout is not None:
                return data
        return b""

    async def _read_frame(self, timeout: float | None) -> bytes:
        """读取下一帧 stdout/stderr；超时返回空字节，对端关闭则结束。"""

        if self._closed:
            return b""
        async with self._recv_lock:
            try:
                if timeout is None:
                    message = await self._connection.recv()
                else:
                    message = await asyncio.wait_for(self._connection.recv(), timeout=timeout)
            except TimeoutError:
                return b""
            except ConnectionClosedOK:
                self._closed = True
                await self._audit.mark_ended()
                return b""
            except ConnectionClosed as exc:
                raise K8sChannelError(
                    "K8S_SESSION_CLOSED", "streaming session closed by peer"
                ) from exc
        frame = message if isinstance(message, bytes) else message.encode("utf-8")
        if not frame:
            return b""
        channel, data = frame[0], frame[1:]
        if channel == _CHANNEL_STDOUT:
            self._audit.stdout.extend(data[:_OUTPUT_EXCERPT_LIMIT - len(self._audit.stdout)])
            return bytes(data)
        if channel == _CHANNEL_STDERR:
            self._audit.stderr.extend(data[:_OUTPUT_EXCERPT_LIMIT - len(self._audit.stderr)])
            return bytes(data)
        # error / 其它通道不回传给交互终端，但计入摘要侧车
        if channel == _CHANNEL_ERROR:
            self._audit.stderr.extend(data[:_OUTPUT_EXCERPT_LIMIT - len(self._audit.stderr)])
        return b""

    async def run_command(self, command_line: str) -> CommandEvent:
        """在交互壳中写入一行命令并尽量收集回显（摘要审计；不做完整 shell AST）。"""

        canonical = command_line.strip()
        decision = await self._policy.authorize(canonical)
        if not decision.allowed:
            raise K8sChannelError(
                "K8S_COMMAND_DENIED",
                decision.user_message or decision.reason_code,
                audit_event_id=decision.audit_event_id,
            )
        excerpt = bytearray()
        await self.write_stdin(canonical + "\n")
        # 短时泵取回显，避免永久挂起；真实交互以 read_output 长读为准。
        deadline = asyncio.get_running_loop().time() + 2.0
        while asyncio.get_running_loop().time() < deadline:
            chunk = await self.read_output(timeout=0.2)
            if not chunk:
                break
            excerpt.extend(chunk[:_OUTPUT_EXCERPT_LIMIT - len(excerpt)])
        event = CommandEvent(
            sequence=self._audit.sequence,
            command=canonical,
            exit_code=None,
            output_excerpt=self._policy.mask_text(_excerpt(bytes(excerpt), b"")),
        )
        self._audit.sequence += 1
        if self._audit.sink is not None:
            await self._audit.sink.emit(event)
        return event

    async def close(self) -> None:
        """关闭长连接并投递会话结束摘要；幂等。"""

        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(ConnectionClosed, OSError):
            await self._connection.close()
        await self._audit.mark_ended()

    async def __aenter__(self) -> K8sStreamingSession:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()


class K8sPtySession(K8sStreamingSession):
    """交互式 PTY：``pods/exec`` + stdin/tty + 默认 ``/bin/sh`` 长连接。"""

    @classmethod
    async def open(
        cls,
        target: K8sTarget,
        credential: K8sCredential,
        scope: NamespaceScope,
        *,
        sink: CommandEventSink | None = None,
        connect_timeout: float = 10.0,
        exec_shell: str = _DEFAULT_PTY_SHELL,
        allowed_containers: Sequence[str] | None = None,
        policy: CommandPolicyGuard | None = None,
        subject: SubjectRef | None = None,
        resource: ResourceRef | None = None,
        account_id: str = "",
        session_id: str | None = None,
        session_factory: Any = None,
        db: Any = None,
        start_sequence: int = 0,
    ) -> K8sPtySession:
        """在作用域与 TLS 约束下建立交互式 exec PTY。

        :raises K8sChannelError: namespace 越权、缺 CA、错误容器、握手/鉴权失败等；
            失败时不遗留连接，并尽量投递 ``session_fail`` 审计。
        """

        audit = _StreamAudit(
            mode=K8sStreamMode.PTY,
            sink=sink,
            sequence=start_sequence,
            stdout=bytearray(),
            stderr=bytearray(),
        )
        try:
            prepared, ssl_context = await cls._prepare(
                target, scope, allowed_containers=allowed_containers
            )
            url = cls._stream_url(prepared, kind="exec", command_argv=(exec_shell,))
            # token 仅在 header；断言 URL 无凭据痕迹由测试覆盖。
            connection = await cls._connect(
                url, credential, ssl_context, connect_timeout=connect_timeout
            )
        except K8sChannelError as exc:
            await audit.mark_failed(exc.code)
            raise
        resolved = policy or await default_command_policy_guard(
            subject=subject,
            resource=resource,
            account_id=account_id,
            session_id=session_id,
            session_factory=session_factory,
            db=db,
        )
        session = cls(
            mode=K8sStreamMode.PTY,
            target=prepared,
            credential=credential,
            connection=connection,
            audit=audit,
            policy=resolved,
        )
        await audit.mark_started()
        return session


class K8sAttachSession(K8sStreamingSession):
    """附加到容器：``pods/attach`` 最小流式（stdin/tty 对齐 PTY）。"""

    @classmethod
    async def open(
        cls,
        target: K8sTarget,
        credential: K8sCredential,
        scope: NamespaceScope,
        *,
        sink: CommandEventSink | None = None,
        connect_timeout: float = 10.0,
        allowed_containers: Sequence[str] | None = None,
        policy: CommandPolicyGuard | None = None,
        subject: SubjectRef | None = None,
        resource: ResourceRef | None = None,
        account_id: str = "",
        session_id: str | None = None,
        session_factory: Any = None,
        db: Any = None,
        start_sequence: int = 0,
    ) -> K8sAttachSession:
        """建连前校验 namespace/容器；无权限或错误容器在 WS 之前拒绝。"""

        audit = _StreamAudit(
            mode=K8sStreamMode.ATTACH,
            sink=sink,
            sequence=start_sequence,
            stdout=bytearray(),
            stderr=bytearray(),
        )
        try:
            prepared, ssl_context = await cls._prepare(
                target, scope, allowed_containers=allowed_containers
            )
            url = cls._stream_url(prepared, kind="attach")
            connection = await cls._connect(
                url, credential, ssl_context, connect_timeout=connect_timeout
            )
        except K8sChannelError as exc:
            await audit.mark_failed(exc.code)
            raise
        resolved = policy or await default_command_policy_guard(
            subject=subject,
            resource=resource,
            account_id=account_id,
            session_id=session_id,
            session_factory=session_factory,
            db=db,
        )
        session = cls(
            mode=K8sStreamMode.ATTACH,
            target=prepared,
            credential=credential,
            connection=connection,
            audit=audit,
            policy=resolved,
        )
        await audit.mark_started()
        return session
