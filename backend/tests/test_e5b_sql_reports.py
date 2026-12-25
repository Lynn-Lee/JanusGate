"""E-5b 自定义 SQL 报表：保守只读守卫、租户强制、CRUD/运行、权限与对抗回归。"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.asset import Asset, Platform
from app.models.governance import ReportDefinition
from app.rbac.permissions import expand_legacy_admin_permissions
from app.services.sql_report_guard import (
    SQL_MAX_LENGTH,
    SQL_MAX_ROWS,
    SqlReportError,
    execute_sql_report,
    validate_sql_report,
)

VALID_SQL = "SELECT id, name FROM assets WHERE tenant_id = :tenant_id ORDER BY id"


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def install_db(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db


def install_user(
    *, tenant_id: str, permissions: list[str], user_id: str = "1", username: str = "alice"
) -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": user_id,
        "username": username,
        "tenant_id": tenant_id,
        "organization_id": None,
        "team_id": None,
        "project_id": None,
        "permissions": list(expand_legacy_admin_permissions(permissions)),
    }


async def seed_assets(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Asset(id=1, name="prod-a", address="203.0.113.10", platform_id=1, tenant_id="tenant-a"))
        session.add(Asset(id=2, name="prod-b", address="203.0.113.20", platform_id=1, tenant_id="tenant-a"))
        session.add(Asset(id=3, name="other-c", address="203.0.113.30", platform_id=1, tenant_id="tenant-b"))
        await session.commit()


@pytest.fixture(autouse=True)
def clear_overrides() -> None:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# 守卫单元：合法子集
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id, name FROM assets WHERE tenant_id = :tenant_id",
        "SELECT COUNT(*) FROM accounts WHERE tenant_id = :tenant_id",
        "SELECT protocol, COUNT(*) AS c FROM accounts WHERE tenant_id = :tenant_id AND status = 'active' GROUP BY protocol ORDER BY c DESC LIMIT 10",
        "SELECT a.name FROM assets a WHERE a.tenant_id = :tenant_id AND a.port IN (22, 2222) LIMIT 5 OFFSET 2",
        "SELECT AVG(port) FROM assets WHERE tenant_id = :tenant_id AND is_active = TRUE",
        "SELECT event_type, COUNT(*) FROM audit_events WHERE tenant_id = :tenant_id GROUP BY event_type HAVING COUNT(*) > 1",
        "SELECT name FROM assets WHERE tenant_id = :tenant_id AND description IS NOT NULL",
        "SELECT id FROM assets WHERE tenant_id = :tenant_id AND name = 'a''b'",
        "SELECT DISTINCT asset_type FROM assets WHERE tenant_id = :tenant_id",
        "SELECT MIN(port), MAX(port), SUM(port) FROM assets WHERE tenant_id = :tenant_id",
    ],
)
def test_guard_accepts_conservative_subset(sql: str) -> None:
    plan = validate_sql_report(sql)
    assert ":tenant_id" in plan.sql
    assert "tenant_id = :tenant_id" in plan.sql


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        # 租户强制缺失/绕过/字面量覆盖/跨列比较
        ("SELECT id FROM assets", "SQL_REPORT_FORBIDDEN"),
        ("SELECT id FROM assets WHERE tenant_id = 'tenant-a'", "SQL_REPORT_FORBIDDEN"),
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id OR 1=1", "SQL_REPORT_FORBIDDEN"),
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id OR tenant_id = 'x'", "SQL_REPORT_FORBIDDEN"),
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id AND tenant_id = 'x'", "SQL_REPORT_FORBIDDEN"),
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id AND tenant_id IN ('a')", "SQL_REPORT_FORBIDDEN"),
        ("SELECT id FROM assets WHERE :tenant_id = tenant_id", "SQL_REPORT_INVALID"),
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id AND id = name", "SQL_REPORT_INVALID"),
        # 多语句/注释/引号标识符/非法字符
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id; DROP TABLE assets", "SQL_REPORT_INVALID"),
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id -- x", "SQL_REPORT_INVALID"),
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id /* c */", "SQL_REPORT_INVALID"),
        ('SELECT "id" FROM assets WHERE tenant_id = :tenant_id', "SQL_REPORT_INVALID"),
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id AND name = 'a' || 'b'", "SQL_REPORT_INVALID"),
        # 集合/CTE/JOIN/子查询/INTO/锁子句
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id UNION SELECT id FROM accounts", "SQL_REPORT_FORBIDDEN"),
        ("WITH x AS (SELECT 1) SELECT id FROM assets WHERE tenant_id = :tenant_id", "SQL_REPORT_FORBIDDEN"),
        ("SELECT id FROM assets a JOIN accounts b ON a.id=b.asset_id WHERE a.tenant_id = :tenant_id", "SQL_REPORT_FORBIDDEN"),
        ("SELECT (SELECT COUNT(*) FROM accounts) FROM assets WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
        ("SELECT id INTO tmp FROM assets WHERE tenant_id = :tenant_id", "SQL_REPORT_FORBIDDEN"),
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id FOR UPDATE", "SQL_REPORT_FORBIDDEN"),
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id FOR SHARE", "SQL_REPORT_FORBIDDEN"),
        # DML/DDL/会话/事务
        ("INSERT INTO assets VALUES (1)", "SQL_REPORT_FORBIDDEN"),
        ("UPDATE assets SET name='x' WHERE tenant_id = :tenant_id", "SQL_REPORT_FORBIDDEN"),
        ("DELETE FROM assets WHERE tenant_id = :tenant_id", "SQL_REPORT_FORBIDDEN"),
        ("DROP TABLE assets", "SQL_REPORT_FORBIDDEN"),
        ("ALTER TABLE assets ADD COLUMN x int", "SQL_REPORT_FORBIDDEN"),
        ("TRUNCATE assets", "SQL_REPORT_FORBIDDEN"),
        ("COPY assets TO '/tmp/x'", "SQL_REPORT_FORBIDDEN"),
        ("CALL do_something()", "SQL_REPORT_FORBIDDEN"),
        ("DO $$ BEGIN END $$", "SQL_REPORT_INVALID"),
        ("SET statement_timeout = 0", "SQL_REPORT_FORBIDDEN"),
        ("EXPLAIN SELECT id FROM assets WHERE tenant_id = :tenant_id", "SQL_REPORT_FORBIDDEN"),
        ("BEGIN", "SQL_REPORT_FORBIDDEN"),
        # 危险/未知函数
        ("SELECT pg_sleep(10) FROM assets WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
        ("SELECT lo_import('/etc/passwd') FROM assets WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
        ("SELECT COALESCE(name, 'x') FROM assets WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
        # 敏感列/非白名单表列/系统目录
        ("SELECT secret_id FROM accounts WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
        ("SELECT credential FROM assets WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
        ("SELECT username FROM accounts WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
        ("SELECT message FROM audit_events WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
        ("SELECT event_metadata FROM audit_events WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
        ("SELECT id FROM pg_catalog.pg_tables WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
        ("SELECT id FROM information_schema.tables WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
        ("SELECT id FROM sqlite_master WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
        ("SELECT id FROM users WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
        ("SELECT nope FROM assets WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
        # 参数注入/未知绑定参数/超限
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id AND name = :other", "SQL_REPORT_INVALID"),
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id LIMIT 5000", "SQL_REPORT_INVALID"),
        ("SELECT id FROM assets WHERE tenant_id = :tenant_id AND name LIKE 'a%'", "SQL_REPORT_FORBIDDEN"),
    ],
)
def test_guard_rejects_adversarial(sql: str, code: str) -> None:
    with pytest.raises(SqlReportError) as excinfo:
        validate_sql_report(sql)
    assert excinfo.value.code == code


def test_guard_rejects_overlong_sql() -> None:
    sql = "SELECT id FROM assets WHERE tenant_id = :tenant_id AND name = '" + "a" * SQL_MAX_LENGTH + "'"
    with pytest.raises(SqlReportError) as excinfo:
        validate_sql_report(sql)
    assert excinfo.value.code == "SQL_REPORT_INVALID"


def test_guard_rejects_empty_and_non_select() -> None:
    for sql in ("", "   ", "SELECT", "SELECT id FROM assets WHERE tenant_id = :tenant_id SELECT 1"):
        with pytest.raises(SqlReportError):
            validate_sql_report(sql)


def test_guard_render_is_canonical_and_binds_only_tenant() -> None:
    plan = validate_sql_report(
        "select  name , COUNT(*) as c from ASSETS where TENANT_ID = :tenant_id group by name"
    )
    assert plan.sql == "SELECT name, COUNT(*) AS c FROM assets WHERE tenant_id = :tenant_id GROUP BY name"


# ---------------------------------------------------------------------------
# 执行：错误稳定码映射（只读事务/超时/失败），不回显细节
# ---------------------------------------------------------------------------


class _FakeDialect:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeBind:
    def __init__(self, name: str) -> None:
        self.dialect = _FakeDialect(name)


class _OrigError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__("db detail should not leak")
        self.sqlstate = sqlstate


class _FakeDB:
    def __init__(self, exc: DBAPIError, dialect: str = "postgresql") -> None:
        self.bind = _FakeBind(dialect)
        self._exc = exc
        self.statements: list[str] = []
        self.rolled_back = False

    async def execute(self, stmt: object, *args: object, **kwargs: object) -> None:
        text_sql = str(stmt)
        self.statements.append(text_sql)
        if text_sql.startswith("SET LOCAL"):
            return None
        raise self._exc

    async def rollback(self) -> None:
        self.rolled_back = True


@pytest.mark.parametrize(
    ("sqlstate", "code", "http_status"),
    [
        ("57014", "SQL_REPORT_TIMEOUT", 504),
        ("25006", "SQL_REPORT_FORBIDDEN", 400),
        ("42P01", "SQL_REPORT_FAILED", 400),
    ],
)
@pytest.mark.asyncio
async def test_execute_maps_db_errors_to_stable_codes(
    sqlstate: str, code: str, http_status: int
) -> None:
    orig = _OrigError(sqlstate)
    db = _FakeDB(DBAPIError("SELECT", {}, orig))
    with pytest.raises(SqlReportError) as excinfo:
        await execute_sql_report(db, sql=VALID_SQL, tenant_id="tenant-a")  # type: ignore[arg-type]
    assert excinfo.value.code == code
    assert excinfo.value.http_status == http_status
    assert "db detail" not in str(excinfo.value)
    assert db.rolled_back is True
    assert "SET LOCAL transaction_read_only = on" in db.statements
    assert any("statement_timeout" in item for item in db.statements)


@pytest.mark.asyncio
async def test_execute_sqlite_skips_set_local_but_rolls_back() -> None:
    orig = _OrigError("HY000")
    db = _FakeDB(DBAPIError("SELECT", {}, orig), dialect="sqlite")
    with pytest.raises(SqlReportError) as excinfo:
        await execute_sql_report(db, sql=VALID_SQL, tenant_id="tenant-a")  # type: ignore[arg-type]
    assert excinfo.value.code == "SQL_REPORT_FAILED"
    assert not any(item.startswith("SET LOCAL") for item in db.statements)
    assert db.rolled_back is True


# ---------------------------------------------------------------------------
# API：CRUD / 运行 / 权限 / 租户隔离 / 兼容
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sql_report_crud_and_run(session_factory: async_sessionmaker[AsyncSession]) -> None:
    install_db(session_factory)
    await seed_assets(session_factory)
    install_user(tenant_id="tenant-a", permissions=["audit:read", "audit:write"])
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        created = client.post(
            "/api/v1/governance/reports/sql",
            json={"name": "资产清单", "description": "只读", "sql": VALID_SQL},
        )
        assert created.status_code == 201
        body = created.json()
        report_id = body["id"]
        assert body["template_key"] == "custom-sql"
        assert body["sql_text"] == VALID_SQL
        assert body["builtin"] is False
        assert body["created_by"] == "1"

        listed = client.get("/api/v1/governance/reports")
        assert listed.status_code == 200
        keys = {item["template_key"] for item in listed.json()["items"]}
        assert "audit-summary" in keys and "soc2-access" in keys and "custom-sql" in keys

        ran = client.post("/api/v1/governance/reports/run", json={"report_id": report_id})
        assert ran.status_code == 200
        result = ran.json()["result"]
        assert ran.json()["template_key"] == "custom-sql"
        assert result["columns"] == ["id", "name"]
        assert result["rows"] == [[1, "prod-a"], [2, "prod-b"]]
        assert result["row_count"] == 2
        assert result["truncated"] is False

        updated = client.patch(
            f"/api/v1/governance/reports/{report_id}",
            json={"description": "改名", "sql": "SELECT name FROM assets WHERE tenant_id = :tenant_id ORDER BY id"},
        )
        assert updated.status_code == 200
        assert updated.json()["description"] == "改名"
        rerun = client.post("/api/v1/governance/reports/run", json={"report_id": report_id})
        assert rerun.json()["result"]["columns"] == ["name"]

        deleted = client.delete(f"/api/v1/governance/reports/{report_id}")
        assert deleted.status_code == 204
        assert client.post("/api/v1/governance/reports/run", json={"report_id": report_id}).status_code == 404


@pytest.mark.asyncio
async def test_sql_report_create_rejects_invalid(session_factory: async_sessionmaker[AsyncSession]) -> None:
    install_db(session_factory)
    install_user(tenant_id="tenant-a", permissions=["audit:write"])
    with TestClient(app) as client:
        for sql, code in (
            ("SELECT id FROM assets", "SQL_REPORT_FORBIDDEN"),
            ("SELECT secret_id FROM accounts WHERE tenant_id = :tenant_id", "SQL_REPORT_INVALID"),
            ("SELECT id FROM assets WHERE tenant_id = :tenant_id; DROP TABLE assets", "SQL_REPORT_INVALID"),
        ):
            resp = client.post("/api/v1/governance/reports/sql", json={"name": "x", "sql": sql})
            assert resp.status_code == 400
            assert resp.json()["detail"] == code


@pytest.mark.asyncio
async def test_sql_report_name_conflict_and_not_sql(session_factory: async_sessionmaker[AsyncSession]) -> None:
    install_db(session_factory)
    install_user(tenant_id="tenant-a", permissions=["audit:read", "audit:write"])
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        first = client.post("/api/v1/governance/reports/sql", json={"name": "dup", "sql": VALID_SQL})
        assert first.status_code == 201
        again = client.post("/api/v1/governance/reports/sql", json={"name": "dup", "sql": VALID_SQL})
        assert again.status_code == 409
        assert again.json()["detail"] == "SQL_REPORT_NAME_CONFLICT"

        builtin_saved = client.post(
            "/api/v1/governance/reports",
            json={"name": "内置保存", "template_key": "audit-summary"},
        )
        assert builtin_saved.status_code == 201
        saved_id = builtin_saved.json()["id"]
        assert client.patch(f"/api/v1/governance/reports/{saved_id}", json={"name": "n"}).status_code == 400
        assert client.delete(f"/api/v1/governance/reports/{saved_id}").status_code == 400
        # 旧内置模板运行兼容保持。
        ran = client.post("/api/v1/governance/reports/run", json={"report_id": saved_id})
        assert ran.status_code == 200
        assert ran.json()["template_key"] == "audit-summary"


@pytest.mark.asyncio
async def test_sql_report_permissions(session_factory: async_sessionmaker[AsyncSession]) -> None:
    install_db(session_factory)
    await seed_assets(session_factory)
    install_user(tenant_id="tenant-a", permissions=["audit:write"])
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        report_id = client.post("/api/v1/governance/reports/sql", json={"name": "p", "sql": VALID_SQL}).json()["id"]

    install_user(tenant_id="tenant-a", permissions=["audit:read"], user_id="2")
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        assert client.get("/api/v1/governance/reports").status_code == 200
        assert client.post("/api/v1/governance/reports/run", json={"report_id": report_id}).status_code == 200
        assert client.post("/api/v1/governance/reports/sql", json={"name": "q", "sql": VALID_SQL}).status_code == 403
        assert client.patch(f"/api/v1/governance/reports/{report_id}", json={"name": "q"}).status_code == 403
        assert client.delete(f"/api/v1/governance/reports/{report_id}").status_code == 403

    install_user(tenant_id="tenant-a", permissions=[], user_id="3")
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        assert client.get("/api/v1/governance/reports").status_code == 403
        assert client.post("/api/v1/governance/reports/run", json={"report_id": report_id}).status_code == 403
        assert client.post("/api/v1/governance/reports/sql", json={"name": "q", "sql": VALID_SQL}).status_code == 403


@pytest.mark.asyncio
async def test_sql_report_cross_tenant_404_and_isolation(session_factory: async_sessionmaker[AsyncSession]) -> None:
    install_db(session_factory)
    await seed_assets(session_factory)
    install_user(tenant_id="tenant-a", permissions=["audit:read", "audit:write"])
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        report_id = client.post("/api/v1/governance/reports/sql", json={"name": "iso", "sql": VALID_SQL}).json()["id"]

    install_user(tenant_id="tenant-b", permissions=["audit:read", "audit:write"], user_id="9")
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        assert client.post("/api/v1/governance/reports/run", json={"report_id": report_id}).status_code == 404
        assert client.patch(f"/api/v1/governance/reports/{report_id}", json={"name": "x"}).status_code == 404
        assert client.delete(f"/api/v1/governance/reports/{report_id}").status_code == 404
        listed = client.get("/api/v1/governance/reports")
        assert all(item["name"] != "iso" for item in listed.json()["items"])
        # 同 SQL 在 tenant-b 运行只见本租户数据。
        own = client.post("/api/v1/governance/reports/sql", json={"name": "iso-b", "sql": VALID_SQL}).json()["id"]
        result = client.post("/api/v1/governance/reports/run", json={"report_id": own}).json()["result"]
        assert result["rows"] == [[3, "other-c"]]


@pytest.mark.asyncio
async def test_sql_report_run_revalidates_stored_sql(session_factory: async_sessionmaker[AsyncSession]) -> None:
    install_db(session_factory)
    install_user(tenant_id="tenant-a", permissions=["audit:read", "audit:write"])
    with TestClient(app) as client:
        report_id = client.post("/api/v1/governance/reports/sql", json={"name": "tamper", "sql": VALID_SQL}).json()["id"]

    async with session_factory() as session:
        row = await session.get(ReportDefinition, report_id)
        assert row is not None
        row.sql_text = "SELECT secret_id FROM accounts WHERE tenant_id = :tenant_id"
        await session.commit()

    with TestClient(app) as client:
        resp = client.post("/api/v1/governance/reports/run", json={"report_id": report_id})
        assert resp.status_code == 400
        assert resp.json()["detail"] == "SQL_REPORT_INVALID"

    async with session_factory() as session:
        row = await session.get(ReportDefinition, report_id)
        assert row is not None
        row.sql_text = "SELECT id FROM assets"
        await session.commit()

    with TestClient(app) as client:
        resp = client.post("/api/v1/governance/reports/run", json={"report_id": report_id})
        assert resp.status_code == 400
        assert resp.json()["detail"] == "SQL_REPORT_FORBIDDEN"


@pytest.mark.asyncio
async def test_sql_report_run_by_template_key_rejected(session_factory: async_sessionmaker[AsyncSession]) -> None:
    install_db(session_factory)
    install_user(tenant_id="tenant-a", permissions=["audit:read", "audit:write"])
    with TestClient(app) as client:
        resp = client.post("/api/v1/governance/reports/run", json={"template_key": "custom-sql"})
        assert resp.status_code == 400
        assert resp.json()["detail"] == "REPORT_TEMPLATE_UNKNOWN"
        # 旧创建路径仍拒绝 custom-sql 作为内置模板。
        create = client.post("/api/v1/governance/reports", json={"name": "x", "template_key": "custom-sql"})
        assert create.status_code == 400
        assert create.json()["detail"] == "REPORT_TEMPLATE_UNKNOWN"


@pytest.mark.asyncio
async def test_sql_report_row_limit_and_isolation(session_factory: async_sessionmaker[AsyncSession]) -> None:
    install_db(session_factory)
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add_all(
            [
                Asset(id=i, name=f"a{i}", address="203.0.113.1", platform_id=1, tenant_id="tenant-a")
                for i in range(1, SQL_MAX_ROWS + 2)
            ]
        )
        session.add(Asset(id=99999, name="other", address="203.0.113.2", platform_id=1, tenant_id="tenant-b"))
        await session.commit()
    install_user(tenant_id="tenant-a", permissions=["audit:read", "audit:write"])
    with TestClient(app) as client:
        report_id = client.post(
            "/api/v1/governance/reports/sql",
            json={"name": "big", "sql": "SELECT id FROM assets WHERE tenant_id = :tenant_id ORDER BY id"},
        ).json()["id"]
        result = client.post("/api/v1/governance/reports/run", json={"report_id": report_id}).json()["result"]
        assert result["row_count"] == SQL_MAX_ROWS
        assert result["truncated"] is True
        assert all(row[0] <= SQL_MAX_ROWS + 1 for row in result["rows"])
        assert 99999 not in {row[0] for row in result["rows"]}


@pytest.mark.asyncio
async def test_sql_report_aggregate_result(session_factory: async_sessionmaker[AsyncSession]) -> None:
    install_db(session_factory)
    await seed_assets(session_factory)
    install_user(tenant_id="tenant-a", permissions=["audit:read", "audit:write"])
    with TestClient(app) as client:
        report_id = client.post(
            "/api/v1/governance/reports/sql",
            json={"name": "agg", "sql": "SELECT COUNT(*) AS total FROM assets WHERE tenant_id = :tenant_id"},
        ).json()["id"]
        result = client.post("/api/v1/governance/reports/run", json={"report_id": report_id}).json()["result"]
        assert result["rows"] == [[2]]
        assert result["columns"] == ["total"]

# ---------------------------------------------------------------------------
# P1-1 回归：SELECT * / 别名.* / 混列绕过逐表列白名单一律拒绝；COUNT(*) 仍允许。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "table", ["assets", "accounts", "sessions", "audit_events"]
)
def test_guard_rejects_bare_select_star(table: str) -> None:
    with pytest.raises(SqlReportError) as excinfo:
        validate_sql_report(f"SELECT * FROM {table} WHERE tenant_id = :tenant_id")
    assert excinfo.value.code == "SQL_REPORT_INVALID"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a.* FROM assets a WHERE a.tenant_id = :tenant_id",
        "SELECT assets.* FROM assets WHERE tenant_id = :tenant_id",
        "SELECT *, name FROM assets WHERE tenant_id = :tenant_id",
        "SELECT name, * FROM assets WHERE tenant_id = :tenant_id",
        "SELECT * FROM assets WHERE tenant_id = :tenant_id ORDER BY id",
        "SELECT * FROM assets WHERE tenant_id = :tenant_id LIMIT 10",
    ],
)
def test_guard_rejects_qualified_and_mixed_star(sql: str) -> None:
    with pytest.raises(SqlReportError) as excinfo:
        validate_sql_report(sql)
    assert excinfo.value.code == "SQL_REPORT_INVALID"


def test_guard_count_star_still_allowed() -> None:
    plan = validate_sql_report("SELECT COUNT(*) FROM assets WHERE tenant_id = :tenant_id")
    assert plan.sql == "SELECT COUNT(*) FROM assets WHERE tenant_id = :tenant_id"


def test_guard_rejects_sensitive_output_alias() -> None:
    for alias in ("credential", "secret_id", "password_hash", "event_metadata", "message"):
        with pytest.raises(SqlReportError) as excinfo:
            validate_sql_report(
                f"SELECT name AS {alias} FROM assets WHERE tenant_id = :tenant_id"
            )
        assert excinfo.value.code == "SQL_REPORT_INVALID"


def test_guard_render_never_emits_select_star() -> None:
    plan = validate_sql_report(
        "SELECT id, COUNT(*) AS c FROM assets WHERE tenant_id = :tenant_id GROUP BY id"
    )
    assert plan.sql.startswith("SELECT id, COUNT(*)")
    assert "SELECT *" not in plan.sql
    assert ", *" not in plan.sql


@pytest.mark.asyncio
async def test_api_rejects_select_star_for_all_whitelist_tables(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    install_user(tenant_id="tenant-a", permissions=["audit:read", "audit:write"])
    with TestClient(app) as client:
        for table in ("assets", "accounts", "sessions", "audit_events"):
            resp = client.post(
                "/api/v1/governance/reports/sql",
                json={"name": f"star-{table}", "sql": f"SELECT * FROM {table} WHERE tenant_id = :tenant_id"},
            )
            assert resp.status_code == 400, table
            assert resp.json()["detail"] == "SQL_REPORT_INVALID"


@pytest.mark.asyncio
async def test_colon_string_literal_is_not_treated_as_bind_param(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Asset(id=1, name=":tenant_id", address="203.0.113.1", platform_id=1, tenant_id="tenant-a"))
        session.add(Asset(id=2, name=":other", address="203.0.113.2", platform_id=1, tenant_id="tenant-a"))
        session.add(Asset(id=3, name=":tenant_id", address="203.0.113.3", platform_id=1, tenant_id="tenant-b"))
        await session.commit()
    install_user(tenant_id="tenant-a", permissions=["audit:read", "audit:write"])
    with TestClient(app) as client:
        report_id = client.post(
            "/api/v1/governance/reports/sql",
            json={
                "name": "colon",
                "sql": "SELECT id, name FROM assets WHERE tenant_id = :tenant_id AND name = ':tenant_id'",
            },
        ).json()["id"]
        result = client.post("/api/v1/governance/reports/run", json={"report_id": report_id}).json()["result"]
        # 字面量 ':tenant_id' 保持字面量（命中 id 1），租户绑定排除 tenant-b 的 id 3。
        assert result["rows"] == [[1, ":tenant_id"]]
