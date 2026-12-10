from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import create_engine, null, text
from sqlalchemy.orm import Session

from deploy import views
from deploy.adapters import orm
from deploy.domain import commands, model
from deploy.service_layer import handlers
from deploy.service_layer.unit_of_work import SqlAlchemyUnitOfWork
from tests.historical_plan_cases import CASES, choose, results


@pytest.fixture
def sqlite_plan_uow():
    orm.start_mappers()
    engine = create_engine("sqlite://")
    try:
        orm.metadata_obj.create_all(engine)
        with Session(engine, expire_on_commit=False) as session:
            async_session = Mock(
                wraps=session,
                execute=AsyncMock(side_effect=session.execute),
                flush=AsyncMock(side_effect=session.flush),
                commit=AsyncMock(side_effect=session.commit),
                rollback=AsyncMock(side_effect=session.rollback),
            )
            uow = SqlAlchemyUnitOfWork(engine, None, owns_engine=False)
            uow.session = async_session
            yield uow
    finally:
        engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "in_memory"])
async def test_legacy_null_step_disqualifies_successful_plan(request, backend):
    uow = request.getfixturevalue("sqlite_plan_uow" if backend == "sqlite" else "in_memory_uow")
    now = datetime(2026, 1, 2, tzinfo=timezone.utc)

    async with uow:
        service = model.Service(name="sample")
        await uow.services.add(service)
        await uow.flush()
        older = model.Deployment(
            service_id=service.id, origin="test", user="test", started=now - timedelta(days=1), finished=now
        )
        newer = model.Deployment(service_id=service.id, origin="test", user="test", started=now, finished=now)
        await uow.deployments.add(older)
        await uow.deployments.add(newer)
        await uow.flush()
        await uow.steps.add(model.Step(name="older success", state="success", deployment_id=older.id))
        await uow.steps.add(model.Step(name="newer success", state="success", deployment_id=newer.id))
        # Bypass the SQL column default, as a legacy row can contain a real NULL.
        await uow.steps.add(
            model.Step(name="legacy step", state=null() if backend == "sqlite" else None, deployment_id=newer.id)
        )
        await uow.commit()

    async with uow:
        assert await uow.deployments.get_last_successful_deployment_id(service.id) == older.id


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "in_memory"])
async def test_reused_historical_plan_starts_first_persisted_step(request, backend, monkeypatch):
    uow = request.getfixturevalue("sqlite_plan_uow" if backend == "sqlite" else "in_memory_uow")
    now = datetime(2026, 1, 2, tzinfo=timezone.utc)
    async with uow:
        if backend == "sqlite":
            # Expose reliance on the database's incidental scan order.
            await uow.session.execute(text("PRAGMA reverse_unordered_selects = ON"))
        service = model.Service(name="sample")
        await uow.services.add(service)
        await uow.flush()
        historical = model.Deployment(service_id=service.id, origin="test", user="test", started=now, finished=now)
        await uow.deployments.add(historical)
        await uow.flush()
        # Insert out of ID order so neither backend can rely on insertion order.
        for step_id, name in ((11, "verify"), (10, "prepare")):
            await uow.steps.add(model.Step(id=step_id, name=name, state="success", deployment_id=historical.id))
        await uow.commit()

    launches = []
    monkeypatch.setattr(
        model.Deployment, "start_deployment_task", lambda deployment, _: launches.append(deployment.id)
    )
    await handlers.start_deployment(
        commands.StartDeployment(service_id=service.id, origin="test", user="test", context={}), uow
    )

    [launched_id] = launches
    first_page = await views.get_step_page(launched_id, uow, limit=1)
    second_page = await views.get_step_page(launched_id, uow, limit=1, before_id=first_page[0].id)
    assert [(step.name, step.state) for step in second_page + first_page] == [
        ("prepare", "running"),
        ("verify", "pending"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "in_memory"])
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
async def test_success_rule_case_table(request, backend, case):
    uow = request.getfixturevalue("sqlite_plan_uow" if backend == "sqlite" else "in_memory_uow")
    repository, domain = await choose(uow, case, sql=backend == "sqlite")
    assert repository == domain == case.expected


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "in_memory"])
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
async def test_history_result_case_table(request, backend, case):
    uow = request.getfixturevalue("sqlite_plan_uow" if backend == "sqlite" else "in_memory_uow")
    repository, domain = await results(uow, case, sql=backend == "sqlite")
    assert repository == domain


@pytest.mark.parametrize(
    ("finished", "states", "expected"),
    [
        (False, (), "running"),
        (False, ("success", "running"), "running"),
        (False, ("success", "failure"), "failed"),
        (True, ("success", "failure"), "failed"),
        (True, ("failure",), "failed"),  # an orphan is finished with a failure step
        (True, ("success", "success"), "succeeded"),
        (True, (), "incomplete"),
        (True, ("success", None), "incomplete"),
        (True, ("success", "pending"), "incomplete"),
    ],
)
def test_history_result_rule(finished, states, expected):
    now = datetime(2026, 1, 2, tzinfo=timezone.utc)
    deployment = model.Deployment(
        service_id=1, origin="test", user="test", started=now, finished=now if finished else None
    )
    steps = [model.Step(name=f"step {index}", state=state) for index, state in enumerate(states)]
    assert deployment.result_with(steps) == expected
