from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from deploy.domain import commands, events, model

# test domain.model.sync_services


def test_sync_services_add():
    services_from_db = []
    services_from_fs = [
        model.Service(name="bar", data={"description": "bar baz foo", "steps": []}),
    ]
    updated_services, deleted_services = model.sync_services(services_from_fs, services_from_db)
    assert updated_services == services_from_fs
    assert deleted_services == []


def test_sync_services_update():
    services_from_db = [
        model.Service(id=1, name="bar", data={"description": "bar baz foo", "steps": []}),
    ]
    services_from_fs = [
        model.Service(name="bar", data={"description": "foobar", "steps": [1]}),
    ]
    updated_services, deleted_services = model.sync_services(services_from_fs, services_from_db)
    assert updated_services == [model.Service(**{**services_from_fs[0].model_dump(), "id": 1})]
    assert deleted_services == []


@pytest.mark.parametrize("existing_id", [None, 42], ids=["insert", "update"])
def test_sync_services_snapshots_nested_source_data(existing_id: int | None) -> None:
    source = model.Service(name="example", data={"steps": [{"name": "accepted"}]})
    targets = [model.Service(id=existing_id, name=source.name)] if existing_id is not None else []

    (synced,), deleted = model.sync_services([source], targets)

    assert deleted == []
    assert synced.id == existing_id
    if targets:
        assert synced is targets[0]
    else:
        synced.id = 43  # A new service receives its ID before events are materialized.
    source.data["steps"][0]["name"] = "mutated"
    synced.raise_recorded_events()

    accepted = {"steps": [{"name": "accepted"}]}
    assert synced.data == accepted
    assert synced.events == [events.ServiceUpdated(id=synced.id, name="example", data=accepted)]


def test_sync_services_leaves_targets_untouched_when_a_later_copy_fails():
    class Uncopyable:
        def __deepcopy__(self, memo):
            raise ValueError("configuration copy failed")

    original = {"steps": [{"name": "original"}]}
    first = model.Service(id=1, name="first", data=original)
    second = model.Service(id=2, name="second")
    sources = [
        model.Service(name="first", data={"steps": [{"name": "replacement"}]}),
        model.Service(name="second", data={"invalid": Uncopyable()}),
    ]

    with pytest.raises(ValueError, match="configuration copy failed"):
        model.sync_services(sources, [first, second])

    assert first.data is original
    assert second.data == {}
    first.raise_recorded_events()
    second.raise_recorded_events()
    assert first.events == second.events == []


def test_sync_services_delete():
    services_from_db = [
        model.Service(name="bar", data={"description": "bar baz foo", "steps": []}),
    ]
    services_from_fs = []
    updated_services, deleted_services = model.sync_services(services_from_fs, services_from_db, force=True)
    assert updated_services == []
    assert deleted_services == services_from_db


# test domain.model.check_sync_deletions


def services(*names):
    return [model.Service(name=name) for name in names]


def test_check_sync_deletions_refuses_empty_source():
    target = services("a", "b", "c")
    with pytest.raises(model.ServiceSyncRefused) as exc_info:
        model.check_sync_deletions([], target, target, force=False)
    assert exc_info.value.would_delete == ["a", "b", "c"]
    assert exc_info.value.total == 3


def test_check_sync_deletions_refuses_more_than_half():
    target = services("a", "b", "c")
    with pytest.raises(model.ServiceSyncRefused):
        model.check_sync_deletions(services("a"), target, services("b", "c"), force=False)


def test_check_sync_deletions_allows_half():
    target = services("a", "b")
    model.check_sync_deletions(services("a"), target, services("b"), force=False)


def test_check_sync_deletions_allows_empty_source_and_target():
    model.check_sync_deletions([], [], [], force=False)


def test_check_sync_deletions_force():
    target = services("a", "b", "c")
    model.check_sync_deletions([], target, target, force=True)


# test the sync_services handler


@pytest.mark.asyncio
@pytest.mark.db("in_memory")
async def test_sync_skips_a_candidate_removed_after_listing(bus, uow, service_in_db, publisher, monkeypatch):
    original_list = uow.services.list
    revoke = AsyncMock(wraps=uow.service_tokens.revoke_for_service)

    async def list_before_removal():
        candidates = await original_list()
        await uow.services.delete(service_in_db)
        return candidates

    monkeypatch.setattr(uow.services, "list", list_before_removal)
    monkeypatch.setattr(uow.service_tokens, "revoke_for_service", revoke)

    result = await bus.handle(commands.SyncServices(force=True))

    assert result.deleted == []
    assert result.skipped == [model.SkippedService(name=service_in_db.name, reason="service already removed")]
    revoke.assert_not_awaited()
    assert publisher.events == []


@pytest.fixture
def service_in_fs(services_filesystem):
    service_directory = services_filesystem.root / "fastdeploy"
    service_directory.mkdir()
    service_config = service_directory / "config.json"
    with service_config.open("w") as f:
        f.write("{}")
    return service_directory


@pytest.mark.asyncio
async def test_sync_services_integration(bus, uow, service_in_fs, service_in_db):
    cmd = commands.SyncServices(force=True)
    result = await bus.handle(cmd)
    async with uow:
        [service] = await uow.services.list()

    # make sure service_in_db is deleted
    assert service.name != service_in_db.name

    # make sure service_in_fs is added
    assert service.name == str(service_in_fs.name)
    assert result == model.ServiceSyncResult(updated=[service_in_fs.name], deleted=[service_in_db.name], skipped=[])


