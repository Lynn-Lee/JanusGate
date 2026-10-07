"""连接器侧 Oracle TNS/Net 查询代理通道（#t71 余项：Oracle 瘦刀）。

实现 Oracle Net / TNS 线协议的 **最小可查子集**：

- TNS CONNECT / ACCEPT / REFUSE / DATA 包帧
- 建连描述符（SERVICE_NAME + 用户 CID）
- Accept 后可选 TLS（有 ``server_ca`` / ``require_tls=True`` 时 ``CERT_REQUIRED`` + hostname）
- DATA 内 JanusGate Oracle 查询子集：AUTH + 一条 QUERY + 关连

把每条 SQL 映射为对齐 #t46 命令事件管线的
:class:`~app.connectors.ssh_channel.CommandEvent`。纯 Python ``asyncio`` 实现，
不 fork ``sqlplus``、不以 ``oracledb`` / ``cx_Oracle`` 代执行当通道。

安全约束由 ``tests/connectors/test_oracle_proxy.py`` 证明关闭：

- **SQL 执行前策略**：``DENY`` / ``REVIEW`` 在建连之前阻断，远端收不到查询。
- **TLS 强校验**：有 ``server_ca`` / ``require_tls=True`` 时 Accept 后 ``start_tls``；
  必须预置 CA，``check_hostname`` + ``CERT_REQUIRED``，拒绝 TOFU。
- **凭据仅内存**：密码不经命令行 / URL；:class:`OracleCredential` 的 ``repr`` 屏蔽密码。
- **结果脱敏**：查询输出经 :meth:`CommandPolicyGuard.mask_text`（#t65）。
- **Auth fail-closed**：坏凭据 / REFUSE 稳定失败，无半开连接。

已知边界：不实现完整 TTC / OAUTH / Redirect / 游标 / prepared / 列级 AST；
内层 AUTH/QUERY 为与本仓库假 server 对齐的 JanusGate 子集（真 Oracle TTC 另记环境约束，对标 SQL Server 刀）。
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import ssl
import struct
from dataclasses import dataclass, field
from typing import Any

from app.connectors.command_policy import CommandPolicyGuard, default_command_policy_guard
from app.connectors.db_channel_errors import (
    DB_CONNECT_DENIED_COPY,
    DB_TLS_CA_DENIED_COPY,
    DbChannelError,
    merge_output_excerpt,
)
from app.connectors.ssh_channel import CommandEvent, CommandEventSink
from app.policy.schemas import ResourceRef, SubjectRef

PROTOCOL = "oracle"

# TNS packet types (Oracle Net)
_TNS_CONNECT = 0x01
_TNS_ACCEPT = 0x02
_TNS_ACK = 0x03
_TNS_REFUSE = 0x04
_TNS_DATA = 0x06

# CONNECT/ACCEPT flag: request or offer TLS after Accept
_FLAG_TLS = 0x00000001

# JanusGate inner DATA magic / message types
_JG_MAGIC = b"JGOR"
_JG_AUTH_REQ = 1
_JG_AUTH_RESP = 2
_JG_QUERY_REQ = 3
_JG_QUERY_RESP = 4

_CONNECT_BODY_PREFIX = 12  # data_offset(2)+data_len(2)+flags(4)+version(4)
_PASSWORD_XOR = 0x5A


class OracleChannelError(DbChannelError):
    """Oracle 代理通道错误（稳定错误码前缀 ``ORACLE_``）。"""


@dataclass(frozen=True)
class OracleTarget:
    """Oracle 连接目标。

    :param host: 数据库主机地址。
    :param port: 数据库端口（默认 1521）。
    :param service: 服务名 / SERVICE_NAME（空则 ``ORCL``）。
    :param username: 登录用户。
    :param require_tls: 为 ``True`` 时 Accept 后强制 TLS 且须提供 ``server_ca``。
    :param server_ca: TLS 校验用 CA PEM；``require_tls=True`` 时必填。
    """

    host: str
    port: int
    service: str
    username: str
    require_tls: bool = False
    server_ca: str | None = None


@dataclass(frozen=True)
class OracleCredential:
    """Oracle 密码凭据，仅内存持有。"""

    password: str = field(repr=False)

    def __post_init__(self) -> None:
        if not self.password:
            raise OracleChannelError(
                "ORACLE_CREDENTIAL_MISSING",
                DB_CONNECT_DENIED_COPY,
            )

    def __repr__(self) -> str:  # pragma: no cover - 简单的敏感信息屏蔽
        return "OracleCredential(password=<redacted>)"


def _tls_server_hostname(host: str) -> str:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    return host


def _build_ssl_context(target: OracleTarget) -> ssl.SSLContext | None:
    if not target.require_tls:
        return None
    ca = (target.server_ca or "").strip()
    if not ca:
        raise OracleChannelError(
            "ORACLE_TLS_CA_MISSING",
            DB_TLS_CA_DENIED_COPY,
        )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    try:
        context.load_verify_locations(cadata=ca)
    except ssl.SSLError as exc:
        raise OracleChannelError(
            "ORACLE_TLS_CA_INVALID",
            DB_TLS_CA_DENIED_COPY,
        ) from exc
    return context


def _obfuscate_password(password: str) -> bytes:
    """线协议口令混淆（非密码学；仅避免明文落盘/日志）。"""

    raw = password.encode("utf-8")
    return bytes(b ^ _PASSWORD_XOR for b in raw)


def _deobfuscate_password(blob: bytes) -> str:
    return bytes(b ^ _PASSWORD_XOR for b in blob).decode("utf-8", errors="replace")


def _pack_tns(msg_type: int, payload: bytes) -> bytes:
    length = 8 + len(payload)
    header = struct.pack("!HHBBH", length, 0, msg_type & 0xFF, 0, 0)
    return header + payload


async def _read_tns_message(
    reader: asyncio.StreamReader,
) -> tuple[int, bytes]:
    """读一个完整 TNS 包（length 含 8 字节头）。"""

    header = await reader.readexactly(8)
    length, _checksum, msg_type, _reserved, _hdr_cksum = struct.unpack("!HHBBH", header)
    if length < 8:
        raise OracleChannelError("ORACLE_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
    body = await reader.readexactly(length - 8)
    return int(msg_type), body


def _build_connect_data(*, host: str, port: int, service: str, username: str) -> str:
    return (
        "(DESCRIPTION="
        f"(ADDRESS=(PROTOCOL=tcp)(HOST={host})(PORT={port}))"
        f"(CONNECT_DATA=(SERVICE_NAME={service})"
        f"(CID=(PROGRAM=JanusGate)(HOST=janusgate)(USER={username}))))"
    )


def _build_connect_payload(
    *, host: str, port: int, service: str, username: str, request_tls: bool
) -> bytes:
    connect_data = _build_connect_data(
        host=host, port=port, service=service, username=username
    ).encode("ascii", errors="replace")
    data_offset = 8 + _CONNECT_BODY_PREFIX
    flags = _FLAG_TLS if request_tls else 0
    version = 0x01380000
    return struct.pack("!HHII", data_offset, len(connect_data), flags, version) + connect_data


def _parse_connect_flags(payload: bytes) -> int:
    if len(payload) < 8:
        return 0
    _data_offset, _data_len, flags = struct.unpack_from("!HHI", payload, 0)
    return int(flags)


def _parse_connect_data(payload: bytes) -> str:
    if len(payload) < 4:
        return ""
    data_offset, data_len = struct.unpack_from("!HH", payload, 0)
    body_off = int(data_offset) - 8
    if body_off < 0 or body_off + int(data_len) > len(payload):
        return payload[_CONNECT_BODY_PREFIX:].decode("ascii", errors="replace")
    return payload[body_off : body_off + int(data_len)].decode("ascii", errors="replace")


def _build_accept_payload(*, offer_tls: bool) -> bytes:
    banner = b"JanusGate-Oracle-NS"
    data_offset = 8 + _CONNECT_BODY_PREFIX
    flags = _FLAG_TLS if offer_tls else 0
    version = 0x01380000
    return struct.pack("!HHII", data_offset, len(banner), flags, version) + banner


def _parse_accept_flags(payload: bytes) -> int:
    if len(payload) < 8:
        return 0
    _o, _l, flags = struct.unpack_from("!HHI", payload, 0)
    return int(flags)


def _build_refuse_payload(reason: str = "refused") -> bytes:
    msg = reason.encode("utf-8", errors="replace")[:200]
    return struct.pack("!H", len(msg)) + msg


def _parse_refuse_reason(payload: bytes) -> str:
    if len(payload) < 2:
        return "refused"
    (length,) = struct.unpack_from("!H", payload, 0)
    return payload[2 : 2 + length].decode("utf-8", errors="replace") or "refused"


def _pack_data(inner: bytes) -> bytes:
    return struct.pack("!H", 0) + inner


def _unpack_data(payload: bytes) -> bytes:
    if len(payload) < 2:
        raise OracleChannelError("ORACLE_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
    return payload[2:]


def _build_auth_req(*, username: str, service: str, password: str) -> bytes:
    user_b = username.encode("utf-8")
    svc_b = service.encode("utf-8")
    pwd_b = _obfuscate_password(password)
    return (
        _JG_MAGIC
        + bytes([_JG_AUTH_REQ])
        + struct.pack("!H", len(user_b))
        + user_b
        + struct.pack("!H", len(svc_b))
        + svc_b
        + struct.pack("!H", len(pwd_b))
        + pwd_b
    )


def _parse_auth_req(inner: bytes) -> tuple[str, str, str]:
    if len(inner) < 5 or inner[:4] != _JG_MAGIC or inner[4] != _JG_AUTH_REQ:
        raise OracleChannelError("ORACLE_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
    idx = 5

    def _read_str() -> str:
        nonlocal idx
        if idx + 2 > len(inner):
            raise OracleChannelError("ORACLE_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
        (n,) = struct.unpack_from("!H", inner, idx)
        idx += 2
        if idx + n > len(inner):
            raise OracleChannelError("ORACLE_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
        val = inner[idx : idx + n].decode("utf-8", errors="replace")
        idx += n
        return val

    user = _read_str()
    service = _read_str()
    if idx + 2 > len(inner):
        raise OracleChannelError("ORACLE_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
    (n,) = struct.unpack_from("!H", inner, idx)
    idx += 2
    pwd_blob = inner[idx : idx + n]
    return user, service, _deobfuscate_password(pwd_blob)


def _build_auth_resp(*, ok: bool, message: str = "") -> bytes:
    msg = message.encode("utf-8", errors="replace")[:500]
    return _JG_MAGIC + bytes([_JG_AUTH_RESP, 0 if ok else 1]) + struct.pack("!H", len(msg)) + msg


def _parse_auth_resp(inner: bytes) -> None:
    if len(inner) < 7 or inner[:4] != _JG_MAGIC or inner[4] != _JG_AUTH_RESP:
        raise OracleChannelError("ORACLE_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
    status = inner[5]
    if status != 0:
        raise OracleChannelError("ORACLE_AUTH_FAILED", DB_CONNECT_DENIED_COPY)


def _build_query_req(sql: str) -> bytes:
    raw = sql.encode("utf-8")
    return _JG_MAGIC + bytes([_JG_QUERY_REQ]) + struct.pack("!I", len(raw)) + raw


def _parse_query_req(inner: bytes) -> str:
    if len(inner) < 9 or inner[:4] != _JG_MAGIC or inner[4] != _JG_QUERY_REQ:
        raise OracleChannelError("ORACLE_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
    (n,) = struct.unpack_from("!I", inner, 5)
    return inner[9 : 9 + n].decode("utf-8", errors="replace")


def _build_query_resp(*, exit_code: int, stdout: str, stderr: str = "") -> bytes:
    out_b = stdout.encode("utf-8", errors="replace")
    err_b = stderr.encode("utf-8", errors="replace")
    return (
        _JG_MAGIC
        + bytes([_JG_QUERY_RESP, exit_code & 0xFF])
        + struct.pack("!I", len(out_b))
        + out_b
        + struct.pack("!I", len(err_b))
        + err_b
    )


def _parse_query_resp(inner: bytes) -> tuple[str, str, int | None]:
    if len(inner) < 10 or inner[:4] != _JG_MAGIC or inner[4] != _JG_QUERY_RESP:
        raise OracleChannelError("ORACLE_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
    exit_code = int(inner[5])
    idx = 6
    if idx + 4 > len(inner):
        raise OracleChannelError("ORACLE_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
    (n_out,) = struct.unpack_from("!I", inner, idx)
    idx += 4
    stdout = inner[idx : idx + n_out].decode("utf-8", errors="replace")
    idx += n_out
    if idx + 4 > len(inner):
        return stdout, "", exit_code
    (n_err,) = struct.unpack_from("!I", inner, idx)
    idx += 4
    stderr = inner[idx : idx + n_err].decode("utf-8", errors="replace")
    return stdout, stderr, exit_code


class OracleQueryChannel:
    """已授权的 Oracle 单查询通道。"""

    def __init__(
        self,
        target: OracleTarget,
        credential: OracleCredential,
        *,
        ssl_context: ssl.SSLContext | None,
        connect_timeout: float,
        policy: CommandPolicyGuard,
    ) -> None:
        self._target = target
        self._credential = credential
        self._ssl = ssl_context
        self._connect_timeout = connect_timeout
        self._policy = policy

    @classmethod
    async def open(
        cls,
        target: OracleTarget,
        credential: OracleCredential,
        *,
        connect_timeout: float = 10.0,
        policy: CommandPolicyGuard | None = None,
        subject: SubjectRef | None = None,
        resource: ResourceRef | None = None,
        account_id: str = "",
        session_id: str | None = None,
        session_factory: Any = None,
        db: Any = None,
    ) -> OracleQueryChannel:
        """准备通道：校验 TLS 约束并解析策略守卫；真正的 TCP 连接在执行查询时建立。"""

        ssl_context = _build_ssl_context(target)
        return cls(
            target,
            credential,
            ssl_context=ssl_context,
            connect_timeout=connect_timeout,
            policy=policy
            or await default_command_policy_guard(
                subject=subject,
                resource=resource,
                account_id=account_id,
                session_id=session_id,
                session_factory=session_factory,
                db=db,
            ),
        )

    async def run_query(
        self,
        sql: str,
        sink: CommandEventSink,
        *,
        sequence: int,
    ) -> CommandEvent:
        """执行一条查询：先策略判定，再连远端，结果脱敏后投递命令事件。"""

        decision = await self._policy.authorize(sql)
        if not decision.allowed:
            raise OracleChannelError(
                "ORACLE_COMMAND_DENIED",
                DB_CONNECT_DENIED_COPY,
                audit_event_id=decision.audit_event_id,
            )
        try:
            stdout, stderr, exit_code = await self._execute_query(sql)
        except ssl.SSLError as exc:
            raise OracleChannelError(
                "ORACLE_TLS_HANDSHAKE_FAILED",
                DB_CONNECT_DENIED_COPY,
            ) from exc
        except TimeoutError as exc:
            raise OracleChannelError(
                "ORACLE_CONNECT_TIMEOUT",
                DB_CONNECT_DENIED_COPY,
            ) from exc
        except OSError as exc:
            raise OracleChannelError(
                "ORACLE_CONNECT_FAILED",
                DB_CONNECT_DENIED_COPY,
            ) from exc

        event = CommandEvent(
            sequence=sequence,
            command=sql,
            exit_code=exit_code,
            output_excerpt=self._policy.mask_text(merge_output_excerpt(stdout, stderr)),
        )
        await sink.emit(event)
        return event

    async def run_script(
        self,
        statements: list[str],
        sink: CommandEventSink,
        *,
        start_sequence: int = 0,
    ) -> list[CommandEvent]:
        events: list[CommandEvent] = []
        for offset, sql in enumerate(statements):
            events.append(await self.run_query(sql, sink, sequence=start_sequence + offset))
        return events

    async def close(self) -> None:
        return None

    async def _execute_query(self, sql: str) -> tuple[str, str, int | None]:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self._target.host, self._target.port),
            timeout=self._connect_timeout,
        )
        try:
            service = (self._target.service or "").strip() or "ORCL"
            connect_payload = _build_connect_payload(
                host=self._target.host,
                port=self._target.port,
                service=service,
                username=self._target.username,
                request_tls=self._ssl is not None,
            )
            writer.write(_pack_tns(_TNS_CONNECT, connect_payload))
            await writer.drain()

            msg_type, resp = await _read_tns_message(reader)
            if msg_type == _TNS_REFUSE:
                raise OracleChannelError("ORACLE_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
            if msg_type != _TNS_ACCEPT:
                raise OracleChannelError("ORACLE_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)

            server_flags = _parse_accept_flags(resp)
            if self._ssl is not None:
                if not (server_flags & _FLAG_TLS):
                    raise OracleChannelError(
                        "ORACLE_TLS_NOT_AVAILABLE",
                        DB_CONNECT_DENIED_COPY,
                    )
                await writer.start_tls(
                    self._ssl,
                    server_hostname=_tls_server_hostname(self._target.host),
                )

            writer.write(
                _pack_tns(
                    _TNS_DATA,
                    _pack_data(
                        _build_auth_req(
                            username=self._target.username,
                            service=service,
                            password=self._credential.password,
                        )
                    ),
                )
            )
            await writer.drain()
            msg_type, auth_body = await _read_tns_message(reader)
            if msg_type == _TNS_REFUSE:
                raise OracleChannelError("ORACLE_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
            if msg_type != _TNS_DATA:
                raise OracleChannelError("ORACLE_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
            _parse_auth_resp(_unpack_data(auth_body))

            writer.write(_pack_tns(_TNS_DATA, _pack_data(_build_query_req(sql))))
            await writer.drain()
            msg_type, query_body = await _read_tns_message(reader)
            if msg_type != _TNS_DATA:
                raise OracleChannelError("ORACLE_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
            return _parse_query_resp(_unpack_data(query_body))
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), timeout=2)
