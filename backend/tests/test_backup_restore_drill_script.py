"""E-2b 备份恢复演练脚本的确定性测试（基线 Q-06）。

用临时 PATH 的假 pg_dump/pg_restore/psql shim 驱动 ``scripts/backup-restore-drill.sh``，
不依赖真实数据库：覆盖输入拒绝（缺参/非法 URL/非法库名/源目标同名/目标已存在）、
步骤顺序、失败与成功路径的 trap 清理、输出脱敏与 shell 静态门禁。
真实 PG16 端到端演练按 runbooks「备份与恢复演练（E-2b）」手工执行并记录证据。
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "backup-restore-drill.sh"
HEAD = "c6v1a2b3c4d5"
DEFAULT_TABLES = (
    "assets\naudit_chain_anchors\naudit_events\nconnector_enrollment_tokens\n"
    "platforms\nsecret_records\nsessions\nusers"
)

PSQL_SHIM = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
secret_file = os.environ.get("SHIM_SECRET_FILE", "")
if secret_file:
    with open(secret_file, "w", encoding="utf-8") as fh:
        fh.write(os.environ.get("PGPASSWORD", ""))
with open(os.environ["SHIM_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"tool": "psql", "args": args}) + "\\n")
def opt(flag):
    return args[args.index(flag) + 1] if flag in args else ""
db, query = opt("-d"), opt("-c")
if os.environ.get("SHIM_LEAK") == "1":
    sys.stderr.write("leak-check:" + os.environ.get("PGPASSWORD", "") + "\\n")
marker = os.environ.get("SHIM_FAIL_PSQL", "")
if marker and marker in query:
    sys.exit(3)
if "FROM pg_database" in query:
    if os.environ.get("SHIM_TARGET_EXISTS") == "1":
        print("1")
elif "version_num FROM alembic_version" in query:
    if db == os.environ.get("JANUSGATE_BACKUP_DRILL_DB", ""):
        print(os.environ.get("SHIM_DRILL_HEAD", "__HEAD__"))
    else:
        print(os.environ.get("SHIM_SOURCE_HEAD", "__HEAD__"))
elif "FROM pg_tables" in query:
    print(os.environ.get("SHIM_TABLES", "__TABLES__"))
elif "information_schema.sequences" in query:
    print(os.environ.get("SHIM_SEQUENCES", "12"))
elif "FROM pg_indexes" in query:
    print(os.environ.get("SHIM_INDEXES", "40"))
"""
PSQL_SHIM = PSQL_SHIM.replace("__HEAD__", HEAD).replace(
    "__TABLES__", DEFAULT_TABLES.replace("\n", "\\n")
)

DUMP_SHIM = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
secret_file = os.environ.get("SHIM_SECRET_FILE", "")
if secret_file:
    with open(secret_file, "w", encoding="utf-8") as fh:
        fh.write(os.environ.get("PGPASSWORD", ""))
