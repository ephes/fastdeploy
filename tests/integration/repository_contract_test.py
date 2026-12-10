from datetime import datetime, timedelta, timezone

import pytest

from deploy import views
from deploy.domain import model
from tests.historical_plan_cases import CASES, choose, results

pytestmark = pytest.mark.asyncio


async def assert_repository_contract_returns_plain_models(uow, user_in_db, service_in_db, deployment_in_db):
    started = datetime.now(timezone.utc) - timedelta(minutes=10)
    finished = started + timedelta(minutes=1)
    previous_deployment = model.Deployment(
        service_id=service_in_db.id,
        origin="github",
        user="fastdeploy",
        started=started,
        finished=finished,
        context={},
    )
    latest_deployment = model.Deployment(
        service_id=service_in_db.id,
        origin="github",
        user="fastdeploy",
        started=finished,
        finished=finished + timedelta(minutes=1),
        context={},
    )
    step = model.Step(name="repository step", deployment_id=deployment_in_db.id)
    deployed_service = model.DeployedService(deployment_id=deployment_in_db.id, config={"foo": "bar"})
    previous_step = model.Step(
        name="first successful step",
        state="success",
        started=started,
        finished=finished,
    )
    latest_step = model.Step(
        name="second successful step",
        state="success",
        started=finished,
        finished=finished + timedelta(minutes=1),
    )

    async with uow:
        await uow.deployments.add(previous_deployment)
        await uow.deployments.add(latest_deployment)
        await uow.commit()
        previous_step.deployment_id = previous_deployment.id
        latest_step.deployment_id = latest_deployment.id
        await uow.steps.add(step)
        await uow.steps.add(previous_step)
        await uow.steps.add(latest_step)
        await uow.deployed_services.add(deployed_service)
        await uow.commit()

    async with uow:
        service = await uow.services.get(service_in_db.id)
        service_by_name = await uow.services.get_by_name(service_in_db.name)
        services = await uow.services.list()
        user = await uow.users.get(user_in_db.name)
        users = await uow.users.list()
        deployment = await uow.deployments.get(deployment_in_db.id)
        deployments = await uow.deployments.get_by_service(service_in_db.id)
        all_deployments = await uow.deployments.list()
        loaded_step = await uow.steps.get(step.id)
        steps = await uow.steps.get_steps_by_deployment(deployment_in_db.id)
        all_steps = await uow.steps.list()
        deployed_services = await uow.deployed_services.list()
        last_successful_deployment_id = await uow.deployments.get_last_successful_deployment_id(service_in_db.id)

    assert isinstance(service, model.Service)
    assert isinstance(service_by_name, model.Service)
    assert all(isinstance(item, model.Service) for item in services)
    assert isinstance(user, model.User)
    assert all(isinstance(item, model.User) for item in users)
    assert isinstance(deployment, model.Deployment)
    assert all(isinstance(item, model.Deployment) for item in deployments)
    assert all(isinstance(item, model.Deployment) for item in all_deployments)
    assert isinstance(loaded_step, model.Step)
    assert all(isinstance(item, model.Step) for item in steps)
    assert all(isinstance(item, model.Step) for item in all_steps)
    assert all(isinstance(item, model.DeployedService) for item in deployed_services)
    assert last_successful_deployment_id == latest_deployment.id


async def test_sqlalchemy_repositories_return_plain_models(uow, user_in_db, service_in_db, deployment_in_db):
    await assert_repository_contract_returns_plain_models(uow, user_in_db, service_in_db, deployment_in_db)


