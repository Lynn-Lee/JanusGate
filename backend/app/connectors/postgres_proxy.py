"""连接器侧 PostgreSQL Simple Query 代理通道（#t71：数据库协议代理）。

实现 PostgreSQL 前端/后端协议的 **Simple Query**（``Q`` 消息）子集，以及：

- ``AuthenticationCleartextPassword``（auth_type=3）
- ``AuthenticationSASL`` / SCRAM-SHA-256（auth_type=10/11/12）

把每条 SQL 映射为对齐 #t46 命令事件管线的
:class:`~app.connectors.ssh_channel.CommandEvent`。纯 Python ``asyncio`` 实现，不 fork
``psql``、不依赖 ``psycopg`` / ``asyncpg``。

安全约束由 ``tests/connectors/test_postgres_proxy.py`` 证明关闭：

- **SQL 执行前策略**：``DENY`` / ``REVIEW`` 在建连之前阻断，远端收不到查询。
- **TLS 强校验**：``require_tls=True`` 时先发 SSLRequest，再 ``start_tls``；必须预置 CA，
  ``check_hostname`` + ``CERT_REQUIRED``，拒绝 TOFU。
- **凭据仅内存**：密码不经命令行 / URL；:class:`PostgresCredential` 的 ``repr`` 屏蔽密码。
- **结果脱敏**：查询输出经 :meth:`CommandPolicyGuard.mask_text`（#t65 ``PolicyDecisionService.mask``）。
- **Auth fail-closed**：未实现的认证类型抛 ``PG_AUTH_UNSUPPORTED``，无半开连接。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import ipaddress
import secrets
import ssl
import struct
import unicodedata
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

PROTOCOL = "postgresql"

_PROTOCOL_VERSION = 196608
_SSL_REQUEST_CODE = 80877103
_MSG_AUTH_REQUEST = b"R"
_MSG_PASSWORD = b"p"
_MSG_QUERY = b"Q"
_MSG_DATA_ROW = b"D"
_MSG_COMMAND_COMPLETE = b"C"
_MSG_ERROR = b"E"
_MSG_READY = b"Z"

_AUTH_OK = 0
_AUTH_CLEARTEXT = 3
_AUTH_SASL = 10
_AUTH_SASL_CONTINUE = 11
_AUTH_SASL_FINAL = 12

_SCRAM_SHA_256 = "SCRAM-SHA-256"
_SCRAM_GS2_HEADER = b"n,,"


class PostgresChannelError(DbChannelError):
    """PostgreSQL 代理通道错误（稳定错误码前缀 ``PG_``）。"""


@dataclass(frozen=True)
class PostgresTarget:
    """PostgreSQL 连接目标。

    :param host: 数据库主机地址。
    :param port: 数据库端口。
    :param database: 连接的数据库名。
    :param username: 数据库角色名。
    :param require_tls: 为 ``True`` 时强制 TLS 且须提供 ``server_ca``。
    :param server_ca: TLS 校验用 CA PEM；``require_tls=True`` 时必填。
    """

    host: str
    port: int
    database: str
    username: str
    require_tls: bool = False
    server_ca: str | None = None


@dataclass(frozen=True)
class PostgresCredential:
    """PostgreSQL 密码凭据，仅内存持有。"""

    password: str = field(repr=False)

    def __post_init__(self) -> None:
        if not self.password:
            raise PostgresChannelError(
                "PG_CREDENTIAL_MISSING",
                DB_CONNECT_DENIED_COPY,
            )

    def __repr__(self) -> str:  # pragma: no cover - 简单的敏感信息屏蔽
        return "PostgresCredential(password=<redacted>)"


def _pack_message(msg_type: bytes, payload: bytes) -> bytes:
    return msg_type + struct.pack("!I", len(payload) + 4) + payload


def _build_startup_message(username: str, database: str) -> bytes:
    body = struct.pack("!I", _PROTOCOL_VERSION)
    for key, value in (("user", username), ("database", database), ("client_encoding", "UTF8")):
        body += key.encode("utf-8") + b"\x00" + value.encode("utf-8") + b"\x00"
    body += b"\x00"
    return struct.pack("!I", len(body) + 4) + body


async def _read_message(reader: asyncio.StreamReader) -> tuple[bytes, bytes]:
    msg_type = await reader.readexactly(1)
    (length,) = struct.unpack("!I", await reader.readexactly(4))
    payload = await reader.readexactly(length - 4)
    return msg_type, payload


def _parse_error(payload: bytes) -> str:
    """解析 ErrorResponse 字段：单字节类型 + NUL 结尾字符串。"""

    parts: list[str] = []
    idx = 0
    while idx < len(payload):
        field_type = payload[idx]
        idx += 1
        if field_type == 0:
            break
        end = payload.find(b"\x00", idx)
        if end == -1:
            break
        value = payload[idx:end].decode("utf-8", errors="replace")
        idx = end + 1
        if chr(field_type) in {"M", "D", "H"}:
            parts.append(value)
    return "; ".join(parts) if parts else "query failed"


def _parse_data_row(payload: bytes) -> str:
    if len(payload) < 2:
        return ""
    column_count = struct.unpack("!h", payload[:2])[0]
    idx = 2
    values: list[str] = []
    for _ in range(column_count):
        (col_len,) = struct.unpack("!i", payload[idx : idx + 4])
        idx += 4
        if col_len == -1:
            values.append("NULL")
            continue
        values.append(payload[idx : idx + col_len].decode("utf-8", errors="replace"))
        idx += col_len
    return "\t".join(values)


def _parse_command_complete(payload: bytes) -> tuple[int | None, str]:
    tag = payload.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
    return 0, tag


def _tls_server_hostname(host: str) -> str:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    return host


def _build_ssl_context(target: PostgresTarget) -> ssl.SSLContext | None:
    if not target.require_tls:
        return None
    ca = (target.server_ca or "").strip()
    if not ca:
        raise PostgresChannelError(
            "PG_TLS_CA_MISSING",
            DB_TLS_CA_DENIED_COPY,
        )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    try:
        context.load_verify_locations(cadata=ca)
    except ssl.SSLError as exc:
        raise PostgresChannelError("PG_TLS_CA_INVALID", DB_TLS_CA_DENIED_COPY) from exc
    return context


def _saslprep_password(password: str) -> str:
    """PostgreSQL 风格：合法 UTF-8 时做 NFC；否则退回原串（与服务端存口令语义对齐）。"""

    try:
        normalized = unicodedata.normalize("NFKC", password)
    except Exception:
        return password
    return normalized


def _scram_hi(password: bytes, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password, salt, iterations)


def _scram_hmac(key: bytes, msg: bytes) -> bytes:
    return hmac.new(key, msg, hashlib.sha256).digest()


def _scram_h(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def _scram_xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b, strict=True))


def _parse_sasl_mechanisms(payload: bytes) -> list[str]:
    """AuthenticationSASL 载荷：NUL 分隔机制名，空串结尾。"""

    mechanisms: list[str] = []
    for part in payload.split(b"\x00"):
        if not part:
            break
        mechanisms.append(part.decode("ascii", errors="replace"))
    return mechanisms


def _build_sasl_initial_response(mechanism: str, client_first: bytes) -> bytes:
    body = mechanism.encode("ascii") + b"\x00"
    body += struct.pack("!i", len(client_first))
    body += client_first
    return body


@dataclass
class _ScramClientState:
    client_nonce: bytes
    client_first_bare: bytes
    client_first: bytes
    server_first: bytes | None = None
    server_nonce: bytes | None = None
    salt_b64: bytes | None = None
    iterations: int | None = None
    server_key: bytes | None = None
    auth_message: bytes | None = None


def _scram_start() -> _ScramClientState:
    nonce = base64.b64encode(secrets.token_bytes(18))
    bare = b"n=,r=" + nonce
    return _ScramClientState(
        client_nonce=nonce,
        client_first_bare=bare,
        client_first=_SCRAM_GS2_HEADER + bare,
    )


def _scram_parse_server_first(state: _ScramClientState, server_first: bytes) -> None:
    attrs: dict[bytes, bytes] = {}
    for part in server_first.split(b","):
        if len(part) < 2 or part[1:2] != b"=":
            raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
        attrs[part[:1]] = part[2:]
    server_nonce = attrs.get(b"r")
    salt_b64 = attrs.get(b"s")
    iterations_raw = attrs.get(b"i")
    if not server_nonce or not salt_b64 or not iterations_raw:
        raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
    if not server_nonce.startswith(state.client_nonce):
        raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
    try:
        iterations = int(iterations_raw)
    except ValueError as exc:
        raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY) from exc
    if iterations < 1:
        raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
    state.server_first = server_first
    state.server_nonce = server_nonce
    state.salt_b64 = salt_b64
    state.iterations = iterations


def _scram_client_final(state: _ScramClientState, password: str) -> bytes:
    if (
        state.server_first is None
        or state.server_nonce is None
        or state.salt_b64 is None
        or state.iterations is None
    ):
        raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
    try:
        salt = base64.b64decode(state.salt_b64)
    except Exception as exc:
        raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY) from exc
    normalized = _saslprep_password(password)
    salted = _scram_hi(normalized.encode("utf-8"), salt, state.iterations)
    client_key = _scram_hmac(salted, b"Client Key")
    stored_key = _scram_h(client_key)
    server_key = _scram_hmac(salted, b"Server Key")
    cbind_b64 = base64.b64encode(_SCRAM_GS2_HEADER)
    client_final_without_proof = b"c=" + cbind_b64 + b",r=" + state.server_nonce
    auth_message = state.client_first_bare + b"," + state.server_first + b"," + client_final_without_proof
    client_signature = _scram_hmac(stored_key, auth_message)
    client_proof = _scram_xor(client_key, client_signature)
    state.server_key = server_key
    state.auth_message = auth_message
    return client_final_without_proof + b",p=" + base64.b64encode(client_proof)


def _scram_verify_server_final(state: _ScramClientState, server_final: bytes) -> None:
    if state.server_key is None or state.auth_message is None:
        raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
    if server_final.startswith(b"e="):
        raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
    attrs: dict[bytes, bytes] = {}
    for part in server_final.split(b","):
        if len(part) < 2 or part[1:2] != b"=":
            continue
        attrs[part[:1]] = part[2:]
    verifier = attrs.get(b"v")
    if verifier is None:
        raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
    expected = base64.b64encode(_scram_hmac(state.server_key, state.auth_message))
    if not hmac.compare_digest(verifier, expected):
        raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY)


class PostgresQueryChannel:
    """已授权的 PostgreSQL Simple Query 通道。"""

    def __init__(
        self,
        target: PostgresTarget,
        credential: PostgresCredential,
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
        target: PostgresTarget,
        credential: PostgresCredential,
        *,
        connect_timeout: float = 10.0,
        policy: CommandPolicyGuard | None = None,
        subject: SubjectRef | None = None,
        resource: ResourceRef | None = None,
        account_id: str = "",
        session_id: str | None = None,
        session_factory: Any = None,
        db: Any = None,
    ) -> PostgresQueryChannel:
        """准备通道：校验 TLS 约束并解析策略守卫；真正的 TCP 连接在执行查询时建立。

        :raises PostgresChannelError: 缺 CA（``PG_TLS_CA_MISSING``）或 CA 无法解析。
        """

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
        """执行一条 Simple Query：先策略判定，再连远端，结果脱敏后投递命令事件。"""

        decision = await self._policy.authorize(sql)
        if not decision.allowed:
            raise PostgresChannelError(
                "PG_COMMAND_DENIED",
                DB_CONNECT_DENIED_COPY,
                audit_event_id=decision.audit_event_id,
            )
        try:
            stdout, stderr, exit_code = await self._execute_simple_query(sql)
        except ssl.SSLError as exc:
            raise PostgresChannelError("PG_TLS_HANDSHAKE_FAILED", DB_CONNECT_DENIED_COPY) from exc
        except TimeoutError as exc:
            raise PostgresChannelError("PG_CONNECT_TIMEOUT", DB_CONNECT_DENIED_COPY) from exc
        except OSError as exc:
            raise PostgresChannelError("PG_CONNECT_FAILED", DB_CONNECT_DENIED_COPY) from exc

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

    async def _execute_simple_query(self, sql: str) -> tuple[str, str, int | None]:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self._target.host, self._target.port),
            timeout=self._connect_timeout,
        )
        try:
            if self._ssl is not None:
                writer.write(struct.pack("!II", 8, _SSL_REQUEST_CODE))
                await writer.drain()
                response = await reader.readexactly(1)
                if response != b"S":
                    raise PostgresChannelError(
                        "PG_TLS_NOT_AVAILABLE",
                        DB_CONNECT_DENIED_COPY,
                    )
                await writer.start_tls(
                    self._ssl,
                    server_hostname=_tls_server_hostname(self._target.host),
                )
            writer.write(_build_startup_message(self._target.username, self._target.database))
            await writer.drain()
            await self._complete_startup(reader, writer)
            writer.write(_pack_message(_MSG_QUERY, sql.encode("utf-8") + b"\x00"))
            await writer.drain()
            return await self._read_query_results(reader)
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), timeout=2)

    async def _complete_startup(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        scram: _ScramClientState | None = None
        while True:
            msg_type, payload = await _read_message(reader)
            if msg_type == _MSG_AUTH_REQUEST:
                if len(payload) < 4:
                    raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
                (auth_type,) = struct.unpack("!I", payload[:4])
                if auth_type == _AUTH_OK:
                    continue
                if auth_type == _AUTH_CLEARTEXT:
                    writer.write(
                        _pack_message(
                            _MSG_PASSWORD,
                            self._credential.password.encode("utf-8") + b"\x00",
                        )
                    )
                    await writer.drain()
                    continue
                if auth_type == _AUTH_SASL:
                    mechanisms = _parse_sasl_mechanisms(payload[4:])
                    if _SCRAM_SHA_256 not in mechanisms:
                        raise PostgresChannelError(
                            "PG_AUTH_UNSUPPORTED",
                            DB_CONNECT_DENIED_COPY,
                        )
                    scram = _scram_start()
                    writer.write(
                        _pack_message(
                            _MSG_PASSWORD,
                            _build_sasl_initial_response(_SCRAM_SHA_256, scram.client_first),
                        )
                    )
                    await writer.drain()
                    continue
                if auth_type == _AUTH_SASL_CONTINUE:
                    if scram is None:
                        raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
                    _scram_parse_server_first(scram, payload[4:])
                    client_final = _scram_client_final(scram, self._credential.password)
                    writer.write(_pack_message(_MSG_PASSWORD, client_final))
                    await writer.drain()
                    continue
                if auth_type == _AUTH_SASL_FINAL:
                    if scram is None:
                        raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
                    _scram_verify_server_final(scram, payload[4:])
                    continue
                raise PostgresChannelError(
                    "PG_AUTH_UNSUPPORTED",
                    DB_CONNECT_DENIED_COPY,
                )
            if msg_type == _MSG_ERROR:
                raise PostgresChannelError("PG_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
            if msg_type == _MSG_READY:
                return

    async def _read_query_results(
        self, reader: asyncio.StreamReader
    ) -> tuple[str, str, int | None]:
        rows: list[str] = []
        stderr = ""
        exit_code: int | None = 0
        complete_tag = ""
        while True:
            msg_type, payload = await _read_message(reader)
            if msg_type == _MSG_DATA_ROW:
                rows.append(_parse_data_row(payload))
            elif msg_type == _MSG_COMMAND_COMPLETE:
                exit_code, complete_tag = _parse_command_complete(payload)
            elif msg_type == _MSG_ERROR:
                stderr = _parse_error(payload)
                exit_code = 1
            elif msg_type == _MSG_READY:
                stdout = "\n".join(rows)
                if complete_tag and not rows:
                    stdout = complete_tag
                return stdout, stderr, exit_code
