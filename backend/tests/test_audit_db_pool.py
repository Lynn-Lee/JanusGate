import pytest
from sqlalchemy import select


@pytest.mark.parametrize("state", ["stopping", "closed"])
async def test_audit_db_replaces_dead_connection(audit_db, state):
    async with audit_db() as db:
        connection = await db.connection()
        driver = (await connection.get_raw_connection()).driver_connection

    # Poison the idle connection after checkin so rollback cannot evict it first.
    if state == "stopping":
        # stop() clears this flag before the worker closes the SQLite handle.
        driver._running = False
    else:
        await driver.close()

    async with audit_db() as db:
        assert await db.scalar(select(1)) == 1
