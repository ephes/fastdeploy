"""One synthetic case table for the success rule of historical plans.

The domain predicate (model.Deployment.succeeded_with / plan_rank), the
in-memory repository and the SQL query must all choose the same deployment
from the same history, or all choose none.

The same histories hold the history result of each deployment
(model.Deployment.result_with) to the repositories' step counts.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import null

from deploy.domain import model

BASE = datetime(2026, 1, 2, tzinfo=timezone.utc)
OWN, OTHER = "planned", "foreign"


@dataclass(frozen=True)
class Past:
    label: str
    states: tuple[str | None, ...]
    start: int | None = 0  # minutes after BASE, None for a missing start
    finished: bool = True
    service: str = OWN


@dataclass(frozen=True)
class Case:
    id: str
    history: tuple[Past, ...]  # inserted in this order, so later entries get higher IDs
    expected: str | None


CASES = [
    Case("empty-history", (), None),
    Case("only-failure", (Past("failed", ("failure",)),), None),
    Case(
        "mixed-steps",
        (Past("older", ("success", "success"), start=-10), Past("mixed", ("success", "failure"))),
        "older",
    ),
    Case("empty-plan", (Past("older", ("success",), start=-10), Past("no steps", ())), "older"),
    Case(
        "still-running", (Past("older", ("success",), start=-10), Past("open", ("success",), finished=False)), "older"
    ),
    Case("open-step", (Past("older", ("success",), start=-10), Past("pending", ("success", "pending"))), "older"),
    Case("missing-step-state", (Past("older", ("success",), start=-10), Past("legacy", ("success", None))), "older"),
    Case("only-missing-step-state", (Past("legacy", (None,)),), None),
    Case(
        "running-failure",
        (Past("older", ("success",), start=-10), Past("failing", ("success", "failure"), finished=False)),
        "older",
    ),
    Case(
        "unfinished-without-steps", (Past("older", ("success",), start=-10), Past("new", (), finished=False)), "older"
    ),
    Case(
        "foreign-service",
        (Past("own", ("success",), start=-10), Past("foreign", ("success",), start=10, service=OTHER)),
        "own",
    ),
    Case("only-foreign-service", (Past("foreign", ("success",), service=OTHER),), None),
    Case(
        "latest-start-wins", (Past("later", ("success",), start=5), Past("earlier", ("success",), start=-5)), "later"
    ),
    Case("start-tie-highest-id", (Past("lower", ("success",)), Past("higher", ("success",))), "higher"),
    Case(
        "missing-start-last",
        (Past("started", ("success",), start=-60), Past("no start", ("success",), start=None)),
        "started",
    ),
    Case(
        "all-missing-starts-highest-id",
        (Past("lower", ("success",), start=None), Past("higher", ("success",), start=None)),
        "higher",
    ),
]


async def store(uow, case: Case, *, sql: bool):
    """Store the case's history; return the services, the labels by id and each deployment with its steps."""
    async with uow:
        services = {name: model.Service(name=name) for name in (OWN, OTHER)}
        for service in services.values():
            await uow.services.add(service)
        await uow.flush()
        labels: dict[int, str] = {}
        histories: list[tuple[model.Deployment, list[model.Step]]] = []
        for past in case.history:
            started = None if past.start is None else BASE + timedelta(minutes=past.start)
            deployment = model.Deployment(
                service_id=services[past.service].id,
                origin="test",
                user="test",
                started=started,
                finished=BASE + timedelta(hours=1) if past.finished else None,
            )
            await uow.deployments.add(deployment)
            await uow.flush()
            labels[deployment.id] = past.label
            steps = []
            for index, state in enumerate(past.states):
                # A real NULL bypasses the SQL column default, as in legacy rows.
                stored = null() if state is None and sql else state
                step = model.Step(name=f"step {index}", state=stored, deployment_id=deployment.id)
                await uow.steps.add(step)
                steps.append(model.Step(name=step.name, state=state, deployment_id=deployment.id))
            histories.append((deployment, steps))
        await uow.commit()
    return services, labels, histories


async def choose(uow, case: Case, *, sql: bool) -> tuple[str | None, str | None]:
    """Store the case's history and return (repository choice, domain choice) as labels."""
    services, labels, histories = await store(uow, case, sql=sql)
    own_id = services[OWN].id
    async with uow:
        chosen = await uow.deployments.get_last_successful_deployment_id(own_id)

    successful = [d for d, steps in histories if d.service_id == own_id and d.succeeded_with(steps)]
    domain = max(successful, key=model.Deployment.plan_rank).id if successful else None
    return labels[chosen] if chosen is not None else None, labels[domain] if domain is not None else None


async def results(uow, case: Case, *, sql: bool) -> tuple[dict[str, str], dict[str, str]]:
    """Store the case's history and return (repository results, domain results) by label."""
    _, labels, histories = await store(uow, case, sql=sql)
    async with uow:
        page = await uow.deployments.list_with_step_counts()
    repository = {labels[d.id]: model.deployment_result(d.finished is not None, counts) for d, counts in page}
    domain = {labels[d.id]: d.result_with(steps) for d, steps in histories}
    for d, steps in histories:
        # The history result and the plan rule never disagree about success.
        assert (domain[labels[d.id]] == "succeeded") == d.succeeded_with(steps)
    return repository, domain
