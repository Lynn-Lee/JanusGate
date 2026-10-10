"""``auth_type`` 归一：Python 与 SQL 去掉同一组首尾空白。

只处理空格、制表符、回车和换行。PostgreSQL ``trim()`` 不去制表符，Python
``str.strip()`` 又会去掉全部 Unicode 空白，两边分开用会把 ``ldap\\t`` 锁在登录外。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.functions import FunctionElement
from sqlalchemy.types import String

# 与 SQL ``chr`` / ``char`` 的 32、9、13、10 相同，顺序不参与匹配。
AUTH_TYPE_EDGE_CHARS = " \t\r\n"


def normalize_auth_type(value: object) -> str:
    """去掉首尾空格、制表符、回车、换行后小写。

    不换行空格、垂直制表符等不在这四类里的字符会保留，这样和 SQL 的判断一致。
    非字符串当成空来源，调用方不会把它认成 ``ldap``。
    """

    if not isinstance(value, str):
        return ""
    return value.strip(AUTH_TYPE_EDGE_CHARS).lower()


class EdgeTrim(FunctionElement[str]):
    """按空格、制表符、回车、换行裁掉两端。PostgreSQL 用 ``btrim``，SQLite 用 ``trim``。"""

    inherit_cache = True
    type = String()

    def __init__(self, value: ColumnElement[Any] | InstrumentedAttribute[Any]) -> None:
        super().__init__(value)


@compiles(EdgeTrim)
def _compile_edge_trim_default(element: EdgeTrim, compiler: Any, **kwargs: Any) -> str:
    column = compiler.process(element.clauses, **kwargs)
    return f"btrim({column}, chr(32) || chr(9) || chr(13) || chr(10))"


@compiles(EdgeTrim, "sqlite")
def _compile_edge_trim_sqlite(element: EdgeTrim, compiler: Any, **kwargs: Any) -> str:
    column = compiler.process(element.clauses, **kwargs)
    return f"trim({column}, char(32) || char(9) || char(13) || char(10))"


def normalized_auth_type(
    column: ColumnElement[Any] | InstrumentedAttribute[Any],
) -> ColumnElement[Any]:
    """SQL 表达式，结果与 :func:`normalize_auth_type` 相同。

    表达式本身不抛错；对不上的行只是不进结果集。
    """

    from sqlalchemy import func

    return func.lower(EdgeTrim(column))
