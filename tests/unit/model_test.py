from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from deploy.domain import events, model
from deploy.service_layer.unit_of_work import AbstractUnitOfWork

pytestmark = pytest.mark.asyncio


@pytest.fixture
def deployment():
    started = datetime.now(timezone.utc) - timedelta(days=1)
    return model.Deployment(service_id=1, origin="GitHub", user="foobar", started=started)


@pytest.fixture
def step():
    started = datetime.now(timezone.utc) - timedelta(days=1)
    finished = started + timedelta(minutes=3)
    return model.Step(name="step from database", started=started, finished=finished, state="failure")


# test domain.model.Deployment.process_step


async def test_not_started_deployment_cannot_process_steps(deployment, step):
    deployment.started = None
    with pytest.raises(ValueError):
        await deployment.process_step(step)


async def test_finished_deployment_cannot_process_steps(deployment, step):
    deployment.finished = datetime.now(timezone.utc)
    with pytest.raises(ValueError):
        await deployment.process_step(step)


async def test_deployment_process_unknown_step(deployment):
    unknown_step = model.Step(id=1, name="Unknown step", deployment_id=deployment.id, state="success")
    modified_steps = deployment.process_step(unknown_step)
    assert unknown_step in modified_steps


async def test_deployment_process_known_running_step(deployment):
    known_step = model.Step(
        id=1, name="known step", started=datetime.now(timezone.utc), deployment_id=deployment.id, state="running"
    )
    finished_step = model.Step(**(known_step.model_dump() | {"state": "success"}))
    deployment.steps = [known_step]
    modified_steps = deployment.process_step(finished_step)
    assert [finished_step] == modified_steps


async def test_deployment_finish_is_idempotent():
    started = datetime.now(timezone.utc) - timedelta(days=1)
    deployment = model.Deployment(
        id=1,
        service_id=1,
        origin="GitHub",
        user="foobar",
        started=started,
        finished=None,
        steps=[model.Step(id=1, name="step-1", deployment_id=1, state="running")],
    )

    removed_once = deployment.finish()
    finished_once = deployment.finished
    removed_twice = deployment.finish()

    assert len(removed_once) == 1
    assert removed_twice == []
    assert deployment.finished == finished_once


class ModelWithEvents(model.EventsMixin):
    def model_dump(self):
        return {"id": 1, "name": "test"}


async def test_events_mixin_creates_events_on_demand():
    instance = ModelWithEvents()
    instance.record(events.UserCreated)
    instance.raise_recorded_events()
    assert instance.events == [events.UserCreated(**ModelWithEvents().model_dump())]


async def test_events_mixin_events_are_consumable_by_unit_of_work():
    instance = ModelWithEvents()
    instance.record(events.UserCreated)

    class Repository:
        def __init__(self, seen):
            self.seen = seen

    class Uow(AbstractUnitOfWork):
        services: Any = Repository({})
        deployments: Any = Repository({})
        steps: Any = Repository({})
        users: Any = Repository({id(instance): instance})

        async def _commit(self):
            pass

        async def flush(self):
            pass

        async def rollback(self):
            pass

    uow = Uow()
    assert list(uow.collect_new_events()) == [events.UserCreated(**ModelWithEvents().model_dump())]


async def test_default_containers_are_not_shared_between_instances():
    first = model.Deployment(service_id=1, origin="GitHub", user="foobar")
    second = model.Deployment(service_id=1, origin="GitHub", user="foobar")
    first.steps.append(model.Step(name="step"))
    first.context["key"] = "value"
    assert second.steps == []
    assert second.context == {}

    first_service, second_service = model.Service(name="a"), model.Service(name="b")
    first_service.data["key"] = "value"
    assert second_service.data == {}

    first_deployed, second_deployed = model.DeployedService(deployment_id=1), model.DeployedService(deployment_id=2)
    first_deployed.config["key"] = "value"
    assert second_deployed.config == {}


# test domain.model.Deployment.finish_as_orphaned


async def test_finish_as_orphaned_adds_failure_step_with_reason():
    started = datetime.now(timezone.utc) - timedelta(days=1)
    reported = model.Step(id=1, name="step-1", deployment_id=1, state="success", started=started, finished=started)
    open_step = model.Step(id=2, name="step-2", deployment_id=1, state="pending")
    deployment = model.Deployment(
        id=1, service_id=1, origin="GitHub", user="foobar", started=started, steps=[reported, open_step]
    )

    removed, failure_step = deployment.finish_as_orphaned()

    assert deployment.finished is not None
    assert removed == [open_step]
    assert failure_step is not None
    assert failure_step.name == model.ORPHANED_STEP_NAME
    assert failure_step.state == "failure"
    assert failure_step.deployment_id == 1
    assert failure_step.message == model.ORPHANED_STEP_MESSAGE
    assert failure_step.started is not None and failure_step.finished is not None
    assert deployment.steps == [reported, failure_step]
    # the failure step is broadcast like a reported step, once it has been saved
    failure_step.id = 3
    failure_step.raise_recorded_events()
    assert [type(event) for event in failure_step.events] == [events.StepProcessed]