@pytest.mark.db("in_memory")
async def test_in_memory_repositories_return_plain_models(uow, user_in_db, service_in_db, deployment_in_db):
    await assert_repository_contract_returns_plain_models(uow, user_in_db, service_in_db, deployment_in_db)


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
async def test_last_successful_deployment_requires_all_steps_successful(uow, service_in_db):
    now = datetime.now(timezone.utc)

    async def add(minutes_ago, step_states, finished=True):
        started = now - timedelta(minutes=minutes_ago)
        deployment = model.Deployment(
            service_id=service_in_db.id,
            origin="github",
            user="fastdeploy",
            started=started,
            finished=started if finished else None,
            context={},
        )
        async with uow:
            await uow.deployments.add(deployment)
            await uow.commit()
            for index, state in enumerate(step_states):
                await uow.steps.add(
                    model.Step(
                        name=f"step {index}",
                        state=state,
                        started=started,
                        finished=started,
                        deployment_id=deployment.id,
                    )
                )
            await uow.commit()
        return deployment

    async def last_successful_id():
        async with uow:
            return await uow.deployments.get_last_successful_deployment_id(service_in_db.id)

    assert await last_successful_id() is None
    await add(60, ["failure"])
    assert await last_successful_id() is None

    successful = await add(50, ["success", "success"])
    await add(40, ["success", "failure"])  # one failed step is enough
    await add(30, [])  # no steps at all
    await add(20, ["success"], finished=False)  # still running
    assert await last_successful_id() == successful.id


@pytest.mark.parametrize("database_type", ["database_url"])
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
async def test_success_rule_matches_domain_predicate(uow, database_type, case):
    """PostgreSQL agrees with the domain predicate (in-memory and SQLite: tests/unit/historical_plan_test.py)."""
    repository, domain = await choose(uow, case, sql=database_type == "database_url")
    assert repository == domain == case.expected


@pytest.mark.parametrize("database_type", ["database_url"])
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
async def test_history_result_matches_domain_rule(uow, database_type, case):
    """PostgreSQL step counts agree with the domain result (in-memory and SQLite: historical_plan_test.py)."""
    repository, domain = await results(uow, case, sql=True)
    assert repository == domain


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
@pytest.mark.parametrize("null_starts", [False, True], ids=["tied-start", "legacy-null-start"])
async def test_previous_plan_prefers_highest_deployment_id_on_start_ties(uow, service_in_db, null_starts):
    started = datetime(2026, 1, 2, tzinfo=timezone.utc)
    finished = started + timedelta(days=2)

    async def add(name, start, state="success"):
        deployment = model.Deployment(
            service_id=service_in_db.id, started=start, finished=finished, origin="test", user="test"
        )
        async with uow:
            await uow.deployments.add(deployment)
            await uow.flush()
            await uow.steps.add(model.Step(name=name, state=state, deployment_id=deployment.id))
            await uow.commit()

    tied_start = None if null_starts else started
    await add("lower ID", tied_start)
    await add("chosen plan", tied_start)
    if not null_starts:
        await add("higher ID without a start", None)
        await add("higher ID with an earlier start", started - timedelta(days=1))
    await add("newer failure", started + timedelta(days=1), state="failure")

    plan = await views.get_steps_to_do_from_service(service_in_db, uow)
    assert [step.name for step in plan] == ["chosen plan"]


@pytest.mark.parametrize("database_type", ["database_url", "in_memory"])
async def test_reconciliation_candidates_match_activity_and_limit(uow, service_in_db):
    now = datetime.now(timezone.utc)
    old = now - views.ORPHAN_RECONCILE_DELAY - timedelta(minutes=1)
    expected = []
    async with uow:
        for started, state, step_started, step_finished, finished in [
            (old, "success", old, old, None),
            (old, "failure", old, old, None),
            (old, None, None, None, None),
            (old, "pending", old, None, None),
            (old, "running", old, None, None),
            (now, None, None, None, None),
            (None, None, None, None, None),
            (old, "success", now, old, None),
            (old, "success", old, now, None),
            (old, "success", old, old, now),
        ]:
            deployment = model.Deployment(
                service_id=service_in_db.id, origin="test", user="test", started=started, finished=finished
            )
            await uow.deployments.add(deployment)
            await uow.flush()
            steps = []
            if state:
                step = model.Step(
                    deployment_id=deployment.id,
                    name="synthetic",
                    state=state,
                    started=step_started,
                    finished=step_finished,
                )
                await uow.steps.add(step)
                steps.append(step)
            if views.deployment_is_orphaned(deployment, steps, now):
                expected.append(deployment.id)
        await uow.commit()
    async with uow:
        assert (
            await uow.deployments.get_orphaned_ids(activity_before=now - views.ORPHAN_RECONCILE_DELAY, limit=2)
            == expected[:2]
        )
        assert (
            await uow.deployments.get_orphaned_ids(activity_before=now - views.ORPHAN_RECONCILE_DELAY, limit=50)
            == expected
        )
