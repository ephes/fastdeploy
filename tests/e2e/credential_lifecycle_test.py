"""Credential boundaries through HTTP, using synthetic in-memory records."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from urllib.parse import quote

import pytest
from httpx import ASGITransport, AsyncClient

from deploy.auth import token_to_payload
from deploy.config import settings
from deploy.domain import model

pytestmark = [pytest.mark.asyncio, pytest.mark.db("in_memory")]


@pytest.mark.parametrize("jti_known", [True, False])
@pytest.mark.parametrize("admins", [[], ["another-admin"]])
async def test_non_admin_cannot_revoke_or_probe_service_tokens(
    app, bus, valid_access_token_in_db, valid_service_token_in_db, monkeypatch, jti_known, admins
):
    monkeypatch.setattr(settings, "service_token_admin_users", admins)
    jti = token_to_payload(valid_service_token_in_db)["jti"]
    async with bus.uow:
        record = await bus.uow.service_tokens.get_by_jti(jti)
    with patch.object(bus, "handle", wraps=bus.handle) as handle:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.delete(
                f"/service-token/{jti if jti_known else 'unknown'}",
                headers={"authorization": f"Bearer {valid_access_token_in_db}"},
            )
    assert response.status_code == 403
    assert response.json() == {"detail": "Service token revocation requires an administrator"}
    handle.assert_not_called()
    assert record.revoked_at is None


@pytest.mark.parametrize("jti", ["é" * 65, "invalid\x00id"], ids=["too-long", "nul"])
@pytest.mark.parametrize("is_admin", [True, False])
async def test_revocation_refuses_invalid_jti_before_lookup(
    app, bus, valid_access_token_in_db, monkeypatch, jti, is_admin
):
    monkeypatch.setattr(settings, "service_token_admin_users", ["user"] if is_admin else [])
    repository = bus.uow.service_tokens
    with patch.object(repository, "get_by_jti", wraps=repository.get_by_jti) as lookup:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.delete(
                f"/service-token/{quote(jti, safe='')}",
                headers={"authorization": f"Bearer {valid_access_token_in_db}"},
            )

    lookup.assert_not_called()
    if is_admin:
        assert response.status_code == 404
        assert response.json() == {"detail": "Service token not found"}
    else:
        assert response.status_code == 403
        assert response.json() == {"detail": "Service token revocation requires an administrator"}


async def test_admin_can_revoke_legacy_jti_at_storage_limit(app, bus, valid_access_token_in_db, monkeypatch):
    monkeypatch.setattr(settings, "service_token_admin_users", ["user"])
    jti = " Legacy-" + "é" * 55 + " "
    now = datetime.now(UTC)
    async with bus.uow as uow:
        await uow.service_tokens.add(
            model.ServiceToken(
                jti=jti, service="fixture", user="user", issued_at=now, expires_at=now + timedelta(days=1)
            )
        )
        await uow.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.delete(
            f"/service-token/{quote(jti, safe='')}", headers={"authorization": f"Bearer {valid_access_token_in_db}"}
        )

    assert response.status_code == 200
    assert response.json()["jti"] == jti


async def test_admin_revocation_is_idempotent(app, valid_access_token_in_db, valid_service_token_in_db, monkeypatch):
    monkeypatch.setattr(settings, "service_token_admin_users", ["user"])
    jti = token_to_payload(valid_service_token_in_db)["jti"]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.delete(
            f"/service-token/{jti}", headers={"authorization": f"Bearer {valid_access_token_in_db}"}
        )
        second = await client.delete(
            f"/service-token/{jti}", headers={"authorization": f"Bearer {valid_access_token_in_db}"}
        )
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()


@pytest.mark.parametrize("credential_type", ["service", "deployment"])
async def test_revocation_refuses_non_user_credentials(
    app, bus, valid_service_token_in_db, valid_deploy_token_in_db, credential_type, monkeypatch
):
    monkeypatch.setattr(settings, "service_token_admin_users", ["user"])
    credential = valid_service_token_in_db if credential_type == "service" else valid_deploy_token_in_db
    with patch.object(bus, "handle", wraps=bus.handle) as handle:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.delete("/service-token/unknown", headers={"authorization": f"Bearer {credential}"})
    assert response.status_code == 401
    handle.assert_not_called()


def assert_private_response(response):
    assert response.headers["cache-control"] == "private, no-store"
    assert "authorization" in {value.strip().lower() for value in response.headers["vary"].split(",")}


async def test_secret_bearing_http_responses_are_not_stored(
    app, service_in_db, deployed_service_in_db, valid_access_token_in_db, user_in_db, password, monkeypatch
):
    from deploy.auth import create_access_token

    monkeypatch.setattr(settings, "service_token_admin_users", ["user"])
    config_credential = create_access_token({"type": "config"}, timedelta(minutes=5))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        responses = [
            await client.post("/token", data={"username": user_in_db.name, "password": password}),
            await client.post(
                "/service-token",
                json={"service": service_in_db.name, "origin": "fixture"},
                headers={"authorization": f"Bearer {valid_access_token_in_db}"},
            ),
            await client.get("/services/", headers={"authorization": f"Bearer {valid_access_token_in_db}"}),
            await client.get("/deployed-services/", headers={"authorization": f"Bearer {config_credential}"}),
        ]
    for response in responses:
        assert response.status_code == 200
        assert_private_response(response)
    assert responses[0].json()["access_token"]
    assert responses[1].json()["service_token"]
    assert responses[2].json()[0]["data"] == service_in_db.data
    assert responses[3].json()[0]["config"] == deployed_service_in_db.config


@pytest.mark.parametrize("path", ["/services/", "/deployed-services/", "/service-token", "/token"])
async def test_secret_response_policy_includes_authentication_errors(app, path):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        if path == "/token":
            response = await client.post(path, data={"username": "unknown", "password": "wrong"})
        elif path == "/service-token":
            response = await client.post(path, json={"service": "fixture", "origin": "fixture"})
        else:
            response = await client.get(path)
    assert response.status_code == 401
    assert_private_response(response)


async def test_config_response_rechecks_same_credentials_after_expiry(app, deployed_service_in_db, monkeypatch):
    from deploy import auth
    from deploy.auth import create_access_token

    credential = create_access_token({"type": "config"}, timedelta(minutes=5))
    headers = {"authorization": f"Bearer {credential}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.get("/deployed-services/", headers=headers)
        assert first.status_code == 200
        assert_private_response(first)

        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(UTC) + timedelta(minutes=10)

        monkeypatch.setattr(auth, "datetime", Later)
        second = await client.get("/deployed-services/", headers=headers)
    assert second.status_code == 401
    assert_private_response(second)
    assert "config" not in second.text


async def test_private_response_policy_preserves_cors_vary(app, valid_access_token_in_db, monkeypatch):
    monkeypatch.setattr(settings, "origins", ["http://localhost:5173"])
    headers = {"authorization": f"Bearer {valid_access_token_in_db}", "origin": settings.origins[0]}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/services/", headers=headers)
    assert response.status_code == 200
    assert_private_response(response)
    assert "origin" in {value.strip().lower() for value in response.headers["vary"].split(",")}


@pytest.mark.parametrize("path", ["/deployments/", "/deployments/1", "/steps/?deployment_id=1", "/steps/1"])
async def test_deployment_read_errors_are_private(app, path):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(path)
    assert response.status_code in {401, 404, 405}
    assert_private_response(response)


async def test_deployment_reads_and_backend_failure_are_private(
    app, bus, deployment_in_db, valid_access_token_in_db, valid_service_token_in_db
):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for path in ["/deployments/", f"/deployments/{deployment_in_db.id}", "/steps/?deployment_id=1"]:
            credential = valid_service_token_in_db if path.startswith("/deployments/1") else valid_access_token_in_db
            response = await client.get(path, headers={"authorization": f"Bearer {credential}"})
            assert response.status_code == 200
            assert_private_response(response)
        with patch.object(bus.uow.deployments, "get", side_effect=RuntimeError("synthetic failure")):
            response = await client.get(
                f"/deployments/{deployment_in_db.id}", headers={"authorization": f"Bearer {valid_service_token_in_db}"}
            )
        assert response.status_code == 500
        assert_private_response(response)
        response = await client.get("/static/missing.txt")
        assert "no-store" not in response.headers.get("cache-control", "")
