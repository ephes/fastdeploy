import abc
import json
from collections.abc import Iterable, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Literal

from . import events as events_module

OPEN_STEP_STATES = ("pending", "running")
SUCCESS_STEP_STATE = "success"
FAILURE_STEP_STATE = "failure"

DeploymentResult = Literal["running", "succeeded", "failed", "incomplete"]


@dataclass(frozen=True)
class StepCounts:
    """How many steps a deployment has, and how many of them succeeded or failed."""

    total: int = 0
    succeeded: int = 0
    failed: int = 0


def deployment_result(finished: bool, counts: StepCounts) -> DeploymentResult:
    """
    The outcome of a deployment as the history shows it.

    - ``failed``: a step failed. This wins even while the deployment runs, and an
      orphaned deployment gets a failure step when it is finished as failed.
    - ``running``: not finished and no step failed.
    - ``succeeded``: finished, at least one step, and every step succeeded
      (``Deployment.succeeded_with``, the rule for plan sources).
    - ``incomplete``: finished without a failure but not successful, for example
      without any step or with a step whose state is missing (a legacy NULL).
    """
    if counts.failed:
        return "failed"
    if not finished:
        return "running"
    if counts.total and counts.succeeded == counts.total:
        return "succeeded"
    return "incomplete"


@dataclass(frozen=True)
class UnfinishedDeploymentActivity:
    id: int
    started: datetime | None
    last_activity: datetime | None
    has_open_steps: bool


def latest_activity_timestamp(*timestamps: datetime | None) -> datetime | None:
    """Compare activity instants with legacy naive values interpreted as UTC."""
    return max(
        (
            value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
            for value in timestamps
            if value is not None
        ),
        default=None,
    )


class Serializable(abc.ABC):
    @abc.abstractmethod
    def model_dump(self) -> dict:
        raise NotImplementedError


class EventsMixin(Serializable):
    """
    We cannot raise events at arbitrary points in time, because
    for some events, we need to know the id of a model, which will
    only be known after the model has been saved and the transaction
    has been committed.

    So we record events to raise, and raise them only after the
    unit of work exits it's context and calls raise_recorded_events
    for all seen models.
    """

    def _make_sure_recording_attributes_exists(self) -> None:
        """
        Prepare recording of events. Cant set attributes in __init__
        because it wont be called if the model is created by orm.
        """
        if not hasattr(self, "_recorded_events"):
            self._recorded_events: list[tuple[Serializable, type[events_module.Event]]] = []
        if not hasattr(self, "events"):
            self.events: list[events_module.Event] = []

    def raise_recorded_events(self):
        self._make_sure_recording_attributes_exists()
        for instance, event_cls in self._recorded_events:
            self.events.append(event_cls(**instance.model_dump()))
        self._recorded_events = []  # really important to avoid busy looping

    def record(self, event_cls: type[events_module.Event]):
        """
        Record event to raise later on.
        """
        self._make_sure_recording_attributes_exists()
        self._recorded_events.append((self, event_cls))


class User(EventsMixin):
    """
    User model used for authentication.
    """

    id: int | None
    name: str | None
    password: str | None

    def __init__(self, *, id=None, name=None, password=None):
        self.id = id
        self.name = name
        self.password = password

    def __repr__(self):
        return f"User(id={self.id}, name={self.name})"

    def __eq__(self, other):
        return self.id == other.id and self.name == other.name

    def __hash__(self):
        return hash(self.name)

    def model_dump(self):
        return {
            "id": self.id,
            "name": self.name,
            "password": self.password,
        }

    def create(self):
        """
        Record created event.
        """
        self.record(events_module.UserCreated)


