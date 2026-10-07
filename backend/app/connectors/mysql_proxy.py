"""连接器侧 MySQL COM_QUERY 代理通道（#t71：数据库协议代理）。

实现 MySQL 4.1+ 线协议的 **COM_QUERY**（``0x03``）子集，以及：

- ``mysql_native_password``
- ``caching_sha2_password``（握手声明与 Auth Switch；fast / full auth）

把每条 SQL 映射为对齐 #t46 命令事件管线的 :class:`~app.connectors.ssh_channel.CommandEvent`。
纯 Python ``asyncio`` 实现，不 fork ``mysql`` 客户端、不依赖 ``mysqlclient`` / ``PyMySQL``。

``caching_sha2_password`` full auth：

- **已 TLS**：口令以 NUL 结尾明文发送（由 TLS 保护）。
- **非 TLS**：向服务端索取 RSA 公钥（``0x02``），口令 XOR nonce 后 PKCS#1 v1.5 加密发送。
  非 TLS full-auth 依赖服务端可下发公钥；若公钥交换失败则 fail-closed。

安全约束由 ``tests/connectors/test_mysql_proxy.py`` 证明，与 PostgreSQL 切片对齐。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import ssl
import struct
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey

from app.connectors.command_policy import CommandPolicyGuard, default_command_policy_guard
from app.connectors.db_channel_errors import (
    DB_CONNECT_DENIED_COPY,
    DB_TLS_CA_DENIED_COPY,
    DbChannelError,
    merge_output_excerpt,
)
from app.connectors.ssh_channel import CommandEvent, CommandEventSink
from app.policy.schemas import ResourceRef, SubjectRef

PROTOCOL = "mysql"

_COM_QUERY = 0x03
_CLIENT_PROTOCOL_41 = 512
_CLIENT_SECURE_CONNECTION = 32768
_CLIENT_CONNECT_WITH_DB = 8
_CLIENT_MULTI_RESULTS = 131072
_CLIENT_PLUGIN_AUTH = 524288
_CLIENT_SSL = 2048

_PLUGIN_NATIVE = "mysql_native_password"
_PLUGIN_CACHING_SHA2 = "caching_sha2_password"

_AUTH_MORE_FAST = 0x03
_AUTH_MORE_FULL = 0x04
_REQUEST_PUBLIC_KEY = 0x02


class MysqlChannelError(DbChannelError):
    """MySQL 代理通道错误（稳定错误码前缀 ``MYSQL_``）。"""


@dataclass(frozen=True)
class MysqlTarget:
    """MySQL / MariaDB 连接目标。

    :param host: 数据库主机地址。
    :param port: 数据库端口。
    :param database: 默认库名。
    :param username: 登录用户。
    :param require_tls: 为 ``True`` 时在握手后发 SSLRequest 并强制校验证书。
    :param server_ca: TLS 校验用 CA PEM；``require_tls=True`` 时必填。
    """

    host: str
    port: int
    database: str
    username: str
    require_tls: bool = False
    server_ca: str | None = None


@dataclass(frozen=True)
class MysqlCredential:
    """MySQL 密码凭据，仅内存持有。"""

    password: str = field(repr=False)

    def __post_init__(self) -> None:
        if not self.password:
            raise MysqlChannelError(
                "MYSQL_CREDENTIAL_MISSING",
                DB_CONNECT_DENIED_COPY,
            )

    def __repr__(self) -> str:  # pragma: no cover - 简单的敏感信息屏蔽
        return "MysqlCredential(password=<redacted>)"


def _mysql_native_password_scramble(password: str, salt: bytes) -> bytes:
    """``mysql_native_password`` 线协议加盐；SHA-1 为协议强制，不是本地 KDF。"""

    stage1 = hashlib.sha1(password.encode("utf-8"), usedforsecurity=False).digest()
    stage2 = hashlib.sha1(stage1, usedforsecurity=False).digest()
    stage3 = hashlib.sha1(stage2 + salt, usedforsecurity=False).digest()
    return bytes(s1 ^ s3 for s1, s3 in zip(stage1, stage3, strict=True))


def _caching_sha2_password_scramble(password: str, salt: bytes) -> bytes:
    """``caching_sha2_password`` 快速认证加盐（SHA-256）。"""

    stage1 = hashlib.sha256(password.encode("utf-8")).digest()
    stage2 = hashlib.sha256(stage1).digest()
    stage3 = hashlib.sha256(stage2 + salt).digest()
    return bytes(s1 ^ s3 for s1, s3 in zip(stage1, stage3, strict=True))


def _scramble_for_plugin(plugin: str, password: str, salt: bytes) -> bytes:
    if plugin == _PLUGIN_CACHING_SHA2:
        return _caching_sha2_password_scramble(password, salt)
    if plugin == _PLUGIN_NATIVE:
        return _mysql_native_password_scramble(password, salt)
    raise MysqlChannelError(
        "MYSQL_AUTH_PLUGIN_UNSUPPORTED",
        DB_CONNECT_DENIED_COPY,
    )


def _xor_password_with_nonce(password: str, nonce: bytes) -> bytes:
    """非 TLS full auth：口令 + NUL 与 20 字节 nonce 循环 XOR。"""

    data = password.encode("utf-8") + b"\x00"
    nonce20 = (nonce + b"\x00" * 20)[:20]
    return bytes(b ^ nonce20[i % 20] for i, b in enumerate(data))


def _rsa_encrypt_password(password: str, nonce: bytes, public_key_pem: bytes) -> bytes:
    public_key = serialization.load_pem_public_key(public_key_pem)
    if not isinstance(public_key, RSAPublicKey):
        raise MysqlChannelError("MYSQL_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
    return public_key.encrypt(_xor_password_with_nonce(password, nonce), padding.PKCS1v15())


async def _read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    header = await reader.readexactly(4)
    length = header[0] | (header[1] << 8) | (header[2] << 16)
    sequence = header[3]
    payload = await reader.readexactly(length)
    return sequence, payload


async def _write_packet(writer: asyncio.StreamWriter, sequence: int, payload: bytes) -> None:
    length = len(payload)
    header = bytes([length & 0xFF, (length >> 8) & 0xFF, (length >> 16) & 0xFF, sequence & 0xFF])
    writer.write(header + payload)
    await writer.drain()


def _read_lenenc_int(data: bytes, idx: int = 0) -> tuple[int, int]:
    first = data[idx]
    if first < 0xFB:
        return first, idx + 1
    if first == 0xFC:
        return struct.unpack_from("<H", data, idx + 1)[0], idx + 3
    if first == 0xFD:
        value = data[idx + 1] | (data[idx + 2] << 8) | (data[idx + 3] << 16)
        return value, idx + 4
    if first == 0xFE:
        return struct.unpack_from("<Q", data, idx + 1)[0], idx + 9
    raise MysqlChannelError("MYSQL_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)


def _read_lenenc_string(data: bytes, idx: int = 0) -> tuple[str, int]:
    length, next_idx = _read_lenenc_int(data, idx)
    raw = data[next_idx : next_idx + length]
    return raw.decode("utf-8", errors="replace"), next_idx + length


def _parse_err_packet(payload: bytes) -> str:
    if not payload or payload[0] != 0xFF:
        return "query failed"
    idx = 3
    if len(payload) > 3 and payload[3:4] == b"#":
        idx = 9
    message = payload[idx:].decode("utf-8", errors="replace")
    return message or "query failed"


def _parse_text_row(payload: bytes) -> str:
    values: list[str] = []
    idx = 0
    while idx < len(payload):
        if payload[idx] == 0xFB:
            values.append("NULL")
            idx += 1
            continue
        value, idx = _read_lenenc_string(payload, idx)
        values.append(value)
    return "\t".join(values)


def _tls_server_hostname(host: str) -> str:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    return host


def _build_ssl_context(target: MysqlTarget) -> ssl.SSLContext | None:
    if not target.require_tls:
        return None
    ca = (target.server_ca or "").strip()
    if not ca:
        raise MysqlChannelError(
            "MYSQL_TLS_CA_MISSING",
            DB_TLS_CA_DENIED_COPY,
        )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    try:
        context.load_verify_locations(cadata=ca)
    except ssl.SSLError as exc:
        raise MysqlChannelError("MYSQL_TLS_CA_INVALID", DB_TLS_CA_DENIED_COPY) from exc
    return context


def _parse_handshake(payload: bytes) -> tuple[bytes, str]:
    """解析 HandshakeV10：返回 (20 字节 salt, auth plugin name)。"""

    if len(payload) < 44 or payload[0] != 10:
        raise MysqlChannelError("MYSQL_HANDSHAKE_INVALID", DB_CONNECT_DENIED_COPY)
    idx = 1
    nul = payload.index(b"\x00", idx)
    idx = nul + 1
    idx += 4  # connection id
    salt1 = payload[idx : idx + 8]
    idx += 8
    idx += 1  # filler
    capability_low = struct.unpack_from("<H", payload, idx)[0]
    idx += 2 + 1 + 2  # charset + status
    capability_high = struct.unpack_from("<H", payload, idx)[0]
    idx += 2
    capabilities = capability_low | (capability_high << 16)
    auth_data_len = payload[idx]
    idx += 1
    idx += 10  # reserved
    salt2_len = max(13, auth_data_len - 8) if auth_data_len else 13
    salt2 = payload[idx : idx + salt2_len]
    idx += salt2_len
    salt = (salt1 + salt2.rstrip(b"\x00"))[:20]
    salt = salt.ljust(20, b"\x00")
    plugin = _PLUGIN_NATIVE
    if capabilities & _CLIENT_PLUGIN_AUTH and idx < len(payload):
        end = payload.find(b"\x00", idx)
        if end == -1:
            plugin = payload[idx:].decode("ascii", errors="replace") or plugin
        else:
            plugin = payload[idx:end].decode("ascii", errors="replace") or plugin
    return salt, plugin


def _parse_auth_switch(payload: bytes) -> tuple[str, bytes]:
    """AuthSwitchRequest：``0xFE`` + plugin + NUL + auth data。"""

    if not payload or payload[0] != 0xFE:
        raise MysqlChannelError("MYSQL_AUTH_PLUGIN_UNSUPPORTED", DB_CONNECT_DENIED_COPY)
    idx = 1
    end = payload.find(b"\x00", idx)
    if end == -1:
        raise MysqlChannelError("MYSQL_AUTH_PLUGIN_UNSUPPORTED", DB_CONNECT_DENIED_COPY)
    plugin = payload[idx:end].decode("ascii", errors="replace")
    auth_data = payload[end + 1 :].rstrip(b"\x00")
    auth_data = auth_data[:20] if len(auth_data) >= 20 else auth_data.ljust(20, b"\x00")
    return plugin, auth_data


class MysqlQueryChannel:
    """已授权的 MySQL COM_QUERY 通道。"""

    def __init__(
        self,
        target: MysqlTarget,
        credential: MysqlCredential,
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
        self._tls_active = False

    @classmethod
    async def open(
        cls,
        target: MysqlTarget,
        credential: MysqlCredential,
        *,
        connect_timeout: float = 10.0,
        policy: CommandPolicyGuard | None = None,
        subject: SubjectRef | None = None,
        resource: ResourceRef | None = None,
        account_id: str = "",
        session_id: str | None = None,
        session_factory: Any = None,
        db: Any = None,
    ) -> MysqlQueryChannel:
        """准备通道：校验 TLS 约束并解析策略守卫。"""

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
        """执行一条 COM_QUERY：先策略判定，再连远端，结果脱敏后投递命令事件。"""

        decision = await self._policy.authorize(sql)
        if not decision.allowed:
            raise MysqlChannelError(
                "MYSQL_COMMAND_DENIED",
                DB_CONNECT_DENIED_COPY,
                audit_event_id=decision.audit_event_id,
            )
        try:
            stdout, stderr, exit_code = await self._execute_query(sql)
        except ssl.SSLError as exc:
            raise MysqlChannelError("MYSQL_TLS_HANDSHAKE_FAILED", DB_CONNECT_DENIED_COPY) from exc
        except TimeoutError as exc:
            raise MysqlChannelError("MYSQL_CONNECT_TIMEOUT", DB_CONNECT_DENIED_COPY) from exc
        except OSError as exc:
            raise MysqlChannelError("MYSQL_CONNECT_FAILED", DB_CONNECT_DENIED_COPY) from exc

        event = CommandEvent(
            sequence=sequence,
            command=sql,
            exit_code=exit_code,
            output_excerpt=self._policy.mask_text(merge_output_excerpt(stdout, stderr)),
        )
        await sink.emit(event)
        return event

    async def close(self) -> None:
        return None

    async def _execute_query(self, sql: str) -> tuple[str, str, int | None]:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self._target.host, self._target.port),
            timeout=self._connect_timeout,
        )
        self._tls_active = False
        try:
            await self._complete_handshake(reader, writer)
            await _write_packet(writer, 0, bytes([_COM_QUERY]) + sql.encode("utf-8"))
            return await self._read_query_results(reader)
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), timeout=2)

    def _client_capabilities(self) -> int:
        return (
            _CLIENT_PROTOCOL_41
            | _CLIENT_SECURE_CONNECTION
            | _CLIENT_CONNECT_WITH_DB
            | _CLIENT_MULTI_RESULTS
            | _CLIENT_PLUGIN_AUTH
        )

    def _build_handshake_response(self, username: str, database: str, plugin: str, salt: bytes) -> bytes:
        capabilities = self._client_capabilities()
        response = bytearray()
        response += struct.pack("<I", capabilities)
        response += struct.pack("<I", 16777216)
        response += bytes([33])
        response += bytes(23)
        response += username.encode("utf-8") + b"\x00"
        scrambled = _scramble_for_plugin(plugin, self._credential.password, salt)
        response += bytes([len(scrambled)]) + scrambled
        response += database.encode("utf-8") + b"\x00"
        response += plugin.encode("ascii") + b"\x00"
        return bytes(response)

    async def _complete_handshake(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        _, payload = await _read_packet(reader)
        salt, plugin = _parse_handshake(payload)
        if plugin not in {_PLUGIN_NATIVE, _PLUGIN_CACHING_SHA2}:
            raise MysqlChannelError(
                "MYSQL_AUTH_PLUGIN_UNSUPPORTED",
                DB_CONNECT_DENIED_COPY,
            )

        capabilities = self._client_capabilities()
        seq = 1
        if self._ssl is not None:
            ssl_caps = capabilities | _CLIENT_SSL
            ssl_request = bytearray()
            ssl_request += struct.pack("<I", ssl_caps)
            ssl_request += struct.pack("<I", 16777216)
            ssl_request += bytes([33])
            ssl_request += bytes(23)
            await _write_packet(writer, seq, bytes(ssl_request))
            # SSLRequest 之后服务端立即进入 TLS；短暂让出，避免 ClientHello
            # 在假 server 尚未 start_tls 时到达导致握手卡死。
            await asyncio.sleep(0.05)
            await writer.start_tls(
                self._ssl,
                server_hostname=_tls_server_hostname(self._target.host),
            )
            self._tls_active = True
            seq += 1

        await _write_packet(
            writer,
            seq,
            self._build_handshake_response(
                self._target.username, self._target.database, plugin, salt
            ),
        )
        await self._finish_auth(reader, writer, salt=salt, plugin=plugin, last_seq=seq)

    async def _finish_auth(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        salt: bytes,
        plugin: str,
        last_seq: int,
    ) -> None:
        seq = last_seq
        while True:
            pkt_seq, auth_payload = await _read_packet(reader)
            seq = pkt_seq
            if not auth_payload:
                raise MysqlChannelError("MYSQL_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
            kind = auth_payload[0]
            if kind == 0x00:
                return
            if kind == 0xFF:
                raise MysqlChannelError("MYSQL_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
            if kind == 0xFE:
                # 短 EOF（<9）在握手阶段不应出现；Auth Switch 带插件名。
                if len(auth_payload) < 9:
                    return
                plugin, salt = _parse_auth_switch(auth_payload)
                if plugin not in {_PLUGIN_NATIVE, _PLUGIN_CACHING_SHA2}:
                    raise MysqlChannelError(
                        "MYSQL_AUTH_PLUGIN_UNSUPPORTED",
                        DB_CONNECT_DENIED_COPY,
                    )
                scrambled = _scramble_for_plugin(plugin, self._credential.password, salt)
                seq += 1
                await _write_packet(writer, seq, scrambled)
                continue
            if kind == 0x01:
                if len(auth_payload) < 2:
                    raise MysqlChannelError("MYSQL_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
                more = auth_payload[1]
                if more == _AUTH_MORE_FAST:
                    # fast auth 成功，随后仍会有 OK。
                    continue
                if more == _AUTH_MORE_FULL:
                    seq += 1
                    await self._caching_sha2_full_auth(reader, writer, salt=salt, seq=seq)
                    return
                raise MysqlChannelError(
                    "MYSQL_AUTH_PLUGIN_UNSUPPORTED",
                    DB_CONNECT_DENIED_COPY,
                )
            raise MysqlChannelError(
                "MYSQL_AUTH_PLUGIN_UNSUPPORTED",
                DB_CONNECT_DENIED_COPY,
            )

    async def _caching_sha2_full_auth(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        salt: bytes,
        seq: int,
    ) -> None:
        if self._tls_active:
            await _write_packet(writer, seq, self._credential.password.encode("utf-8") + b"\x00")
            _, result = await _read_packet(reader)
            if not result or result[0] == 0xFF:
                raise MysqlChannelError("MYSQL_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
            if result[0] == 0x00:
                return
            raise MysqlChannelError("MYSQL_AUTH_FAILED", DB_CONNECT_DENIED_COPY)

        # 非 TLS：索取 RSA 公钥并加密口令。
        await _write_packet(writer, seq, bytes([_REQUEST_PUBLIC_KEY]))
        _, key_packet = await _read_packet(reader)
        if not key_packet or key_packet[0] != 0x01:
            raise MysqlChannelError("MYSQL_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
        public_key_pem = key_packet[1:]
        try:
            encrypted = _rsa_encrypt_password(self._credential.password, salt, public_key_pem)
        except Exception as exc:
            raise MysqlChannelError("MYSQL_AUTH_FAILED", DB_CONNECT_DENIED_COPY) from exc
        await _write_packet(writer, seq + 1, encrypted)
        _, result = await _read_packet(reader)
        if not result or result[0] == 0xFF:
            raise MysqlChannelError("MYSQL_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
        if result[0] != 0x00:
            raise MysqlChannelError("MYSQL_AUTH_FAILED", DB_CONNECT_DENIED_COPY)

    async def _read_query_results(
        self, reader: asyncio.StreamReader
    ) -> tuple[str, str, int | None]:
        _, payload = await _read_packet(reader)
        if not payload:
            raise MysqlChannelError("MYSQL_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
        if payload[0] == 0xFF:
            return "", _parse_err_packet(payload), 1
        if payload[0] == 0x00:
            tag = payload[5:].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
            return tag or "OK", "", 0

        column_count, _ = _read_lenenc_int(payload, 0)
        for _ in range(column_count):
            await _read_packet(reader)
        rows: list[str] = []
        while True:
            _, row_payload = await _read_packet(reader)
            if not row_payload:
                break
            if row_payload[0] == 0xFF:
                return "", _parse_err_packet(row_payload), 1
            if row_payload[0] == 0xFE and len(row_payload) < 9:
                break
            if row_payload[0] == 0x00:
                tag = row_payload[5:].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
                stdout = "\n".join(rows)
                return stdout or tag or "OK", "", 0
            rows.append(_parse_text_row(row_payload))
        return "\n".join(rows), "", 0
