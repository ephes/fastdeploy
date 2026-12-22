import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from deploy import views
from deploy.auth import create_access_token, issue_service_token
from deploy.config import settings
from deploy.domain import commands, events, model
from deploy.entrypoints.routers import deployments
from deploy.service_layer import handlers

pytestmark = pytest.mark.asyncio


# test get_deployments endpoint


async def test_get_deployments_without_authentication(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(app.url_path_for("get_deployments"))

    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}


async def test_get_deployments_happy(app, deployment_in_db, valid_access_token_in_db):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_deployments"),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
        )

    assert response.status_code == 200
    result = response.json()
    assert result[0].pop("result") in ("running", "succeeded", "failed", "incomplete")
    deployment_from_api = model.Deployment(**result[0])
    assert deployment_from_api == deployment_in_db


@pytest.mark.db("in_memory")
async def test_get_deployments_reports_each_result(app, uow, service_in_db, valid_access_token_in_db):
    now = datetime.now(timezone.utc)
    long_ago = now - timedelta(minutes=10)
    rows = {
        "succeeded": (now, True, ("success", "success")),
        "failed": (now, True, ("success", "failure")),
        "incomplete": (now, True, ()),
        "running": (now, False, ("success", "running")),
        "failing while running": (now, False, ("failure", "running")),
        "orphaned": (long_ago, False, ("success",)),
    }
    ids = {}
    async with uow:
        for label, (started, finished, states) in rows.items():
            deployment = model.Deployment(
                service_id=service_in_db.id,
                origin="frontend",
                user="asdf",
                started=started,
                finished=started if finished else None,
            )
            await uow.deployments.add(deployment)
            await uow.commit()
            ids[label] = deployment.id
            for index, state in enumerate(states):
                await uow.steps.add(
                    model.Step(name=f"step {index}", deployment_id=deployment.id, state=state, started=started)
                )
            await uow.commit()

    counts = AsyncMock(wraps=uow.deployments.list_with_step_counts)
    with patch.object(uow.deployments, "list_with_step_counts", counts):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                app.url_path_for("get_deployments"),
                headers={"authorization": f"Bearer {valid_access_token_in_db}"},
            )

    assert response.status_code == 200
    results = {row["id"]: row["result"] for row in response.json()}
    assert {label: results[deployment_id] for label, deployment_id in ids.items()} == {
        "succeeded": "succeeded",
        "failed": "failed",
        "incomplete": "incomplete",
        "running": "running",
        "failing while running": "failed",
        "orphaned": "failed",  # finished as failed by the reconciliation before the page is read
    }
    # One read for the whole page, not one per deployment.
    counts.assert_awaited_once()


@pytest.mark.db("in_memory")
async def test_get_deployments_reconciles_orphaned_unfinished(app, uow, service_in_db, valid_access_token_in_db):
    started = datetime.now(timezone.utc) - timedelta(minutes=10)
    async with uow:
        deployment = model.Deployment(
            service_id=service_in_db.id,
            origin="frontend",
            user="asdf",
            started=started,
            finished=None,
        )
        await uow.deployments.add(deployment)
        await uow.commit()
        step = model.Step(
            name="finished step",
            deployment_id=deployment.id,
            state="success",
            started=started,
            finished=started,
            message="ok",
        )
        await uow.steps.add(step)
        await uow.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_deployments"),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
        )

    assert response.status_code == 200
    deployments = response.json()
    reconciled = next(d for d in deployments if d["id"] == deployment.id)
    assert reconciled["finished"] is not None

    async with uow:
        updated = await uow.deployments.get(deployment.id)
    assert updated.finished is not None


@pytest.mark.db("in_memory")
async def test_get_deployments_does_not_reconcile_running(app, uow, service_in_db, valid_access_token_in_db):
    started = datetime.now(timezone.utc) - timedelta(minutes=10)
    async with uow:
        deployment = model.Deployment(
            service_id=service_in_db.id,
            origin="frontend",
            user="asdf",
            started=started,
            finished=None,
        )
        await uow.deployments.add(deployment)
        await uow.commit()
        step = model.Step(
            name="running step",
            deployment_id=deployment.id,
            state="running",
            started=started,
            finished=None,
            message="",
        )
        await uow.steps.add(step)
        await uow.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_deployments"),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
        )

    assert response.status_code == 200
    deployments = response.json()
    running = next(d for d in deployments if d["id"] == deployment.id)
    assert running["finished"] is None

    async with uow:
        updated = await uow.deployments.get(deployment.id)
    assert updated.finished is None


# test get_deployment_details endpoint