class Step(EventsMixin):
    """
    Base class for all deployment steps. All steps have a name.
    They can also have started and finished timestamps, depending on
    whether they have been started or finished.
    """

    id: int | None
    name: str
    deployment_id: int | None

    def __init__(
        self, *, id=None, name, started=None, finished=None, state="pending", message="", deployment_id=None, **_kwargs
    ):
        self.id = id
        self.name = name
        self.started = started
        self.finished = finished
        self.state = state
        self.deployment_id = deployment_id
        self.message = message

    def __eq__(self, other):
        if not isinstance(other, Step):
            return NotImplemented
        if self.id is None or other.id is None:
            return self is other
        return self.id == other.id

    def __repr__(self):
        return f"Step(id={self.id}, name={self.name}, state={self.state}, deployment={self.deployment_id})"

    @classmethod
    def new_pending_from_old(cls, other):
        """Last successful steps have to be re-created to be able to be used in a new deployment."""
        return cls(name=other.name)

    def model_dump(self):
        return {
            "id": self.id,
            "name": self.name,
            "started": self.started,
            "finished": self.finished,
            "state": self.state,
            "deployment_id": self.deployment_id,
            "message": self.message,
        }

    def json(self):
        data = self.model_dump()
        for key in ("started", "finished"):
            if data[key] is not None:
                data[key] = data[key].isoformat()
        return json.dumps(data)

    def delete(self):
        """Record deleted event."""
        self.record(events_module.StepDeleted)

    def process(self):
        """
        Record processed event.
        """
        self.record(events_module.StepProcessed)

    def start(self):
        """
        Change state to 'running' and set started timestamp.
        """
        self.state = "running"
        self.started = datetime.now(timezone.utc)


class Service(EventsMixin):
    """
    Services are deployed. They have a name and a config (which is a JSON)
    and reflected in the data attribute. They also need to have a script
    which is called to deploy them called 'deploy_script' in data.
    """

    id: int | None
    name: str
    user: str = ""  # str instead of fk because of transport via service token
    origin: str = ""

    def __init__(self, *, id=None, name: str = "", data: dict | None = None):
        self.id = id
        self.name = name
        self.data = data if data is not None else {}

    def __repr__(self):
        return f"Service(id={self.id}, name={self.name})"

    def __hash__(self):
        return hash(self.name)

    def __eq__(self, other):
        return self.name == other.name

    def model_dump(self):
        return {
            "id": self.id,
            "name": self.name,
            "data": self.data,
        }

    def delete(self):
        """Record deleted event."""
        self.record(events_module.ServiceDeleted)

    def update(self):
        """Record updated event."""
        self.record(events_module.ServiceUpdated)

    def get_deploy_script(self) -> str:
        deploy_script = self.data.get("deploy_script", "deploy.sh")
        # If it's an absolute path, return as-is
        if deploy_script.startswith("/"):
            return deploy_script
        # If it already contains the service name prefix, return as-is
        if deploy_script.startswith(f"{self.name}/"):
            return deploy_script
        # Otherwise, prepend service name for backward compatibility
        return f"{self.name}/{deploy_script}"


class DeploymentAlreadyRunning(Exception):
    """
    Raised when a deployment is started for a service that already has an
    active (unfinished, non-orphaned) deployment. Only one deployment per
    service may run at a time.
    """

    def __init__(self, service_id: int, deployment_id: int):
        self.service_id = service_id
        self.deployment_id = deployment_id
        super().__init__(f"Deployment {deployment_id} is still running for service {service_id}")


class DeploymentOrphanBacklog(Exception):
    """The service has more orphan candidates than a start can reconcile."""


class ServiceHasActiveDeployment(Exception):
    """
    Raised when a service is deleted while one of its deployments is still
    active. Deleting the service would also delete that deployment and its
    steps, while the detached deploy task keeps running.
    """

    def __init__(self, service_id: int, deployment_id: int):
        self.service_id = service_id
        self.deployment_id = deployment_id
        super().__init__(f"Deployment {deployment_id} is still running for service {service_id}")


# Runner clocks may be up to five minutes ahead of the API clock.
MAX_STEP_FUTURE_SKEW = timedelta(minutes=5)


def admitted_step_start(timestamp: datetime) -> datetime:
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("step started must include a timezone")
    normalized = timestamp.astimezone(timezone.utc)
    if normalized > datetime.now(timezone.utc) + MAX_STEP_FUTURE_SKEW:
        raise ValueError("step started exceeds the five minute future skew limit")
    return normalized


