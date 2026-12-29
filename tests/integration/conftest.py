import asyncio

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from deploy.bootstrap import bootstrap
from deploy.config import settings
from deploy.service_layer.unit_of_work import SqlAlchemyUnitOfWork


@pytest_asyncio.fixture
async def independent_bus(database, publisher, services_filesystem):
    """Request-like buses with independent connections and real commits."""
    buses = []

    async def make():
        engine = create_async_engine(settings.database_url)
        uow = SqlAlchemyUnitOfWork(engine, sessionmaker(class_=AsyncSession, expire_on_commit=False))
        await uow.connect()
        bus = await bootstrap(
            start_orm=False, create_db_and_tables=False, uow=uow, publish=publisher, fs=services_filesystem
        )
        buses.append(bus)
        return bus

    yield make
    for bus in reversed(buses):
        await bus.uow.close()


@pytest.fixture
def lock_waiters(database):
    """How many connections PostgreSQL currently lets wait for a lock in the test database."""

    async def count() -> int:
        statement = (
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        async with database.connect() as conn:
            return await conn.scalar(text(statement))

    return count


@pytest.fixture
def meeting_point(lock_waiters):
    """
    A place inside concurrent commands which the first one leaves only when all
    the others have reached it too or are held up by a database lock.
    """

    def make(commands: int):
        arrived = 0

        async def meet() -> None:
            nonlocal arrived
            arrived += 1
            while True:
                if arrived + await lock_waiters() >= commands:
                    return
                await asyncio.sleep(0.01)

        return meet

    return make


@pytest.fixture
def waits_for_lock(lock_waiters):
    """
    Wait until the task either ends or is held up by a database lock; returns
    whether it is held up. Only for tests in which nothing else waits for one.
    """

    async def wait(task: asyncio.Task) -> bool:
        async with asyncio.timeout(10):
            while not task.done():
                if await lock_waiters():
                    return True
                await asyncio.sleep(0.01)
        return False

    return wait
