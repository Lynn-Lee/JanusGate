"""E-5b 自定义 SQL 报表的保守只读守卫与执行。

安全边界（v1，创建与运行两处都校验，防绕过）：

* 仅允许**单条只读 SELECT**。禁止 WITH/CTE、JOIN、子查询、UNION/INTERSECT/EXCEPT、
  多语句、``SELECT INTO``、``FOR UPDATE/SHARE`` 锁子句、DML/DDL/COPY/CALL/DO/EXPLAIN、
  事务与会话 SET 等。词法层先拒绝注释/分号/引号标识符/非法字符，语法层用受限
  递归下降只接受 ``SELECT [DISTINCT] 列 FROM 单表 [别名] [WHERE ...] [GROUP BY ...]
  [HAVING ...] [ORDER BY ...] [LIMIT n [OFFSET m]]``。
* 仅允许**白名单租户业务表与列**（全部带 ``tenant_id``），逐表显式列白名单，禁止
  敏感列（凭据/密钥/口令哈希/TOTP/恢复码/payload/metadata 等）与系统目录
  （``pg_*``/``information_schema``/``sqlite_master``）。**拒绝裸 ``*`` 与 ``别名.*``/``表.*``**
  （会绕过列白名单返回敏感列），仅 ``COUNT(*)`` 允许。函数仅白名单聚合
  ``COUNT/SUM/MIN/MAX/AVG``，其余函数调用一律拒绝。
* **租户强制**：WHERE 必须是顶层 AND 合取，且包含显式 ``tenant_id = :tenant_id``
  谓词（列在左、绑定参数在右）。拒绝 OR 绕过、字面量覆盖、跨列比较、子查询等
  无法证明安全的写法。参数经 DB API 绑定，禁止字符串拼接租户值。
* 解析通过后**从 AST 重新渲染**规范化 SQL 再执行（只用白名单标识符与重转义字面量），
  作为纵深防御。SQL 长度、列数、行数上限；PG 在只读事务中执行并设 ``statement_timeout``。
* 执行错误只回稳定码（``SQL_REPORT_INVALID``/``SQL_REPORT_FORBIDDEN``/
  ``SQL_REPORT_TIMEOUT``/``SQL_REPORT_FAILED``），不回显 SQL 原文/DB 异常细节/业务数据。

不引入新增运行时依赖（纯标准库词法/语法校验）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, NoReturn

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

SQL_MAX_LENGTH = 4000
SQL_MAX_COLUMNS = 30
SQL_MAX_ROWS = 1000
SQL_MAX_IN_ITEMS = 50
SQL_STATEMENT_TIMEOUT_MS = 5000
SQL_MAX_OFFSET = 1_000_000

# 稳定错误码。INVALID=语法/白名单/长度等；FORBIDDEN=租户强制失败或危险语句；
# TIMEOUT=statement_timeout 取消；FAILED=其余执行失败（不回显细节）。
SQL_REPORT_INVALID = "SQL_REPORT_INVALID"
SQL_REPORT_FORBIDDEN = "SQL_REPORT_FORBIDDEN"
SQL_REPORT_TIMEOUT = "SQL_REPORT_TIMEOUT"
SQL_REPORT_FAILED = "SQL_REPORT_FAILED"

# 每表显式列白名单（全部为带 tenant_id 的租户业务表）。敏感列一律不列入：
# assets 排除 username/credential/server_ca/trusted_ssh_ca_id；
# accounts 排除 username/secret_id/last_verify_message_id/last_gateway_verify_message_id；
# sessions 排除 connection_token_id/connector_session_id/connection_url/workflow_request_id/
#   jit_grant_id/failure_reason/audit_event_ids；
# audit_events 排除 message/event_metadata/previous_event_hash/event_hash/siem_delivery_error。
SQL_TABLE_COLUMNS: dict[str, frozenset[str]] = {
    "assets": frozenset(
        {
            "id", "tenant_id", "name", "address", "asset_type", "node_id", "zone_id",
            "platform_id", "port", "is_active", "description", "namespace",
            "created_at", "updated_at",
        }
    ),
    "accounts": frozenset(
        {
            "id", "tenant_id", "asset_id", "protocol", "organization_id", "team_id",
            "project_id", "status", "rotation_policy", "use_token_request",
            "token_ttl_seconds", "template_id", "verify_status", "last_verify_at",
            "credential_type", "gateway_verify_status", "last_gateway_verify_at",
            "created_at", "updated_at",
        }
    ),
    "sessions": frozenset(
        {
            "id", "tenant_id", "subject_id", "asset_id", "account_id", "connector_id",
            "protocol", "status", "client_ip", "client_ip_source",
            "created_at", "updated_at", "closed_at",
        }
    ),
    "audit_events": frozenset(
        {
            "id", "tenant_id", "actor_id", "actor_username", "event_type", "category",
            "action", "resource_type", "resource_id", "session_id", "severity",
            "sequence_number", "hash_algorithm", "siem_delivery_status",
            "siem_delivery_attempts", "siem_next_retry_at", "created_at",
        }
    ),
}

SQL_AGGREGATE_FUNCTIONS = frozenset({"COUNT", "SUM", "MIN", "MAX", "AVG"})

# P3-2：输出列别名不得与敏感列同名，避免误导性标签（别名只是白名单列的展示名）。
SQL_FORBIDDEN_ALIAS_NAMES = frozenset(
    {
        "username", "credential", "server_ca", "trusted_ssh_ca_id", "secret_id",
        "password_hash", "totp_secret", "recovery_codes", "private_key",
        "event_metadata", "message", "connection_token_id", "connection_url",
        "failure_reason", "siem_delivery_error", "previous_event_hash", "event_hash",
    }
)

# 语法关键字（大小写不敏感）。作为标识符/别名出现时一律拒绝。
_GRAMMAR_KEYWORDS = frozenset(
    {
        "SELECT", "DISTINCT", "FROM", "AS", "WHERE", "AND", "GROUP", "BY", "HAVING",
        "ORDER", "ASC", "DESC", "LIMIT", "OFFSET", "IS", "NOT", "NULL", "IN", "TRUE",
        "FALSE",
    }
)
# 危险/不支持关键字：出现即 FORBIDDEN（含 OR 绕过、集合操作、锁子句、DML/DDL 等）。
_FORBIDDEN_KEYWORDS = frozenset(
    {
        "OR", "UNION", "INTERSECT", "EXCEPT", "WITH", "JOIN", "INNER", "LEFT", "RIGHT",
        "FULL", "CROSS", "OUTER", "NATURAL", "ON", "USING", "INTO", "FOR", "SHARE",
        "UPDATE", "INSERT", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE", "COPY",
        "CALL", "DO", "SET", "EXPLAIN", "ANALYZE", "BEGIN", "COMMIT", "ROLLBACK",
        "GRANT", "REVOKE", "EXEC", "EXECUTE", "LIKE", "ILIKE", "BETWEEN", "EXISTS",
        "CASE", "WHEN", "THEN", "ELSE", "END", "CAST", "COLLATE", "RETURNING", "VALUES",
        "TABLE", "ONLY", "LATERAL", "SIMILAR", "ESCAPE", "ANY", "SOME", "ALL", "ARRAY",
        "ROW", "ROWS", "RANGE", "OVER", "PARTITION", "WINDOW", "FILTER", "WITHIN",
        "RECURSIVE", "LOCK", "NOWAIT", "SKIP", "LOCKED", "CURRENT", "OF",
    }
)
_KEYWORDS = _GRAMMAR_KEYWORDS | _FORBIDDEN_KEYWORDS

_COMPARISON_OPS = frozenset({"=", "!=", "<>", "<", "<=", ">", ">="})
_ALLOWED_CHARS = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"
    " \t\r\n'(),.:=<>!+-*/%"
)
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUMBER_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?")


class SqlReportError(Exception):
    """携带稳定错误码与 HTTP 状态；消息即稳定码，不含 SQL/DB 细节。"""

    def __init__(self, code: str, http_status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.http_status = http_status


@dataclass(frozen=True)
class _Token:
    kind: str  # ident | keyword | number | string | param | op
    value: str
    upper: str = ""


@dataclass
class _Column:
    qualifier: str | None
    name: str


@dataclass
class _SelectItem:
    column: _Column | None = None
    func: str | None = None
    func_arg_star: bool = False
    func_arg: _Column | None = None
    alias: str | None = None


@dataclass
class _Literal:
    kind: str  # string | number | bool | param
    value: Any


@dataclass
class _Predicate:
    left: _Column | _SelectItem
    op: str  # = != <> < <= > >= | IS NULL | IS NOT NULL | IN
    right: _Literal | None = None
    in_items: list[_Literal] = field(default_factory=list)
    is_tenant_guard: bool = False


@dataclass
class _Plan:
    distinct: bool
    items: list[_SelectItem]
    table: str
    alias: str | None
    where: list[_Predicate]
    group_by: list[_Column]
    having: list[_Predicate]
    order_by: list[tuple[_Column, str]]
    limit: int | None
    offset: int | None
    sql: str = ""


def _tokenize(sql: str) -> list[_Token]:
    if len(sql) > SQL_MAX_LENGTH:
        raise SqlReportError(SQL_REPORT_INVALID)
    if not sql.strip():
        raise SqlReportError(SQL_REPORT_INVALID)
    # 注释/分号/引号标识符/反斜杠等在任何位置都拒绝（防注释与多语句绕过）。
    for forbidden in ("--", "/*", "*/", ";", "\\", '"', "`"):
        if forbidden in sql:
            raise SqlReportError(SQL_REPORT_INVALID)
    for ch in sql:
        if ch not in _ALLOWED_CHARS:
            raise SqlReportError(SQL_REPORT_INVALID)

    tokens: list[_Token] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if ch == "'":
            j = i + 1
            buf: list[str] = []
            while j < n:
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        buf.append("'")
                        j += 2
                        continue
                    break
                if sql[j] in "\r\n":
                    raise SqlReportError(SQL_REPORT_INVALID)
                buf.append(sql[j])
                j += 1
            if j >= n:
                raise SqlReportError(SQL_REPORT_INVALID)
            tokens.append(_Token("string", "".join(buf)))
            i = j + 1
            continue
        if ch == ":":
            match = _IDENT_RE.match(sql, i + 1)
            if not match:
                raise SqlReportError(SQL_REPORT_INVALID)
            tokens.append(_Token("param", match.group(0)))
            i = match.end()
            continue
        if ch.isalpha() or ch == "_":
            match = _IDENT_RE.match(sql, i)
            if match is None:
                raise SqlReportError(SQL_REPORT_INVALID)
            word = match.group(0)
            upper = word.upper()
            kind = "keyword" if upper in _KEYWORDS else "ident"
            tokens.append(_Token(kind, word, upper))
            i = match.end()
            continue
        if ch.isdigit():
            match = _NUMBER_RE.match(sql, i)
            if match is None:
                raise SqlReportError(SQL_REPORT_INVALID)
            tokens.append(_Token("number", match.group(0)))
            i = match.end()
            continue
        two = sql[i : i + 2]
        if two in ("<=", ">=", "!=", "<>"):
            tokens.append(_Token("op", two))
            i += 2
            continue
        if ch in "=<>+-*/%(),.":
            tokens.append(_Token("op", ch))
            i += 1
            continue
        raise SqlReportError(SQL_REPORT_INVALID)
    if not tokens:
        raise SqlReportError(SQL_REPORT_INVALID)
    return tokens


class _Parser:
    def __init__(self, tokens: list[_Token]) -> None:
        self._tokens = tokens
        self._pos = 0
        self._table: str = ""
        self._alias: str | None = None

    def _peek(self) -> _Token | None:
        if self._pos < len(self._tokens):
            return self._tokens[self._pos]
        return None

    def _next(self) -> _Token:
        token = self._peek()
        if token is None:
            raise SqlReportError(SQL_REPORT_INVALID)
        self._pos += 1
        return token

    def _expect_keyword(self, word: str) -> None:
        token = self._peek()
        if token is None or token.kind != "keyword" or token.upper != word:
            self._fail_unexpected(token)
        self._pos += 1

    def _accept_keyword(self, word: str) -> bool:
        token = self._peek()
        if token is not None and token.kind == "keyword" and token.upper == word:
            self._pos += 1
            return True
        return False

    def _fail_unexpected(self, token: _Token | None) -> NoReturn:
        if token is not None and token.kind == "keyword" and token.upper in _FORBIDDEN_KEYWORDS:
            raise SqlReportError(SQL_REPORT_FORBIDDEN)
        raise SqlReportError(SQL_REPORT_INVALID)

    def _expect_op(self, op: str) -> None:
        token = self._peek()
        if token is None or token.kind != "op" or token.value != op:
            self._fail_unexpected(token)
        self._pos += 1

    def _accept_op(self, op: str) -> bool:
        token = self._peek()
        if token is not None and token.kind == "op" and token.value == op:
            self._pos += 1
            return True
        return False

    def _ident(self) -> str:
        token = self._peek()
        if token is None or token.kind != "ident":
            self._fail_unexpected(token)
        self._pos += 1
        return token.value.lower()

    def parse(self) -> _Plan:
        self._expect_keyword("SELECT")
        distinct = self._accept_keyword("DISTINCT")
        items = self._parse_select_list()
        self._expect_keyword("FROM")
        self._parse_table()
        where: list[_Predicate] = []
        if self._accept_keyword("WHERE"):
            where = self._parse_predicates(allow_aggregate_left=False)
        group_by: list[_Column] = []
        if self._accept_keyword("GROUP"):
            self._expect_keyword("BY")
            group_by = self._parse_column_list()
        having: list[_Predicate] = []
        if self._accept_keyword("HAVING"):
            having = self._parse_predicates(allow_aggregate_left=True)
        order_by: list[tuple[_Column, str]] = []
        if self._accept_keyword("ORDER"):
            self._expect_keyword("BY")
            order_by = self._parse_order_list()
        limit: int | None = None
        offset: int | None = None
        if self._accept_keyword("LIMIT"):
            limit = self._parse_int(1, SQL_MAX_ROWS)
            if self._accept_keyword("OFFSET"):
                offset = self._parse_int(0, SQL_MAX_OFFSET)
        if self._peek() is not None:
            self._fail_unexpected(self._peek())
        plan = _Plan(
            distinct=distinct,
            items=items,
            table=self._table,
            alias=self._alias,
            where=where,
            group_by=group_by,
            having=having,
            order_by=order_by,
            limit=limit,
            offset=offset,
        )
        self._validate_columns(plan)
        if not any(predicate.is_tenant_guard for predicate in where):
            raise SqlReportError(SQL_REPORT_FORBIDDEN)
        return plan

    def _parse_select_list(self) -> list[_SelectItem]:
        items: list[_SelectItem] = []
        while True:
            items.append(self._parse_select_item())
            if len(items) > SQL_MAX_COLUMNS:
                raise SqlReportError(SQL_REPORT_INVALID)
            if not self._accept_op(","):
                break
        return items

    def _parse_select_item(self) -> _SelectItem:
        token = self._peek()
        if token is not None and token.kind == "op" and token.value == "*":
            # P1-1：裸 * 会绕过逐表列白名单返回敏感列，一律拒绝（COUNT(*) 仍允许）。
            raise SqlReportError(SQL_REPORT_INVALID)
        item = self._parse_select_expr()
        if self._accept_keyword("AS"):
            alias = self._ident()
            if alias in SQL_FORBIDDEN_ALIAS_NAMES:
                raise SqlReportError(SQL_REPORT_INVALID)
            item.alias = alias
        return item

    def _parse_select_expr(self) -> _SelectItem:
        token = self._peek()
        if (
            token is not None
            and token.kind == "ident"
            and token.upper in SQL_AGGREGATE_FUNCTIONS
            and self._pos + 1 < len(self._tokens)
            and self._tokens[self._pos + 1].kind == "op"
            and self._tokens[self._pos + 1].value == "("
        ):
            func = token.upper
            self._pos += 2
            if self._accept_op("*"):
                if func != "COUNT":
                    raise SqlReportError(SQL_REPORT_INVALID)
                self._expect_op(")")
                return _SelectItem(func=func, func_arg_star=True)
            arg = self._parse_column()
            self._expect_op(")")
            return _SelectItem(func=func, func_arg=arg)
        if token is not None and token.kind == "ident" and self._pos + 1 < len(
            self._tokens
        ) and self._tokens[self._pos + 1].kind == "op" and self._tokens[self._pos + 1].value == "(":
            # 非白名单函数调用一律拒绝。
            raise SqlReportError(SQL_REPORT_INVALID)
        return _SelectItem(column=self._parse_column())

    def _parse_table(self) -> None:
        table = self._ident()
        if table not in SQL_TABLE_COLUMNS:
            raise SqlReportError(SQL_REPORT_INVALID)
        self._table = table
        token = self._peek()
        if (token is not None and token.kind == "ident") or self._accept_keyword("AS"):
            self._alias = self._ident()

    def _parse_column(self) -> _Column:
        first = self._ident()
        if self._accept_op("."):
            qualifier = first
            name = self._ident()
        else:
            qualifier = None
            name = first
        return _Column(qualifier=qualifier, name=name)

    def _validate_column(self, column: _Column) -> None:
        if column.qualifier is not None and column.qualifier not in (self._table, self._alias):
            raise SqlReportError(SQL_REPORT_INVALID)
        if column.name not in SQL_TABLE_COLUMNS[self._table]:
            raise SqlReportError(SQL_REPORT_INVALID)

    def _validate_columns(self, plan: _Plan) -> None:
        for item in plan.items:
            if item.column is not None:
                self._validate_column(item.column)
            if item.func_arg is not None:
                self._validate_column(item.func_arg)
        for predicate in [*plan.where, *plan.having]:
            left = predicate.left
            if isinstance(left, _Column):
                self._validate_column(left)
            else:
                if left.column is not None:
                    self._validate_column(left.column)
                if left.func_arg is not None:
                    self._validate_column(left.func_arg)
        for column in plan.group_by:
            self._validate_column(column)
        aliases = {item.alias for item in plan.items if item.alias}
        for column, _direction in plan.order_by:
            if column.qualifier is None and column.name in aliases:
                continue
            self._validate_column(column)

    def _parse_column_list(self) -> list[_Column]:
        columns = [self._parse_column()]
        while self._accept_op(","):
            columns.append(self._parse_column())
        return columns

    def _parse_order_list(self) -> list[tuple[_Column, str]]:
        items: list[tuple[_Column, str]] = []
        while True:
            column = self._parse_column()
            direction = "ASC"
            if self._accept_keyword("DESC"):
                direction = "DESC"
            else:
                self._accept_keyword("ASC")
            items.append((column, direction))
            if not self._accept_op(","):
                break
        return items

    def _parse_predicates(self, *, allow_aggregate_left: bool) -> list[_Predicate]:
        predicates = [self._parse_predicate(allow_aggregate_left=allow_aggregate_left)]
        while True:
            token = self._peek()
            if token is not None and token.kind == "keyword" and token.upper == "OR":
                raise SqlReportError(SQL_REPORT_FORBIDDEN)
            if not self._accept_keyword("AND"):
                break
            predicates.append(self._parse_predicate(allow_aggregate_left=allow_aggregate_left))
        return predicates

    def _parse_predicate(self, *, allow_aggregate_left: bool) -> _Predicate:
        left: _Column | _SelectItem = (
            self._parse_select_expr() if allow_aggregate_left else self._parse_column()
        )
        token = self._peek()
        if token is not None and token.kind == "keyword" and token.upper == "IS":
            if isinstance(left, _Column) and left.name == "tenant_id":
                raise SqlReportError(SQL_REPORT_FORBIDDEN)
            self._pos += 1
            negated = self._accept_keyword("NOT")
            self._expect_keyword("NULL")
            return _Predicate(left=left, op="IS NOT NULL" if negated else "IS NULL")
        if token is not None and token.kind == "keyword" and token.upper == "IN":
            if isinstance(left, _Column) and left.name == "tenant_id":
                raise SqlReportError(SQL_REPORT_FORBIDDEN)
            self._pos += 1
            self._expect_op("(")
            in_items = [self._parse_value()]
            while self._accept_op(","):
                in_items.append(self._parse_value())
                if len(in_items) > SQL_MAX_IN_ITEMS:
                    raise SqlReportError(SQL_REPORT_INVALID)
            self._expect_op(")")
            return _Predicate(left=left, op="IN", in_items=in_items)
        if token is None or token.kind != "op" or token.value not in _COMPARISON_OPS:
            self._fail_unexpected(token)
        op = self._next().value
        right = self._parse_value()
        is_tenant_guard = (
            isinstance(left, _Column)
            and left.name == "tenant_id"
            and op == "="
            and right.kind == "param"
            and right.value == "tenant_id"
        )
        if isinstance(left, _Column) and left.name == "tenant_id" and not is_tenant_guard:
            raise SqlReportError(SQL_REPORT_FORBIDDEN)
        return _Predicate(left=left, op=op, right=right, is_tenant_guard=is_tenant_guard)

    def _parse_value(self) -> _Literal:
        token = self._peek()
        if token is None:
            raise SqlReportError(SQL_REPORT_INVALID)
        if token.kind == "string":
            self._pos += 1
            return _Literal("string", token.value)
        if token.kind == "number":
            self._pos += 1
            return _Literal("number", token.value)
        if token.kind == "param":
            self._pos += 1
            if token.value != "tenant_id":
                raise SqlReportError(SQL_REPORT_INVALID)
            return _Literal("param", token.value)
        if token.kind == "keyword" and token.upper in ("TRUE", "FALSE"):
            self._pos += 1
            return _Literal("bool", token.upper == "TRUE")
        if token.kind == "keyword" and token.upper == "NULL":
            # NULL 只允许出现在 IS [NOT] NULL，不允许作为比较右值。
            raise SqlReportError(SQL_REPORT_INVALID)
        self._fail_unexpected(token)
        raise SqlReportError(SQL_REPORT_INVALID)

    def _parse_int(self, minimum: int, maximum: int) -> int:
        token = self._peek()
        if token is None or token.kind != "number" or "." in token.value:
            self._fail_unexpected(token)
        self._pos += 1
        value = int(token.value)
        if value < minimum or value > maximum:
            raise SqlReportError(SQL_REPORT_INVALID)
        return value


def _render_literal(literal: _Literal) -> str:
    if literal.kind == "string":
        # P3-1：转义字面量内的冒号（text() 把 \: 当字面冒号），避免 ':tenant_id' 等
        # 被 SQLAlchemy text() 误当作绑定参数；唯一绑定参数仍是 :tenant_id。
        escaped = str(literal.value).replace("'", "''").replace(":", "\\:")
        return "'" + escaped + "'"
    if literal.kind == "number":
        return str(literal.value)
    if literal.kind == "bool":
        return "TRUE" if literal.value else "FALSE"
    return ":tenant_id"


def _render_column(column: _Column, alias: str | None) -> str:
    qualifier = column.qualifier or alias
    if qualifier:
        return f"{qualifier}.{column.name}"
    return column.name


def _render_item(item: _SelectItem, alias: str | None) -> str:
    if item.func:
        if item.func_arg_star:
            arg = "*"
        else:
            if item.func_arg is None:
                raise SqlReportError(SQL_REPORT_INVALID)
            arg = _render_column(item.func_arg, alias)
        text_sql = f"{item.func}({arg})"
    else:
        if item.column is None:
            raise SqlReportError(SQL_REPORT_INVALID)
        text_sql = _render_column(item.column, alias)
    if item.alias:
        text_sql += f" AS {item.alias}"
    return text_sql


def _render_predicate(predicate: _Predicate, alias: str | None) -> str:
    if isinstance(predicate.left, _Column):
        left = _render_column(predicate.left, alias)
    else:
        left = _render_item(predicate.left, alias)
    if predicate.op in ("IS NULL", "IS NOT NULL"):
        return f"{left} {predicate.op}"
    if predicate.op == "IN":
        items = ", ".join(_render_literal(item) for item in predicate.in_items)
        return f"{left} IN ({items})"
    if predicate.right is None:
        raise SqlReportError(SQL_REPORT_INVALID)
    return f"{left} {predicate.op} {_render_literal(predicate.right)}"


def _render(plan: _Plan) -> str:
    parts = ["SELECT"]
    if plan.distinct:
        parts.append("DISTINCT")
    parts.append(", ".join(_render_item(item, plan.alias) for item in plan.items))
    parts.append("FROM")
    parts.append(plan.table if not plan.alias else f"{plan.table} AS {plan.alias}")
    if plan.where:
        parts.append("WHERE")
        parts.append(" AND ".join(_render_predicate(p, plan.alias) for p in plan.where))
    if plan.group_by:
        parts.append("GROUP BY")
        parts.append(", ".join(_render_column(c, plan.alias) for c in plan.group_by))
    if plan.having:
        parts.append("HAVING")
        parts.append(" AND ".join(_render_predicate(p, plan.alias) for p in plan.having))
    if plan.order_by:
        parts.append("ORDER BY")
        aliases = {item.alias for item in plan.items if item.alias}
        fragments = []
        for column, direction in plan.order_by:
            if column.qualifier is None and column.name in aliases:
                fragments.append(f"{column.name} {direction}")
            else:
                fragments.append(f"{_render_column(column, plan.alias)} {direction}")
        parts.append(", ".join(fragments))
    if plan.limit is not None:
        parts.append(f"LIMIT {plan.limit}")
        if plan.offset is not None:
            parts.append(f"OFFSET {plan.offset}")
    return " ".join(parts)


def validate_sql_report(sql: str) -> _Plan:
    """校验并返回规范化执行计划。创建与运行两处都调用，防绕过写入。"""

    tokens = _tokenize(sql)
    plan = _Parser(tokens).parse()
    plan.sql = _render(plan)
    return plan


def _json_value(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return str(value)


def _sqlstate(exc: DBAPIError) -> str | None:
    orig = exc.orig
    for attr in ("sqlstate", "pgcode"):
        code = getattr(orig, attr, None)
        if code:
            return str(code)
    return None


async def execute_sql_report(db: AsyncSession, *, sql: str, tenant_id: str) -> dict[str, Any]:
    """在只读事务/行数上限内执行已校验 SQL，结果仅白名单列与有限行。"""

    plan = validate_sql_report(sql)
    dialect = db.bind.dialect.name if db.bind is not None else ""
    try:
        if dialect == "postgresql":
            await db.execute(text("SET LOCAL transaction_read_only = on"))
            await db.execute(text(f"SET LOCAL statement_timeout = {SQL_STATEMENT_TIMEOUT_MS}"))
        result = await db.execute(text(plan.sql).bindparams(tenant_id=tenant_id))
        columns = list(result.keys())
        fetched = result.fetchmany(SQL_MAX_ROWS + 1)
        truncated = len(fetched) > SQL_MAX_ROWS
        rows = fetched[:SQL_MAX_ROWS]
        data = [[_json_value(value) for value in row] for row in rows]
        return {
            "columns": columns,
            "rows": data,
            "row_count": len(data),
            "truncated": truncated,
        }
    except DBAPIError as exc:
        state = _sqlstate(exc)
        if state == "57014":
            raise SqlReportError(SQL_REPORT_TIMEOUT, http_status=504) from None
        if state == "25006":
            raise SqlReportError(SQL_REPORT_FORBIDDEN) from None
        raise SqlReportError(SQL_REPORT_FAILED) from None
    except SqlReportError:
        raise
    except Exception:
        raise SqlReportError(SQL_REPORT_FAILED) from None
    finally:
        await db.rollback()