import json
import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from deploy.auth import create_access_token
from deploy.domain import commands, events, model
from deploy.entrypoints.helper_models import (
    MAX_STEP_MESSAGE_LENGTH,
    MAX_STEP_NAME_LENGTH,
    StepResult,
)
from deploy.entrypoints.routers import steps
from deploy.tasks import MAX_STEP_MESSAGE_SIZE

pytestmark = pytest.mark.asyncio

# test process_step_result endpoint


@pytest.fixture
def step():
    return model.Step(name="foo bar baz")


async def test_process_step_no_access_token(app, step):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(app.url_path_for("process_step_result"), json=step.model_dump())

    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}


@pytest.fixture
def invalid_deploy_token():
    return create_access_token({"type": "deployment", "deployment": 1}, timedelta(minutes=-5))


async def test_process_step_invalid_access_token(app, step, invalid_deploy_token):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            app.url_path_for("process_step_result"),
            json=step.model_dump(),
            headers={"authorization": f"Bearer {invalid_deploy_token}"},
        )

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}


@pytest.fixture
def valid_deploy_token(deployment):
    data = {"type": "deployment", "deployment": deployment.id}
    return create_access_token(data, timedelta(minutes=5))


async def test_process_step_deployment_not_found(app, step, valid_deploy_token):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            app.url_path_for("process_step_result"),
            json=step.model_dump(),
            headers={"authorization": f"Bearer {valid_deploy_token}"},
        )

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}


@pytest.fixture
def valid_deploy_token_in_db(deployment_in_db):
    data = {"type": "deployment", "deployment": deployment_in_db.id}
    return create_access_token(data, timedelta(minutes=5))


@pytest.fixture
def step_result(deployment_in_db):
    return StepResult(
        name="just a small step",
        deployment_id=deployment_in_db.id,
        state="success",
        started=datetime.now(timezone.utc) - timedelta(minutes=3),
        finished=datetime.now(timezone.utc) - timedelta(minutes=2),
        message="",
    )


@pytest.mark.parametrize("state", ["success", "failure"])
async def test_process_step_happy(state, app, uow, step_result, publisher, valid_deploy_token_in_db, deployment_in_db):
    step_result.state = state
    deployment_in_db.started = datetime.now(timezone.utc)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            app.url_path_for("process_step_result"),
            json=json.loads(step_result.model_dump_json()),
            headers={"authorization": f"Bearer {valid_deploy_token_in_db}"},
        )

    # make sure step was processed
    assert response.status_code == 200
    result = response.json()
    assert "processed" in result["detail"]

    # make sure processed step was dispatched to event handlers
    channel, step_processed = publisher.events[0]
    assert channel == "broadcast"
    assert isinstance(step_processed, events.StepProcessed)
    assert step_processed.name == step_result.name
    assert step_processed.state == state

    # make sure step was persisted
    async with uow:
        [step] = await uow.steps.list()
        assert step.name == step_result.name
        assert step.state == state


async def test_process_step_repeated_report(app, uow, step_result, publisher, valid_deploy_token_in_db):
    """A retried report (lost response) is accepted again without a second step or event."""
    payload = json.loads(step_result.model_dump_json())
    headers = {"authorization": f"Bearer {valid_deploy_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post(app.url_path_for("process_step_result"), json=payload, headers=headers)
        events_after_first_report = len(publisher.events)
        second = await client.post(app.url_path_for("process_step_result"), json=payload, headers=headers)
        conflicting = await client.post(
            app.url_path_for("process_step_result"), json=payload | {"state": "failure"}, headers=headers
        )

    assert (first.status_code, second.status_code) == (200, 200)
    assert second.json() == first.json()
    assert conflicting.status_code == 409
    assert conflicting.json() == {"detail": "Step was already reported with a different result"}
    assert len(publisher.events) == events_after_first_report
    async with uow:
        [step] = await uow.steps.list()
        assert (step.name, step.state) == (step_result.name, "success")


@pytest.mark.db("in_memory")
@pytest.mark.parametrize(
    "error_type, expected_status, detail",
    [
        (model.StepReportConflict, 409, "Step was already reported with a different result"),
        # refused by the domain model: permanent
        (ValueError, 400, "Something went wrong"),
        # unexpected, for example a lost database connection: the deploy task repeats the report
        (ConnectionError, 500, "Something went wrong"),
    ],
)
async def test_step_report_error_survives_logging_failure(
    app,
    bus,
    deployment_in_db,
    step_result,
    valid_deploy_token_in_db,
    monkeypatch,
    caplog,
    error_type,
    expected_status,
    detail,
):
    error = (
        model.StepReportConflict(deployment_id=deployment_in_db.id, name=step_result.name)
        if error_type is model.StepReportConflict
        else error_type("synthetic report rejection")
    )
    monkeypatch.setitem(bus.command_handlers, commands.ProcessStep, AsyncMock(side_effect=error))
    handler = logging.Handler()
    handler.emit = Mock(side_effect=OSError("synthetic diagnostic outage"))
    monkeypatch.setattr(steps.logger, "handlers", [handler])
    caplog.set_level(logging.WARNING, logger=steps.logger.name)

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            app.url_path_for("process_step_result"),
            json=json.loads(step_result.model_dump_json()),
            headers={"authorization": f"Bearer {valid_deploy_token_in_db}"},
        )

    assert response.status_code == expected_status, response.text
    handler.emit.assert_called_once()
    assert response.json() == {"detail": detail}


