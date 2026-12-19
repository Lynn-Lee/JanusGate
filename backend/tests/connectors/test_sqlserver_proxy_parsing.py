"""#t71 SQL Server TDS 解析器边界：短包 / 未知令牌 / 类型分支一律 fail-closed。"""

from __future__ import annotations

import asyncio
import socket
import ssl
import struct
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest

from app.connectors.command_policy import CommandPolicyGuard, InMemoryCommandAuditSink
from app.connectors.sqlserver_proxy import (
    _ENCRYPT_NOT_SUP,
    _ENCRYPT_ON,
    _TOKEN_COLMETADATA,
    _TOKEN_DONE,
    _TOKEN_DONEINPROC,
    _TOKEN_ENVCHANGE,
    _TOKEN_ERROR,
    _TOKEN_INFO,
    _TOKEN_LOGINACK,
    _TOKEN_NBCROW,
    _TOKEN_ROW,
    _TYPE_LOGIN7,
    _TYPE_PRELOGIN,
    _TYPE_SQL_BATCH,
    _TYPE_TABULAR,
    SqlServerChannelError,
    SqlServerCredential,
    SqlServerQueryChannel,
    SqlServerTarget,
    _build_prelogin,
    _build_ssl_context,
    _ColumnMeta,
    _decode_b_varchar,
    _decode_us_varchar,
    _pack_tds,
    _parse_colmetadata,
    _parse_error_token,
    _parse_login_response,
    _parse_prelogin_encryption,
    _parse_query_response,
    _parse_tabular_response,
    _read_row_value,
    _read_tds_message,
    _skip_type_info,
    _tls_server_hostname,
    _ucs2,
)
from app.connectors.ssh_channel import CommandEvent
from app.models.acl import CommandFilterAction
from app.policy.schemas import (
    CommandDecisionResponse,
    CommandFilterEffect,
    MaskingResponse,
    ResourceRef,
    SubjectRef,
)


def _code(exc: pytest.ExceptionInfo[SqlServerChannelError]) -> str:
    return str(exc.value.code)


def _done(*, error: bool = False, token: int = _TOKEN_DONE) -> bytes:
    status = 0x10 | (0x02 if error else 0)
    return bytes([token]) + struct.pack("<HHQ", status, 0xC1, 0)


