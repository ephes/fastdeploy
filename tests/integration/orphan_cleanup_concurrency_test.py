"""
The orphan cleanup racing the deploy task's own finish, against the real database.

Each side runs on its own connection/transaction (like two concurrent API
requests), so this exercises the database row locks rather than the test
suite's shared rolling-back session.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from deploy.adapters import repository
from deploy.bootstrap import bootstrap
from deploy.config import settings
from deploy.domain import commands, model
from deploy.service_layer import unit_of_work

pytestmark = pytest.mark.asyncio


async def make_bus(publisher, services_filesystem):
    engine = create_async_engine(settings.database_url, echo=False)
    session_factory = sessionmaker(class_=AsyncSession, expire_on_commit=False)
    uow = unit_of_work.SqlAlchemyUnitOfWork(engine, session_factory)
    await uow.connect()
    return await bootstrap(
        start_orm=False, create_db_and_tables=False, uow=uow, publish=publisher, fs=services_filesystem
    )


async def add_orphan(bus) -> int:
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    service = model.Service(name="orphan-race", data={})
    async with bus.uow as uow:
        await uow.services.add(service)
        await uow.commit()
        deployment = model.Deployment(service_id=service.id, origin="test", user="test", started=old)
        await uow.deployments.add(deployment)
        await uow.commit()
        await uow.steps.add(
            model.Step(name="done", state="success", deployment_id=deployment.id, started=old, finished=old)
        )
        await uow.commit()
    assert deployment.id is not None
    return deployment.id


async def load(bus, deployment_id):
    async with bus.uow as uow:
        deployment = await uow.deployments.get(deployment_id)
        steps = await uow.steps.get_steps_by_deployment(deployment_id)
    return deployment, steps


class Pause:
    """Where the cleanup stops until the finish has either committed or waits for a lock."""

    def __init__(self):
        self.reached = asyncio.Event()
        self.over = asyncio.Event()

    async def __call__(self):
        self.reached.set()
        await self.over.wait()


async def race(publisher, services_filesystem, pause, waits_for_lock):
    """Start the finish while the cleanup pauses; returns the cleanup's result and whether the finish had to wait."""
    setup_bus = await make_bus(publisher, services_filesystem)
    deployment_id = await add_orphan(setup_bus)
    cleanup_bus = await make_bus(publisher, services_filesystem)
    finish_bus = await make_bus(publisher, services_filesystem)
    cleanup = asyncio.create_task(cleanup_bus.handle(commands.FinishOrphanedDeployment(deployment_id=deployment_id)))
    finish = None
    try:
        await asyncio.wait_for(pause.reached.wait(), timeout=10)
        finish = asyncio.create_task(finish_bus.handle(commands.FinishDeployment(deployment_id=deployment_id)))
        finish_waited = await waits_for_lock(finish)
        pause.over.set()
        cleaned_up = await asyncio.wait_for(cleanup, timeout=10)
        await asyncio.wait_for(finish, timeout=10)
        deployment, steps = await load(setup_bus, deployment_id)
    finally:
        pause.over.set()
        await asyncio.gather(cleanup, *([finish] if finish else []), return_exceptions=True)
        for bus in (setup_bus, cleanup_bus, finish_bus):
            await bus.uow.close()
    return cleaned_up, finish_waited, deployment, steps


async def test_finish_committed_while_cleanup_waits_is_not_marked_failed(
    database, publisher, services_filesystem, monkeypatch, waits_for_lock
):
    """The deploy task finishes after the cleanup classified the deployment but before it locked it."""
    original = repository.SqlAlchemyServiceRepository.lock_for_deployment
    pause = Pause()

    async def slow_lock_for_deployment(self, service_id):
        await original(self, service_id)
        await pause()

    monkeypatch.setattr(repository.SqlAlchemyServiceRepository, "lock_for_deployment", slow_lock_for_deployment)

    cleaned_up, finish_waited, deployment, steps = await race(publisher, services_filesystem, pause, waits_for_lock)

    assert cleaned_up is False
    assert finish_waited is False
    assert deployment.finished is not None
    assert [(step.name, step.state) for step in steps] == [("done", "success")]


async def test_finish_waits_for_cleanup_and_keeps_failure(
    database, publisher, services_filesystem, monkeypatch, waits_for_lock
):
    """The cleanup holds the deployment lock; the deploy task's finish waits and does not undo the failure."""
    original = repository.SqlAlchemyDeploymentRepository.get_for_update
    calls = []
    pause = Pause()

    async def slow_get_for_update(self, deployment_id):
        result = await original(self, deployment_id)
        calls.append(deployment_id)
        if len(calls) == 1:
            # only the cleanup (first caller) pauses while holding the lock
            await pause()
        return result

    monkeypatch.setattr(repository.SqlAlchemyDeploymentRepository, "get_for_update", slow_get_for_update)

    cleaned_up, finish_waited, deployment, steps = await race(publisher, services_filesystem, pause, waits_for_lock)

    assert cleaned_up is True
    # the finish blocked on the deployment lock instead of committing under the cleanup
    assert finish_waited is True
    assert deployment.finished is not None
    assert sorted((step.name, step.state) for step in steps) == [
        ("deployment orphaned", "failure"),
        ("done", "success"),
    ]


async def test_cleanup_projects_owner_and_rechecks_steps_after_service_lock(independent_bus, monkeypatch):
    writer = await independent_bus()
    lock_holder = await independent_bus()
    cleanup = await independent_bus()
    deployment_id = await add_orphan(writer)
    deployment, _ = await load(writer, deployment_id)
    old = deployment.started
    async with writer.uow as uow:
        for number in range(1000):
            await uow.steps.add(
                model.Step(
                    name=f"step-{number}", deployment_id=deployment_id, state="success", started=old, finished=old
                )
            )
        await uow.commit()

    statements = []

    @event.listens_for(cleanup.uow.engine.sync_engine, "before_cursor_execute")
    def record_queries(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(" ".join(statement.split()))

    pre_lock_statements = asyncio.get_running_loop().create_future()
    original_lock = repository.SqlAlchemyServiceRepository.lock_for_deployment

    async def observe_lock(repo, service_id):
        pre_lock_statements.set_result(tuple(statements))
        await original_lock(repo, service_id)

    monkeypatch.setattr(repository.SqlAlchemyServiceRepository, "lock_for_deployment", observe_lock)
    command = commands.FinishOrphanedDeployment(deployment_id=deployment_id)
    async with asyncio.TaskGroup() as tasks, lock_holder.uow as holder:
        await original_lock(holder.services, deployment.service_id)
        result = tasks.create_task(asyncio.wait_for(cleanup.handle(command), timeout=10))
        (owner_query,) = await asyncio.wait_for(pre_lock_statements, timeout=5)
        assert owner_query.startswith("SELECT deployment.service_id FROM deployment ")
        async with writer.uow as uow:
            await uow.deployments.get_for_update(deployment_id)
            await uow.steps.add(model.Step(name="new report", deployment_id=deployment_id, state="running"))
            await uow.commit()

    assert result.result() is False
    assert sum(" FROM step " in statement for statement in statements) == 1
    deployment, steps = await load(writer, deployment_id)
    assert deployment.finished is None
    assert len(steps) == 1002
    assert any(step.name == "new report" and step.state == "running" for step in steps)
