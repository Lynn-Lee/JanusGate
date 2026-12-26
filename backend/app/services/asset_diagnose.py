"""资产连通性分步诊断：dns → network/port（一次 TCP 握手推导两项）。

地址安全策略与 ``AssetService.test_connection`` 一致：解析出任一私网/回环地址即拒绝，
不发起连接。每一步和整体都有超时；返回文本只含固定说明，不带套接字原文。
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from contextlib import suppress
from time import monotonic
from typing import Literal

from pydantic import BaseModel

from app.services.asset import _is_private_ip

DNS_TIMEOUT_SECONDS = 3.0
TCP_TIMEOUT_SECONDS = 5.0
OVERALL_TIMEOUT_SECONDS = 10.0
_MAX_TARGETS = 4

StepName = Literal["network", "dns", "port", "auth", "permission"]
StepStatus = Literal["ok", "warn", "fail", "skipped"]
STEP_ORDER: tuple[StepName, ...] = ("network", "dns", "port", "auth", "permission")


class DiagnoseStep(BaseModel):
    step: StepName
    status: StepStatus
    duration_ms: float
    detail: str
    fix_hint: str | None = None


def step(
    name: StepName, status: StepStatus, detail: str, fix_hint: str | None = None,
    *, started: float | None = None,
) -> DiagnoseStep:
    duration = 0.0 if started is None else round((monotonic() - started) * 1000, 1)
    return DiagnoseStep(
        step=name, status=status, detail=detail, fix_hint=fix_hint, duration_ms=duration
    )


async def _resolve(address: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(address, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


async def _open(ip: str, port: int) -> None:
    _, writer = await asyncio.open_connection(ip, port)
    writer.close()
    with suppress(OSError):
        await writer.wait_closed()


async def probe_dns(steps: dict[StepName, DiagnoseStep], address: str, port: int) -> list[str]:
    started = monotonic()
    try:
        ipaddress.ip_address(address)
    except ValueError:
        pass
    else:
        steps["dns"] = step("dns", "ok", "地址是 IP，无需解析", started=started)
        return [address]
    try:
        async with asyncio.timeout(DNS_TIMEOUT_SECONDS):
            targets = await _resolve(address, port)
    except TimeoutError:
        steps["dns"] = step("dns", "fail", "域名解析超时", "检查 DNS 服务器可用性", started=started)
        return []
    except (OSError, UnicodeError):
        targets = []
    if not targets:
        steps["dns"] = step("dns", "fail", "域名无法解析", "核对资产地址和 DNS 记录", started=started)
        return []
    steps["dns"] = step("dns", "ok", f"解析到 {len(targets)} 个地址", started=started)
    return targets


async def probe_tcp(steps: dict[StepName, DiagnoseStep], targets: list[str], port: int) -> None:
    started = monotonic()
    if any(_is_private_ip(ip) for ip in targets):
        steps["network"] = step(
            "network", "fail", "SSRF protection: private/internal IP blocked",
            "控制面不直接探测私网或回环地址，请通过连接器或网关账号校验", started=started,
        )
        steps["port"] = step("port", "skipped", "未发起连接")
        return
    refused = False
    for ip in targets[:_MAX_TARGETS]:
        try:
            async with asyncio.timeout(TCP_TIMEOUT_SECONDS / min(len(targets), _MAX_TARGETS)):
                await _open(ip, port)
        except ConnectionRefusedError:
            refused = True
        except OSError:
            continue
        else:
            steps["network"] = step("network", "ok", "目标主机可达", started=started)
            steps["port"] = step("port", "ok", f"端口 {port} 已开放", started=started)
            return
    if refused:
        steps["network"] = step("network", "ok", "目标主机可达", started=started)
        steps["port"] = step(
            "port", "fail", f"端口 {port} 拒绝连接", "确认服务已启动且端口配置正确", started=started
        )
        return
    steps["network"] = step(
        "network", "fail", "连接超时或网络不可达", "检查路由、防火墙和安全组", started=started
    )
    steps["port"] = step("port", "skipped", "网络不可达，未能判断端口状态")