@pytest.mark.db("in_memory")
async def test_step_report_error_logs_only_bounded_category_and_deployment_id(
    app, bus, deployment_in_db, step_result, valid_deploy_token_in_db, monkeypatch, caplog
) -> None:
    marker = "synthetic settlement payload"
    error_type = type("SyntheticSettlementError" + "X" * 100, (ValueError,), {})
    monkeypatch.setitem(bus.command_handlers, commands.ProcessStep, AsyncMock(side_effect=error_type(marker)))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            app.url_path_for("process_step_result"),
            json=step_result.model_dump(mode="json"),
            headers={"authorization": f"Bearer {valid_deploy_token_in_db}"},
        )

    assert response.status_code == 400
    assert response.json() == {"detail": "Something went wrong"}
    assert marker not in caplog.text
    [record] = [record for record in caplog.records if record.name == steps.logger.name]
    assert record.exc_info is None
    assert record.getMessage() == (
        f"could not process step for deployment {deployment_in_db.id} category={error_type.__name__[:100]}"
    )


@pytest.mark.parametrize(
    "field, limit",
    [("message", MAX_STEP_MESSAGE_LENGTH), ("name", MAX_STEP_NAME_LENGTH)],
)
async def test_process_step_rejects_oversized_fields(
    field, limit, app, uow, step_result, publisher, valid_deploy_token_in_db
):
    payload = json.loads(step_result.model_dump_json()) | {field: "x" * (limit + 1)}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            app.url_path_for("process_step_result"),
            json=payload,
            headers={"authorization": f"Bearer {valid_deploy_token_in_db}"},
        )

    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["loc"] == ["body", field]
    assert error["type"] == "string_too_long"
    assert f"at most {limit} characters" in error["msg"]
    # nothing was stored or broadcast
    assert publisher.events == []
    async with uow:
        assert await uow.steps.list() == []


@pytest.mark.parametrize("field", ["message", "name"])
async def test_process_step_rejects_nul_characters(field, app, uow, step_result, valid_deploy_token_in_db):
    """PostgreSQL cannot store them, so repeating the report would not help."""
    payload = json.loads(step_result.model_dump_json()) | {field: "before\x00after"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            app.url_path_for("process_step_result"),
            json=payload,
            headers={"authorization": f"Bearer {valid_deploy_token_in_db}"},
        )

    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["loc"] == ["body", field]
    async with uow:
        assert await uow.steps.list() == []


async def test_process_step_accepts_message_at_the_limit(app, uow, step_result, valid_deploy_token_in_db):
    """The deploy task cuts messages to this length, they must still be accepted."""
    assert MAX_STEP_MESSAGE_LENGTH == MAX_STEP_MESSAGE_SIZE
    payload = json.loads(step_result.model_dump_json()) | {"message": "x" * MAX_STEP_MESSAGE_LENGTH}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            app.url_path_for("process_step_result"),
            json=payload,
            headers={"authorization": f"Bearer {valid_deploy_token_in_db}"},
        )

    assert response.status_code == 200
    async with uow:
        [step] = await uow.steps.list()
        assert len(step.message) == MAX_STEP_MESSAGE_LENGTH