@pytest.mark.asyncio
async def test_sync_services_adds_and_updates_without_force(bus, uow, services_filesystem, publisher):
    async with uow:
        await uow.services.add(model.Service(name="keep", data={"old": True}))
        await uow.services.add(model.Service(name="gone", data={}))
        await uow.services.add(model.Service(name="other", data={}))
        await uow.commit()
    for name in ("keep", "other", "new"):
        (services_filesystem.root / name).mkdir()
        (services_filesystem.root / name / "config.json").write_text("{}")

    result = await bus.handle(commands.SyncServices())

    assert sorted(result.updated) == ["keep", "new"]
    assert result.deleted == ["gone"]
    assert result.skipped == []
    async with uow:
        names = sorted(service.name for service in await uow.services.list())
    assert names == ["keep", "new", "other"]
    deleted_events = [event for _, event in publisher.events if getattr(event, "deleted", False)]
    assert [event.name for event in deleted_events] == ["gone"]


@pytest.mark.asyncio
async def test_sync_services_empty_directory_is_refused(bus, uow, service_in_db, publisher):
    with pytest.raises(model.ServiceSyncRefused) as exc_info:
        await bus.handle(commands.SyncServices())

    assert exc_info.value.would_delete == [service_in_db.name]
    async with uow:
        [service] = await uow.services.list()
    assert service.name == service_in_db.name
    assert publisher.events == []


@pytest.mark.asyncio
async def test_sync_services_empty_directory_force_deletes(bus, uow, service_in_db):
    result = await bus.handle(commands.SyncServices(force=True))

    assert result.deleted == [service_in_db.name]
    async with uow:
        assert await uow.services.list() == []


async def add_running_deployment(uow, service):
    deployment = model.Deployment(
        service_id=service.id, origin="test", user="test", started=datetime.now(timezone.utc), finished=None
    )
    async with uow:
        await uow.deployments.add(deployment)
        await uow.commit()
        step = model.Step(name="running step", state="running", deployment_id=deployment.id)
        await uow.steps.add(step)
        await uow.commit()
    return deployment


@pytest.mark.asyncio
async def test_sync_services_keeps_service_with_running_deployment(bus, uow, service_in_db, publisher):
    deployment = await add_running_deployment(uow, service_in_db)

    result = await bus.handle(commands.SyncServices(force=True))

    assert result.deleted == []
    assert result.skipped == [
        model.SkippedService(name=service_in_db.name, reason=f"deployment {deployment.id} is still running")
    ]
    async with uow:
        [service] = await uow.services.list()
        [kept] = await uow.deployments.get_by_service(service.id)
    assert service.name == service_in_db.name
    assert kept.id == deployment.id
    assert publisher.events == []


@pytest.mark.asyncio
async def test_sync_services_deletes_service_with_stale_deployment(bus, uow, service_in_db):
    deployment = await add_running_deployment(uow, service_in_db)
    async with uow:
        deployment.started = datetime.now(timezone.utc) - timedelta(days=2)
        await uow.deployments.add(deployment)
        await uow.commit()

    result = await bus.handle(commands.SyncServices(force=True))

    assert result.deleted == [service_in_db.name]
    assert result.skipped == []


@pytest.mark.asyncio
async def test_sync_services_deletes_service_with_orphaned_deployment(bus, uow, service_in_db):
    """An orphaned deployment (no open steps, no recent activity) does not count as running."""
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    deployment = model.Deployment(service_id=service_in_db.id, origin="test", user="test", started=old, finished=None)
    async with uow:
        await uow.deployments.add(deployment)
        await uow.commit()
        await uow.steps.add(
            model.Step(name="done", state="success", deployment_id=deployment.id, started=old, finished=old)
        )
        await uow.commit()

    result = await bus.handle(commands.SyncServices(force=True))

    assert result.deleted == [service_in_db.name]
    assert result.skipped == []


@pytest.mark.asyncio
async def test_sync_services_keeps_service_whose_deployment_reported_recently(bus, uow, service_in_db):
    """No open steps, but the last step was just reported: the deploy task may still be finishing."""
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    deployment = model.Deployment(service_id=service_in_db.id, origin="test", user="test", started=old, finished=None)
    async with uow:
        await uow.deployments.add(deployment)
        await uow.commit()
        await uow.steps.add(
            model.Step(
                name="done",
                state="success",
                deployment_id=deployment.id,
                started=old,
                finished=datetime.now(timezone.utc),
            )
        )
        await uow.commit()

    result = await bus.handle(commands.SyncServices(force=True))

    assert result.deleted == []
    assert result.skipped == [
        model.SkippedService(name=service_in_db.name, reason=f"deployment {deployment.id} is still running")
    ]


@pytest.mark.asyncio
async def test_sync_acquires_ownership_before_reading_source(in_memory_uow, monkeypatch):
    from deploy import views
    from deploy.service_layer.handlers import sync_services

    lock = AsyncMock()
    monkeypatch.setattr(in_memory_uow.services, "lock_for_sync", lock, raising=False)

    async def source(fs):
        lock.assert_awaited_once()
        return []

    monkeypatch.setattr(views, "get_services_from_filesystem", source)
    await sync_services(commands.SyncServices(), in_memory_uow, None)
