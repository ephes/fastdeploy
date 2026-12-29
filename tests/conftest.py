# ruff: noqa: E402  (frontend/dist must exist before the app is imported)
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# The FastAPI app mounts the built frontend from "frontend/dist" (relative to
# the working directory) at import time and refuses to start when it is
# missing. A clean checkout has no frontend build, so create the empty
# directory before the app is imported. It is git-ignored.
Path("frontend/dist").mkdir(parents=True, exist_ok=True)

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from deploy.adapters import filesystem, orm
from deploy.auth import create_access_token, get_password_hash, issue_service_token
from deploy.bootstrap import bootstrap, get_bus
from deploy.config import settings
from deploy.domain import model
from deploy.entrypoints.fastapi_app import app as fastapi_app
from deploy.service_layer import unit_of_work


@pytest.fixture(scope="session")
def anyio_backend():
    """Choose asyncio backend for tests"""
    return "asyncio"


@pytest_asyncio.fixture(loop_scope="function")
async def virtual_time(monkeypatch):
    """
    Timers of the running event loop expire in order, but without waiting:
    whenever the loop would sleep until its next timer, its clock jumps there.

    Budgets and deadlines are then exact, however slow the machine is. Only for
    tests that stay inside the event loop: the clock would also jump while a
    database, a thread or a child process is still working. ``datetime.now``
    keeps the real time.
    """
    loop = asyncio.get_running_loop()
    selector = loop._selector
    real_select = selector.select
    now = loop.time()

    def select(timeout=None):
        nonlocal now
        events = real_select(None if timeout is None else 0)
        if timeout and not events:
            now += timeout
        return events

    with monkeypatch.context() as patch:
        patch.setattr(loop, "time", lambda: now)
        patch.setattr(selector, "select", select)
        yield


@pytest.fixture(scope="session")
def install_script(tmp_path_factory):
    """
    Create executable scripts that start fast.

    macOS checks every new executable file when it is first started, which takes
    more than 100 ms. The scripts are therefore links to one launcher per
    interpreter, which runs the source stored beside the link.
    """
    launchers = tmp_path_factory.mktemp("launchers")
    sources = {
        "sh": '#!/bin/sh\n. "$0.source"\n',
        "python": (
            f"#!{sys.executable}\n"
            "import sys\n"
            "with open(sys.argv[0] + '.source') as source:\n"
            "    exec(compile(source.read(), source.name, 'exec'))\n"
        ),
    }
    for name, source in sources.items():
        (launchers / name).write_text(source)
        (launchers / name).chmod(0o755)

    def install(path: Path, source: str, interpreter: str) -> None:
        Path(f"{path}.source").write_text(source)
        path.symlink_to(launchers / interpreter)

    return install


async def recreate_schema(engine):
    async with engine.begin() as conn:
        await conn.run_sync(orm.metadata_obj.drop_all)
        await conn.run_sync(orm.metadata_obj.create_all)


async def empty_tables(engine):
    """
    Remove all rows and restart the ids. The table locks wait for transactions a
    test left open, as dropping the tables would.
    """
    tables = [f'"{table.name}"' for table in reversed(orm.metadata_obj.sorted_tables)]
    statements = [f"LOCK TABLE {', '.join(tables)} IN ACCESS EXCLUSIVE MODE"]
    for table in tables:
        statements.append(f"DELETE FROM {table}")
        statements.append(f"PERFORM setval(pg_get_serial_sequence('{table}', 'id'), 1, false)")
    async with engine.begin() as conn:
        await conn.execute(text(f"DO $$ BEGIN {'; '.join(statements)}; END $$"))


@pytest.fixture(scope="session")
def database_schema():
    """Whether the tables exist already; dropped once after the last test."""
    state = {"created": False}
    yield state

    async def drop_schema():
        engine = create_async_engine(settings.database_url)
        async with engine.begin() as conn:
            await conn.run_sync(orm.metadata_obj.drop_all)
        await engine.dispose()

    asyncio.run(drop_schema())


@pytest_asyncio.fixture(loop_scope="function")
async def database(request, database_schema):
    """
    An engine for the empty test database. The tables are created once per test
    run and emptied for each test; tests marked ``changes_schema`` leave new
    tables to the next one.
    """
    engine = create_async_engine(settings.database_url, echo=False)
    created, database_schema["created"] = database_schema["created"], False
    if created:
        await empty_tables(engine)
    else:
        await recreate_schema(engine)
    database_schema["created"] = request.node.get_closest_marker("changes_schema") is None
    orm.start_mappers()
    yield engine
    await engine.dispose()


@pytest.fixture
def database_type(request):
    """Make it possible for tests to choose database type"""
    database = "database_url"  # default
    marker = request.node.get_closest_marker("db")
    if marker is not None:
        database = marker.args[0]
    return database


