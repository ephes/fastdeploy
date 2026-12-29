"""
Deleting a service must not remove a deployment that is still running.

The concurrency test uses separate connections/transactions (like two API
requests) against the real database, so it exercises the service row lock
shared with deployment starts.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, call, patch

import pytest
from sqlalchemy import text
from sqlalchemy.exc import NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from deploy import views
from deploy.adapters import repository
from deploy.bootstrap import bootstrap
from deploy.config import settings
from deploy.domain import commands, model
from deploy.service_layer import handlers, unit_of_work

pytestmark = pytest.mark.asyncio


async def add_deployment(uow, service, *, finished=None, step_state="running"):
    deployment = model.Deployment(
        service_id=service.id, origin="test", user="test", started=datetime.now(timezone.utc), finished=finished
    )
    async with uow:
        await uow.deployments.add(deployment)
        await uow.commit()
        await uow.steps.add(model.Step(name="step", state=step_state, deployment_id=deployment.id))
        await uow.commit()
    return deployment


async def test_delete_service_with_running_deployment_is_refused(bus, uow, service_in_db, publisher):
    deployment = await add_deployment(uow, service_in_db)

    with pytest.raises(model.ServiceHasActiveDeployment) as exc_info:
        await bus.handle(commands.DeleteService(service_id=service_in_db.id))

    assert exc_info.value.deployment_id == deployment.id
    assert exc_info.value.service_id == service_in_db.id
    async with uow:
        service = await uow.services.get(service_in_db.id)
        [kept] = await uow.deployments.get_by_service(service_in_db.id)
        [step] = await uow.steps.get_steps_by_deployment(deployment.id)
    assert service.name == service_in_db.name
    assert kept.id == deployment.id
    assert step.name == "step"
    assert publisher.events == []


async def test_delete_service_with_finished_deployment_cascades(bus, uow, service_in_db):
    deployment = await add_deployment(uow, service_in_db, finished=datetime.now(timezone.utc), step_state="success")

    await bus.handle(commands.DeleteService(service_id=service_in_db.id))

    async with uow:
        assert await uow.deployments.get_by_service(service_in_db.id) == []
        assert await uow.steps.get_steps_by_deployment(deployment.id) == []
        with pytest.raises(NoResultFound):
            await uow.services.get(service_in_db.id)


async def test_delete_service_with_stale_deployment_is_allowed(bus, uow, service_in_db):
    """Same rule as the single-flight check: a deployment whose deploy task has ended no longer blocks."""
    deployment = await add_deployment(uow, service_in_db)
    async with uow:
        deployment.started = datetime.now(timezone.utc) - timedelta(days=2)
        await uow.deployments.add(deployment)
        await uow.commit()

    await bus.handle(commands.DeleteService(service_id=service_in_db.id))

    async with uow:
        assert await uow.deployments.get_by_service(service_in_db.id) == []


async def test_sync_classifies_deployment_after_waiting_for_row_lock(independent_bus, monkeypatch):
    blocker, syncer = await independent_bus(), await independent_bus()
    service = model.Service(name="expiring-deployment")
    async with blocker.uow as uow:
        await uow.services.add(service)
        await uow.commit()
    deployment = await add_deployment(blocker.uow, service)
    expiry = deployment.started + views.STALE_DEPLOYMENT_AGE
    sync_time = now = expiry - timedelta(seconds=1)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(handlers, "datetime", Clock)
    waiting = asyncio.Event()
    original_lock = repository.SqlAlchemyServiceRepository.lock_for_deployment

    async def lock_candidate(self, service_id):
        waiting.set()
        return await original_lock(self, service_id)

    original_revoke = repository.SqlAlchemyServiceTokenRepository.revoke_for_service
    revocations = []

    async def record_revoke(self, name, revoked_at):
        revocations.append((name, revoked_at))
        await original_revoke(self, name, revoked_at)

    async with blocker.uow as uow:
        assert await original_lock(uow.services, service.id)
        monkeypatch.setattr(repository.SqlAlchemyServiceRepository, "lock_for_deployment", lock_candidate)
        monkeypatch.setattr(repository.SqlAlchemyServiceTokenRepository, "revoke_for_service", record_revoke)
        task = asyncio.create_task(syncer.handle(commands.SyncServices(force=True)))
        try:
            await asyncio.wait_for(waiting.wait(), 5)
            now = expiry
        finally:
            await uow.rollback()
            result = await asyncio.wait_for(task, 5)

    assert result.deleted == [service.name]
    assert result.skipped == []
    assert revocations == [(service.name, sync_time)]


@pytest.mark.db("in_memory")
async def test_delete_service_guard_with_in_memory_repositories(bus, uow, service_in_db):
    deployment = await add_deployment(uow, service_in_db)

    with pytest.raises(model.ServiceHasActiveDeployment):
        await bus.handle(commands.DeleteService(service_id=service_in_db.id))

    async with uow:
        assert (await uow.services.get(service_in_db.id)).name == service_in_db.name
        assert [d.id for d in await uow.deployments.get_by_service(service_in_db.id)] == [deployment.id]


@pytest.mark.db("in_memory")
@pytest.mark.parametrize("sync", [False, True])
async def test_deletion_stops_scanning_at_first_active_deployment(bus, uow, service_in_db, sync):
    stale = await add_deployment(uow, service_in_db)
    stale.started -= timedelta(days=2)
    blocker = await add_deployment(uow, service_in_db)
    for _ in range(100):
        await add_deployment(uow, service_in_db, step_state="pending")

    with (
        patch.object(
            uow.steps, "get_steps_by_deployment", new_callable=AsyncMock, wraps=uow.steps.get_steps_by_deployment
        ) as step_loads,
        patch.object(
            uow.deployments, "get_unfinished_activity_page", wraps=uow.deployments.get_unfinished_activity_page
        ) as activity_reads,
    ):
        if sync:
            result = await bus.handle(commands.SyncServices(force=True))
            assert result.skipped == [
                model.SkippedService(name=service_in_db.name, reason=f"deployment {blocker.id} is still running")
            ]
        else:
            with pytest.raises(model.ServiceHasActiveDeployment) as exc_info:
                await bus.handle(commands.DeleteService(service_id=service_in_db.id))
            assert exc_info.value.deployment_id == blocker.id

    step_loads.assert_not_called()
    assert activity_reads.await_args_list == [call(service_in_db.id, after_id=None, limit=50)]


async def make_bus(publisher, services_filesystem):
    engine = create_async_engine(settings.database_url, echo=False)
    session_factory = sessionmaker(class_=AsyncSession, expire_on_commit=False)
    uow = unit_of_work.SqlAlchemyUnitOfWork(engine, session_factory)
    await uow.connect()
    return await bootstrap(
        start_orm=False, create_db_and_tables=False, uow=uow, publish=publisher, fs=services_filesystem
    )


async def test_manual_delete_waits_for_sync_to_commit_inventory_updates(independent_bus, monkeypatch):
    syncer, deleter = await independent_bus(), await independent_bus()
    target = model.Service(name="delete-after-sync", data={"generation": "old"})
    added_name = "new-after-sync"
    async with syncer.uow as uow:
        await uow.services.add(target)
        await uow.commit()
    async with deleter.uow as uow:
        delete_pid = await uow.session.scalar(text("SELECT pg_backend_pid()"))

    async def source_snapshot(fs):
        return [model.Service(name=name, data={"generation": "new"}) for name in (target.name, added_name)]

    monkeypatch.setattr(views, "get_services_from_filesystem", source_snapshot)
    original_list = repository.SqlAlchemyServiceRepository.list
    deletion = None
    delete_waited_for_sync = False

    async def list_before_delete(self):
        nonlocal deletion, delete_waited_for_sync
        rows = await original_list(self)
        deletion = asyncio.create_task(deleter.handle(commands.DeleteService(service_id=target.id)))
        # Without the inventory lock, deletion commits against this snapshot.
        # With the lock, resume sync as soon as PostgreSQL confirms the wait.
        blocked_by_sync = text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))")
        async with asyncio.timeout(5):
            while not deletion.done():
                if await self.session.scalar(blocked_by_sync, {"pid": delete_pid}):
                    delete_waited_for_sync = True
                    break
                await asyncio.sleep(0.01)
        return rows

    with monkeypatch.context() as patch:
        patch.setattr(repository.SqlAlchemyServiceRepository, "list", list_before_delete)
        try:
            result = await syncer.handle(commands.SyncServices())
        finally:
            if deletion is not None:
                await asyncio.wait_for(deletion, 5)

    assert delete_waited_for_sync
    assert result.updated == [target.name, added_name]
    assert result.deleted == result.skipped == []
    async with syncer.uow as uow:
        [remaining] = await uow.services.list()
    assert (remaining.name, remaining.data) == (added_name, {"generation": "new"})


async def test_deployment_lock_flushes_pending_service_edits_first(database, publisher, services_filesystem):
    bus = await make_bus(publisher, services_filesystem)
    try:
        edited = model.Service(name="lock-flush-edited", data={})
        locked = model.Service(name="lock-flush-locked", data={})
        async with bus.uow as uow:
            await uow.services.add(edited)
            await uow.services.add(locked)
            await uow.commit()
        async with bus.uow as uow:
            service = await uow.services.get_by_name(edited.name)
            service.data = {"edited": True}
            assert uow.session.dirty
            assert await uow.services.lock_for_deployment(locked.id) is True
            # Autoflush wrote the pending edit before the row lock statement ran.
            assert not uow.session.dirty
            await uow.rollback()
    finally:
        await bus.uow.close()


@patch("deploy.tasks.subprocess.Popen")
async def test_delete_racing_with_deployment_start_keeps_the_deployment(
    popen, database, publisher, services_filesystem, monkeypatch, waits_for_lock
):
    """
    The start holds the service lock and has not committed its deployment yet
    when the delete arrives. The delete has to wait for the start and then see
    the new deployment, instead of deleting the service underneath it.
    """
    setup_bus = await make_bus(publisher, services_filesystem)
    service = model.Service(name="delete-race", data={})
    async with setup_bus.uow as uow:
        await uow.services.add(service)
        await uow.commit()
    service_id = service.id
    assert service_id is not None

    start_holds_lock = asyncio.Event()
    delete_arrived = asyncio.Event()
    original = repository.SqlAlchemyDeploymentRepository.get_unfinished_activity_page

    async def slow_get_unfinished_activity_page(self, service_id, **page):
        result = await original(self, service_id, **page)
        if not start_holds_lock.is_set():
            # first caller is the start: it holds the service lock here
            start_holds_lock.set()
            await delete_arrived.wait()
        return result

    monkeypatch.setattr(
        repository.SqlAlchemyDeploymentRepository, "get_unfinished_activity_page", slow_get_unfinished_activity_page
    )

    start_bus = await make_bus(publisher, services_filesystem)
    delete_bus = await make_bus(publisher, services_filesystem)
    running = []
    try:
        start = asyncio.create_task(
            start_bus.handle(commands.StartDeployment(service_id=service_id, origin="test", user="test", context={}))
        )
        running.append(start)
        await asyncio.wait_for(start_holds_lock.wait(), timeout=10)
        delete = asyncio.create_task(delete_bus.handle(commands.DeleteService(service_id=service_id)))
        running.append(delete)
        delete_waited = await waits_for_lock(delete)
        delete_arrived.set()
        assert delete_waited
        with pytest.raises(model.ServiceHasActiveDeployment) as exc_info:
            await asyncio.wait_for(delete, timeout=30)
        await asyncio.wait_for(start, timeout=30)

        async with setup_bus.uow as uow:
            kept = await uow.services.get(service_id)
            [deployment] = await uow.deployments.get_by_service(service_id)
        assert kept.name == "delete-race"
        assert exc_info.value.deployment_id == deployment.id
        assert popen.call_count == 1
    finally:
        delete_arrived.set()
        await asyncio.gather(*running, return_exceptions=True)
        for bus in (start_bus, delete_bus, setup_bus):
            await bus.uow.close()