def _error_body(message: str) -> bytes:
    msg = _ucs2(message)
    body = struct.pack("<I", 50000) + bytes([1, 16])
    body += struct.pack("<H", len(msg) // 2) + msg + b"\x00\x00" + struct.pack("<I", 1)
    return struct.pack("<H", len(body)) + body


def _loginack() -> bytes:
    body = b"\x01" + struct.pack("<I", 0x74000004) + b"\x00" + struct.pack("<I", 1)
    return bytes([_TOKEN_LOGINACK]) + struct.pack("<H", len(body)) + body


def _colmeta(*type_infos: bytes) -> bytes:
    body = struct.pack("<H", len(type_infos))
    for index, type_info in enumerate(type_infos):
        name = _ucs2(f"c{index}")
        # ColName = B_VARCHAR（1 字节字符数 + UTF-16LE），按 MS-TDS COLMETADATA 编码。
        body += struct.pack("<IH", 0, 0) + type_info + bytes([len(name) // 2]) + name
    return bytes([_TOKEN_COLMETADATA]) + body


def test_credential_and_tls_preflight_fail_closed() -> None:
    with pytest.raises(SqlServerChannelError) as missing:
        SqlServerCredential(password="")
    assert _code(missing) == "SQLSERVER_CREDENTIAL_MISSING"

    with pytest.raises(SqlServerChannelError) as invalid_ca:
        _build_ssl_context(
            SqlServerTarget("db", 1433, "master", "sa", require_tls=True, server_ca="not a pem")
        )
    assert _code(invalid_ca) == "SQLSERVER_TLS_CA_INVALID"
    assert _build_ssl_context(SqlServerTarget("db", 1433, "master", "sa")) is None

    assert _tls_server_hostname("db.internal") == "db.internal"
    assert _tls_server_hostname("10.0.0.5") == "10.0.0.5"


def test_prelogin_encryption_parse_handles_truncated_and_missing_option() -> None:
    assert _parse_prelogin_encryption(_build_prelogin(encrypt=_ENCRYPT_ON)) == _ENCRYPT_ON
    # 选项表被截断：停止解析而不是越界。
    assert _parse_prelogin_encryption(b"\x00\x00") is None
    # 只有 VERSION 选项：无 ENCRYPTION 值。
    only_version = b"\x00" + struct.pack("!HH", 6, 0) + b"\xff"
    assert _parse_prelogin_encryption(only_version) is None


@pytest.mark.asyncio
async def test_read_tds_message_joins_packets_and_rejects_bad_headers() -> None:
    reader = asyncio.StreamReader()
    first = struct.pack("!BBHHBB", _TYPE_TABULAR, 0x00, 8 + 2, 0, 1, 0) + b"ab"
    reader.feed_data(first + _pack_tds(_TYPE_TABULAR, b"cd", packet_id=2))
    assert await _read_tds_message(reader) == (_TYPE_TABULAR, b"abcd")

    short = asyncio.StreamReader()
    short.feed_data(struct.pack("!BBHHBB", _TYPE_TABULAR, 0x01, 4, 0, 1, 0))
    with pytest.raises(SqlServerChannelError) as too_short:
        await _read_tds_message(short)
    assert _code(too_short) == "SQLSERVER_PROTOCOL_INVALID"

    mixed = asyncio.StreamReader()
    mixed.feed_data(
        struct.pack("!BBHHBB", _TYPE_TABULAR, 0x00, 9, 0, 1, 0)
        + b"a"
        + _pack_tds(_TYPE_PRELOGIN, b"b")
    )
    with pytest.raises(SqlServerChannelError) as mismatched:
        await _read_tds_message(mixed)
    assert _code(mismatched) == "SQLSERVER_PROTOCOL_INVALID"


def test_varchar_decoders_tolerate_truncated_buffers() -> None:
    assert _decode_b_varchar(b"", 0) == ("", 0)
    assert _decode_b_varchar(b"\x05a\x00", 0) == ("", 3)
    assert _decode_b_varchar(b"\x01a\x00", 0) == ("a", 3)
    assert _decode_us_varchar(b"\x01", 0) == ("", 0)
    assert _decode_us_varchar(b"\x09\x00a\x00", 0) == ("", 4)


def test_error_token_parse_degrades_to_generic_message() -> None:
    assert _parse_error_token(b"\x01", 0) == ("query failed", 0)
    assert _parse_error_token(struct.pack("<H", 50) + b"xx", 0) == ("query failed", 4)
    assert _parse_error_token(struct.pack("<H", 2) + b"xx", 0) == ("query failed", 4)
    body = _error_body("boom")
    assert _parse_error_token(body, 0) == ("boom", len(body))


_COLLATION = b"\x09\x04\xd0\x00\x34"


@pytest.mark.parametrize(
    ("type_info", "consumed"),
    [
        # FIXEDLENTYPE：只有类型字节。
        (b"\x1f", 1),  # NULLTYPE
        (b"\x30", 1),  # INT1
        (b"\x32", 1),  # BIT
        (b"\x34", 1),  # INT2
        (b"\x38", 1),  # INT4
        (b"\x3a", 1),  # DATETIM4
        (b"\x3b", 1),  # FLT4
        (b"\x3c", 1),  # MONEY
        (b"\x3d", 1),  # DATETIME
        (b"\x3e", 1),  # FLT8
        (b"\x7a", 1),  # MONEY4
        (b"\x7f", 1),  # INT8
        # BYTELEN_TYPE：类型 + 1 字节 max length。
        (b"\x26\x04", 2),  # INTN（QA 复现：旧实现返回 1）
        (b"\x24\x10", 2),  # GUID
        (b"\x68\x01", 2),  # BITN
        (b"\x6d\x08", 2),  # FLTN
        (b"\x6e\x08", 2),  # MONEYN
        (b"\x6f\x08", 2),  # DATETIMN
        (b"\x25\x10", 2),  # VARBINARY（legacy）
        (b"\x27\x10", 2),  # VARCHAR（legacy）
        (b"\x2d\x10", 2),  # BINARY（legacy）
        (b"\x2f\x10", 2),  # CHAR（legacy）
        # BYTELEN + PRECISION + SCALE。
        (b"\x6c\x11\x12\x02", 4),  # NUMERICN
        (b"\x6a\x11\x12\x02", 4),  # DECIMALN
        (b"\x37\x11\x12\x02", 4),  # DECIMAL（legacy）
        (b"\x3f\x11\x12\x02", 4),  # NUMERIC（legacy）
        # TDS 7.3：DATEN 无长度；TIMEN / DATETIME2N / DATETIMEOFFSETN 只有 SCALE。
        (b"\x28", 1),
        (b"\x29\x07", 2),
        (b"\x2a\x07", 2),
        (b"\x2b\x07", 2),
        # USHORTLEN_TYPE：2 字节 max length；字符类再加 5 字节 COLLATION。
        (b"\xe7\x00\x01" + _COLLATION, 8),  # NVARCHAR
        (b"\xef\x20\x00" + _COLLATION, 8),  # NCHAR
        (b"\xa7\x10\x00" + _COLLATION, 8),  # BigVarChar
        (b"\xaf\x10\x00" + _COLLATION, 8),  # BigChar
        (b"\xa5\x10\x00", 3),  # BigVarBinary（无 COLLATION）
        (b"\xad\x10\x00", 3),  # BigBinary
    ],
)
def test_skip_type_info_applies_tds_length_classes(type_info: bytes, consumed: int) -> None:
    assert _skip_type_info(type_info, 0) == consumed
    # 非零起点 + 尾随字节：只消费 TYPE_INFO 本身。
    assert _skip_type_info(b"\xaa" + type_info + b"\xbb\xbb", 1) == consumed + 1


def test_skip_type_info_rejects_unsupported_unknown_and_truncated_types() -> None:
    assert _skip_type_info(b"", 0) == 0
    unsupported = (
        b"\x22",  # IMAGE（LONGLEN）
        b"\x23",  # TEXT（LONGLEN）
        b"\x63",  # NTEXT（LONGLEN）
        b"\x62",  # sql_variant
        b"\xf0",  # UDT
        b"\xf1",  # XML
        b"\xf4",  # JSON
        b"\xf5",  # VECTOR
        b"\xe7\xff\xff" + _COLLATION,  # nvarchar(max)：PLP
        b"\xa7\xff\xff" + _COLLATION,  # varchar(max)
        b"\xa5\xff\xff",  # varbinary(max)
    )
    for type_info in unsupported:
        with pytest.raises(SqlServerChannelError) as exc:
            _skip_type_info(type_info, 0)
        assert _code(exc) == "SQLSERVER_TYPE_UNSUPPORTED", type_info
    for type_info in (b"\x99", b"\x2c", b"\x26", b"\x6c\x11", b"\xe7\x00", b"\xe7\x10\x00\x09"):
        with pytest.raises(SqlServerChannelError) as exc:
            _skip_type_info(type_info, 0)
        assert _code(exc) == "SQLSERVER_PROTOCOL_INVALID", type_info


def test_colmetadata_parse_handles_no_metadata_and_truncation() -> None:
    assert _parse_colmetadata(b"\xff\xff", 0) == ([], 2)
    for payload in (b"\x01", b"\x01\x00\x00\x00", b"\x01\x00" + b"\x00" * 6):
        with pytest.raises(SqlServerChannelError) as exc:
            _parse_colmetadata(payload, 0)
        assert _code(exc) == "SQLSERVER_PROTOCOL_INVALID"


def _raises(code: str, payload: bytes, type_id: int) -> None:
    with pytest.raises(SqlServerChannelError) as exc:
        _read_row_value(payload, 0, _ColumnMeta(type_id=type_id))
    assert _code(exc) == code, (payload, hex(type_id))


def test_row_values_decode_scalar_types_and_nulls() -> None:
    nvarchar = _ColumnMeta(type_id=0xE7)
    varchar = _ColumnMeta(type_id=0xA7)
    assert _read_row_value(b"\xff\xff", 0, nvarchar) == ("NULL", 2)
    assert _read_row_value(b"\x04\x00" + _ucs2("ok"), 0, nvarchar) == ("ok", 6)
    assert _read_row_value(b"\x02\x00ok", 0, varchar) == ("ok", 4)

    # INT1 = tinyint，无符号。
    assert _read_row_value(b"\xfe", 0, _ColumnMeta(type_id=0x30)) == ("254", 1)
    assert _read_row_value(struct.pack("<h", -2), 0, _ColumnMeta(type_id=0x34)) == ("-2", 2)
    assert _read_row_value(struct.pack("<i", 42), 0, _ColumnMeta(type_id=0x38)) == ("42", 4)
    assert _read_row_value(struct.pack("<q", 2**40), 0, _ColumnMeta(type_id=0x7F)) == (
        str(2**40),
        8,
    )
    assert _read_row_value(b"\x01", 0, _ColumnMeta(type_id=0x32)) == ("1", 1)
    assert _read_row_value(struct.pack("<f", 1.5), 0, _ColumnMeta(type_id=0x3B)) == ("1.5", 4)
    assert _read_row_value(struct.pack("<d", 0.1), 0, _ColumnMeta(type_id=0x3E)) == ("0.1", 8)
    assert _read_row_value(b"", 0, _ColumnMeta(type_id=0x1F)) == ("NULL", 0)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (b"\x00", ("NULL", 1)),
        (b"\x01\xff", ("255", 2)),
        (b"\x02" + struct.pack("<h", -300), ("-300", 3)),
        (b"\x04" + struct.pack("<i", 42), ("42", 5)),
        (b"\x04" + struct.pack("<i", -7), ("-7", 5)),
        (b"\x08" + struct.pack("<q", -(2**40)), (str(-(2**40)), 9)),
    ],
)
def test_row_value_decodes_nullable_intn(payload: bytes, expected: tuple[str, int]) -> None:
    assert _read_row_value(payload, 0, _ColumnMeta(type_id=0x26)) == expected


def test_row_value_decodes_nullable_bitn_and_fltn() -> None:
    bitn = _ColumnMeta(type_id=0x68)
    fltn = _ColumnMeta(type_id=0x6D)
    assert _read_row_value(b"\x00", 0, bitn) == ("NULL", 1)
    assert _read_row_value(b"\x01\x00", 0, bitn) == ("0", 2)
    assert _read_row_value(b"\x01\x01", 0, bitn) == ("1", 2)
    assert _read_row_value(b"\x00", 0, fltn) == ("NULL", 1)
    assert _read_row_value(b"\x04" + struct.pack("<f", 3.25), 0, fltn) == ("3.25", 5)
    assert _read_row_value(b"\x08" + struct.pack("<d", -2.5), 0, fltn) == ("-2.5", 9)


def test_row_value_truncation_and_bad_lengths_fail_closed() -> None:
    for payload, type_id in (
        (b"\x01", 0xE7),  # 长度字段截断
        (b"\x08\x00ab", 0xE7),  # 值截断
        (b"\x01", 0x38),  # INT4 截断
        (b"", 0x26),  # INTN 无长度字节
        (b"\x04\x01", 0x26),  # INTN 值截断
        (b"\x03\x00\x00\x00", 0x26),  # INTN 非法长度
        (b"\x02\x00\x00", 0x68),  # BITN 非法长度
        (b"\x02\x00\x00", 0x6D),  # FLTN 非法长度
    ):
        _raises("SQLSERVER_PROTOCOL_INVALID", payload, type_id)


@pytest.mark.parametrize(
    "type_id",
    [
        0x24,
        0x6A,
        0x6C,
        0x37,
        0x3F,
        0x6E,
        0x3C,
        0x7A,
        0x6F,
        0x3D,
        0x3A,
        0x28,
        0x29,
        0x2A,
        0x2B,
        0xA5,
        0xAD,
        0x25,
        0x27,
        0x2D,
        0x2F,
    ],
)
def test_row_value_rejects_unsupported_types_explicitly(type_id: int) -> None:
    # GUID / DECIMAL / MONEY / DATETIME / DATE / TIME / binary / legacy：显式报错，不静默为空。
    _raises("SQLSERVER_TYPE_UNSUPPORTED", b"\x04\x00\x00\x00\x00", type_id)


def test_tabular_response_decodes_nullable_int_column_end_to_end() -> None:
    # QA 复现：单列 INTN 值 42 旧实现解析为 ('', '', 0)。
    payload = (
        _colmeta(b"\x26\x04", b"\xe7\x00\x01" + _COLLATION, b"\x26\x01")
        + bytes([_TOKEN_ROW])
        + b"\x04"
        + struct.pack("<i", 42)
        + struct.pack("<H", 4)
        + _ucs2("ok")
        + b"\x01\x07"
        + bytes([_TOKEN_ROW])
        + b"\x00"
        + b"\xff\xff"
        + b"\x00"
        + _done()
    )
    assert _parse_query_response(payload) == ("42\tok\t7\nNULL\tNULL\tNULL", "", 0)


# 按 MS-TDS 逐字节手工构造（不经 _colmeta 助手）：SELECT CAST(42 AS int NULL) AS id, N'ok' AS name
_SPEC_COLMETADATA = bytes.fromhex(
    "81"  # COLMETADATA
    "0200"  # Count = 2
    "00000000"
    "0900"  # col1 UserType(ULONG) + Flags(nullable)
    "2604"  # TYPE_INFO: INTN, max length 4
    "02"
    "6900"
    "6400"  # ColName B_VARCHAR: 2 chars "id"
    "00000000"
    "0900"  # col2 UserType + Flags
    "e71400"
    "0904d00034"  # TYPE_INFO: NVARCHAR(10), max length 20 bytes + COLLATION
    "04"
    "6e00"
    "6100"
    "6d00"
    "6500"  # ColName B_VARCHAR: 4 chars "name"
)
_SPEC_ROW = bytes.fromhex(
    "d1"  # ROW
    "04"
    "2a000000"  # INTN: length 4, 42
    "0400"
    "6f00"
    "6b00"  # NVARCHAR: 4 bytes "ok"
)
_SPEC_DONE = bytes.fromhex("fd1000c1000100000000000000")


def test_spec_encoded_colmetadata_with_b_varchar_colname_decodes_rows() -> None:
    # 回归：旧实现按 US_VARCHAR 读 ColName，真 SQL Server 结果被静默解析为 ('', '', 0)。
    assert _parse_query_response(_SPEC_COLMETADATA + _SPEC_ROW + _SPEC_DONE) == ("42\tok", "", 0)
    columns, end = _parse_colmetadata(_SPEC_COLMETADATA, 1)
    assert [c.type_id for c in columns] == [0x26, 0xE7]
    assert end == len(_SPEC_COLMETADATA)


def test_colname_missing_or_truncated_fails_closed() -> None:
    for payload in (
        _SPEC_COLMETADATA[:-1],  # ColName 字符被截断
        _SPEC_COLMETADATA[:-9],  # ColName 长度字节缺失
        _SPEC_COLMETADATA[:13],  # 第 1 列 ColName 越界（声明 2 字符仅剩 1 字节）
    ):
        with pytest.raises(SqlServerChannelError) as exc:
            _parse_query_response(payload + _SPEC_ROW + _SPEC_DONE)
        assert _code(exc) == "SQLSERVER_PROTOCOL_INVALID"
        with pytest.raises(SqlServerChannelError) as exc:
            _parse_colmetadata(payload, 1)
        assert _code(exc) == "SQLSERVER_PROTOCOL_INVALID"


def test_us_varchar_encoded_colname_is_not_silently_accepted() -> None:
    # 旧假 server 的错误编码（2 字节长度）不得再被静默解析为空结果。
    wrong = (
        bytes([_TOKEN_COLMETADATA])
        + struct.pack("<H", 1)
        + struct.pack("<IH", 0, 0)
        + b"\x26\x04"
        + struct.pack("<H", 1)
        + _ucs2("v")
    )
    with pytest.raises(SqlServerChannelError) as exc:
        _parse_query_response(
            wrong + bytes([_TOKEN_ROW]) + b"\x04" + struct.pack("<i", 42) + _done()
        )
    assert _code(exc) == "SQLSERVER_PROTOCOL_INVALID"


def test_tabular_response_rejects_unsupported_column_types() -> None:
    guid_row = _colmeta(b"\x24\x10") + bytes([_TOKEN_ROW]) + b"\x10" + b"\x00" * 16 + _done()
    text_meta = _colmeta(b"\x23\x10\x00\x00\x00" + _COLLATION) + _done()
    for payload in (guid_row, text_meta):
        with pytest.raises(SqlServerChannelError) as exc:
            _parse_query_response(payload)
        assert _code(exc) == "SQLSERVER_TYPE_UNSUPPORTED"


def test_tabular_response_maps_rows_info_envchange_and_errors() -> None:
    envchange = bytes([_TOKEN_ENVCHANGE]) + struct.pack("<H", 3) + b"\x01\x00\x00"
    info = bytes([_TOKEN_INFO]) + _error_body("changed db")
    payload = (
        envchange
        + info
        + _colmeta(b"\x38", b"\xe7\x00\x01" + b"\x00" * 5)
        + bytes([_TOKEN_ROW])
        + struct.pack("<i", 42)
        + struct.pack("<H", 4)
        + _ucs2("ok")
        + _done(token=_TOKEN_DONEINPROC)
    )
    assert _parse_query_response(payload) == ("42\tok", "", 0)

    error_payload = bytes([_TOKEN_ERROR]) + _error_body("Invalid object name") + _done(error=True)
    assert _parse_query_response(error_payload) == ("", "Invalid object name", 1)
    assert _parse_query_response(_done(error=True)) == ("", "", 1)

    # 截断的 LOGINACK / ENVCHANGE / DONE：显式报 SQLSERVER_PROTOCOL_INVALID，不再静默停止。
    for truncated in (
        bytes([_TOKEN_LOGINACK, 0x01]),
        bytes([_TOKEN_ENVCHANGE, 0x01]),
        bytes([_TOKEN_DONE, 0x00]),
        # 声明长度越过 payload 边界。
        bytes([_TOKEN_LOGINACK]) + struct.pack("<H", 99),
        bytes([_TOKEN_ENVCHANGE]) + struct.pack("<H", 99),
    ):
        with pytest.raises(SqlServerChannelError) as exc:
            _parse_tabular_response(truncated)
        assert _code(exc) == "SQLSERVER_PROTOCOL_INVALID"

    for unsupported in (bytes([_TOKEN_NBCROW]), b"\x42"):
        with pytest.raises(SqlServerChannelError) as exc:
            _parse_tabular_response(unsupported)
        assert _code(exc) == "SQLSERVER_PROTOCOL_INVALID"


def test_order_token_is_parsed_not_rejected() -> None:
    # C-8（第 11 条）：ORDER 令牌（0xA9）按长度跳过，含 ORDER BY 的查询正常返回。
    from app.connectors.sqlserver_proxy import _TOKEN_ORDER

    order = bytes([_TOKEN_ORDER]) + struct.pack("<H", 2) + struct.pack("<H", 1)
    payload = (
        _colmeta(b"\x38")
        + bytes([_TOKEN_ROW])
        + struct.pack("<i", 42)
        + order
        + _done()
    )
    assert _parse_query_response(payload) == ("42", "", 0)


def test_order_token_truncation_fails_closed() -> None:
    from app.connectors.sqlserver_proxy import _TOKEN_ORDER

    for truncated in (
        bytes([_TOKEN_ORDER, 0x02]),  # 长度字段截断
        bytes([_TOKEN_ORDER]) + struct.pack("<H", 99),  # 声明长度越界
        bytes([_TOKEN_ORDER]) + struct.pack("<H", 4) + b"\x01\x00",  # 体不足
    ):
        with pytest.raises(SqlServerChannelError) as exc:
            _parse_tabular_response(truncated)
        assert _code(exc) == "SQLSERVER_PROTOCOL_INVALID"


def test_error_token_short_body_does_not_overread() -> None:
    # C-8（第 11 条）：ERROR/INFO 体最小 6 字节（number4+state1+class1）；
    # 4–5 字节畸形体不越界读取，降级为通用消息。
    for length in (4, 5):
        body = struct.pack("<H", length) + b"\x00" * length
        message, end = _parse_error_token(body, 0)
        assert message == "query failed"
        assert end == len(body)


def test_login_response_requires_loginack_without_errors() -> None:
    _parse_login_response(_loginack() + _done())
    for payload in (_done(), bytes([_TOKEN_ERROR]) + _error_body("Login failed") + _loginack()):
        with pytest.raises(SqlServerChannelError) as exc:
            _parse_login_response(payload)
        assert _code(exc) == "SQLSERVER_AUTH_FAILED"


# ---------------------------------------------------------------------------
# 通道级异常路径：脚本化假 server，按顺序回放 TDS 消息。
# ---------------------------------------------------------------------------


class _AllowAllPolicy:
    def evaluate_command(self, request: object) -> CommandDecisionResponse:
        return CommandDecisionResponse(
            effect=CommandFilterEffect.ALLOW,
            action=CommandFilterAction.ACCEPT,
            reason_code="COMMAND_ACCEPTED_BY_DEFAULT",
            explain_trace=["test"],
            audit_event_id="pde_test",
        )

    def mask(self, request: object) -> MaskingResponse:
        return MaskingResponse(
            masked_text=str(getattr(request, "text", "")),
            redaction_count=0,
            explain_trace=[],
            audit_event_id="pde_mask",
        )


def _guard() -> CommandPolicyGuard:
    return CommandPolicyGuard(
        _AllowAllPolicy(),
        subject=SubjectRef(id="u1", tenant_id="t1"),
        resource=ResourceRef(id="a1", type="asset", tenant_id="t1"),
        account_id="acct",
        audit_sink=InMemoryCommandAuditSink(),
    )


@dataclass
class _Sink:
    events: list[CommandEvent] = field(default_factory=list)

    async def emit(self, event: CommandEvent) -> None:
        self.events.append(event)


async def _scripted_server(replies: list[bytes]) -> AsyncIterator[int]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            for reply in replies:
                await _read_tds_message(reader)
                writer.write(reply)
                await writer.drain()
            await reader.read()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield port
    finally:
        server.close()
        await server.wait_closed()


async def _run(port: int, *, ssl_target: bool = False) -> CommandEvent:
    target = SqlServerTarget("127.0.0.1", port, "", "sa")
    channel = await SqlServerQueryChannel.open(
        target, SqlServerCredential(password="pw"), policy=_guard(), connect_timeout=2
    )
    if ssl_target:
        # 跳过真实 CA：只验证 Prelogin 拒绝加密时在 start_tls 之前 fail-closed。
        channel._ssl = ssl.create_default_context()
    return await channel.run_query("SELECT 1", _Sink(), sequence=0)


_PRELOGIN_NO_TLS = _pack_tds(_TYPE_PRELOGIN, _build_prelogin(encrypt=_ENCRYPT_NOT_SUP))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("replies", "ssl_target", "expected"),
    [
        ([_pack_tds(_TYPE_SQL_BATCH, b"x")], False, "SQLSERVER_PROTOCOL_INVALID"),
        ([_PRELOGIN_NO_TLS], True, "SQLSERVER_TLS_NOT_AVAILABLE"),
        (
            [_PRELOGIN_NO_TLS, _pack_tds(_TYPE_LOGIN7, _loginack())],
            False,
            "SQLSERVER_AUTH_FAILED",
        ),
        (
            [
                _PRELOGIN_NO_TLS,
                _pack_tds(_TYPE_TABULAR, _loginack() + _done()),
                _pack_tds(_TYPE_PRELOGIN, _done()),
            ],
            False,
            "SQLSERVER_PROTOCOL_INVALID",
        ),
    ],
)
async def test_channel_fails_closed_on_unexpected_server_messages(
    replies: list[bytes], ssl_target: bool, expected: str
) -> None:
    async for port in _scripted_server(replies):
        with pytest.raises(SqlServerChannelError) as exc:
            await _run(port, ssl_target=ssl_target)
        assert _code(exc) == expected


