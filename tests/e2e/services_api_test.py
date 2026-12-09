from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.orm.exc import NoResultFound

from deploy.config import settings
from deploy.domain import commands, model
from deploy.service_layer.messagebus import MessageBus

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def user_is_admin(monkeypatch):
    """Delete and sync need an administrator; the fixture user is one unless a test says otherwise."""
    monkeypatch.setattr(settings, "service_token_admin_users", ["user"])


@pytest.mark.db("in_memory")
async def test_delete_and_sync_need_an_administrator(app, uow, service_in_db, valid_access_token_in_db, monkeypatch):
    # Routes build their own Bus from the app's bus, so spy on the class every route bus dispatches through.
    handle = AsyncMock(return_value=None)
    monkeypatch.setattr(MessageBus, "handle", handle)
    monkeypatch.setattr(settings, "service_token_admin_users", ["someone-else"])
    headers = {"authorization": f"Bearer {valid_access_token_in_db}"}
    delete_path = app.url_path_for("delete_service", service_id=service_in_db.id)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        delete = await client.delete(delete_path, headers=headers)
        sync = await client.post(app.url_path_for("sync_services"), headers=headers)
        listing = await client.get(app.url_path_for("get_services"), headers=headers)
        assert (delete.status_code, sync.status_code, listing.status_code) == (403, 403, 200)
        assert delete.json() == sync.json() == {"detail": "This action requires an administrator"}
        handle.assert_not_called()

        # the spy sees the dispatch once the same user is an administrator
        monkeypatch.setattr(settings, "service_token_admin_users", ["user"])
        assert (await client.delete(delete_path, headers=headers)).status_code == 200
    assert [type(call.args[0]) for call in handle.call_args_list] == [commands.DeleteService]
    async with uow:
        assert (await uow.services.get(service_in_db.id)).name == service_in_db.name


async def test_get_services_without_authentication(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(app.url_path_for("get_services"))

    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}


@pytest.mark.db("database_url")
async def test_get_empty_list_of_services(app, valid_access_token_in_db):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_services"),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
        )

    assert response.status_code == 200
    result = response.json()
    assert result == []


async def test_get_services_happy(app, service_in_db, valid_access_token_in_db):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_services"),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
        )

    assert response.status_code == 200
    result = response.json()
    service_from_api = result[0]
    assert service_from_api["name"] == service_in_db.name


async def test_get_service_names_without_authentication(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(app.url_path_for("get_service_names"))

    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}


async def test_get_service_names_happy(app, valid_access_token_in_db, services_filesystem):
    (services_filesystem.root / "fastdeploy").mkdir()  # create service directory
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_service_names"),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
        )

    assert response.status_code == 200
    result = response.json()
    assert "fastdeploy" in result


@pytest.mark.parametrize("limit", ["MAX_SOURCE_ENTRIES", "MAX_SOURCE_SERVICES"])
async def test_get_service_names_refuses_oversized_root_with_422(
    app, valid_access_token_in_db, services_filesystem, monkeypatch, limit
):
    from deploy.adapters import filesystem

    for number in range(3):
        (services_filesystem.root / f"service-{number}").mkdir()
    monkeypatch.setattr(filesystem, limit, 2)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_service_names"),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
        )

    assert response.status_code == 422
    assert "limit" in response.json()["detail"]


async def test_delete_service_without_authentication(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.delete(app.url_path_for("delete_service", service_id=1))

    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}


@pytest.mark.db("database_url")
async def test_delete_non_existing_service(app, valid_access_token_in_db):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.delete(
            app.url_path_for("delete_service", service_id=42),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
        )

    assert response.status_code == 404
    assert response.json() == {"detail": "Service does not exist"}