async def test_finish_as_orphaned_on_finished_deployment_is_noop():
    started = datetime.now(timezone.utc) - timedelta(days=1)
    deployment = model.Deployment(id=1, service_id=1, origin="GitHub", user="foobar", started=started)
    deployment.finish()
    finished = deployment.finished

    assert deployment.finish_as_orphaned() == ([], None)
    assert deployment.finished == finished
    assert deployment.steps == []


# test repeated step reports (the response to a processed report got lost)


def make_running_deployment(steps):
    started = datetime.now(timezone.utc) - timedelta(minutes=10)
    return model.Deployment(id=1, service_id=1, origin="GitHub", user="foobar", started=started, steps=steps)


def make_report(name, started, state="success", message=""):
    return model.Step(
        name=name, started=started, finished=started + timedelta(seconds=5), state=state, message=message
    )


@pytest.mark.parametrize("state", ["success", "failure"])
async def test_repeated_report_of_known_step_is_idempotent(state):
    build = model.Step(id=1, name="build", deployment_id=1, state="running")
    test = model.Step(id=2, name="test", deployment_id=1, state="pending")
    publish = model.Step(id=3, name="publish", deployment_id=1, state="pending")
    deployment = make_running_deployment([build, test, publish])
    started = datetime.now(timezone.utc)

    expected_states = [state, "running" if state == "success" else "pending", "pending"]
    expected_modified = [test, build] if state == "success" else [build]
    assert deployment.process_step(make_report("build", started, state=state)) == expected_modified
    assert [step.state for step in deployment.steps] == expected_states
    finished_once = build.finished

    # the same report again: nothing to insert or update, next step advanced only once
    assert deployment.process_step(make_report("build", started, state=state)) == []
    assert [step.state for step in deployment.steps] == expected_states
    assert build.finished == finished_once


async def test_repeated_report_of_unknown_step_is_idempotent():
    deployment = make_running_deployment([])
    started = datetime.now(timezone.utc)
    first = make_report("gather facts", started, message="ok")
    deployment.steps = deployment.process_step(first)
    assert deployment.steps == [first]

    assert deployment.process_step(make_report("gather facts", started, message="ok")) == []


@pytest.mark.parametrize("changed", [{"state": "failure"}, {"message": "something else"}])
async def test_conflicting_repeated_report_is_rejected(changed):
    build = model.Step(id=1, name="build", deployment_id=1, state="running")
    test = model.Step(id=2, name="test", deployment_id=1, state="pending")
    deployment = make_running_deployment([build, test])
    started = datetime.now(timezone.utc)
    deployment.process_step(make_report("build", started, message="built"))

    conflicting = make_report("build", started, **({"message": "built"} | changed))
    with pytest.raises(model.StepReportConflict):
        deployment.process_step(conflicting)
    assert (build.state, build.message, test.state) == ("success", "built", "running")


async def test_steps_sharing_a_name_are_not_repeated_reports():
    """Same name but another started timestamp is another step, planned or not."""
    first = model.Step(id=1, name="restart", deployment_id=1, state="running")
    second = model.Step(id=2, name="restart", deployment_id=1, state="pending")
    deployment = make_running_deployment([first, second])
    started = datetime.now(timezone.utc)

    assert deployment.process_step(make_report("restart", started)) == [second, first]
    # a retry of the first report must not consume the second planned step
    assert deployment.process_step(make_report("restart", started)) == []
    assert second.state == "running"

    later = started + timedelta(seconds=1)
    assert deployment.process_step(make_report("restart", later)) == [second]
    assert (second.state, second.started) == ("success", later)

    # an unplanned third step of that name is still added
    third = make_report("restart", later + timedelta(seconds=1))
    assert deployment.process_step(third) == [third]


@pytest.mark.parametrize("result", ["success", "failure"])
async def test_runner_sequence_of_progress_and_result_reports(result):
    """Deploy scripts report "running" when a step starts and its result when it ends."""
    build = model.Step(id=1, name="build", deployment_id=1, state="running")
    test = model.Step(id=2, name="test", deployment_id=1, state="pending")
    publish = model.Step(id=3, name="publish", deployment_id=1, state="pending")
    deployment = make_running_deployment([build, test, publish])
    t0 = datetime.now(timezone.utc)

    # progress of the running step: recorded, no other step is advanced
    assert deployment.process_step(make_report("build", t0, state="running", message="building")) == [build]
    assert [step.state for step in deployment.steps] == ["running", "pending", "pending"]
    assert build.message == "building"
    assert (build.started, build.finished) == (t0, None)  # still running, so not finished
    # the same progress report again (lost response) changes nothing
    assert deployment.process_step(make_report("build", t0, state="running", message="building")) == []

    assert deployment.process_step(make_report("build", t0 + timedelta(seconds=1), message="built")) == [test, build]
    assert [step.state for step in deployment.steps] == ["success", "running", "pending"]
    assert build.finished is not None

    # progress of the step that was advanced to running, then its result
    t2 = t0 + timedelta(seconds=2)
    assert deployment.process_step(make_report("test", t2, state="running")) == [test]
    assert [step.state for step in deployment.steps] == ["success", "running", "pending"]
    modified = deployment.process_step(make_report("test", t2 + timedelta(seconds=1), state=result))
    if result == "success":
        assert modified == [publish, test]
        assert [step.state for step in deployment.steps] == ["success", "success", "running"]
    else:
        assert modified == [test]
        assert [step.state for step in deployment.steps] == ["success", "failure", "pending"]