@pytest.mark.asyncio
async def test_channel_maps_refused_connection_and_runs_script() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    with pytest.raises(SqlServerChannelError) as refused:
        await _run(closed_port)
    assert _code(refused) == "SQLSERVER_CONNECT_FAILED"

    row = bytes([_TOKEN_ROW]) + struct.pack("<i", 1)
    replies = [
        _PRELOGIN_NO_TLS,
        _pack_tds(_TYPE_TABULAR, _loginack() + _done()),
        _pack_tds(_TYPE_TABULAR, _colmeta(b"\x38") + row + _done()),
    ]
    async for port in _scripted_server(replies):
        channel = await SqlServerQueryChannel.open(
            SqlServerTarget("127.0.0.1", port, "app", "sa"),
            SqlServerCredential(password="pw"),
            policy=_guard(),
        )
        sink = _Sink()
        events = await channel.run_script(["SELECT 1"], sink, start_sequence=5)
        await channel.close()
    assert [(e.sequence, e.exit_code, e.output_excerpt) for e in events] == [(5, 0, "1")]
    assert sink.events == events


@pytest.mark.asyncio
async def test_channel_order_by_query_returns_rows_with_order_token() -> None:
    # C-8（第 11 条）：含 ORDER BY 的查询服务器返回 ORDER 令牌，通道正常解析返回行。
    from app.connectors.sqlserver_proxy import _TOKEN_ORDER

    order = bytes([_TOKEN_ORDER]) + struct.pack("<H", 2) + struct.pack("<H", 1)
    row = bytes([_TOKEN_ROW]) + struct.pack("<i", 7)
    replies = [
        _PRELOGIN_NO_TLS,
        _pack_tds(_TYPE_TABULAR, _loginack() + _done()),
        _pack_tds(_TYPE_TABULAR, _colmeta(b"\x38") + row + order + _done()),
    ]
    async for port in _scripted_server(replies):
        channel = await SqlServerQueryChannel.open(
            SqlServerTarget("127.0.0.1", port, "app", "sa"),
            SqlServerCredential(password="pw"),
            policy=_guard(),
        )
        sink = _Sink()
        event = await channel.run_query("SELECT id FROM t ORDER BY id", sink, sequence=0)
        await channel.close()
    assert event.exit_code == 0
    assert event.output_excerpt == "7"
