import logging
from contextlib import suppress
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from jwt import InvalidTokenError
from sqlalchemy.exc import NoResultFound

from ... import views
from ...auth import InvalidCredentials
from ...config import settings
from ...domain import commands, events, model
from ...restore import validate_restore_context
from ...tasks import DeploymentContext
from ..dependencies import (
    OAUTH2_SCHEME,
    credentials_exception,
    get_current_active_deployment,
    get_current_active_service,
    get_current_active_user,
)
from ..helper_models import (
    POSTGRES_INTEGER_MAX,
    Bus,
    DeploymentWithDetailsUrl,
    DeploymentWithResult,
    DeploymentWithSteps,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/deployments",
    tags=["deployments"],
    responses={404: {"description": "Not found"}},
)


async def reconcile_orphaned_deployments(bus: Bus) -> None:
    """Finish a bounded batch of orphaned deployments as failed for history reads."""
    orphaned_ids = await views.get_orphaned_unfinished_deployment_ids(bus.uow)
    for orphaned_id in orphaned_ids:
        await bus.handle(commands.FinishOrphanedDeployment(deployment_id=orphaned_id))


@router.get("/", dependencies=[Depends(get_current_active_user)])
async def get_deployments(
    bus: Bus = Depends(),
    limit: int = Query(50, ge=1, le=200),
    before_id: int | None = Query(None, ge=1, le=POSTGRES_INTEGER_MAX),
    service_id: int | None = Query(None, ge=1, le=POSTGRES_INTEGER_MAX),
) -> list[DeploymentWithResult]:
    """
    Get a bounded deployment history page, ordered by descending id.

    Each row carries ``result``: ``running``, ``succeeded``, ``failed`` or ``incomplete``.
    """
    await reconcile_orphaned_deployments(bus)
    page = await views.get_all_deployments(bus.uow, limit=limit, before_id=before_id, service_id=service_id)
    return [DeploymentWithResult(**deployment.model_dump(), result=result) for deployment, result in page]


@router.get("/{deployment_id}")
async def get_deployment_details(
    deployment_id: int,
    bus: Bus = Depends(),
    service: model.Service = Depends(get_current_active_service),
) -> DeploymentWithSteps:
    """
    Fetch details of a deployment including the steps. Needs to be authenticated
    with a service token for the service which is associated with the deployment.
    Unknown deployments, integer ids outside the storage range, and deployments
    of other services all return 404.
    """
    not_found = HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Deployment not found")
    if not 1 <= deployment_id <= POSTGRES_INTEGER_MAX:
        raise not_found
    try:
        deployment = await views.get_deployment_with_steps(deployment_id, bus.uow)
    except views.DeploymentNotFound as e:
        raise not_found from e
    if service.id is None or service.id != deployment.service_id:
        with suppress(Exception):
            logger.info("service %s requested deployment %s of another service", service.id, deployment_id)
        raise not_found

    # Classify the authorized snapshot. The command rechecks under locks before writing.
    is_orphaned = views.deployment_is_orphaned(deployment, deployment.steps, datetime.now(timezone.utc))
    if is_orphaned and await bus.handle(commands.FinishOrphanedDeployment(deployment_id=deployment_id)):
        deployment = await views.get_deployment_with_steps(deployment_id, bus.uow)
    return DeploymentWithSteps(**deployment.model_dump())


@router.put("/finish/")
async def finish_deployment(
    token: str = Depends(OAUTH2_SCHEME),
    deployment: model.Deployment = Depends(get_current_active_deployment),
    bus: Bus = Depends(),
) -> dict:
    """
    Finish a deployment. Need to be authenticated with a deployment token.
    """
    if deployment.id is None:
        # this cannot happen -> it's just a type guard for command
        raise HTTPException(status_code=404, detail="Deployment not found")
    cmd = commands.FinishDeployment(deployment_id=deployment.id, deployment_token=token)
    try:
        await bus.handle(cmd)
    except (InvalidCredentials, InvalidTokenError):
        raise credentials_exception() from None
    except views.DeploymentNotFound as e:
        raise HTTPException(status_code=404, detail="Deployment not found") from e
    return {"detail": f"Deployment {deployment.id} finished"}