async def test_progress_report_of_unplanned_step_gets_its_result():
    deployment = make_running_deployment([])
    t0 = datetime.now(timezone.utc)
    progress = make_report("backup", t0, state="running")
    assert deployment.process_step(progress) == [progress]
    assert progress.finished is None
    deployment.steps.append(progress)

    assert deployment.process_step(make_report("backup", t0 + timedelta(seconds=1), message="done")) == [progress]
    assert (progress.state, progress.message) == ("success", "done")


async def test_result_may_carry_the_start_of_its_progress_report():
    """An API client may report the real start of a step with its progress and with its result."""
    deployment = make_running_deployment([model.Step(id=1, name="build", deployment_id=1, state="running")])
    [build] = deployment.steps
    started = datetime.now(timezone.utc)
    deployment.process_step(make_report("build", started, state="running", message="building"))

    assert deployment.process_step(make_report("build", started, message="built")) == [build]
    assert (build.state, build.started, build.message) == ("success", started, "built")
    # the progress report arriving again after the result changes nothing
    with pytest.raises(model.StepReportConflict):
        deployment.process_step(make_report("build", started, state="running", message="building"))
    assert (build.state, build.message) == ("success", "built")


@pytest.mark.parametrize("result", ["success", "failure"])
async def test_progress_report_never_overwrites_a_result(result):
    build = model.Step(id=1, name="build", deployment_id=1, state="running")
    test = model.Step(id=2, name="test", deployment_id=1, state="pending")
    deployment = make_running_deployment([build, test])
    started = datetime.now(timezone.utc)
    deployment.process_step(make_report("build", started, state=result, message="done"))
    states = [step.state for step in deployment.steps]

    # the same report demoted to progress is a conflict
    with pytest.raises(model.StepReportConflict):
        deployment.process_step(make_report("build", started, state="running"))
    # a later progress report of that name is a step of its own
    late = make_report("build", started + timedelta(seconds=30), state="running")
    assert deployment.process_step(late) == [late]

    assert [step.state for step in deployment.steps] == states
    assert (build.state, build.message) == (result, "done")


@pytest.mark.parametrize("state", ["pending", "succes", "", "SUCCESS", "warning"])
@pytest.mark.parametrize("name", ["build", "test", "unplanned"])
async def test_unknown_report_state_is_rejected_without_mutation(state, name):
    build = model.Step(id=1, name="build", deployment_id=1, state="running")
    test = model.Step(id=2, name="test", deployment_id=1, state="pending")
    deployment = make_running_deployment([build, test])
    before = [step.model_dump() for step in deployment.steps]
    report = make_report(name, datetime.now(timezone.utc), state=state, message="50%")
    report_before = report.model_dump()

    with pytest.raises(ValueError, match="running, success or failure"):
        deployment.process_step(report)

    assert [step.model_dump() for step in deployment.steps] == before
    assert report.model_dump() == report_before
    for step in [*deployment.steps, report]:
        step.raise_recorded_events()
        assert step.events == []
    deployment.raise_recorded_events()
    assert deployment.events == []


async def test_planned_steps_without_a_report_are_not_taken_for_processed_reports():
    """The first planned step is started by the server; a report for it is not a repeat."""
    started = datetime.now(timezone.utc)
    build = model.Step(id=1, name="build", deployment_id=1, state="running", started=started)
    deployment = make_running_deployment([build])

    assert deployment.process_step(make_report("build", started, message="built")) == [build]
    assert (build.state, build.message) == ("success", "built")


async def test_repeated_report_refuses_timestamp_without_timezone():
    """Legacy persisted timestamps do not allow new reports without a timezone."""
    deployment = make_running_deployment([])
    naive = datetime(2026, 1, 2, 3, 4, 5, 678, tzinfo=timezone.utc).replace(tzinfo=None)
    stored = make_report("build", naive.replace(tzinfo=timezone.utc))
    stored.finished = datetime.now(timezone.utc)
    deployment.steps = [stored]

    with pytest.raises(ValueError, match="timezone"):
        deployment.process_step(make_report("build", naive))
