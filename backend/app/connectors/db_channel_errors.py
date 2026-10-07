"""#t71 数据库通道共享错误与输出摘要工具。"""

from __future__ import annotations

_OUTPUT_EXCERPT_LIMIT = 4096

# Design：建连失败用户可见文案（控制台）；错误码仍供日志 / QA。
DB_CONNECT_DENIED_COPY = "无法连接"
DB_TLS_CA_DENIED_COPY = "无法连接（需要 CA）"

# 映射到「无法连接（需要 CA）」的稳定错误码。
_TLS_CA_CODES = frozenset(
    {
        "PG_TLS_CA_MISSING",
        "PG_TLS_CA_INVALID",
        "MYSQL_TLS_CA_MISSING",
        "MYSQL_TLS_CA_INVALID",
        "SQLSERVER_TLS_CA_MISSING",
        "SQLSERVER_TLS_CA_INVALID",
        "ORACLE_TLS_CA_MISSING",
        "ORACLE_TLS_CA_INVALID",
    }
)

# 映射到「无法连接」的稳定错误码（Auth 不支持 / DENY·REVIEW / 建连失败等）。
_CONNECT_DENIED_CODES = frozenset(
    {
        "PG_AUTH_UNSUPPORTED",
        "PG_AUTH_FAILED",
        "PG_COMMAND_DENIED",
        "PG_CREDENTIAL_MISSING",
        "PG_CONNECT_FAILED",
        "PG_CONNECT_TIMEOUT",
        "PG_TLS_HANDSHAKE_FAILED",
        "PG_TLS_NOT_AVAILABLE",
        "MYSQL_AUTH_PLUGIN_UNSUPPORTED",
        "MYSQL_AUTH_FAILED",
        "MYSQL_COMMAND_DENIED",
        "MYSQL_CREDENTIAL_MISSING",
        "MYSQL_CONNECT_FAILED",
        "MYSQL_CONNECT_TIMEOUT",
        "MYSQL_TLS_HANDSHAKE_FAILED",
        "MYSQL_HANDSHAKE_INVALID",
        "MYSQL_PROTOCOL_INVALID",
        "SQLSERVER_AUTH_UNSUPPORTED",
        "SQLSERVER_AUTH_FAILED",
        "SQLSERVER_COMMAND_DENIED",
        "SQLSERVER_CREDENTIAL_MISSING",
        "SQLSERVER_CONNECT_FAILED",
        "SQLSERVER_CONNECT_TIMEOUT",
        "SQLSERVER_TLS_HANDSHAKE_FAILED",
        "SQLSERVER_TLS_NOT_AVAILABLE",
        "SQLSERVER_PROTOCOL_INVALID",
        "ORACLE_AUTH_UNSUPPORTED",
        "ORACLE_AUTH_FAILED",
        "ORACLE_COMMAND_DENIED",
        "ORACLE_CREDENTIAL_MISSING",
        "ORACLE_CONNECT_FAILED",
        "ORACLE_CONNECT_TIMEOUT",
        "ORACLE_TLS_HANDSHAKE_FAILED",
        "ORACLE_TLS_NOT_AVAILABLE",
        "ORACLE_PROTOCOL_INVALID",
    }
)


class DbChannelError(RuntimeError):
    """数据库代理通道错误，携带稳定错误码且不承载凭据上下文。

    :param code: 稳定的机器可读错误码，用于审计与安全回归断言。
    :param detail: 面向运维的人类可读描述，不得包含密码等敏感信息。
    """

    def __init__(self, code: str, detail: str, *, audit_event_id: str = "") -> None:
        self.code = code
        self.detail = detail
        self.audit_event_id = audit_event_id
        super().__init__(f"{code}: {detail}")

    @property
    def user_facing_copy(self) -> str:
        """控制台建连失败文案：缺 CA →「无法连接（需要 CA）」；其余 →「无法连接」。"""

        if self.code in _TLS_CA_CODES:
            return DB_TLS_CA_DENIED_COPY
        if self.code in _CONNECT_DENIED_CODES:
            return DB_CONNECT_DENIED_COPY
        return DB_CONNECT_DENIED_COPY


def merge_output_excerpt(stdout: str, stderr: str) -> str:
    """合并 stdout/stderr 为命令事件摘要，stderr 保留独立预算。"""

    if not stderr:
        return stdout[:_OUTPUT_EXCERPT_LIMIT]
    if not stdout:
        return stderr[:_OUTPUT_EXCERPT_LIMIT]
    err_budget = min(len(stderr), _OUTPUT_EXCERPT_LIMIT // 2)
    out_budget = _OUTPUT_EXCERPT_LIMIT - err_budget
    return stdout[:out_budget] + stderr[:err_budget]