def as_utc(timestamp: datetime) -> datetime:
    """
    A timestamp without a timezone counts as local time, which is also how the
    database driver stores it; it comes back from the database with a timezone.
    Compare timestamps through this, so a reloaded one equals the reported one.
    """
    return timestamp.astimezone(timezone.utc)


# Step names share the API/storage column limit and the runner admission bound.
MAX_STEP_NAME_LENGTH = 255

# States a deploy script may report for a step: progress (``running``) or a
# result. ``pending`` is the state of a planned step and never reported.
REPORTED_STEP_STATES = ("running", "success", "failure")


class StepReportConflict(ValueError):
    """
    Raised when a step report repeats an already reported result (same step
    name and started timestamp) but with a different state or message.
    """

    def __init__(self, deployment_id: int | None, name: str):
        self.deployment_id = deployment_id
        self.name = name
        super().__init__(f"Step {name!r} of deployment {deployment_id} was already reported with a different result")


# Name of the failure step that records why a deployment was finished by the
# orphan cleanup instead of by its deploy task.
ORPHANED_STEP_NAME = "deployment orphaned"
ORPHANED_STEP_MESSAGE = (
    "Finished by the orphan cleanup: the deploy task never reported the end of this deployment "
    "(it stopped reporting without finishing it), so its outcome is unknown and it is recorded as failed. "
    "Check the fastdeploy service journal for the deploy task's output."
)


# Name of the failure step that records that the deploy task of a deployment
# could not be started.
LAUNCH_FAILED_STEP_NAME = "deployment launch failed"


class DeploymentLaunchFailed(Exception):
    """
    Raised when the deploy task of a new deployment could not be started. The
    deployment was finished as failed, so it does not block further starts.
    """

    def __init__(self, deployment_id: int):
        self.deployment_id = deployment_id
        super().__init__(f"Deploy task of deployment {deployment_id} could not be started")


