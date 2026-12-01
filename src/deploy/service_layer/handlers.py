import logging
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import NoResultFound

from .. import auth, views
from ..adapters.filesystem import AbstractFilesystem
from ..domain import commands, events, model
from ..service_layer.unit_of_work import AbstractUnitOfWork

logger = logging.getLogger(__name__)


async def create_user(command: commands.CreateUser, uow: AbstractUnitOfWork):
    user = model.User(name=command.username, password=command.password_hash)
    async with uow:
        await uow.users.add(user)
        user.create()
        await uow.commit()


async def delete_service(command: commands.DeleteService, uow: AbstractUnitOfWork):
    """
    Delete a service together with its deployments and steps.

    Raises ``ServiceHasActiveDeployment`` (and changes nothing) while a
    deployment of the service is still active, like a services sync.
    """
    async with uow:
        # Match sync's order: take the inventory lock before any service row lock.
        await uow.services.lock_for_sync()
        now = datetime.now(timezone.utc)
        # Serialize with deployment starts: a start that already holds the
        # lock has committed its deployment once we get the lock.
        await uow.services.lock_for_deployment(command.service_id)
        service = await uow.services.get(command.service_id)
        active_id = await first_active_deployment_id(command.service_id, uow, now)
        if active_id is not None:
            raise model.ServiceHasActiveDeployment(command.service_id, active_id)
        await uow.service_tokens.revoke_for_service(service.name, now)
        await uow.services.delete(service)
        service.delete()
        await uow.commit()


async def sync_services(
    command: commands.SyncServices, uow: AbstractUnitOfWork, fs: AbstractFilesystem
) -> model.ServiceSyncResult:
    """
    Orchestrate the sync of services between filesystem and database.

    Raises ``ServiceSyncRefused`` (and changes nothing) when the sync would
    delete all or more than half of the services without force, or when the
    supplied confirmation differs from the current candidates. Services with
    an active deployment and candidates already removed are reported as skipped.
    """
    async with uow:
        await uow.services.lock_for_sync()
        source_services = await views.get_services_from_filesystem(fs)
        now = datetime.now(timezone.utc)
        target_services = await uow.services.list()
        updated_services, candidates = model.sync_services(
            source_services, target_services, force=command.force, confirmation=command.confirmation
        )

        deleted: list[model.Service] = []
        skipped: list[model.SkippedService] = []
        # lock in id order, deployment starts lock a single service row
        for service in sorted(candidates, key=lambda s: s.id or 0):
            if service.id is None:
                continue
            # Serialize with deployment starts: a start that already holds the
            # lock has committed its deployment once we get the lock.
            if not await uow.services.lock_for_deployment(service.id):
                skipped.append(model.SkippedService(name=service.name, reason="service already removed"))
                continue
            active_id = await first_active_deployment_id(service.id, uow, datetime.now(timezone.utc))
            if active_id is not None:
                logger.warning("Not deleting service %s: deployment %s is still running", service.name, active_id)
                skipped.append(
                    model.SkippedService(name=service.name, reason=f"deployment {active_id} is still running")
                )
                continue
            await uow.service_tokens.revoke_for_service(service.name, now)
            await uow.services.delete(service)
            service.delete()
            deleted.append(service)

        for to_update in updated_services:
            await uow.services.add(to_update)
        await uow.commit()

    return model.ServiceSyncResult(
        updated=[service.name for service in updated_services],
        deleted=[service.name for service in deleted],
        skipped=skipped,
    )


async def first_active_deployment_id(service_id: int, uow: AbstractUnitOfWork, now: datetime) -> int | None:
    """Return the first deployment that blocks service deletion."""
    async for activity in views.unfinished_deployment_activity(service_id, uow):
        if (
            views.classify_unfinished_activity(activity.started, activity.last_activity, activity.has_open_steps, now)
            == "active"
        ):
            return activity.id
    return None


