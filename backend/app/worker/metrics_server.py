"""worker 进程的可配置 ``/metrics`` HTTP 端点（C-8，S-12/Q-06）。

默认关闭（``WORKER_METRICS_PORT=0``）。显式配置端口后绑定 ``WORKER_METRICS_HOST``
（默认 127.0.0.1），仅响应 ``GET/HEAD /metrics``，返回现有 ``metrics_registry.render()``
的 Prometheus 文本（``text/plain; version=0.0.4; charset=utf-8``）。其它路径 404、其它
方法 405。限制请求行/头大小与读取超时，避免慢速连接耗尽；不回显内部异常原文，不暴露
敏感信息。绑定失败显式抛出由调用方失败退出；随 worker 优雅关闭。

不引入额外 HTTP 框架：用 ``asyncio.start_server`` 手写最小 HTTP/1.1 解析，每请求后关闭
连接（不做 keep-alive），攻击面最小。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from app.observability.metrics import PROMETHEUS_CONTENT_TYPE, metrics_registry

logger = logging.getLogger(__name__)

METRICS_PATH = "/metrics"
# 请求行 + 全部头的字节上限。超过即拒绝，避免超大头耗尽内存。
MAX_HEADER_BYTES = 8192
# 读取请求头的超时（秒）。慢速连接在此时间内未发完头即被关闭。
HEADER_TIMEOUT_SECONDS = 5.0


class WorkerMetricsServer:
    """最小 Prometheus 抓取端点。仅 GET/HEAD /metrics。"""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        max_header_bytes: int = MAX_HEADER_BYTES,
        header_timeout_seconds: float = HEADER_TIMEOUT_SECONDS,
    ) -> None:
        self._host = host
        self._port = port
        self._max_header_bytes = max_header_bytes
        self._header_timeout_seconds = header_timeout_seconds
        self._server: asyncio.Server | None = None

    @property
    def port(self) -> int:
        """实际绑定端口（传入 0 时由系统分配后读取）。未启动时返回配置值。"""

        if self._server is not None and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self._port

    async def start(self) -> None:
        """绑定并监听。端口被占用等绑定失败显式抛出 OSError，由调用方失败退出。"""

        self._server = await asyncio.start_server(
            self._handle,
            self._host,
            self._port,
            limit=self._max_header_bytes,
        )

    async def stop(self) -> None:
        if self._server is None:
            return
        self._server.close()
        with contextlib.suppress(Exception):
            await self._server.wait_closed()
        self._server = None

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            try:
                raw = await asyncio.wait_for(
                    reader.readuntil(b"\r\n\r\n"),
                    timeout=self._header_timeout_seconds,
                )
            except asyncio.LimitOverrunError:
                await self._send(writer, 431, "Request Header Fields Too Large", b"")
                return
            except (TimeoutError, asyncio.IncompleteReadError, ConnectionError):
                with contextlib.suppress(Exception):
                    await self._send(writer, 408, "Request Timeout", b"")
                return
            request_line = raw.split(b"\r\n", 1)[0].decode("latin-1")
            parts = request_line.split(" ")
            if len(parts) < 2:
                await self._send(writer, 400, "Bad Request", b"")
                return
            method, path = parts[0].upper(), parts[1]
            if path != METRICS_PATH:
                await self._send(writer, 404, "Not Found", b"")
                return
            if method not in {"GET", "HEAD"}:
                await self._send(
                    writer, 405, "Method Not Allowed", b"", extra_headers="Allow: GET, HEAD\r\n"
                )
                return
            body = metrics_registry.render().encode("utf-8")
            await self._send(
                writer,
                200,
                "OK",
                body if method == "GET" else b"",
                content_type=PROMETHEUS_CONTENT_TYPE,
                content_length=len(body),
            )
        except Exception as exc:
            # 只记异常类名，不回显内部细节。
            logger.error("worker metrics request failed (%s)", type(exc).__name__)
        finally:
            with contextlib.suppress(Exception):
                writer.close()
                await writer.wait_closed()

    async def _send(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        reason: str,
        body: bytes,
        *,
        content_type: str = "text/plain; charset=utf-8",
        content_length: int | None = None,
        extra_headers: str = "",
    ) -> None:
        length = content_length if content_length is not None else len(body)
        head = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {length}\r\n"
            "Connection: close\r\n"
            f"{extra_headers}"
            "\r\n"
        ).encode("latin-1")
        writer.write(head + body)
        with contextlib.suppress(Exception):
            await writer.drain()