with open(os.environ["SHIM_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"tool": "pg_dump", "args": args}) + "\\n")
if os.environ.get("SHIM_LEAK") == "1":
    sys.stderr.write("leak-check:" + os.environ.get("PGPASSWORD", "") + "\\n")
if os.environ.get("SHIM_FAIL_DUMP") == "1":
    sys.exit(2)
path = args[args.index("-f") + 1]
with open(path, "wb") as fh:
    fh.write(b"FAKE-PGDUMP-CUSTOM\\n")
"""

RESTORE_SHIM = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
secret_file = os.environ.get("SHIM_SECRET_FILE", "")
if secret_file:
    with open(secret_file, "w", encoding="utf-8") as fh:
        fh.write(os.environ.get("PGPASSWORD", ""))
with open(os.environ["SHIM_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"tool": "pg_restore", "args": args}) + "\\n")
if os.environ.get("SHIM_LEAK") == "1":
    sys.stderr.write("leak-check:" + os.environ.get("PGPASSWORD", "") + "\\n")
if os.environ.get("SHIM_FAIL_RESTORE") == "1":
    sys.exit(2)
"""


class DrillRun:
    def __init__(self, tmp_path: Path) -> None:
        self.bin_dir = tmp_path / "bin"
        self.bin_dir.mkdir()
        self.tmpdir = tmp_path / "work"
        self.tmpdir.mkdir()
        self.log = tmp_path / "shim.log"
        self.secret_file = tmp_path / "shim-secret.txt"
        for name, body in (
            ("psql", PSQL_SHIM),
            ("pg_dump", DUMP_SHIM),
            ("pg_restore", RESTORE_SHIM),
        ):
            shim = self.bin_dir / name
            shim.write_text(body)
            shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def run(
        self,
        *,
        source_url: str | None = "postgresql+asyncpg://janusgate:s3cr3t%21pass@127.0.0.1:55432/janusgate",
        drill_db: str | None = "drill_e2b",
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.bin_dir.parent),
            "TMPDIR": str(self.tmpdir),
            "SHIM_LOG": str(self.log),
            "SHIM_SECRET_FILE": str(self.secret_file),
            "PG_DUMP": str(self.bin_dir / "pg_dump"),
            "PG_RESTORE": str(self.bin_dir / "pg_restore"),
            "PSQL": str(self.bin_dir / "psql"),
        }
        if source_url is not None:
            env["JANUSGATE_BACKUP_SOURCE_URL"] = source_url
        if drill_db is not None:
            env["JANUSGATE_BACKUP_DRILL_DB"] = drill_db
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["/bin/bash", str(SCRIPT)],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def calls(self) -> list[dict[str, object]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def psql_queries(self) -> list[str]:
        out = []
        for call in self.calls():
            if call["tool"] == "psql":
                args = call["args"]
                assert isinstance(args, list)
                if "-c" in args:
                    out.append(str(args[args.index("-c") + 1]))
        return out


@pytest.fixture
def drill(tmp_path: Path) -> DrillRun:
    return DrillRun(tmp_path)


def test_drill_script_static_safety_gate() -> None:
    """脚本存在、可执行、严格模式、trap 清理、mktemp、密码只经 PGPASSWORD、无 eval。"""
    assert SCRIPT.is_file()
    assert os.access(SCRIPT, os.X_OK)
    body = SCRIPT.read_text()
    assert "set -euo pipefail" in body
    assert "trap cleanup EXIT" in body
    assert "mktemp -d" in body
    assert 'rm -rf "$workdir"' in body
    assert "PGPASSWORD" in body
    assert "DROP DATABASE IF EXISTS" in body
    assert "eval " not in body
    # 密码/URL 脱敏后才输出客户端 stderr。
    assert "[REDACTED]" in body
    assert "emit_stderr_redacted" in body
    subprocess.run(["/bin/bash", "-n", str(SCRIPT)], check=True, capture_output=True)


def test_missing_source_url_rejected(drill: DrillRun) -> None:
    result = drill.run(source_url=None)
    assert result.returncode != 0
    assert "JANUSGATE_BACKUP_SOURCE_URL" in result.stderr
    assert drill.calls() == []


def test_missing_drill_db_rejected(drill: DrillRun) -> None:
    result = drill.run(drill_db=None)
    assert result.returncode != 0
    assert "JANUSGATE_BACKUP_DRILL_DB" in result.stderr
    assert drill.calls() == []


@pytest.mark.parametrize(
    "url",
    [
        "mysql://u:p@h/db",
        "postgresql://u:p@h",
        "not-a-url",
        "postgresql://@h/db",
        "postgresql://u:p@h:99999/db",
        "postgresql://u:p@h/db?sslmode=require",
    ],
)
def test_invalid_source_url_rejected(drill: DrillRun, url: str) -> None:
    result = drill.run(source_url=url)
    assert result.returncode != 0
    assert "validate_inputs" in result.stderr
    assert url not in result.stdout + result.stderr
    assert drill.calls() == []


@pytest.mark.parametrize(
    "url",
    ["postgresql://u:p%zz@h/db", "postgresql://u:p%2@h/db"],
)
def test_invalid_percent_encoding_rejected(drill: DrillRun, url: str) -> None:
    result = drill.run(source_url=url)
    assert result.returncode != 0
    assert "percent-encoding" in result.stderr
    assert drill.calls() == []


@pytest.mark.parametrize("name", ["bad-name", "1abc", "a b", 'a"b', "a;b"])
def test_invalid_drill_db_name_rejected(drill: DrillRun, name: str) -> None:
    result = drill.run(drill_db=name)
    assert result.returncode != 0
    assert "JANUSGATE_BACKUP_DRILL_DB" in result.stderr
    assert drill.calls() == []


@pytest.mark.parametrize("name", ["janusgate", "JANUSGATE"])
def test_same_source_and_target_rejected(drill: DrillRun, name: str) -> None:
    result = drill.run(drill_db=name)
    assert result.returncode != 0
    assert "differ from the source" in result.stderr
    assert drill.calls() == []


def test_existing_target_rejected_without_create(drill: DrillRun) -> None:
    result = drill.run(extra_env={"SHIM_TARGET_EXISTS": "1"})
    assert result.returncode != 0
    assert "already exists" in result.stderr
    queries = drill.psql_queries()
    assert any("FROM pg_database" in q for q in queries)
    assert not any("CREATE DATABASE" in q for q in queries)
    assert list(drill.tmpdir.iterdir()) == []


def test_expected_head_mismatch_rejected_before_dump(drill: DrillRun) -> None:
    result = drill.run(extra_env={"JANUSGATE_BACKUP_EXPECTED_HEAD": "other_head"})
    assert result.returncode != 0
    assert "JANUSGATE_BACKUP_EXPECTED_HEAD" in result.stderr
    assert not any(c["tool"] == "pg_dump" for c in drill.calls())
    assert list(drill.tmpdir.iterdir()) == []


def test_happy_path_order_summary_and_cleanup(drill: DrillRun) -> None:
    result = drill.run()
    assert result.returncode == 0, result.stderr
    calls = drill.calls()
    tools = [str(c["tool"]) for c in calls]
    queries = drill.psql_queries()

    def first_index(tool: str) -> int:
        return tools.index(tool)

    create_idx = next(i for i, q in enumerate(queries) if "CREATE DATABASE" in q)
    drop_idx = next(i for i, q in enumerate(queries) if "DROP DATABASE" in q)
    psql_positions = [i for i, t in enumerate(tools) if t == "psql"]
    assert first_index("pg_dump") < psql_positions[create_idx]
    assert psql_positions[create_idx] < first_index("pg_restore")
    assert drop_idx == len(queries) - 1
    # restore 之后才在演练库上跑校验查询。
    drill_verify = [
        i
        for i, c in enumerate(calls)
        if c["tool"] == "psql" and "-d" in c["args"] and "drill_e2b" in c["args"]
    ]
    assert drill_verify and min(drill_verify) > first_index("pg_restore")

    assert f"step=source_head status=ok alembic_version={HEAD}" in result.stdout
    assert "step=pg_dump status=ok" in result.stdout
    assert "step=create_drill_db status=ok" in result.stdout
    assert "step=pg_restore status=ok" in result.stdout
    assert f"step=verify_schema status=ok alembic_version={HEAD}" in result.stdout
    assert "required_tables=7" in result.stdout
    assert "step=verify_audit_chain status=skipped" in result.stdout
    assert "step=drop_drill_db status=ok" in result.stdout
    assert f"drill_result=ok drill_db=drill_e2b alembic_version={HEAD}" in result.stdout

    # 密码（percent-decode 后）与完整 URL 不得出现在任何输出或 shim 参数里。
    combined = result.stdout + result.stderr + drill.log.read_text()
    assert "s3cr3t!pass" not in combined
    assert "s3cr3t%21pass" not in combined
    assert "postgresql+asyncpg://janusgate" not in combined
    assert "+asyncpg" not in drill.log.read_text()
    # P2-1 回归：客户端实际收到的 PGPASSWORD 必须是解码后的字面口令。
    assert drill.secret_file.read_text() == "s3cr3t!pass"
    # 临时目录（dump 文件与 stderr 捕获）必须被 trap 清理。
    assert list(drill.tmpdir.iterdir()) == []


def test_drill_head_mismatch_fails_and_drops_drill_db(drill: DrillRun) -> None:
    result = drill.run(extra_env={"SHIM_DRILL_HEAD": "deadbeef1234"})
    assert result.returncode != 0
    assert "does not match the source head" in result.stderr
    assert any("DROP DATABASE" in q for q in drill.psql_queries())
    assert list(drill.tmpdir.iterdir()) == []


def test_restore_failure_fails_and_drops_drill_db(drill: DrillRun) -> None:
    result = drill.run(extra_env={"SHIM_FAIL_RESTORE": "1"})
    assert result.returncode != 0
    assert "step=pg_restore status=failed" in result.stderr
    assert any("DROP DATABASE" in q for q in drill.psql_queries())
    assert list(drill.tmpdir.iterdir()) == []


def test_dump_failure_leaves_no_drill_db(drill: DrillRun) -> None:
    result = drill.run(extra_env={"SHIM_FAIL_DUMP": "1"})
    assert result.returncode != 0
    assert "step=pg_dump status=failed" in result.stderr
    queries = drill.psql_queries()
    assert not any("CREATE DATABASE" in q for q in queries)
    assert not any("DROP DATABASE" in q for q in queries)
    assert list(drill.tmpdir.iterdir()) == []


def test_create_failure_exits_nonzero_and_cleans_workdir(drill: DrillRun) -> None:
    result = drill.run(extra_env={"SHIM_FAIL_PSQL": "CREATE DATABASE"})
    assert result.returncode != 0
    assert "step=create_drill_db status=failed" in result.stderr
    assert not any("DROP DATABASE" in q for q in drill.psql_queries())
    assert list(drill.tmpdir.iterdir()) == []


def test_client_stderr_is_redacted(drill: DrillRun) -> None:
    url = "postgresql://u:p%40ss%2Fword@db.local:5432/src"
    result = drill.run(
        source_url=url,
        extra_env={"SHIM_LEAK": "1", "SHIM_FAIL_RESTORE": "1"},
    )
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "p@ss/word" not in combined
    assert url not in combined
    assert "[REDACTED]" in combined
    assert any("DROP DATABASE" in q for q in drill.psql_queries())
    assert list(drill.tmpdir.iterdir()) == []


def test_verify_chain_requested_but_python_missing_fails(drill: DrillRun) -> None:
    result = drill.run(
        extra_env={
            "JANUSGATE_BACKUP_VERIFY_TENANT_ID": "default",
            "JANUSGATE_BACKUP_PYTHON": "/nonexistent-janusgate-python",
        }
    )
    assert result.returncode != 0
    assert "verify_audit_chain" in result.stderr
    assert "python interpreter not found" in result.stderr
    assert "status=skipped" not in result.stdout
    assert any("DROP DATABASE" in q for q in drill.psql_queries())
    assert list(drill.tmpdir.iterdir()) == []


def test_percent_decoded_password_reaches_clients(drill: DrillRun) -> None:
    """P2-1 回归：PGPASSWORD 必须是 percent-decode 后的字面口令（覆盖 @ / % !），
    不得是字面量 \\xNN 或编码态原文；防止「输出无密码」类断言假绿。"""
    result = drill.run(source_url="postgresql://u:p%40ss%2Fword%21%25@db.local:5432/src")
    assert result.returncode == 0, result.stderr
    received = drill.secret_file.read_text()
    assert received == "p@ss/word!%"
    assert "\\x" not in received
    assert "%40" not in received


def test_drill_url_and_encoded_password_redacted_on_chain_verify_failure(
    drill: DrillRun,
) -> None:
    """P3-1：verify-audit-chain 失败输出必须脱敏 drill_url 与编码态口令。"""
    fake_python = drill.bin_dir / "fake-python"
    fake_python.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "sys.stderr.write('db-url-leak:' + os.environ.get('DATABASE_URL', '') + '\\n')\n"
        "sys.exit(1)\n"
    )
    fake_python.chmod(0o755)
    url = "postgresql://u:dr1ll%25pass%21word@db.local:5432/src"
    result = drill.run(
        source_url=url,
        extra_env={
            "JANUSGATE_BACKUP_VERIFY_TENANT_ID": "default",
            "JANUSGATE_BACKUP_PYTHON": str(fake_python),
        },
    )
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "dr1ll%pass!word" not in combined
    assert "dr1ll%25pass%21word" not in combined
    assert url not in combined
    assert "[REDACTED_URL]" in combined
    assert "step=verify_audit_chain status=failed" in result.stderr
    assert any("DROP DATABASE" in q for q in drill.psql_queries())
    assert list(drill.tmpdir.iterdir()) == []