@pytest_asyncio.fixture(loop_scope="function")
async def rolling_back_database_session(database):
    """Wraps the session in a transaction and rolls back after each test."""
    connection = await database.connect()
    transaction = await connection.begin()
    session = sessionmaker(class_=AsyncSession, expire_on_commit=False)(bind=connection)
    yield session
    await session.close()
    await transaction.rollback()
    await connection.close()


@pytest.fixture
def rolling_back_database_uow(rolling_back_database_session):
    """
    Returns a unit of work that rolls back all changes after each test.
    """

    def session_factory(bind=None):
        """
        Just a helper to be able to pass the rollback_postgres_session
        to the unit of work.
        """
        return rolling_back_database_session

    class FakeEngine:
        async def connect(self):
            return None

    return unit_of_work.TestableSqlAlchemyUnitOfWork(FakeEngine(), session_factory)


@pytest.fixture
def in_memory_uow():
    return unit_of_work.InMemoryUnitOfWork()


@pytest.fixture
def uow(request, database_type):
    """Builds a unit of work for the given database type."""
    if database_type == "database_url":
        return request.getfixturevalue("rolling_back_database_uow")
    elif database_type == "in_memory":
        return request.getfixturevalue("in_memory_uow")
    else:
        raise ValueError(f"unknown database type: {database_type}")


class TestablePublisher:
    def __init__(self):
        self.events = []

    async def __call__(self, message, event):
        self.events.append((message, event))


@pytest.fixture
def publisher():
    return TestablePublisher()


@pytest.fixture
def services_filesystem(tmp_path) -> filesystem.AbstractFilesystem:
    return filesystem.Filesystem(tmp_path)


@pytest_asyncio.fixture(loop_scope="function")
async def bus(uow, publisher, services_filesystem):
    """The central message bus."""
    bus = await bootstrap(
        start_orm=False, create_db_and_tables=False, uow=uow, publish=publisher, fs=services_filesystem
    )
    return bus


@pytest.fixture
def app(bus):
    """
    Returns a fastapi app with custom message bus dependency.
    """
    fastapi_app.dependency_overrides[get_bus] = lambda: bus
    return fastapi_app


@pytest.fixture(autouse=True)
def clear_login_throttle():
    """The failed login counters are process wide; start every test without them."""
    from deploy.login_throttle import login_throttle

    login_throttle.clear()
    yield
    login_throttle.clear()


@pytest.fixture
def password():
    return "password"


@pytest.fixture
def user(password):
    return model.User(name="user", password=get_password_hash(password))


@pytest_asyncio.fixture(loop_scope="function")
async def user_in_db(bus, user):
    async with bus.uow as uow:
        await uow.users.add(user)
        await uow.commit()
    return user


@pytest.fixture
def valid_access_token(user):
    return create_access_token({"type": "user", "user": user.name}, timedelta(minutes=5))


@pytest.fixture
def valid_access_token_in_db(user_in_db):
    return create_access_token({"type": "user", "user": user_in_db.name}, timedelta(minutes=5))


@pytest.fixture
def service():
    return model.Service(name="fastdeploytest", data={"foo": "bar"})


@pytest_asyncio.fixture(loop_scope="function")
async def service_in_db(bus, service):
    async with bus.uow as uow:
        await uow.services.add(service)
        await uow.commit()
    return service


@pytest_asyncio.fixture(loop_scope="function")
async def valid_service_token_in_db(bus, service_in_db, user_in_db):
    token, _ = await issue_service_token(
        service=service_in_db.name,
        origin="GitHub",
        user=user_in_db.name,
        expires_delta=timedelta(minutes=5),
        uow=bus.uow,
    )
    return token


@pytest.fixture
def deployment(service_in_db):
    return model.Deployment(
        started=datetime.now(timezone.utc), service_id=service_in_db.id, origin="github", user="fastdeploy"
    )


@pytest_asyncio.fixture(loop_scope="function")
async def deployment_in_db(bus, deployment):
    async with bus.uow as uow:
        await uow.deployments.add(deployment)
        await uow.commit()
    return deployment


@pytest.fixture
def valid_deploy_token_in_db(deployment_in_db):
    return create_access_token({"type": "deployment", "deployment": deployment_in_db.id}, timedelta(minutes=5))


@pytest.fixture
def deployed_service(deployment_in_db):
    return model.DeployedService(
        deployment_id=deployment_in_db.id,
        config={"foo": "bar"},
    )


@pytest_asyncio.fixture(loop_scope="function")
async def deployed_service_in_db(bus, deployed_service):
    async with bus.uow as uow:
        await uow.deployed_services.add(deployed_service)
        await uow.commit()
    return deployed_service


@pytest.fixture(autouse=True)
def isolated_deployment_configs(tmp_path, monkeypatch):
    """Use synthetic, per-test files instead of the host's /var/tmp."""
    from deploy.secure_config import SecureConfig

    original_init = SecureConfig.__init__

    def initialize(self, config_dir=None):
        original_init(self, config_dir=tmp_path if config_dir is None else config_dir)

    monkeypatch.setattr(SecureConfig, "__init__", initialize)