@router.post(
    "/",
    responses={
        409: {"description": "Another deployment is still running or the service has an orphan backlog"},
        413: {"description": "The deployment context is too large"},
        422: {"description": "Invalid context or restore input outside the service storage policy"},
        500: {"description": "The deploy task could not be started; the deployment was finished as failed"},
    },
)
async def start_deployment(
    request: Request,
    token: str = Depends(OAUTH2_SCHEME),
    context: DeploymentContext = DeploymentContext(env={}),  # noqa: B008 -- FastAPI copies body defaults per request
    service: model.Service = Depends(get_current_active_service),
    bus: Bus = Depends(),
) -> DeploymentWithDetailsUrl:
    """
    Start a new deployment. Needs to be authenticated with a service token. Invoked
    by frontend or github action. The service token is used to get the current
    service from the database.

    Only one deployment per service may run at a time: if the service still has
    an active deployment, the request is rejected with 409 Conflict and the
    response detail names the running deployment id.

    If the service has more than one repair batch of orphan candidates, the
    request is rejected with 409 Conflict. Reconcile them through deployment
    history reads before retrying.

    If the deploy task cannot be started, the new deployment is finished as
    failed (it does not block the next start) and the request is answered with
    500; the response detail names the failed deployment id.

    The context is stored, passed to the deploy script and sent to every
    websocket client, so its JSON encoding is limited to
    `DEPLOYMENT_CONTEXT_MAX_BYTES`; a larger one is rejected with 413.
    """
    if service.id is None:
        # this cannot happen -> it's just a type guard
        raise HTTPException(status_code=404, detail="Service not found")

    context_size = len(context.model_dump_json().encode("utf-8"))
    if context_size > settings.deployment_context_max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=(
                f"Deployment context is too large: {context_size} bytes, "
                f"at most {settings.deployment_context_max_bytes} are allowed"
            ),
        )

    try:
        validate_restore_context(service.name, context.env)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e

    # register deployment started handler to get the deployment_id
    class DeploymentStartedHandler:
        event: events.DeploymentStarted

        async def __call__(self, event: events.DeploymentStarted):
            self.event = event

    handle_deployment_started = DeploymentStartedHandler()

    cmd = commands.StartDeployment(
        service_id=service.id,
        origin=service.origin,
        user=service.user,
        context=context.model_dump(),
        service_token=token,
    )
    started_handlers = bus.event_handlers[events.DeploymentStarted]
    started_handlers.append(handle_deployment_started)
    try:
        await bus.handle(cmd)
    except (InvalidCredentials, InvalidTokenError):
        raise credentials_exception() from None
    except model.DeploymentAlreadyRunning as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": f"Deployment {e.deployment_id} is still running for service {service.name}",
                "deployment_id": e.deployment_id,
            },
        ) from e
    except model.DeploymentOrphanBacklog as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "orphan_backlog",
                "message": "Reconcile orphaned deployments with GET /deployments/ using a user token, then retry.",
            },
        ) from e
    except model.DeploymentLaunchFailed as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "message": f"Deploy task of deployment {e.deployment_id} could not be started",
                "deployment_id": e.deployment_id,
            },
        ) from e
    except NoResultFound as e:
        raise HTTPException(status_code=404, detail="Service not found") from e
    finally:
        started_handlers.remove(handle_deployment_started)

    started_event = handle_deployment_started.event
    # convert to string because url_for returns a URL and pydantic does not like that
    details_url = str(request.url_for("get_deployment_details", deployment_id=str(started_event.id)))
    return DeploymentWithDetailsUrl(**started_event.model_dump(), details=details_url)