@pytest.mark.parametrize(
    "_backend",
    [
        pytest.param("memory", marks=pytest.mark.db("in_memory")),
        pytest.param("postgresql", marks=pytest.mark.db("database_url")),
    ],
)
@pytest.mark.parametrize(
    ("service_id", "dispatch"),
    [(-(2**31) - 1, False), (-(2**31), False), (0, False), (1, True), (2**31 - 1, True), (2**31, False)],
)
async def test_delete_service_integer_boundary(
    app, bus, valid_access_token_in_db, monkeypatch, _backend, service_id, dispatch
):
    handler = Mock(wraps=bus.command_handlers[commands.DeleteService])
    monkeypatch.setitem(bus.command_handlers, commands.DeleteService, handler)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.delete(
            app.url_path_for("delete_service", service_id=service_id),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
        )

    assert handler.call_count == int(dispatch)
    assert response.status_code == 404
    assert response.json() == {"detail": "Service does not exist"}


async def test_delete_service_with_running_deployment_conflicts(
    app, service_in_db, valid_access_token_in_db, publisher, uow
):
    deployment = model.Deployment(
        service_id=service_in_db.id, origin="test", user="test", started=datetime.now(timezone.utc), finished=None
    )
    async with uow:
        await uow.deployments.add(deployment)
        await uow.commit()
        await uow.steps.add(model.Step(name="running step", state="running", deployment_id=deployment.id))
        await uow.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.delete(
            app.url_path_for("delete_service", service_id=service_in_db.id),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
        )

    assert response.status_code == 409
    assert response.json() == {
        "detail": {
            "message": f"Deployment {deployment.id} is still running for service {service_in_db.id}",
            "deployment_id": deployment.id,
        }
    }
    assert publisher.events == []
    async with uow:
        assert (await uow.services.get(service_in_db.id)).name == service_in_db.name
        [kept] = await uow.deployments.get_by_service(service_in_db.id)
        [step] = await uow.steps.get_steps_by_deployment(deployment.id)
    assert kept.id == deployment.id
    assert step.name == "running step"


@pytest.mark.db("in_memory")
async def test_delete_service_happy(app, service_in_db, valid_access_token_in_db, publisher, uow):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.delete(
            app.url_path_for("delete_service", service_id=service_in_db.id),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
        )

    # make sure delete was called properly
    assert response.status_code == 200
    result = response.json()
    assert result == {"detail": f"Service {service_in_db.id} deleted"}

    # make sure deleted service event was dispatched to event handlers
    [(channel, delete_event)] = publisher.events
    assert channel == "broadcast"
    assert delete_event.id == service_in_db.id

    # make sure service_in_db is not in db anymore
    async with uow as uow:
        with pytest.raises((NoResultFound, StopIteration, RuntimeError)):
            await uow.services.get(service_in_db.id)

    # FIXME: make sure deployments for this service are also removed
    # maybe just listen to the service delete event and run cleanup
    # function etc...


async def test_sync_services_without_authentication(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(app.url_path_for("sync_services"))

    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}


@pytest.fixture
def service_in_fs(services_filesystem):
    service_directory = services_filesystem.root / "fastdeploy"
    service_directory.mkdir()
    service_config = service_directory / "config.json"
    with service_config.open("w") as f:
        f.write("{}")
    return service_directory


async def test_sync_services_happy(app, uow, valid_access_token_in_db, service_in_fs):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            app.url_path_for("sync_services"),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
        )

    assert response.status_code == 200
    result = response.json()
    assert result == {"detail": "Services synced", "updated": [service_in_fs.name], "deleted": [], "skipped": []}
    async with uow:
        service = await uow.services.get_by_name(service_in_fs.name)
    assert service.name == service_in_fs.name


async def post_sync(app, access_token, params=None):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.post(
            app.url_path_for("sync_services"),
            params=params,
            headers={"authorization": f"Bearer {access_token}"},
        )


@pytest.mark.db("in_memory")
async def test_sync_order_is_stable_across_source_enumerations(
    app, uow, valid_access_token_in_db, services_filesystem, monkeypatch
):
    names = ["alpha", "middle", "zulu"]
    services = [model.Service(name=name) for name in names]
    async with uow:
        for service in services:
            await uow.services.add(service)
            directory = services_filesystem.root / service.name
            directory.mkdir()
            (directory / "config.json").write_text('{"revision": 1}', encoding="utf-8")
        await uow.commit()

    inventories = iter([["zulu", "alpha", "middle"], ["middle", "zulu", "alpha"]])
    monkeypatch.setattr(services_filesystem, "list", lambda: next(inventories))
    add = AsyncMock(wraps=uow.services.add)
    monkeypatch.setattr(uow.services, "add", add)

    receipts = []
    update_orders = []
    for _ in range(2):
        for service in services:
            service.data = {}
        add.reset_mock()
        response = await post_sync(app, valid_access_token_in_db)
        assert response.status_code == 200
        receipts.append(response.json())
        update_orders.append([call.args[0].name for call in add.await_args_list])

    assert update_orders == [names, names]
    assert receipts == [{"detail": "Services synced", "updated": names, "deleted": [], "skipped": []}] * 2