async def test_get_deployment_details_no_such_deployment(app, valid_service_token_in_db):
    headers = {"authorization": f"Bearer {valid_service_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(app.url_path_for("get_deployment_details", deployment_id=666), headers=headers)

    assert response.status_code == 404
    assert response.json() == {"detail": "Deployment not found"}


async def test_get_deployment_details_outside_postgres_integer_range(app, valid_service_token_in_db) -> None:
    headers = {"authorization": f"Bearer {valid_service_token_in_db}"}
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        response = await client.get(app.url_path_for("get_deployment_details", deployment_id=2**31), headers=headers)

    assert response.status_code == 404
    assert response.json() == {"detail": "Deployment not found"}


async def test_get_deployment_details_wrong_service(app, uow, valid_service_token_in_db):
    service = model.Service(name="another service")
    async with uow:
        await uow.services.add(service)
        await uow.commit()
        assert isinstance(service.id, int)
        deployment = model.Deployment(service_id=service.id, origin="frontend", user="asdf")
        await uow.deployments.add(deployment)
        await uow.commit()

    headers = {"authorization": f"Bearer {valid_service_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_deployment_details", deployment_id=deployment.id), headers=headers
        )

    # same response as for an unknown id, so foreign ids are not revealed
    assert response.status_code == 404
    assert response.json() == {"detail": "Deployment not found"}


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
async def test_get_deployment_details_foreign_orphan_stays_opaque_on_logging_failure(
    app, bus, uow, valid_service_token_in_db, monkeypatch, caplog
):
    """A faulting log sink must not reveal or reconcile another service's deployment."""
    started = datetime.now(timezone.utc) - timedelta(minutes=10)
    service = model.Service(name="another service")
    async with uow:
        await uow.services.add(service)
        await uow.commit()
        assert isinstance(service.id, int)
        deployment = model.Deployment(
            service_id=service.id, origin="frontend", user="asdf", started=started, finished=None
        )
        await uow.deployments.add(deployment)
        await uow.commit()
        step = model.Step(
            name="finished step",
            deployment_id=deployment.id,
            state="success",
            started=started,
            finished=started,
            message="ok",
        )
        await uow.steps.add(step)
        await uow.commit()
    deployment_id = deployment.id

    reconcile = AsyncMock()
    monkeypatch.setitem(bus.command_handlers, commands.FinishOrphanedDeployment, reconcile)
    handler = logging.Handler()
    handler.emit = Mock(side_effect=OSError("synthetic diagnostic outage"))
    monkeypatch.setattr(deployments.logger, "handlers", [handler])
    caplog.set_level(logging.INFO, logger=deployments.logger.name)

    headers = {"authorization": f"Bearer {valid_service_token_in_db}"}
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_deployment_details", deployment_id=deployment_id), headers=headers
        )

        missing = await client.get(
            app.url_path_for("get_deployment_details", deployment_id=deployment_id + 1), headers=headers
        )

    assert missing.status_code == 404
    assert response.status_code == missing.status_code
    assert response.json() == missing.json() == {"detail": "Deployment not found"}
    handler.emit.assert_called_once()
    reconcile.assert_not_called()
    async with uow:
        unchanged = await uow.deployments.get(deployment_id)
    assert unchanged.finished is None


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
async def test_get_deployment_details_happy(app, uow, service_in_db, valid_service_token_in_db, monkeypatch):
    async with uow:
        deployment = model.Deployment(service_id=service_in_db.id, origin="frontend", user="asdf")
        await uow.deployments.add(deployment)
        await uow.commit()
        step = model.Step(name="step of deployment", deployment_id=deployment.id, state="running", message="")
        await uow.steps.add(step)
        await uow.commit()

    step_repository = type(uow.steps)
    get_steps = step_repository.get_steps_by_deployment
    step_reads = []

    async def count_step_reads(self, deployment_id):
        step_reads.append(deployment_id)
        return await get_steps(self, deployment_id)

    monkeypatch.setattr(step_repository, "get_steps_by_deployment", count_step_reads)
    headers = {"authorization": f"Bearer {valid_service_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_deployment_details", deployment_id=deployment.id), headers=headers
        )

    assert response.status_code == 200
    data = response.json()
    assert [row["id"] for row in data["steps"]] == [step.id]
    assert data["finished"] is None
    assert step_reads == [deployment.id]