@pytest.mark.parametrize("result", ["success", "failure"])
async def test_process_step_runner_sequence(result, app, uow, publisher, valid_deploy_token_in_db, deployment_in_db):
    """
    Replay what the deploy scripts emit: "running" when a step starts and its
    result when it ends, each line stamped with its own started timestamp by the
    deploy task. Every report is accepted and the planned steps follow.
    """
    planned = [
        model.Step(name="dump", deployment_id=deployment_in_db.id, state="running"),
        model.Step(name="upload", deployment_id=deployment_in_db.id, state="pending"),
        model.Step(name="cleanup", deployment_id=deployment_in_db.id, state="pending"),
    ]
    async with uow:
        for step in planned:
            await uow.steps.add(step)
        await uow.commit()

    async def planned_steps():
        steps = await uow.steps.get_steps_by_deployment(deployment_in_db.id)
        return sorted(steps, key=lambda step: step.id)

    t0 = datetime.now(timezone.utc) - timedelta(minutes=1)
    lines = [
        ("dump", "running", "dumping"),
        ("dump", "success", "dumped"),
        ("upload", "running", "uploading"),
        ("upload", result, "upload finished"),
    ]
    headers = {"authorization": f"Bearer {valid_deploy_token_in_db}"}
    responses, states_after, finished_after = [], [], []
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for position, (name, state, message) in enumerate(lines):
            started = t0 + timedelta(seconds=position)
            payload = {
                "name": name,
                "state": state,
                "message": message,
                "started": started.isoformat(),
                "finished": (started + timedelta(seconds=1)).isoformat(),
            }
            response = await client.post(app.url_path_for("process_step_result"), json=payload, headers=headers)
            responses.append((response.status_code, response.json()))
            async with uow:
                steps = await planned_steps()
                states_after.append([step.state for step in steps])
                finished_after.append([step.finished is not None for step in steps])

    assert responses == [(200, {"detail": "step processed"})] * len(lines)
    next_state = "running" if result == "success" else "pending"
    assert states_after == [
        ["running", "pending", "pending"],
        ["success", "running", "pending"],
        ["success", "running", "pending"],
        ["success", result, next_state],
    ]
    # a step has a finished timestamp exactly when it has a result
    assert finished_after == [[state in ("success", "failure") for state in states] for states in states_after]
    async with uow:
        steps = await planned_steps()
        assert [(step.name, step.message) for step in steps[:2]] == [("dump", "dumped"), ("upload", "upload finished")]
        assert len(steps) == len(planned)
    reported = [(event.name, event.state) for _, event in publisher.events if isinstance(event, events.StepProcessed)]
    for name, state, _ in lines:
        assert (name, state) in reported


@pytest.mark.db("in_memory")
@pytest.mark.parametrize("state", ["pending", "succes", "", "SUCCESS", "warning"])
async def test_process_step_rejects_unknown_state(
    state, app, uow, step_result, publisher, valid_deploy_token_in_db, deployment_in_db
):
    build = model.Step(name=step_result.name, deployment_id=deployment_in_db.id, state="running")
    next_step = model.Step(name="next", deployment_id=deployment_in_db.id, state="pending")
    async with uow:
        for step in [build, next_step]:
            await uow.steps.add(step)
        await uow.commit()
    before = [step.model_dump() for step in [build, next_step]]
    payload = json.loads(step_result.model_dump_json()) | {"state": state}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            app.url_path_for("process_step_result"),
            json=payload,
            headers={"authorization": f"Bearer {valid_deploy_token_in_db}"},
        )
    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["loc"] == ["body", "state"]
    assert error["type"] == "literal_error"
    assert publisher.events == []
    async with uow:
        assert [step.model_dump() for step in await uow.steps.list()] == before
        saved = await uow.deployments.get(deployment_in_db.id)
        assert saved.finished is None


# test get_steps_by_deployment endpoint


async def test_get_steps_by_deployment_no_access_token(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(app.url_path_for("get_steps_by_deployment"), params={"deployment_id": 1})

    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}


@pytest_asyncio.fixture(loop_scope="function")
async def step_in_db(uow, deployment_in_db):
    step = model.Step(name="foo bar baz", deployment_id=deployment_in_db.id)
    async with uow:
        await uow.steps.add(step)
        await uow.commit()
    return step