class Deployment(EventsMixin):
    """
    Representing a single deployment for a service. It has an origin
    to indicate who started the deployment (GitHub, Frontend, etc..),
    a context passed to the deployment script and a list of steps.
    """

    id: int | None
    service_id: int
    origin: str
    user: str
    started: datetime | None
    finished: datetime | None
    context: dict
    steps: list[Step]

    def __init__(
        self,
        *,
        id=None,
        service_id: int,
        origin: str,
        user: str,
        started: datetime | None = None,
        finished: datetime | None = None,
        context: dict | None = None,
        steps: list[Step] | None = None,
    ):
        self.id = id
        self.service_id = service_id
        self.origin = origin
        self.user = user
        self.started = started
        self.finished = finished
        self.context = context if context is not None else {}
        self.steps = steps if steps is not None else []

    def model_dump(self):
        if not hasattr(self, "steps"):
            steps = []
        else:
            steps = [step.model_dump() for step in self.steps]
        return {
            "id": self.id,
            "service_id": self.service_id,
            "origin": self.origin,
            "user": self.user,
            "started": self.started,
            "finished": self.finished,
            "context": self.context,
            "steps": steps,
        }

    def __repr__(self):
        return f"Deployment(id={self.id}, service_id={self.service_id})"

    def succeeded_with(self, steps: Iterable[Step]) -> bool:
        """
        Whether this deployment, with the given steps, can serve as a plan for the next one.

        It must be finished and have at least one step, and every step must be
        in state ``success``. A missing state (a legacy NULL) or any other state
        disqualifies it, so an orphaned or failed deployment never qualifies.
        The SQL repository evaluates the same rule in a single query.
        """
        states = [step.state for step in steps]
        return self.finished is not None and bool(states) and all(state == SUCCESS_STEP_STATE for state in states)

    def result_with(self, steps: Iterable[Step]) -> DeploymentResult:
        """The history outcome of this deployment with the given steps (see ``deployment_result``)."""
        states = [step.state for step in steps]
        counts = StepCounts(
            total=len(states),
            succeeded=states.count(SUCCESS_STEP_STATE),
            failed=states.count(FAILURE_STEP_STATE),
        )
        return deployment_result(self.finished is not None, counts)

    def plan_rank(self) -> tuple[bool, datetime | None, int]:
        """
        Order successful deployments as plan sources: the highest rank wins.

        Latest start first, deployments without a start after all started ones,
        and the greatest ID on equal (or missing) starts. Matches the SQL order
        ``started desc nulls last, id desc``.
        """
        if self.id is None:
            raise ValueError("an unsaved deployment has no plan rank")
        return (self.started is not None, self.started, self.id)

    def __eq__(self, other):
        if not isinstance(other, Deployment):
            return NotImplemented
        if self.id is None or other.id is None:
            return self is other
        return self.id == other.id

    def process_step(self, step: Step) -> list[Step]:
        """
        After a deployment step has finished, the result has to be processed.
        We need to check whether the current step is in the list of the steps
        we need to take etc.

        A report is a progress report (``running``) or a result (``success``,
        ``failure``); any other state raises ``ValueError`` before anything is
        changed. A progress report marks its step as running and never touches a
        step that already has a result: steps with a result are not looked up, so
        a later ``running`` report of the same name is a new step.

        Returns a new list of steps that have been modified. It is empty for a
        repeated report of an already processed step (same name and started
        timestamp, same state and message), so processing a report is idempotent.
        A report that repeats a step's result with a different state or message
        raises ``StepReportConflict``. Only a result sets the finished timestamp.

        * Find out whether the step is already known
        * If it's a known pending step, update the pending steps state and add
          to the list of modified steps
        * If it's unknown, add it to the list of modified steps
        * Determine which step is now running and add it to the list
          of modified steps, too
        """
        reported_started = admitted_step_start(step.started) if step.started is not None else None

        if step.state not in REPORTED_STEP_STATES:
            raise ValueError("reported step state must be running, success or failure")

        if self.started is None:
            raise ValueError("deployment has not started yet")

        if self.finished is not None:
            raise ValueError("deployment has already finished")

        steps = self.steps
        modified_steps: list[Step] = []

        # A report that was already processed is sent again when its response got
        # lost. A processed step keeps the reported started timestamp, so name and
        # started identify the report; steps that merely share a name differ in it.
        if reported_started is not None:
            for processed_step in steps:
                if processed_step.started is None:
                    continue
                if processed_step.name != step.name or as_utc(processed_step.started) != reported_started:
                    continue
                if (processed_step.state, processed_step.message or "") == (step.state, step.message or ""):
                    return []
                if processed_step.finished is not None:
                    raise StepReportConflict(deployment_id=self.id, name=step.name)

        step.started = reported_started
        # a progress report does not end the step
        step.finished = datetime.now(timezone.utc) if step.state != "running" else None

        # find out whether the step is already known
        known_step = None
        running_steps = [step for step in steps if step.state == "running"]
        for running_step in running_steps:
            if running_step.name == step.name:
                known_step = running_step
                break

        pending_steps = [step for step in steps if step.state == "pending"]
        if known_step is None:
            # finished step was not already running -> maybe it was pending?
            for pending_step in pending_steps:
                if pending_step.name == step.name:
                    known_step = pending_step
                    break
        else:
            # step was already running -> change state of next pending step to
            # running, but only when the step succeeded: a failure ends the
            # deployment and a progress report leaves the step running
            if len(pending_steps) > 0 and step.state == "success":
                next_pending_step = pending_steps[0]
                next_pending_step.state = "running"
                modified_steps.append(next_pending_step)

        if known_step is None:
            # if it's an unknown step, create a new step
            step.deployment_id = self.id
            modified_steps.append(step)
        else:
            # if it's a known step, update it
            known_step.started = step.started
            known_step.finished = step.finished
            known_step.state = step.state
            known_step.message = step.message
            modified_steps.append(known_step)

        # raise processed events for all modified steps
        for step in modified_steps:
            step.process()
        return modified_steps

    def prepare_steps(self) -> None:
        """
        Assign the planned steps to this deployment and start the first one. The
        steps have to be stored before the deploy task is started, because the
        task may report its first step right away.
        """
        if self.started is None or self.finished is not None or self.id is None:
            raise ValueError("Unable to start deployment")

        if self.steps:
            self.steps[0].start()
        for step in self.steps:
            step.deployment_id = self.id

    def start_deployment_task(self, service: Service):
        """
        Start actual deployment task and raise started event. Has to be called
        after the deployment and its prepared steps were committed.
        """
        if self.started is None or self.finished is not None or self.id is None:
            raise ValueError("Unable to start deployment")

        # start the deployment task
        from ..tasks import get_deploy_environment, run_deploy

        environment = get_deploy_environment(self, service.get_deploy_script())
        run_deploy(environment)  # subprocess.Popen(...)

        # raise processed events for all steps and record started event
        for step in self.steps:
            step.process()
        self.record(events_module.DeploymentStarted)

    def finish(self):
        """
        Set finished timestamp, record finished event and
        return all steps that have to be removed.
        """
        if self.finished is not None:
            return []

        self.finished = datetime.now(timezone.utc)
        self.record(events_module.DeploymentFinished)

        steps_to_remove = []
        for step in self.steps:
            if step.state in ("running", "pending"):
                steps_to_remove.append(step)
                step.delete()
        return steps_to_remove

    def finish_as_orphaned(self) -> tuple[list[Step], Step | None]:
        """
        Finish a deployment that its deploy task stopped reporting without
        finishing it. The outcome is unknown, so the deployment must not look
        successful: a failure step with the reason is added. Returns the steps
        to remove (like ``finish``) and the added failure step, or ``([], None)``
        if the deployment is already finished.
        """
        return self.finish_as_failed(ORPHANED_STEP_NAME, ORPHANED_STEP_MESSAGE)

    def finish_as_failed(self, name: str, message: str) -> tuple[list[Step], Step | None]:
        """
        Finish a deployment that will not be finished by its deploy task and add
        a failure step that records the reason, so it does not look successful.
        Returns the steps to remove (like ``finish``) and the added failure step,
        or ``([], None)`` if the deployment is already finished.
        """
        if self.finished is not None:
            return [], None

        now = datetime.now(timezone.utc)
        failure_step = Step(
            name=name,
            state="failure",
            started=now,
            finished=now,
            message=message,
            deployment_id=self.id,
        )
        steps_to_remove = self.finish()
        removed = {id(step) for step in steps_to_remove}
        self.steps = [step for step in self.steps if id(step) not in removed]
        self.steps.append(failure_step)
        failure_step.process()
        return steps_to_remove, failure_step