@pytest.mark.db("in_memory")
async def test_get_deployment_details_reconciles_orphaned_unfinished(
    app, uow, service_in_db, valid_service_token_in_db, monkeypatch
):
    started = datetime.now(timezone.utc) - timedelta(minutes=10)
    async with uow:
        deployment = model.Deployment(
            service_id=service_in_db.id,
            origin="frontend",
            user="asdf",
            started=started,
            finished=None,
        )
        await uow.deployments.add(deployment)
        await uow.commit()
        step = model.Step(
            name="finished step",
            deployment_id=deployment.id,
            state="success",
            started=started,
            finished=started,
            message="ok",
        )
        await uow.steps.add(step)
        await uow.commit()

    get_for_update = uow.deployments.get_for_update
    get_steps = uow.steps.get_steps_by_deployment
    locked_reads = []
    failure_step_seen_after_lock = []

    async def record_locked_read(deployment_id):
        locked_reads.append(deployment_id)
        return await get_for_update(deployment_id)

    async def record_step_read(deployment_id):
        steps = await get_steps(deployment_id)
        if locked_reads:
            failure_step_seen_after_lock.append(any(step.name == model.ORPHANED_STEP_NAME for step in steps))
        return steps

    monkeypatch.setattr(uow.deployments, "get_for_update", record_locked_read)
    monkeypatch.setattr(uow.steps, "get_steps_by_deployment", record_step_read)
    headers = {"authorization": f"Bearer {valid_service_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_deployment_details", deployment_id=deployment.id), headers=headers
        )

    assert response.status_code == 200
    data = response.json()
    assert data["finished"] is not None
    assert_finished_as_orphaned([model.Step(**step) for step in data["steps"]])
    assert locked_reads == [deployment.id]
    assert failure_step_seen_after_lock == [False, True]

    async with uow:
        updated = await uow.deployments.get(deployment.id)
    assert updated.finished is not None


@pytest.mark.db("in_memory")
async def test_get_deployment_details_does_not_reconcile_brand_new_without_steps(
    app, uow, service_in_db, valid_service_token_in_db
):
    started = datetime.now(timezone.utc)
    async with uow:
        deployment = model.Deployment(
            service_id=service_in_db.id,
            origin="frontend",
            user="asdf",
            started=started,
            finished=None,
        )
        await uow.deployments.add(deployment)
        await uow.commit()

    headers = {"authorization": f"Bearer {valid_service_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_deployment_details", deployment_id=deployment.id), headers=headers
        )

    assert response.status_code == 200
    assert response.json()["finished"] is None


@pytest.mark.db("in_memory")
async def test_get_deployments_does_not_reconcile_brand_new_without_steps(
    app, uow, service_in_db, valid_access_token_in_db
):
    started = datetime.now(timezone.utc)
    async with uow:
        deployment = model.Deployment(
            service_id=service_in_db.id,
            origin="frontend",
            user="asdf",
            started=started,
            finished=None,
        )
        await uow.deployments.add(deployment)
        await uow.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_deployments"),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
        )

    assert response.status_code == 200
    deployments = response.json()
    fresh = next(d for d in deployments if d["id"] == deployment.id)
    assert fresh["finished"] is None


@pytest.mark.db("in_memory")
async def test_get_deployments_reconciles_old_without_steps(app, uow, service_in_db, valid_access_token_in_db):
    started = datetime.now(timezone.utc) - timedelta(minutes=10)
    async with uow:
        deployment = model.Deployment(
            service_id=service_in_db.id,
            origin="frontend",
            user="asdf",
            started=started,
            finished=None,
        )
        await uow.deployments.add(deployment)
        await uow.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_deployments"),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
        )

    assert response.status_code == 200
    deployments = response.json()
    reconciled = next(d for d in deployments if d["id"] == deployment.id)
    assert reconciled["finished"] is not None


# test finish_deployment endpoint


async def test_finish_deployment_invalid_access_token(app, valid_service_token_in_db):
    headers = {"authorization": f"Bearer {valid_service_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        finish_deployment = app.url_path_for("finish_deployment")
        response = await client.put(finish_deployment, headers=headers)

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}


