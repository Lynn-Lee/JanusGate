"""连接器侧 SQL Server TDS 查询代理通道（#t71 余项：SQL Server 瘦刀）。

实现 TDS 7.4 线协议的 **最小可查子集**：

- Prelogin（VERSION / ENCRYPTION）
- Login7（SQL 认证，口令仅内存；线协议 XOR/nibble 混淆）
- SQL Batch（一条查询）
- 结果令牌：LOGINACK / COLMETADATA / ROW / DONE / ERROR

把每条 SQL 映射为对齐 #t46 命令事件管线的
:class:`~app.connectors.ssh_channel.CommandEvent`。纯 Python ``asyncio`` 实现，
不 fork ``sqlcmd``、不依赖 ``pyodbc`` / ``pymssql``。

安全约束由 ``tests/connectors/test_sqlserver_proxy.py`` 证明关闭：

- **SQL 执行前策略**：``DENY`` / ``REVIEW`` 在建连之前阻断，远端收不到查询。
- **TLS 强校验**：有 ``server_ca`` / ``require_tls=True`` 时 Prelogin 协商加密后
  ``start_tls``；必须预置 CA，``check_hostname`` + ``CERT_REQUIRED``，拒绝 TOFU。
- **凭据仅内存**：密码不经命令行 / URL；:class:`SqlServerCredential` 的 ``repr`` 屏蔽密码。
- **结果脱敏**：查询输出经 :meth:`CommandPolicyGuard.mask_text`（#t65）。
- **Auth fail-closed**：非 Login7 SQL 认证路径或坏凭据稳定失败，无半开连接。

列类型子集（MS-TDS TYPE_INFO）：COLMETADATA 按 FIXEDLEN / BYTELEN / USHORTLEN 规则跳过；
ROW 解码 tinyint/smallint/int/bigint、bit、real/float（含可空 N 形式与 NULL）与非 (max)
的 char/varchar/nchar/nvarchar。其余类型显式抛 ``SQLSERVER_TYPE_UNSUPPORTED``，不静默为空。

已知边界：不实现 SSPI/NTLM、MARS、RPC、prepared、列级 AST、NBCROW、PLP（(max) 类型）；
TLS 握手采用 Prelogin 协商后的裸 ``start_tls``（与本仓库假 server 对齐；真 SQL Server TDS 包封装握手另记环境约束）。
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

PROTOCOL = "sqlserver"

# TDS packet types
_TYPE_SQL_BATCH = 0x01
_TYPE_TABULAR = 0x04
_TYPE_LOGIN7 = 0x10
_TYPE_PRELOGIN = 0x12

_STATUS_EOM = 0x01

# Prelogin option tokens
_PL_VERSION = 0x00
_PL_ENCRYPTION = 0x01
_PL_TERMINATOR = 0xFF

# ENCRYPTION values (MS-TDS)
_ENCRYPT_OFF = 0x00
_ENCRYPT_ON = 0x01
_ENCRYPT_NOT_SUP = 0x02
_ENCRYPT_REQ = 0x03

# Response tokens
_TOKEN_ERROR = 0xAA
_TOKEN_INFO = 0xAB
_TOKEN_LOGINACK = 0xAD
_TOKEN_ENVCHANGE = 0xE3
_TOKEN_COLMETADATA = 0x81
_TOKEN_ROW = 0xD1
_TOKEN_NBCROW = 0xD2
_TOKEN_DONE = 0xFD
_TOKEN_DONEPROC = 0xFE
_TOKEN_DONEINPROC = 0xFF
_TOKEN_ORDER = 0xA9

_TDS_VERSION = 0x74000004  # TDS 7.4
_DEFAULT_PACKET_SIZE = 4096

# ALL_HEADERS for TDS 7.2+ SQL Batch (22 bytes)
_SQL_BATCH_ALL_HEADERS = (
    b"\x04\x00\x00\x00"  # TotalLength = 22
    b"\x12\x00\x00\x00"  # HeaderLength = 18
    b"\x02\x00"  # HeaderType = TransactionDescriptor
    + b"\x00" * 8  # TransactionDescriptor
    + b"\x01\x00\x00\x00"  # OutstandingRequestCount = 1
)


class SqlServerChannelError(DbChannelError):
    """SQL Server 代理通道错误（稳定错误码前缀 ``SQLSERVER_``）。"""


@dataclass(frozen=True)
class SqlServerTarget:
    """SQL Server 连接目标。

    :param host: 数据库主机地址。
    :param port: 数据库端口（默认 1433）。
    :param database: 初始库名（空则 ``master``）。
    :param username: 登录用户。
    :param require_tls: 为 ``True`` 时 Prelogin 后强制 TLS 且须提供 ``server_ca``。
    :param server_ca: TLS 校验用 CA PEM；``require_tls=True`` 时必填。
    """

    host: str
    port: int
    database: str
    username: str
    require_tls: bool = False
    server_ca: str | None = None


@dataclass(frozen=True)
class SqlServerCredential:
    """SQL Server 密码凭据，仅内存持有。"""

    password: str = field(repr=False)

    def __post_init__(self) -> None:
        if not self.password:
            raise SqlServerChannelError(
                "SQLSERVER_CREDENTIAL_MISSING",
                DB_CONNECT_DENIED_COPY,
            )

    def __repr__(self) -> str:  # pragma: no cover - 简单的敏感信息屏蔽
        return "SqlServerCredential(password=<redacted>)"


def _tls_server_hostname(host: str) -> str:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    return host


def _build_ssl_context(target: SqlServerTarget) -> ssl.SSLContext | None:
    if not target.require_tls:
        return None
    ca = (target.server_ca or "").strip()
    if not ca:
        raise SqlServerChannelError(
            "SQLSERVER_TLS_CA_MISSING",
            DB_TLS_CA_DENIED_COPY,
        )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    try:
        context.load_verify_locations(cadata=ca)
    except ssl.SSLError as exc:
        raise SqlServerChannelError(
            "SQLSERVER_TLS_CA_INVALID",
            DB_TLS_CA_DENIED_COPY,
        ) from exc
    return context


def _obfuscate_password(password: str) -> bytes:
    """Login7 口令混淆：UTF-16LE 后半字节交换再 XOR ``0xA5``（MS-TDS）。"""

    raw = password.encode("utf-16-le")
    out = bytearray(len(raw))
    for i, byte in enumerate(raw):
        swapped = ((byte << 4) & 0xF0) | ((byte >> 4) & 0x0F)
        out[i] = swapped ^ 0xA5
    return bytes(out)


def _ucs2(text: str) -> bytes:
    return text.encode("utf-16-le")


def _pack_tds(msg_type: int, payload: bytes, *, packet_id: int = 1) -> bytes:
    length = 8 + len(payload)
    header = struct.pack(
        "!BBHHBB",
        msg_type,
        _STATUS_EOM,
        length,
        0,  # SPID
        packet_id & 0xFF,
        0,  # Window
    )
    return header + payload


async def _read_tds_message(
    reader: asyncio.StreamReader,
) -> tuple[int, bytes]:
    """读完整 TDS 消息（拼接至 EOM）。"""

    chunks: list[bytes] = []
    msg_type: int | None = None
    while True:
        header = await reader.readexactly(8)
        ptype, status, length, _spid, _pid, _window = struct.unpack("!BBHHBB", header)
        if length < 8:
            raise SqlServerChannelError("SQLSERVER_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
        body = await reader.readexactly(length - 8)
        if msg_type is None:
            msg_type = ptype
        elif msg_type != ptype:
            raise SqlServerChannelError("SQLSERVER_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
        chunks.append(body)
        if status & _STATUS_EOM:
            break
    if msg_type is None:  # pragma: no cover - 循环至少读一个包
        raise SqlServerChannelError("SQLSERVER_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
    return msg_type, b"".join(chunks)


def _build_prelogin(*, encrypt: int) -> bytes:
    # Options: VERSION, ENCRYPTION, terminator. Offsets relative to start of PRELOGIN data.
    # Layout: token table then data.
    # VERSION data = 6 bytes (major.minor.build.sub + two zero)
    # ENCRYPTION data = 1 byte
    version_data = bytes([0x10, 0x00, 0x0A, 0x00, 0x00, 0x00])  # 16.0.10.0 stub
    encrypt_data = bytes([encrypt & 0xFF])
    # token table: each entry = token(1) + offset(2 BE) + length(2 BE); terminator 0xFF
    # offset counted from start of entire PRELOGIN payload (including token table)
    table_size = 5 + 5 + 1  # VERSION + ENCRYPTION + terminator
    version_offset = table_size
    encrypt_offset = version_offset + len(version_data)
    table = (
        bytes([_PL_VERSION])
        + struct.pack("!HH", version_offset, len(version_data))
        + bytes([_PL_ENCRYPTION])
        + struct.pack("!HH", encrypt_offset, len(encrypt_data))
        + bytes([_PL_TERMINATOR])
    )
    return table + version_data + encrypt_data


def _parse_prelogin_encryption(payload: bytes) -> int | None:
    idx = 0
    while idx < len(payload):
        token = payload[idx]
        if token == _PL_TERMINATOR:
            break
        if idx + 5 > len(payload):
            break
        offset, length = struct.unpack("!HH", payload[idx + 1 : idx + 5])
        offset_i = int(offset)
        length_i = int(length)
        idx += 5
        if token == _PL_ENCRYPTION and length_i >= 1 and offset_i + 1 <= len(payload):
            return int(payload[offset_i])
    return None


def _build_login7(
    *,
    username: str,
    password: str,
    database: str,
    server: str,
    hostname: str = "janusgate",
    app_name: str = "JanusGate",
) -> bytes:
    """构造 Login7 载荷（不含 TDS 包头）。"""

    fields: list[tuple[str, bytes]] = [
        ("hostname", _ucs2(hostname)),
        ("username", _ucs2(username)),
        ("password", _obfuscate_password(password)),
        ("app_name", _ucs2(app_name)),
        ("server", _ucs2(server)),
        ("unused", b""),
        ("library", _ucs2("JanusGate")),
        ("language", _ucs2("us_english")),
        ("database", _ucs2(database)),
    ]
    # Fixed 36 + OffsetLength 58 = 94 before variable data
    header_len = 94
    data = bytearray()
    offsets_lengths: list[tuple[int, int]] = []
    for _name, value in fields:
        # Password length is in Unicode chars (bytes/2); others too for string fields
        if _name == "password":
            cch = len(value) // 2
        elif _name == "unused":
            cch = len(value)
        else:
            cch = len(value) // 2
        offsets_lengths.append((header_len + len(data), cch))
        data.extend(value)

    # ClientID (6) already in the 58-byte OffsetLength block after first 9 pairs
    # Structure: 36 fixed + 9*(ib+cch)=36 + ClientID(6) + 3*(ib+cch)=12 + cbSSPILong(4) = 94
    total_len = header_len + len(data)
    out = bytearray()
    out.extend(struct.pack("<I", total_len))
    out.extend(struct.pack("<I", _TDS_VERSION))
    out.extend(struct.pack("<I", _DEFAULT_PACKET_SIZE))
    out.extend(struct.pack("<I", 0x07000000))  # ClientProgVer
    out.extend(struct.pack("<I", 0))  # ClientPID
    out.extend(struct.pack("<I", 0))  # ConnectionID
    # OptionFlags1: SET_LANG_ON | INIT_DB_FATAL | INIT_LANG_FATAL
    out.append(0xE0)
    # OptionFlags2: ODBC_ON (no integrated security)
    out.append(0x03)
    out.append(0x00)  # TypeFlags
    out.append(0x00)  # OptionFlags3
    out.extend(struct.pack("<i", 0))  # ClientTimeZone
    out.extend(struct.pack("<I", 0x00000409))  # ClientLCID en-US

    # 9 OffsetLength pairs for HostName..Database
    for ib, cch in offsets_lengths:
        out.extend(struct.pack("<HH", ib, cch))

    # ClientID 6 bytes
    out.extend(b"\x00" * 6)
    # SSPI / AtchDBFile / ChangePassword OffsetLength (unused)
    out.extend(struct.pack("<HH", 0, 0))
    out.extend(struct.pack("<HH", 0, 0))
    out.extend(struct.pack("<HH", 0, 0))
    # cbSSPILong
    out.extend(struct.pack("<I", 0))

    if len(out) != header_len:  # pragma: no cover - 固定布局不变量
        raise RuntimeError("SQLSERVER_LOGIN7_HEADER_LENGTH_MISMATCH")
    out.extend(data)
    return bytes(out)


def _build_sql_batch(sql: str) -> bytes:
    return _SQL_BATCH_ALL_HEADERS + _ucs2(sql)


def _decode_b_varchar(buf: bytes, idx: int) -> tuple[str, int]:
    if idx >= len(buf):
        return "", idx
    length = buf[idx]
    idx += 1
    end = idx + length * 2
    if end > len(buf):
        return "", len(buf)
    return buf[idx:end].decode("utf-16-le", errors="replace"), end


def _decode_us_varchar(buf: bytes, idx: int) -> tuple[str, int]:
    if idx + 2 > len(buf):
        return "", idx
    (length,) = struct.unpack_from("<H", buf, idx)
    idx += 2
    end = idx + length * 2
    if end > len(buf):
        return "", len(buf)
    return buf[idx:end].decode("utf-16-le", errors="replace"), end


def _parse_error_token(payload: bytes, idx: int) -> tuple[str, int]:
    """解析 ERROR/INFO 令牌体（从长度字段起，不含 token 字节）。"""

    if idx + 2 > len(payload):
        return "query failed", idx
    (length,) = struct.unpack_from("<H", payload, idx)
    start = idx
    idx += 2
    end = start + 2 + length
    if end > len(payload):
        return "query failed", len(payload)
    if idx + 6 > end:
        return "query failed", end
    # number(4) state(1) class(1) msgtext US_VARCHAR ...
    idx += 6
    message, idx = _decode_us_varchar(payload, idx)
    # skip servername, procname, line
    _, idx = _decode_b_varchar(payload, idx)
    _, idx = _decode_b_varchar(payload, idx)
    if idx + 4 <= end:
        idx += 4  # line number
    return message or "query failed", max(idx, end)


# MS-TDS 2.2.5.4.x / 2.2.5.5.1 TYPE_INFO 长度类（COLMETADATA 内）。
# FIXEDLENTYPE：TYPE_INFO 只有类型字节；值为 ROW 内固定字节数。
_FIXEDLEN_TYPES: dict[int, int] = {
    0x1F: 0,  # NULLTYPE
    0x30: 1,  # INT1 tinyint（无符号）
    0x32: 1,  # BIT
    0x34: 2,  # INT2 smallint
    0x38: 4,  # INT4 int
    0x3A: 4,  # DATETIM4 smalldatetime
    0x3B: 4,  # FLT4 real
    0x3C: 8,  # MONEY
    0x3D: 8,  # DATETIME
    0x3E: 8,  # FLT8 float
    0x7A: 4,  # MONEY4 smallmoney
    0x7F: 8,  # INT8 bigint
}
# BYTELEN_TYPE：TYPE_INFO 带 1 字节 max length；ROW 值前 1 字节长度（0 = NULL）。
_BYTELEN_TYPES = frozenset(
    {
        0x24,  # GUID
        0x25,  # VARBINARY（legacy）
        0x26,  # INTN
        0x27,  # VARCHAR（legacy）
        0x2D,  # BINARY（legacy）
        0x2F,  # CHAR（legacy）
        0x37,  # DECIMAL（legacy）
        0x3F,  # NUMERIC（legacy）
        0x68,  # BITN
        0x6A,  # DECIMALN
        0x6C,  # NUMERICN
        0x6D,  # FLTN
        0x6E,  # MONEYN
        0x6F,  # DATETIMN
    }
)
# 以上 BYTELEN 中额外带 PRECISION + SCALE（各 1 字节）。
_PRECISION_SCALE_TYPES = frozenset({0x37, 0x3F, 0x6A, 0x6C})
# TDS 7.3：DATEN 无 TYPE_VARLEN；TIMEN / DATETIME2N / DATETIMEOFFSETN 只有 1 字节 SCALE。
_TYPE_DATEN = 0x28
_SCALE_ONLY_TYPES = frozenset({0x29, 0x2A, 0x2B})
# USHORTLEN_TYPE：TYPE_INFO 带 2 字节 max length；字符类再带 5 字节 COLLATION。
_USHORTLEN_TYPES = frozenset({0xA5, 0xA7, 0xAD, 0xAF, 0xE7, 0xEF})
_COLLATION_TYPES = frozenset({0xA7, 0xAF, 0xE7, 0xEF})
_USHORT_MAXLEN = 0xFFFF  # (max) 类型：值走 PLP 编码，本通道不支持
# 已知但本通道不解析的类型：LONGLEN（TEXT/IMAGE/NTEXT/sql_variant，COLMETADATA 另带
# TableName）、PARTLEN（XML/UDT/JSON）、VECTOR。显式拒绝，绝不静默跳过。
_REJECTED_TYPES = frozenset({0x22, 0x23, 0x62, 0x63, 0xF0, 0xF1, 0xF4, 0xF5})

# ROW 值已支持解码的 BYTELEN 可空类型 → 合法非 NULL 长度（MS-TDS 2.2.5.4.2）。
# 其余已知类型在 ROW 处显式抛 SQLSERVER_TYPE_UNSUPPORTED。
_NULLABLE_VALUE_LENGTHS: dict[int, frozenset[int]] = {
    0x26: frozenset({1, 2, 4, 8}),  # INTN
    0x68: frozenset({1}),  # BITN
    0x6D: frozenset({4, 8}),  # FLTN
}


def _type_unsupported() -> SqlServerChannelError:
    return SqlServerChannelError("SQLSERVER_TYPE_UNSUPPORTED", DB_CONNECT_DENIED_COPY)


def _protocol_invalid() -> SqlServerChannelError:
    return SqlServerChannelError("SQLSERVER_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)


def _skip_type_info(buf: bytes, idx: int) -> int:
    """按 MS-TDS TYPE_INFO 规则跳过一列类型描述，返回其后的偏移。

    已知但不支持的类型抛 ``SQLSERVER_TYPE_UNSUPPORTED``；未知类型字节或截断抛
    ``SQLSERVER_PROTOCOL_INVALID``。
    """

    if idx >= len(buf):
        return idx
    type_id = buf[idx]
    idx += 1
    if type_id in _FIXEDLEN_TYPES or type_id == _TYPE_DATEN:
        end = idx
    elif type_id in _SCALE_ONLY_TYPES:
        end = idx + 1
    elif type_id in _BYTELEN_TYPES:
        end = idx + 1 + (2 if type_id in _PRECISION_SCALE_TYPES else 0)
    elif type_id in _USHORTLEN_TYPES:
        if idx + 2 > len(buf):
            raise _protocol_invalid()
        (max_len,) = struct.unpack_from("<H", buf, idx)
        if max_len == _USHORT_MAXLEN:
            raise _type_unsupported()
        end = idx + 2 + (5 if type_id in _COLLATION_TYPES else 0)
    elif type_id in _REJECTED_TYPES:
        raise _type_unsupported()
    else:
        raise _protocol_invalid()
    if end > len(buf):
        raise _protocol_invalid()
    return end


@dataclass
class _ColumnMeta:
    type_id: int
    extra: bytes = b""


def _skip_col_name(payload: bytes, idx: int) -> int:
    """跳过 ColName（B_VARCHAR：1 字节字符数 + UTF-16LE）；缺失或越界即 fail-closed。"""

    if idx >= len(payload):
        raise _protocol_invalid()
    end = idx + 1 + payload[idx] * 2
    if end > len(payload):
        raise _protocol_invalid()
    return end


def _parse_colmetadata(payload: bytes, idx: int) -> tuple[list[_ColumnMeta], int]:
    """COLMETADATA（MS-TDS 2.2.7.4，TDS 7.2+）：每列 UserType(ULONG) + Flags(USHORT)
    + TYPE_INFO + ColName(B_VARCHAR)。TableName 仅随 text/ntext/image 出现，这些类型已在
    TYPE_INFO 处显式拒绝；CekTable / CryptoMetaData 只在协商列加密后出现，本通道不协商。
    """

    if idx + 2 > len(payload):
        raise SqlServerChannelError("SQLSERVER_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
    (count,) = struct.unpack_from("<H", payload, idx)
    idx += 2
    if count == 0xFFFF:
        return [], idx
    columns: list[_ColumnMeta] = []
    for _ in range(count):
        if idx + 6 > len(payload):
            raise SqlServerChannelError("SQLSERVER_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
        idx += 4  # UserType
        idx += 2  # Flags
        if idx >= len(payload):
            raise SqlServerChannelError("SQLSERVER_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
        type_id = payload[idx]
        type_start = idx
        idx = _skip_type_info(payload, idx)
        columns.append(_ColumnMeta(type_id=type_id, extra=payload[type_start:idx]))
        idx = _skip_col_name(payload, idx)
    return columns, idx


def _take(payload: bytes, idx: int, size: int) -> bytes:
    if idx + size > len(payload):
        raise _protocol_invalid()
    return payload[idx : idx + size]


def _decode_fixed(type_id: int, raw: bytes) -> str:
    """解码整数 / BIT / 浮点值（FIXEDLEN 与对应 N 类型共用）。"""

    if type_id in {0x3B, 0x3E, 0x6D}:  # FLT4 / FLT8 / FLTN
        if len(raw) == 4:
            return format(struct.unpack("<f", raw)[0], ".7g")
        return repr(struct.unpack("<d", raw)[0])
    if type_id in {0x32, 0x68}:  # BIT / BITN
        return "1" if raw[0] else "0"
    # INT1（tinyint）无符号；INT2/4/8 有符号。
    return str(int.from_bytes(raw, "little", signed=len(raw) != 1))


def _read_row_value(payload: bytes, idx: int, col: _ColumnMeta) -> tuple[str, int]:
    """解码 ROW 内一列值；截断抛 PROTOCOL_INVALID，不支持的类型抛 TYPE_UNSUPPORTED。"""

    type_id = col.type_id
    if type_id in {0xE7, 0xEF, 0xA7, 0xAF}:  # NVARCHAR / NCHAR / BigVarChar / BigChar
        (length,) = struct.unpack("<H", _take(payload, idx, 2))
        idx += 2
        if length == 0xFFFF:
            return "NULL", idx
        raw = _take(payload, idx, length)
        idx += length
        if type_id in {0xE7, 0xEF}:
            return raw.decode("utf-16-le", errors="replace"), idx
        return raw.decode("utf-8", errors="replace"), idx
    if type_id == 0x1F:  # NULLTYPE：无数据字节
        return "NULL", idx
    if type_id in {0x30, 0x32, 0x34, 0x38, 0x3B, 0x3E, 0x7F}:
        size = _FIXEDLEN_TYPES[type_id]
        return _decode_fixed(type_id, _take(payload, idx, size)), idx + size
    valid_lengths = _NULLABLE_VALUE_LENGTHS.get(type_id)
    if valid_lengths is not None:  # INTN / BITN / FLTN：1 字节长度，0 = NULL
        length = _take(payload, idx, 1)[0]
        idx += 1
        if length == 0:
            return "NULL", idx
        if length not in valid_lengths:
            raise _protocol_invalid()
        return _decode_fixed(type_id, _take(payload, idx, length)), idx + length
    # GUID / DECIMAL / MONEY / DATETIME / DATE / TIME / binary 等：显式拒绝，不静默为空。
    raise _type_unsupported()


def _parse_tabular_response(payload: bytes) -> tuple[str, str, int | None, bool]:
    """解析登录后或查询后的 tabular 令牌流。"""

    rows: list[str] = []
    stderr = ""
    exit_code: int | None = 0
    columns: list[_ColumnMeta] = []
    idx = 0
    saw_loginack = False
    while idx < len(payload):
        token = payload[idx]
        idx += 1
        if token == _TOKEN_ERROR:
            message, idx = _parse_error_token(payload, idx)
            stderr = message
            exit_code = 1
        elif token == _TOKEN_INFO:
            _, idx = _parse_error_token(payload, idx)
        elif token in {_TOKEN_LOGINACK, _TOKEN_ENVCHANGE}:
            if idx + 2 > len(payload):
                raise _protocol_invalid()
            (length,) = struct.unpack_from("<H", payload, idx)
            if idx + 2 + length > len(payload):
                raise _protocol_invalid()
            idx += 2 + length
            if token == _TOKEN_LOGINACK:
                saw_loginack = True
        elif token == _TOKEN_ORDER:
            # ORDER（MS-TDS 2.2.7.13）：Length(USHORT) + ColNum 数组（每项 USHORT）。
            # 含 ORDER BY 的查询会返回它；按长度校验后跳过，不当未知令牌拒绝。
            if idx + 2 > len(payload):
                raise _protocol_invalid()
            (length,) = struct.unpack_from("<H", payload, idx)
            if idx + 2 + length > len(payload):
                raise _protocol_invalid()
            idx += 2 + length
        elif token == _TOKEN_COLMETADATA:
            columns, idx = _parse_colmetadata(payload, idx)
        elif token == _TOKEN_ROW:
            values: list[str] = []
            for col in columns:
                value, idx = _read_row_value(payload, idx, col)
                values.append(value)
            rows.append("\t".join(values))
        elif token == _TOKEN_NBCROW:
            # Not expected in minimal subset — fail closed
            raise SqlServerChannelError("SQLSERVER_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
        elif token in {_TOKEN_DONE, _TOKEN_DONEPROC, _TOKEN_DONEINPROC}:
            if idx + 12 > len(payload):
                raise _protocol_invalid()
            status, _cur, _count = struct.unpack_from("<HHQ", payload, idx)
            idx += 12
            if status & 0x02:  # DONE_ERROR
                exit_code = 1
            if not rows and not stderr and token == _TOKEN_DONE:
                # allow empty result
                pass
        else:
            # Unknown token — fail closed to avoid silent half-parse
            raise SqlServerChannelError("SQLSERVER_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
    stdout = "\n".join(rows)
    return stdout, stderr, exit_code, saw_loginack


def _parse_login_response(payload: bytes) -> None:
    _stdout, stderr, exit_code, saw_loginack = _parse_tabular_response(payload)
    if exit_code == 1 or stderr:
        raise SqlServerChannelError("SQLSERVER_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
    if not saw_loginack:
        raise SqlServerChannelError("SQLSERVER_AUTH_FAILED", DB_CONNECT_DENIED_COPY)


def _parse_query_response(payload: bytes) -> tuple[str, str, int | None]:
    stdout, stderr, exit_code, _saw = _parse_tabular_response(payload)
    return stdout, stderr, exit_code


class SqlServerQueryChannel:
    """已授权的 SQL Server SQL Batch 查询通道。"""

    def __init__(
        self,
        target: SqlServerTarget,
        credential: SqlServerCredential,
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
        self._packet_id = 1

    def _next_packet_id(self) -> int:
        self._packet_id = (self._packet_id % 255) + 1
        return self._packet_id

    @classmethod
    async def open(
        cls,
        target: SqlServerTarget,
        credential: SqlServerCredential,
        *,
        connect_timeout: float = 10.0,
        policy: CommandPolicyGuard | None = None,
        subject: SubjectRef | None = None,
        resource: ResourceRef | None = None,
        account_id: str = "",
        session_id: str | None = None,
        session_factory: Any = None,
        db: Any = None,
    ) -> SqlServerQueryChannel:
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
        """执行一条 SQL Batch：先策略判定，再连远端，结果脱敏后投递命令事件。"""

        decision = await self._policy.authorize(sql)
        if not decision.allowed:
            raise SqlServerChannelError(
                "SQLSERVER_COMMAND_DENIED",
                DB_CONNECT_DENIED_COPY,
                audit_event_id=decision.audit_event_id,
            )
        try:
            stdout, stderr, exit_code = await self._execute_query(sql)
        except ssl.SSLError as exc:
            raise SqlServerChannelError(
                "SQLSERVER_TLS_HANDSHAKE_FAILED",
                DB_CONNECT_DENIED_COPY,
            ) from exc
        except TimeoutError as exc:
            raise SqlServerChannelError(
                "SQLSERVER_CONNECT_TIMEOUT",
                DB_CONNECT_DENIED_COPY,
            ) from exc
        except OSError as exc:
            raise SqlServerChannelError(
                "SQLSERVER_CONNECT_FAILED",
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
            encrypt = _ENCRYPT_REQ if self._ssl is not None else _ENCRYPT_NOT_SUP
            writer.write(_pack_tds(_TYPE_PRELOGIN, _build_prelogin(encrypt=encrypt), packet_id=1))
            await writer.drain()
            ptype, prelogin_payload = await _read_tds_message(reader)
            if ptype not in {_TYPE_TABULAR, _TYPE_PRELOGIN}:
                raise SqlServerChannelError("SQLSERVER_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
            server_encrypt = _parse_prelogin_encryption(prelogin_payload)
            if self._ssl is not None:
                if server_encrypt == _ENCRYPT_NOT_SUP:
                    raise SqlServerChannelError(
                        "SQLSERVER_TLS_NOT_AVAILABLE",
                        DB_CONNECT_DENIED_COPY,
                    )
                await writer.start_tls(
                    self._ssl,
                    server_hostname=_tls_server_hostname(self._target.host),
                )
            database = (self._target.database or "").strip() or "master"
            login_payload = _build_login7(
                username=self._target.username,
                password=self._credential.password,
                database=database,
                server=self._target.host,
            )
            writer.write(
                _pack_tds(_TYPE_LOGIN7, login_payload, packet_id=self._next_packet_id())
            )
            await writer.drain()
            ptype, login_resp = await _read_tds_message(reader)
            if ptype != _TYPE_TABULAR:
                raise SqlServerChannelError("SQLSERVER_AUTH_FAILED", DB_CONNECT_DENIED_COPY)
            _parse_login_response(login_resp)

            writer.write(
                _pack_tds(
                    _TYPE_SQL_BATCH,
                    _build_sql_batch(sql),
                    packet_id=self._next_packet_id(),
                )
            )
            await writer.drain()
            ptype, query_resp = await _read_tds_message(reader)
            if ptype != _TYPE_TABULAR:
                raise SqlServerChannelError("SQLSERVER_PROTOCOL_INVALID", DB_CONNECT_DENIED_COPY)
            return _parse_query_response(query_resp)
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), timeout=2)
