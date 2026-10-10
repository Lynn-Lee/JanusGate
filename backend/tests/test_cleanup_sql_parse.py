"""运维文档里的历史值清洗 SQL 必须能被 Postgres 语法解析。

后端 CI 的 backend-quality job 不启动 Postgres。这里用 pglast（捆绑的 libpg_query）
做语法解析。PG16 会拒绝 ``NOT IN`` 列表最后一项后面的尾逗号，pglast 报同样的
``syntax error at or near ")"``。``:cutoff`` 占位的 queued 收口语句不是清洗 SQL，不解析。
"""

from __future__ import annotations

import re
import textwrap
from pathlib import Path

import pytest
from pglast.parser import ParseError, parse_sql

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DOCS = ("docs/site/admin.md", "docs/site/runbooks.md")
_FENCE = re.compile(r"```sql\n(.*?)```", re.DOTALL)
_TRAILING_COMMA = """
UPDATE credential_rotations
SET error_code = 'LEGACY_ROTATION_ERROR'
WHERE error_code NOT IN (
    'VAULT_SECRET_UNAVAILABLE',
);
"""


def _sql_fences(relative: str) -> list[str]:
    text = (_REPO_ROOT / relative).read_text(encoding="utf-8")
    return [textwrap.dedent(match.group(1)).strip() for match in _FENCE.finditer(text)]


def _cleanup_sql(relative: str) -> list[str]:
    return [sql for sql in _sql_fences(relative) if "LEGACY_" in sql and ":cutoff" not in sql]


def test_cleanup_sql_fences_cover_both_rotation_updates() -> None:
    for relative in _DOCS:
        blocks = _cleanup_sql(relative)
        assert len(blocks) == 6
        joined = "\n".join(blocks)
        assert "UPDATE credential_rotations" in joined
        assert "UPDATE automation_job_runs" in joined
        assert joined.count("LEGACY_ROTATION_ERROR") == 2


def test_cleanup_sql_parses_with_pglast() -> None:
    statements = 0
    for relative in _DOCS:
        for sql in _cleanup_sql(relative):
            parsed = parse_sql(sql)
            assert parsed
            statements += len(parsed)
    assert statements == 14


def test_queued_cutoff_sql_is_not_treated_as_cleanup() -> None:
    fences = _sql_fences("docs/site/runbooks.md")
    cutoff = [sql for sql in fences if ":cutoff" in sql]
    assert len(cutoff) == 1
    assert "LEGACY_" not in cutoff[0]
    assert cutoff[0] not in _cleanup_sql("docs/site/runbooks.md")


def test_pglast_rejects_trailing_comma_before_not_in_close() -> None:
    with pytest.raises(ParseError, match=r'syntax error at or near "\)"'):
        parse_sql(_TRAILING_COMMA)