async def test_finish_deployment_happy(app, valid_deploy_token_in_db):
    headers = {"authorization": f"Bearer {valid_deploy_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        finish_deployment = app.url_path_for("finish_deployment")
        response = await client.put(finish_deployment, headers=headers)

    assert response.status_code == 200
    detail = response.json()["detail"]
    assert "finished" in detail


# test start_deployment endpoint


async def test_deploy_no_access_token(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        start_deployment = app.url_path_for("start_deployment")
        response = await client.post(start_deployment)

    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}


@pytest.fixture
def invalid_service_token(service):
    return create_access_token(
        {"type": "service", "user": "foobar", "origin": "GitHub", "service": service.name}, timedelta(minutes=-5)
    )


async def test_deploy_invalid_access_token(app, invalid_service_token):
    headers = {"authorization": f"Bearer {invalid_service_token}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        start_deployment = app.url_path_for("start_deployment")
        response = await client.post(start_deployment, headers=headers)

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}


@pytest_asyncio.fixture(loop_scope="function")
async def valid_service_token(bus, service, user_in_db):
    """Valid service token, but service is not in database."""
    token, _ = await issue_service_token(
        service=service.name, origin="GitHub", user=user_in_db.name, expires_delta=timedelta(minutes=5), uow=bus.uow
    )
    return token


async def test_deploy_service_not_found(app, valid_service_token):
    headers = {"authorization": f"Bearer {valid_service_token}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        start_deployment = app.url_path_for("start_deployment")
        response = await client.post(start_deployment, headers=headers)

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}


@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_service_with_context(popen, app, valid_service_token_in_db):
    my_context = {"env": {"foobar": "barfoo"}}
    headers = {"authorization": f"Bearer {valid_service_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        start_deployment = app.url_path_for("start_deployment")
        response = await client.post(start_deployment, headers=headers, json=my_context)

    # assert subprocess.Popen was called correctly
    assert popen.call_args.args[0][-1] == "deploy.tasks"
    # Context is now passed via secure config file, not environment
    # Check that DEPLOY_CONFIG_FILE is in environment instead of CONTEXT
    assert "DEPLOY_CONFIG_FILE" in popen.call_args.kwargs["env"]
    assert "CONTEXT" not in popen.call_args.kwargs["env"]  # Should not be in env for security

    # assert response is correct
    assert response.status_code == 200
    deployment_from_api = response.json()
    assert "id" in deployment_from_api
    assert deployment_from_api["context"] == my_context


@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_rejects_oversized_context(popen, app, uow, publisher, valid_service_token_in_db, monkeypatch):
    monkeypatch.setattr(settings, "deployment_context_max_bytes", 1024)
    too_large = {"env": {"blob": "x" * 1024}}
    headers = {"authorization": f"Bearer {valid_service_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(app.url_path_for("start_deployment"), headers=headers, json=too_large)

    assert response.status_code == 413
    detail = response.json()["detail"]
    assert "Deployment context is too large" in detail
    assert "at most 1024" in detail
    # nothing was started, stored or broadcast
    assert not popen.called
    assert publisher.events == []
    async with uow:
        assert await uow.deployments.list() == []


@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_context_limit_counts_encoded_bytes(popen, app, valid_service_token_in_db, monkeypatch):
    """The limit is on the UTF-8 encoded JSON, not on the number of characters."""
    context = {"env": {"k": "x" * 100}}
    encoded_size = len('{"env":{"k":"' + "x" * 100 + '"}}')
    headers = {"authorization": f"Bearer {valid_service_token_in_db}"}
    start_deployment = app.url_path_for("start_deployment")

    monkeypatch.setattr(settings, "deployment_context_max_bytes", encoded_size)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        at_limit = await client.post(start_deployment, headers=headers, json=context)
        # same number of characters, but more bytes
        multibyte = await client.post(start_deployment, headers=headers, json={"env": {"k": "\u00e4" * 100}})

    assert at_limit.status_code == 200
    assert multibyte.status_code == 413


@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_service_happy(popen, app, uow, publisher, valid_service_token_in_db, service_in_db):
    headers = {"authorization": f"Bearer {valid_service_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        start_deployment = app.url_path_for("start_deployment")
        response = await client.post(start_deployment, headers=headers)

    print("response.content: ", response.content)
    assert response.status_code == 200
    deployment_from_api = response.json()
    assert "id" in deployment_from_api

    # make sure added deployment was dispatched to event handlers
    channel, deployment_started = publisher.events[0]
    assert channel == "broadcast"
    assert isinstance(deployment_started, events.DeploymentStarted)
    assert deployment_started.service_id == service_in_db.id

    # make sure deployment was added to service in database
    async with uow:
        deployment = await uow.deployments.get(deployment_from_api["id"])
    assert deployment.service_id == service_in_db.id


# single-flight: only one running deployment per service


async def add_unfinished_deployment(uow, service_id, started, step_states=(), step_finished=None):
    async with uow:
        deployment = model.Deployment(
            service_id=service_id,
            origin="frontend",
            user="asdf",
            started=started,
            finished=None,
        )
        await uow.deployments.add(deployment)
        await uow.commit()
        for idx, state in enumerate(step_states):
            await uow.steps.add(
                model.Step(
                    name=f"step {idx}",
                    deployment_id=deployment.id,
                    state=state,
                    started=started,
                    finished=step_finished,
                )
            )
        await uow.commit()
    return deployment


async def post_start_deployment(app, service_token):
    headers = {"authorization": f"Bearer {service_token}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.post(app.url_path_for("start_deployment"), headers=headers)


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_second_start_while_running_is_rejected(popen, app, uow, valid_service_token_in_db):
    first = await post_start_deployment(app, valid_service_token_in_db)
    assert first.status_code == 200
    first_id = first.json()["id"]

    second = await post_start_deployment(app, valid_service_token_in_db)

    assert second.status_code == 409
    detail = second.json()["detail"]
    assert detail["deployment_id"] == first_id
    assert str(first_id) in detail["message"]
    assert popen.call_count == 1
    async with uow:
        deployments = await uow.deployments.list()
    assert [d.id for d in deployments] == [first_id]


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_start_after_finish_is_allowed(popen, app, bus, valid_service_token_in_db):
    first = await post_start_deployment(app, valid_service_token_in_db)
    assert first.status_code == 200
    await bus.handle(commands.FinishDeployment(deployment_id=first.json()["id"]))

    second = await post_start_deployment(app, valid_service_token_in_db)

    assert second.status_code == 200
    assert second.json()["id"] != first.json()["id"]
    assert popen.call_count == 2


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
@pytest.mark.parametrize("broken_logging", [False, True])
@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_launch_failure_finishes_deployment_as_failed(
    popen, app, uow, valid_service_token_in_db, monkeypatch, broken_logging
):
    popen.side_effect = OSError("cannot fork /secret/path")

    if broken_logging:
        handler = logging.Handler(level=logging.ERROR)
        emit = Mock(side_effect=RuntimeError("logging sink unavailable"))
        monkeypatch.setattr(handler, "emit", emit)
        monkeypatch.setattr(handlers.logger, "handlers", [handler])

    failed = await post_start_deployment(app, valid_service_token_in_db)

    if broken_logging:
        emit.assert_called_once()

    assert failed.status_code == 500
    detail = failed.json()["detail"]
    async with uow:
        [deployment] = await uow.deployments.list()
        steps = await uow.steps.get_steps_by_deployment(deployment.id)
    assert detail == {
        "message": f"Deploy task of deployment {deployment.id} could not be started",
        "deployment_id": deployment.id,
    }
    assert deployment.finished is not None
    # the planned steps are gone, the failure step tells why without leaking details
    [step] = steps
    assert (step.name, step.state) == (model.LAUNCH_FAILED_STEP_NAME, "failure")
    assert "OSError" in step.message
    assert "secret" not in step.message

    # the failed deployment does not block the service
    popen.side_effect = None
    second = await post_start_deployment(app, valid_service_token_in_db)
    assert second.status_code == 200
    assert second.json()["id"] != deployment.id


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_start_reconciles_orphaned_deployment(popen, app, uow, service_in_db, valid_service_token_in_db):
    started = datetime.now(timezone.utc) - timedelta(minutes=10)
    orphan = await add_unfinished_deployment(uow, service_in_db.id, started, step_states=("success",))

    response = await post_start_deployment(app, valid_service_token_in_db)

    assert response.status_code == 200
    assert response.json()["id"] != orphan.id
    async with uow:
        reconciled = await uow.deployments.get(orphan.id)
        steps = await uow.steps.get_steps_by_deployment(orphan.id)
    assert reconciled.finished is not None
    assert_finished_as_orphaned(steps)


@pytest.mark.db("in_memory")
@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_start_commits_orphan_and_launches_once_when_warning_fails(
    popen, app, uow, publisher, service_in_db, valid_service_token_in_db, monkeypatch
):
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    orphan = await add_unfinished_deployment(uow, service_in_db.id, old, step_states=("success",))
    warning = Mock(side_effect=RuntimeError("synthetic warning failure"))
    commit = AsyncMock(wraps=uow.commit)
    monkeypatch.setattr(handlers.logger, "warning", warning)
    monkeypatch.setattr(uow, "commit", commit)

    response = await post_start_deployment(app, valid_service_token_in_db)
    retry = await post_start_deployment(app, valid_service_token_in_db)

    assert response.status_code == 200
    started_id = response.json()["id"]
    assert retry.status_code == 409
    assert retry.json()["detail"]["deployment_id"] == started_id
    warning.assert_called_once()
    commit.assert_awaited_once()
    popen.assert_called_once()
    async with uow:
        assert {d.id for d in await uow.deployments.list()} == {orphan.id, started_id}
        assert (await uow.deployments.get(orphan.id)).finished is not None
        steps = await uow.steps.get_steps_by_deployment(orphan.id)
    assert_finished_as_orphaned(steps)
    assert sum(step.name == model.ORPHANED_STEP_NAME for step in steps) == 1
    assert [event.id for _, event in publisher.events if isinstance(event, events.DeploymentFinished)] == [orphan.id]


@pytest.mark.db("in_memory")
@pytest.mark.parametrize("with_active", [False, True], ids=["only-orphans", "later-active"])
@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_start_refuses_orphan_backlog_before_full_reloads(
    popen, app, uow, publisher, service_in_db, valid_service_token_in_db, monkeypatch, with_active
):
    now = datetime.now(timezone.utc)
    old = now - views.ORPHAN_RECONCILE_DELAY - timedelta(seconds=1)
    ids = []
    for _ in range(max(views.DEPLOYMENT_ACTIVITY_BATCH_SIZE, views.ORPHAN_RECONCILE_BATCH_SIZE) + 1):
        orphan = await add_unfinished_deployment(uow, service_in_db.id, old, step_states=("success",))
        ids.append(orphan.id)
    if with_active:
        active = await add_unfinished_deployment(uow, service_in_db.id, now)
        ids.append(active.id)
    reload = AsyncMock(wraps=uow.deployments.get_for_update)
    commit = AsyncMock(wraps=uow.commit)
    monkeypatch.setattr(uow.deployments, "get_for_update", reload)
    monkeypatch.setattr(uow, "commit", commit)

    response = await post_start_deployment(app, valid_service_token_in_db)

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "orphan_backlog"
    assert "GET /deployments/" in response.json()["detail"]["message"]
    reload.assert_not_awaited()
    commit.assert_not_awaited()
    popen.assert_not_called()
    assert not publisher.events
    async with uow:
        remaining = await uow.deployments.list()
        assert {deployment.id for deployment in remaining} == set(ids)
        assert all(deployment.finished is None for deployment in remaining)
        assert all(step.state == "success" for step in await uow.steps.list())


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_rejected_while_deployment_has_running_steps(
    popen, app, uow, service_in_db, valid_service_token_in_db
):
    started = datetime.now(timezone.utc) - timedelta(minutes=10)
    running = await add_unfinished_deployment(uow, service_in_db.id, started, step_states=("success", "running"))

    response = await post_start_deployment(app, valid_service_token_in_db)

    assert response.status_code == 409
    assert response.json()["detail"]["deployment_id"] == running.id
    popen.assert_not_called()
    async with uow:
        still_running = await uow.deployments.get(running.id)
    assert still_running.finished is None


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_rejected_while_brand_new_deployment_has_no_steps_yet(
    popen, app, uow, service_in_db, valid_service_token_in_db
):
    """A just-created deployment (steps not yet written) must block, not count as orphaned."""
    fresh = await add_unfinished_deployment(uow, service_in_db.id, datetime.now(timezone.utc))

    response = await post_start_deployment(app, valid_service_token_in_db)

    assert response.status_code == 409
    assert response.json()["detail"]["deployment_id"] == fresh.id
    popen.assert_not_called()


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_not_blocked_by_deployment_whose_deploy_task_has_ended(
    popen, app, uow, service_in_db, valid_service_token_in_db
):
    """
    A deploy task killed with its open steps never finishes the deployment. It must not wedge the
    service longer than a live task could have needed, although its token is still valid.
    """
    age = settings.deployment_max_age + timedelta(minutes=1)
    assert age < timedelta(minutes=settings.deployment_access_token_expire_minutes)
    started = datetime.now(timezone.utc) - age
    stale = await add_unfinished_deployment(uow, service_in_db.id, started, step_states=("running", "pending"))

    response = await post_start_deployment(app, valid_service_token_in_db)

    assert response.status_code == 200
    assert response.json()["id"] != stale.id
    async with uow:
        untouched = await uow.deployments.get(stale.id)
    assert untouched.finished is None


@pytest.mark.db("in_memory")
@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_start_leaves_expired_orphan_with_new_open_step_untouched(
    popen, app, uow, service_in_db, valid_service_token_in_db, monkeypatch
):
    now = datetime.now(timezone.utc)
    started = now - views.STALE_DEPLOYMENT_AGE - views.ORPHAN_RECONCILE_DELAY
    orphan = await add_unfinished_deployment(uow, service_in_db.id, started)
    late_step = model.Step(name="late report", deployment_id=orphan.id, state="running", started=now)
    get_for_update = uow.deployments.get_for_update

    async def report_before_lock(deployment_id: int) -> model.Deployment:
        assert deployment_id == orphan.id
        await uow.steps.add(late_step)
        return await get_for_update(deployment_id)

    monkeypatch.setattr(uow.deployments, "get_for_update", report_before_lock)

    response = await post_start_deployment(app, valid_service_token_in_db)

    assert response.status_code == 200
    assert response.json()["id"] != orphan.id
    popen.assert_called_once()
    async with uow:
        untouched = await uow.deployments.get(orphan.id)
        [step] = await uow.steps.get_steps_by_deployment(orphan.id)
    assert untouched.finished is None
    assert (step.id, step.name, step.state) == (late_step.id, "late report", "running")


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_running_deployment_of_other_service_does_not_block(
    popen, app, uow, service_in_db, valid_service_token_in_db
):
    other = model.Service(name="other-service", data={})
    async with uow:
        await uow.services.add(other)
        await uow.commit()
    await add_unfinished_deployment(uow, other.id, datetime.now(timezone.utc), step_states=("running",))

    response = await post_start_deployment(app, valid_service_token_in_db)

    assert response.status_code == 200


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_rejected_start_leaves_orphan_untouched(
    popen, app, uow, publisher, service_in_db, valid_service_token_in_db
):
    """A refused start must not mutate state, not even reconciling orphans of the same service."""
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    orphan = await add_unfinished_deployment(uow, service_in_db.id, old, step_states=("success",))
    active = await add_unfinished_deployment(uow, service_in_db.id, datetime.now(timezone.utc))

    response = await post_start_deployment(app, valid_service_token_in_db)

    assert response.status_code == 409
    assert response.json()["detail"]["deployment_id"] == active.id
    popen.assert_not_called()
    assert not any(isinstance(event, events.DeploymentFinished) for _, event in publisher.events)
    async with uow:
        untouched = await uow.deployments.get(orphan.id)
    assert untouched.finished is None


def assert_finished_as_orphaned(steps, reported=("success",)):
    """An orphaned deployment keeps its reported steps and gets a failure step with the reason."""
    by_name = {step.name: step for step in steps}
    marker = by_name.pop(model.ORPHANED_STEP_NAME)
    assert marker.state == "failure"
    assert marker.message == model.ORPHANED_STEP_MESSAGE
    assert sorted(step.state for step in by_name.values()) == sorted(reported)


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
async def test_get_deployments_finishes_orphan_as_failed(app, uow, publisher, service_in_db, valid_access_token_in_db):
    """Every reported step succeeded, but the deploy task never finished: this must not look successful."""
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    orphan = await add_unfinished_deployment(uow, service_in_db.id, old, step_states=("success",), step_finished=old)

    headers = {"authorization": f"Bearer {valid_access_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(app.url_path_for("get_deployments"), headers=headers)

    assert response.status_code == 200
    assert next(d for d in response.json() if d["id"] == orphan.id)["finished"] is not None
    async with uow:
        steps = await uow.steps.get_steps_by_deployment(orphan.id)
    assert_finished_as_orphaned(steps)
    published = [event for _, event in publisher.events]
    assert any(isinstance(event, events.DeploymentFinished) and event.id == orphan.id for event in published)
    assert any(
        isinstance(event, events.StepProcessed) and event.name == model.ORPHANED_STEP_NAME and event.state == "failure"
        for event in published
    )


@pytest.mark.db("in_memory")
async def test_history_settles_orphan_once_when_warning_fails(
    app, uow, publisher, service_in_db, valid_access_token_in_db, monkeypatch
):
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    orphan = await add_unfinished_deployment(uow, service_in_db.id, old, step_states=("success",), step_finished=old)
    warn = Mock(side_effect=RuntimeError("warning sink unavailable"))
    monkeypatch.setattr(handlers.logger, "warning", warn)

    headers = {"authorization": f"Bearer {valid_access_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        history_url = app.url_path_for("get_deployments")
        response = await client.get(history_url, headers=headers)
        again = await client.get(history_url, headers=headers)

    assert response.status_code == again.status_code == 200
    assert next(d for d in response.json() if d["id"] == orphan.id)["finished"] is not None
    assert again.json() == response.json()
    warn.assert_called_once()
    async with uow:
        steps = await uow.steps.get_steps_by_deployment(orphan.id)
    assert sum(step.name == model.ORPHANED_STEP_NAME for step in steps) == 1
    assert_finished_as_orphaned(steps)
    assert (
        sum(isinstance(event, events.DeploymentFinished) and event.id == orphan.id for _, event in publisher.events)
        == 1
    )


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
async def test_get_deployment_details_shows_orphan_failure(app, uow, service_in_db, valid_service_token_in_db):
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    orphan = await add_unfinished_deployment(
        uow, service_in_db.id, old, step_states=("success", "failure"), step_finished=old
    )

    headers = {"authorization": f"Bearer {valid_service_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_deployment_details", deployment_id=orphan.id), headers=headers
        )
        again = await client.get(app.url_path_for("get_deployment_details", deployment_id=orphan.id), headers=headers)

    assert response.status_code == 200
    data = response.json()
    assert data["finished"] is not None
    assert_finished_as_orphaned([model.Step(**step) for step in data["steps"]], reported=("success", "failure"))
    # reconciling is not repeated, there is exactly one marker step
    assert again.json() == data


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
async def test_get_deployments_does_not_finish_deployment_with_recent_step(
    app, uow, service_in_db, valid_access_token_in_db
):
    """Started long ago, but the last step was reported just now: the deploy task may still be finishing."""
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    recent = await add_unfinished_deployment(
        uow, service_in_db.id, old, step_states=("success",), step_finished=datetime.now(timezone.utc)
    )

    headers = {"authorization": f"Bearer {valid_access_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(app.url_path_for("get_deployments"), headers=headers)

    assert response.status_code == 200
    async with uow:
        untouched = await uow.deployments.get(recent.id)
        steps = await uow.steps.get_steps_by_deployment(recent.id)
    assert untouched.finished is None
    assert [step.name for step in steps] == ["step 0"]


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
@patch("deploy.tasks.subprocess.Popen")
async def test_deploy_rejected_while_last_step_was_reported_recently(
    popen, app, uow, service_in_db, valid_service_token_in_db
):
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    recent = await add_unfinished_deployment(
        uow, service_in_db.id, old, step_states=("success",), step_finished=datetime.now(timezone.utc)
    )

    response = await post_start_deployment(app, valid_service_token_in_db)

    assert response.status_code == 409
    assert response.json()["detail"]["deployment_id"] == recent.id
    popen.assert_not_called()


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
async def test_finish_after_orphan_cleanup_keeps_failure(app, uow, service_in_db, valid_access_token_in_db):
    """A late finish from the deploy task does not turn an orphaned deployment into a success."""
    old = datetime.now(timezone.utc) - timedelta(minutes=10)
    orphan = await add_unfinished_deployment(uow, service_in_db.id, old, step_states=("success",), step_finished=old)

    headers = {"authorization": f"Bearer {valid_access_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.get(app.url_path_for("get_deployments"), headers=headers)
        deployment_token = create_access_token({"type": "deployment", "deployment": orphan.id}, timedelta(minutes=5))
        response = await client.put(
            app.url_path_for("finish_deployment"), headers={"authorization": f"Bearer {deployment_token}"}
        )

    assert response.status_code == 200
    async with uow:
        steps = await uow.steps.get_steps_by_deployment(orphan.id)
    assert_finished_as_orphaned(steps)


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
async def test_supervisor_start_failure_records_one_failed_launch(
    app, uow, valid_service_token_in_db, monkeypatch, tmp_path
):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from deploy import tasks

    child = Mock(pid=73001)
    monkeypatch.setattr(tasks.subprocess, "Popen", Mock(return_value=child))
    monkeypatch.setattr(tasks.os, "killpg", Mock(side_effect=ProcessLookupError))
    supervisor = Mock()
    supervisor.start.side_effect = RuntimeError("supervisor unavailable")
    monkeypatch.setattr(tasks, "threading", SimpleNamespace(Thread=Mock(return_value=supervisor)))
    failed = await post_start_deployment(app, valid_service_token_in_db)
    assert failed.status_code == 500
    async with uow:
        [deployment] = await uow.deployments.list()
        [step] = await uow.steps.get_steps_by_deployment(deployment.id)
    assert deployment.finished is not None
    assert (step.name, step.state) == (model.LAUNCH_FAILED_STEP_NAME, "failure")
    child.wait.assert_called_once()
    assert not list(tmp_path.glob("deploy_*.json"))


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
async def test_oversized_serialized_config_records_failed_launch(
    app, uow, valid_service_token_in_db, monkeypatch, tmp_path
):
    from unittest.mock import Mock

    from deploy import tasks
    from deploy.secure_config import CONFIG_MAX_BYTES

    monkeypatch.setattr(settings, "deployment_context_max_bytes", CONFIG_MAX_BYTES * 2)
    spawn = Mock()
    monkeypatch.setattr(tasks.subprocess, "Popen", spawn)
    context = {"env": {"value": "\u2603" * (CONFIG_MAX_BYTES // 6)}}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            app.url_path_for("start_deployment"),
            json=context,
            headers={"authorization": f"Bearer {valid_service_token_in_db}"},
        )
    assert response.status_code == 500
    spawn.assert_not_called()
    async with uow:
        [deployment] = await uow.deployments.list()
        [step] = await uow.steps.get_steps_by_deployment(deployment.id)
    assert deployment.finished is not None
    assert (step.name, step.state) == (model.LAUNCH_FAILED_STEP_NAME, "failure")
    assert not list(tmp_path.glob("deploy_*.json"))