class DuplicateServiceName(ValueError):
    """The sync source contains more than one definition for a service."""


def sync_services(
    source_services: list[Service],
    target_services: list[Service],
    *,
    force: bool = False,
    confirmation: str | None = None,
) -> tuple[list[Service], list[Service]]:
    """Validate deletions and plan all updates before changing any target."""
    source_snapshot = tuple(source_services)
    source_names: set[str] = set()
    for service in source_snapshot:
        if service.name in source_names:
            raise DuplicateServiceName(f"Duplicate service name {service.name!r}")
        source_names.add(service.name)
    deleted_services = [service for service in target_services if service.name not in source_names]
    check_sync_deletions(source_snapshot, target_services, deleted_services, force, confirmation)
    updates: list[tuple[Service, dict]] = []
    target_name_lookup = {service.name: service for service in target_services}
    for service in source_snapshot:
        data = deepcopy(service.data)
        target_service = target_name_lookup.get(service.name)
        if target_service is None:
            target_service = Service(id=service.id, name=service.name)
        elif target_service.data == data:
            continue
        updates.append((target_service, data))

    updated_services = []
    for target_service, data in updates:
        target_service.data = data
        target_service.update()
        updated_services.append(target_service)

    return updated_services, deleted_services


@dataclass
class SkippedService:
    """A service that a sync would have deleted but kept."""

    name: str
    reason: str


@dataclass
class ServiceSyncResult:
    """Names of the services a sync updated (or added), deleted and skipped."""

    updated: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    skipped: list[SkippedService] = field(default_factory=list)