async def revoke_service_token(command: commands.RevokeServiceToken, uow: AbstractUnitOfWork) -> model.ServiceToken:
    """Revoke an issued service token by its id (jti)."""
    async with uow:
        # lock the row so concurrent revocations keep the first revoked_at
        service_token = await uow.service_tokens.get_by_jti(command.jti, for_update=True)
        if service_token is None:
            raise model.ServiceTokenNotFound(command.jti)
        service_token.revoke(datetime.now(timezone.utc))
        await uow.service_tokens.add(service_token)
        await uow.commit()
    return service_token


async def purge_service_tokens(command: commands.PurgeServiceTokens, uow: AbstractUnitOfWork) -> int:
    """
    Delete records of service tokens that expired or were revoked more than
    ``retention_days`` ago. Returns the number of deleted records.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=command.retention_days)
    async with uow:
        deleted = await uow.service_tokens.delete_stale(cutoff)
        await uow.commit()
    return deleted


async def get_deployment_for_update(deployment_id: int, uow: AbstractUnitOfWork) -> model.Deployment:
    """
    Must be called inside an open unit of work. Locks the deployment row (see
    ``get_for_update``) and loads its current steps. Raises DeploymentNotFound
    for an unknown id.
    """
    try:
        deployment = await uow.deployments.get_for_update(deployment_id)
    except NoResultFound as e:
        raise views.DeploymentNotFound(deployment_id) from e
    deployment.steps = await uow.steps.get_steps_by_deployment(deployment_id)
    return deployment


async def finish_deployment(command: commands.FinishDeployment, uow: AbstractUnitOfWork):
    """
    Finish a deployment.

    Get steps from deployment that have to be removed, because they
    where still running or pending. Remove those steps from the database
    and update the finished deployment.
    """
    async with uow:
        deployment = await get_deployment_for_update(command.deployment_id, uow)
        validate_deployment_authority(command.deployment_token, command.deployment_id)
        removed_steps = deployment.finish()
        for step in removed_steps:
            await uow.steps.delete(step)
        await uow.deployments.add(deployment)
        await uow.commit()


async def stage_orphaned_deployment_finish(
    deployment: model.Deployment, steps: list[model.Step], uow: AbstractUnitOfWork
) -> None:
    """
    Finish an orphaned deployment as failed inside the current unit of work:
    remove its open steps and add the failure step that records the reason.
    An orphaned deployment must never look successful.
    """
    deployment.steps = steps
    await stage_failed_deployment_finish(deployment, model.ORPHANED_STEP_NAME, model.ORPHANED_STEP_MESSAGE, uow)


async def stage_failed_deployment_finish(
    deployment: model.Deployment, name: str, message: str, uow: AbstractUnitOfWork
) -> None:
    """
    Finish a deployment as failed inside the current unit of work: remove its
    open steps and add a failure step with the given name and message.
    """
    removed_steps, failure_step = deployment.finish_as_failed(name, message)
    for step in removed_steps:
        await uow.steps.delete(step)
    if failure_step is not None:
        await uow.steps.add(failure_step)
    await uow.deployments.add(deployment)


async def finish_orphaned_deployment(command: commands.FinishOrphanedDeployment, uow: AbstractUnitOfWork) -> bool:
    """
    Finish an orphaned deployment as failed. The orphan rule is checked again
    while the service is locked, so a deployment that reported a step (or was
    finished) in the meantime is left alone. Returns whether it was finished.
    """
    async with uow:
        try:
            service_id = await uow.deployments.get_service_id(command.deployment_id)
        except NoResultFound:
            return False
    async with uow:
        # Same service lock as deployment starts and services syncs, then the
        # deployment lock that finishing and step processing take as well, so the
        # check below sees the current state and nothing changes it until commit.
        await uow.services.lock_for_deployment(service_id)
        try:
            deployment = await get_deployment_for_update(command.deployment_id, uow)
        except views.DeploymentNotFound:
            return False  # deleted in the meantime
        steps = deployment.steps
        now = datetime.now(timezone.utc)
        if not views.deployment_is_orphaned(deployment, steps, now):
            return False
        await stage_orphaned_deployment_finish(deployment, steps, uow)
        await uow.commit()
    with suppress(Exception):
        logger.warning("Finished orphaned deployment %s as failed", command.deployment_id)
    return True


async def finish_orphans_or_raise_if_running(service_id: int, uow: AbstractUnitOfWork) -> None:
    """
    Must be called inside an open unit of work, after the service has been
    locked for deployment. Raises ``DeploymentAlreadyRunning`` if the service
    has an active deployment or ``DeploymentOrphanBacklog`` if the orphan
    candidate budget is exhausted. Otherwise stages orphan settlement in the
    current transaction. Nothing is mutated when the start is refused.
    """
    now = datetime.now(timezone.utc)
    orphan_ids: list[int] = []
    async for activity in views.unfinished_deployment_activity(service_id, uow):
        state = views.classify_unfinished_activity(
            activity.started, activity.last_activity, activity.has_open_steps, now
        )
        if state == "active":
            raise model.DeploymentAlreadyRunning(service_id=service_id, deployment_id=activity.id)
        if state == "orphaned":
            if len(orphan_ids) == views.ORPHAN_RECONCILE_BATCH_SIZE:
                raise model.DeploymentOrphanBacklog
            orphan_ids.append(activity.id)

    # Lock and reload the orphans: the deploy task may have finished a deployment
    # or reported a step since it was classified (finishing and step processing
    # take the deployment lock, not the service lock). Check all before staging,
    # so a refused start changes nothing.
    locked: list[model.Deployment] = []
    for orphan_id in orphan_ids:
        try:
            orphan = await get_deployment_for_update(orphan_id, uow)
        except views.DeploymentNotFound:
            continue
        if orphan.finished is not None:
            continue
        state = views.classify_unfinished_deployment(orphan, orphan.steps, datetime.now(timezone.utc))
        if state == "active":
            raise model.DeploymentAlreadyRunning(service_id=service_id, deployment_id=orphan_id)
        if state == "orphaned":
            locked.append(orphan)

    for orphan in locked:
        with suppress(Exception):
            logger.warning("Finishing orphaned deployment %s as failed before starting a new one", orphan.id)
        await stage_orphaned_deployment_finish(orphan, orphan.steps, uow)


async def start_deployment(command: commands.StartDeployment, uow: AbstractUnitOfWork):
    """
    Start a deployment. The list of deployment steps is fetched from the
    configuration of the service to deploy or the last successful deployment.
    """
    async with uow:
        # Single-flight per service: lock the service row so concurrent starts
        # for the same service are serialized, reconcile orphaned deployments and
        # refuse if another deployment is still active. The lock is held until
        # the commit below, which also makes the new deployment visible.
        await uow.services.lock_for_deployment(command.service_id)
        service = await uow.services.get(command.service_id)
        if command.service_token is not None:
            try:
                payload = auth.token_to_payload(command.service_token)
                if payload.get("type") != "service":
                    raise auth.InvalidCredentials("not a service token")
                current = await auth.service_from_payload(payload, uow, for_update=True)
                auth.token_to_payload(command.service_token)  # expiry after credential lock waits
                if current.id != command.service_id:
                    raise auth.InvalidCredentials("service changed")
                command.user, command.origin = current.user, current.origin
            except NoResultFound:
                raise auth.InvalidCredentials("credential owner no longer exists") from None
        await finish_orphans_or_raise_if_running(command.service_id, uow)

        # Plan inside this transaction: the public planning view opens its own
        # UOW, whose exit would roll back and release our service lock.
        previous_steps = await views.get_steps_from_last_deployment(service, uow)
        steps = (
            [model.Step.new_pending_from_old(step) for step in previous_steps]
            if previous_steps
            else await views.get_steps_to_do_from_service(service)
        )
        deployment = model.Deployment(
            service_id=command.service_id,
            origin=command.origin,
            user=command.user,
            context=command.context,
            started=datetime.now(timezone.utc),
            finished=None,
            steps=steps,
        )

        # Store the deployment and its planned steps in one transaction, before the
        # deploy task exists: the detached task may report its first step right
        # away and has to find the planned steps. The flush allocates the
        # deployment id while the service lock is still held.
        await uow.deployments.add(deployment)
        await uow.flush()
        deployment.prepare_steps()
        for step in deployment.steps:
            await uow.steps.add(step)
        await uow.commit()

        # start deployment task
        try:
            deployment.start_deployment_task(service)
        except Exception as e:
            # Without a deploy task nothing would ever finish the deployment, and it
            # would block the service until it counts as orphaned. Details stay in
            # the log: the step message is shown to users.
            deployment_id = deployment.id
            assert deployment_id is not None
            failed = await get_deployment_for_update(deployment_id, uow)
            message = f"The deploy task could not be started ({type(e).__name__}). See the fastdeploy service log."
            await stage_failed_deployment_finish(failed, model.LAUNCH_FAILED_STEP_NAME, message, uow)
            await uow.commit()
            with suppress(Exception):
                logger.exception("Could not start deploy task of deployment %s", deployment_id)
            raise model.DeploymentLaunchFailed(deployment_id) from e


def validate_deployment_authority(token: str | None, deployment_id: int) -> None:
    if token is not None and auth.deployment_id_from_token(token) != deployment_id:
        raise auth.InvalidCredentials("deployment credential changed")


async def process_step(command: commands.ProcessStep, uow: AbstractUnitOfWork):
    """
    Process a reported deployment step (progress or result).
    """
    # get the deployment that we are deploying from database
    step = model.Step(**command.model_dump(exclude={"deployment_token"}))
    async with uow:
        deployment = await get_deployment_for_update(command.deployment_id, uow)
        validate_deployment_authority(command.deployment_token, command.deployment_id)
        steps_to_update = deployment.process_step(step)
        for step in steps_to_update:
            await uow.steps.add(step)
        await uow.commit()


PUBLISH_EVENTS = events.ServiceDeleted | events.DeploymentStarted | events.DeploymentFinished | events.StepDeleted


async def publish_event(event: PUBLISH_EVENTS, publish: Callable):
    logger.info(
        "Publishing event=%s id=%s service_id=%s deployment_id=%s",
        type(event).__name__,
        getattr(event, "id", None),
        getattr(event, "service_id", None),
        getattr(event, "deployment_id", None),
    )
    await publish("broadcast", event)


async def update_deployed_services(event: events.DeploymentFinished):
    """
    Depending on which service was deployed, add a service to the
    list of deployed services or remove it.
    """
    pass


EVENT_HANDLERS = {
    events.ServiceDeleted: [publish_event],
    events.ServiceUpdated: [publish_event],
    events.DeploymentFinished: [publish_event, update_deployed_services],
    events.DeploymentStarted: [publish_event],
    events.StepDeleted: [publish_event],
    events.StepProcessed: [publish_event],
    events.UserCreated: [],
}  # type: dict[type[events.Event], list[Callable]]

COMMAND_HANDLERS = {
    commands.CreateUser: create_user,
    commands.DeleteService: delete_service,
    commands.SyncServices: sync_services,
    commands.RevokeServiceToken: revoke_service_token,
    commands.PurgeServiceTokens: purge_service_tokens,
    commands.StartDeployment: start_deployment,
    commands.FinishDeployment: finish_deployment,
    commands.FinishOrphanedDeployment: finish_orphaned_deployment,
    commands.ProcessStep: process_step,
}  # type: dict[type[commands.Command], Callable]