@pytest.mark.db("in_memory")
async def test_force_sync_rejects_duplicate_source_names(
    app, uow, valid_access_token_in_db, services_filesystem, publisher, monkeypatch
) -> None:
    existing = model.Service(name="existing", data={"description": "original"})
    async with uow:
        await uow.services.add(existing)
        await uow.services.add(model.Service(name="absent-from-source"))
        await uow.commit()
    monkeypatch.setattr(
        services_filesystem,
        "get_configs",
        lambda: [("existing", {"description": "first"}), ("existing", {"description": "second"})],
    )

    response = await post_sync(app, valid_access_token_in_db, params={"force": "true"})

    assert response.status_code == 422
    assert response.json() == {"detail": "Duplicate service name 'existing'"}
    async with uow:
        assert {service.name: service.data for service in await uow.services.list()} == {
            "existing": {"description": "original"},
            "absent-from-source": {},
        }
    assert publisher.events == []


async def test_sync_services_empty_directory_is_refused(app, uow, valid_access_token_in_db, service_in_db):
    response = await post_sync(app, valid_access_token_in_db)

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["would_delete"] == [service_in_db.name]
    assert detail["total"] == 1
    async with uow:
        service = await uow.services.get_by_name(service_in_db.name)
    assert service.id == service_in_db.id


@pytest.mark.db("in_memory")
async def test_force_sync_requires_fresh_confirmation_when_deletion_candidates_change(
    app, uow, valid_access_token_in_db, service_in_fs, publisher
):
    names = {"missing-a", "missing-b", service_in_fs.name}
    async with uow:
        for name in names:
            await uow.services.add(model.Service(name=name, data={}))
        await uow.commit()

    proposed = await post_sync(app, valid_access_token_in_db)
    assert proposed.status_code == 409
    detail = proposed.json()["detail"]
    assert detail["would_delete"] == ["missing-a", "missing-b"]

    (service_in_fs / "config.json").unlink()
    service_in_fs.rmdir()
    forced = await post_sync(
        app,
        valid_access_token_in_db,
        params={"force": "true", "confirmation": detail.get("confirmation", "0" * 64)},
    )
    assert forced.status_code == 409
    replacement = forced.json()["detail"]
    assert replacement["would_delete"] == sorted(names)
    assert replacement["confirmation"] != detail["confirmation"]
    async with uow:
        assert {service.name for service in await uow.services.list()} == names
    assert publisher.events == []

    confirmed = await post_sync(
        app, valid_access_token_in_db, params={"force": "true", "confirmation": replacement["confirmation"]}
    )
    assert confirmed.status_code == 200
    assert set(confirmed.json()["deleted"]) == names


async def test_sync_services_empty_directory_force(app, uow, valid_access_token_in_db, service_in_db):
    response = await post_sync(app, valid_access_token_in_db, params={"force": "true"})

    assert response.status_code == 200
    assert response.json() == {
        "detail": "Services synced",
        "updated": [],
        "deleted": [service_in_db.name],
        "skipped": [],
    }
    async with uow:
        assert await uow.services.list() == []


@pytest.mark.asyncio
@pytest.mark.db("in_memory")
async def test_sync_bad_config_returns_bounded_validation_error(app, services_filesystem, valid_access_token_in_db):
    source = services_filesystem.root / "bad-source"
    source.mkdir()
    (source / "config.json").write_text('{"ansible_playbook": 12}')
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/services/sync", headers={"authorization": f"Bearer {valid_access_token_in_db}"})
    assert response.status_code == 422
    assert response.json() == {"detail": "invalid playbook path"}