class ServiceSyncRefused(Exception):
    """A sync needs confirmation of its current deletion candidates."""

    def __init__(self, reason: str, candidates: list[Service], total: int, confirmation: str):
        self.reason = reason
        self.would_delete = sorted(service.name for service in candidates)
        self.total = total
        self.confirmation = confirmation
        super().__init__(reason)


def check_sync_deletions(
    source_services: Sequence[Service],
    target_services: list[Service],
    deleted_services: list[Service],
    force: bool,
    confirmation: str | None = None,
) -> None:
    """Check confirmed identities and refuse unusually large unforced deletions."""
    total = len(target_services)
    suspicious = bool(deleted_services) and (not source_services or len(deleted_services) * 2 > total)
    if confirmation is None and (force or not suspicious):
        return

    identities = sorted((service.name, service.id or 0) for service in deleted_services)
    current = sha256(json.dumps(identities).encode()).hexdigest()
    if confirmation is not None and confirmation != current:
        reason = "The services that would be deleted have changed. Review them before retrying."
    elif force or not suspicious:
        return
    elif not source_services:
        reason = f"No services found in the services directory, refusing to delete all {total} services"
    else:
        reason = f"Refusing to delete {len(deleted_services)} of {total} services (more than half)"
    raise ServiceSyncRefused(reason, deleted_services, total, current)


class DeployedService(EventsMixin):
    """
    A deployed service is a service that has been deployed with a
    specific config and is now running.
    For example assume there's a podcast service that can be configures
    with a domain name. Then a DeployedService would be a specific
    podcast running on this configured domain.
    """

    id: int | None
    deployment_id: int
    config: dict

    def __init__(self, *, id=None, deployment_id: int, config: dict | None = None):
        self.id = id
        self.deployment_id = deployment_id
        self.config = config if config is not None else {}

    def model_dump(self):
        return {
            "id": self.id,
            "deployment_id": self.deployment_id,
            "config": self.config,
        }

    def __repr__(self):
        return f"DeployedService(id={self.id}, deployment_id={self.deployment_id})"

    def __eq__(self, other):
        return self.id == other.id

    def __hash__(self):
        return hash(self.deployment_id)


SERVICE_TOKEN_JTI_MAX_LENGTH = 64


class ServiceToken:
    """
    Record of an issued service token. The token itself is a JWT carrying
    the ``jti`` of this record. A token is only accepted while its record
    exists and has not been revoked.
    """

    id: int | None
    jti: str
    service: str
    origin: str
    user: str
    issued_at: datetime
    expires_at: datetime
    revoked_at: datetime | None

    def __init__(
        self,
        *,
        id=None,
        jti: str,
        service: str,
        origin: str = "",
        user: str,
        issued_at: datetime,
        expires_at: datetime,
        revoked_at: datetime | None = None,
    ):
        self.id = id
        self.jti = jti
        self.service = service
        self.origin = origin
        self.user = user
        self.issued_at = issued_at
        self.expires_at = expires_at
        self.revoked_at = revoked_at

    def __repr__(self):
        return f"ServiceToken(jti={self.jti}, service={self.service}, user={self.user})"

    @property
    def revoked(self) -> bool:
        return self.revoked_at is not None

    def is_stale(self, cutoff: datetime) -> bool:
        """
        A record is stale when the token expired before ``cutoff`` or was
        revoked before ``cutoff``. Stale records can be deleted: a token
        without record is rejected just like an expired or revoked one.
        """
        if self.expires_at < cutoff:
            return True
        return self.revoked_at is not None and self.revoked_at < cutoff

    def revoke(self, now: datetime) -> None:
        """Revoke the token. Revoking an already revoked token keeps the first timestamp."""
        if self.revoked_at is None:
            self.revoked_at = now

    def model_dump(self):
        return {
            "id": self.id,
            "jti": self.jti,
            "service": self.service,
            "origin": self.origin,
            "user": self.user,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "revoked_at": self.revoked_at,
        }


class ServiceTokenNotFound(Exception):
    def __init__(self, jti: str):
        self.jti = jti
        super().__init__(f"Service token {jti} not found")