async def test_get_steps_by_deployment_happy(app, step_in_db, valid_access_token_in_db):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_steps_by_deployment"),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
            params={"deployment_id": step_in_db.deployment_id},
        )

    assert response.status_code == 200
    steps_by_deployment = response.json()
    assert steps_by_deployment[0]["id"] == step_in_db.id
    assert "deployment_id" in steps_by_deployment[0]


async def test_get_steps_by_deployment_unknown_deployment(app, valid_access_token_in_db):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            app.url_path_for("get_steps_by_deployment"),
            headers={"authorization": f"Bearer {valid_access_token_in_db}"},
            params={"deployment_id": 666},
        )

    assert response.status_code == 404
    assert response.json() == {"detail": "Deployment not found"}


@pytest.mark.db("in_memory")
@pytest.mark.parametrize("started", ["2026-01-01T12:00:00", "2999-01-01T12:00:00Z"])
async def test_report_time_refused_before_steps_or_events(app, uow, publisher, valid_deploy_token_in_db, started):
    payload = {
        "name": "synthetic",
        "state": "success",
        "started": started,
        "finished": "2026-01-01T12:00:00Z",
        "message": "",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/steps/", json=payload, headers={"Authorization": f"Bearer {valid_deploy_token_in_db}"}
        )
    assert response.status_code == 422
    assert publisher.events == []
    async with uow:
        assert await uow.steps.list() == []


@pytest.mark.db("in_memory")
async def test_offset_start_retry_keeps_utc_identity_and_server_finish(app, uow, publisher, valid_deploy_token_in_db):
    started = datetime.now(timezone(timedelta(hours=3))) - timedelta(minutes=1)
    payload = {
        "name": "synthetic",
        "state": "success",
        "started": started.isoformat(),
        "finished": (started + timedelta(days=1)).isoformat(),
        "message": "done",
    }
    headers = {"Authorization": f"Bearer {valid_deploy_token_in_db}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/steps/", json=payload, headers=headers)
        events_after_first = len(publisher.events)
        retry = await client.post(
            "/steps/", json=payload | {"started": started.astimezone(timezone.utc).isoformat()}, headers=headers
        )
    assert first.status_code == retry.status_code == 200
    assert len(publisher.events) == events_after_first
    async with uow:
        [saved] = await uow.steps.list()
        assert saved.started == started
        assert saved.started.tzinfo is timezone.utc
        assert started < saved.finished <= datetime.now(timezone.utc)


@pytest.mark.parametrize("database_type", ["in_memory", "database_url"])
async def test_step_pages_bound_rows_and_traverse_exactly(
    app, uow, deployment_in_db, valid_access_token_in_db, database_type
):
    from sqlalchemy import event

    statements = []
    if database_type == "database_url":
        event.listen(
            uow.session.sync_session.bind,
            "before_cursor_execute",
            lambda c, cur, sql, p, ctx, many: statements.append(sql),
        )
    async with uow:
        for index in range(1001):
            await uow.steps.add(
                model.Step(name=f"synthetic-{index}", deployment_id=deployment_in_db.id, message="\x01" * 4096)
            )
        await uow.commit()
    statements.clear()
    headers = {"authorization": f"Bearer {valid_access_token_in_db}"}
    seen, before_id = [], None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        while True:
            params = {"deployment_id": deployment_in_db.id, "limit": 25}
            if before_id is not None:
                params["before_id"] = before_id
            response = await client.get("/steps/", params=params, headers=headers)
            assert response.status_code == 200
            rows = response.json()
            assert len(rows) <= 25
            assert len(response.content) < 1024 * 1024
            ids = [row["id"] for row in rows]
            assert ids == sorted(ids, reverse=True)
            assert before_id is None or all(id < before_id for id in ids)
            seen.extend(ids)
            if len(rows) < 25:
                break
            before_id = ids[-1]
        for invalid in ({"limit": 26}, {"limit": 0}, {"before_id": 0}):
            response = await client.get(
                "/steps/", params={"deployment_id": deployment_in_db.id} | invalid, headers=headers
            )
            assert response.status_code == 422
    assert seen == list(range(1001, 0, -1))
    if database_type == "database_url":
        page_reads = [sql for sql in statements if "FROM deployment" in sql or "FROM step" in sql]
        assert len(page_reads) == len(seen) // 25 + 1
        assert all(
            "LEFT OUTER JOIN" in sql and "LIMIT" in sql and "ORDER BY step.id DESC" in sql for sql in page_reads
        )
