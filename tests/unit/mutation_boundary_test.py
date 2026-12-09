"""Production HTTP mutation errors with synthetic in-memory records."""

from unittest.mock import AsyncMock, Mock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import OperationalError

from deploy.config import settings
from deploy.domain import commands
from deploy.entrypoints import fastapi_app

pytestmark = [pytest.mark.asyncio, pytest.mark.db("in_memory")]


@pytest.mark.parametrize("operation", ["delete", "finish", "start"])
async def test_commit_failure_is_server_error(
    operation,
    app,
    bus,
    service_in_db,
    deployment_in_db,
    valid_access_token_in_db,
    valid_service_token_in_db,
    valid_deploy_token_in_db,
    monkeypatch,
):
    commit = AsyncMock(side_effect=OperationalError("synthetic-private-query", {}, Exception("synthetic-secret")))
    monkeypatch.setattr(bus.uow, "commit", commit)
    monkeypatch.setattr(settings, "service_token_admin_users", ["user"])
    if operation == "delete":
        # An existing finished deployment does not block deletion.
        deployment_in_db.finished = deployment_in_db.started
        method, url, token = "DELETE", f"/services/{service_in_db.id}", valid_access_token_in_db
    elif operation == "finish":
        method, url, token = "PUT", "/deployments/finish/", valid_deploy_token_in_db
    else:
        deployment_in_db.finished = deployment_in_db.started
        method, url, token = "POST", "/deployments/", valid_service_token_in_db
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        response = await client.request(method, url, headers={"Authorization": f"Bearer {token}"})
    assert commit.await_count == 1  # the injected fault actually ran
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}


async def test_private_error_response_survives_logging_failure(app, monkeypatch):
    async def broken_service():
        raise RuntimeError("synthetic private backend detail")

    monkeypatch.setattr(app.router, "routes", app.router.routes.copy())
    app.add_api_route("/deployments/synthetic-error", broken_service, methods=["POST"])
    error = Mock(side_effect=OSError("synthetic logging failure"))
    monkeypatch.setattr(fastapi_app.logger, "error", error)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/deployments/synthetic-error")

    error.assert_called_once_with("request_failed category=%s", "RuntimeError")
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.headers["Vary"] == "Authorization"


async def test_delete_missing_service_is_still_404(app, valid_access_token_in_db, monkeypatch):
    monkeypatch.setattr(settings, "service_token_admin_users", ["user"])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.delete(
            "/services/987", headers={"Authorization": f"Bearer {valid_access_token_in_db}"}
        )
    assert response.status_code == 404
    assert response.json() == {"detail": "Service does not exist"}


async def test_missing_finish_after_authentication_is_still_404(app, bus, valid_deploy_token_in_db, monkeypatch):
    # A row may disappear between token resolution and the mutation.
    from deploy import views

    handle = AsyncMock(side_effect=views.DeploymentNotFound(1))
    monkeypatch.setitem(bus.command_handlers, commands.FinishDeployment, handle)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.put(
            "/deployments/finish/", headers={"Authorization": f"Bearer {valid_deploy_token_in_db}"}
        )
    assert response.status_code == 404


async def test_missing_service_after_authentication_is_404(app, bus, valid_service_token_in_db, monkeypatch):
    from sqlalchemy.exc import NoResultFound

    handle = AsyncMock(side_effect=NoResultFound())
    monkeypatch.setitem(bus.command_handlers, commands.StartDeployment, handle)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/deployments/", headers={"Authorization": f"Bearer {valid_service_token_in_db}"})
    handle.assert_awaited_once()
    assert response.status_code == 404
    assert response.json() == {"detail": "Service not found"}
