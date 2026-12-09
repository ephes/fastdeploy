"""CORS answers only explicitly configured origins; same-origin use needs none."""

import pytest
from httpx import ASGITransport, AsyncClient

from deploy.config import settings

pytestmark = [pytest.mark.asyncio, pytest.mark.db("in_memory")]

DEV_ORIGIN = "http://localhost:5173"
PREFLIGHT = {"access-control-request-method": "GET", "access-control-request-headers": "authorization"}


def vary(response) -> set[str]:
    return {value.strip().lower() for value in response.headers.get("vary", "").split(",")}


async def requests_from(app, origin, token):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        preflight = await client.options("/services/", headers={"origin": origin, **PREFLIGHT})
        response = await client.get("/services/", headers={"origin": origin, "authorization": f"Bearer {token}"})
    return preflight, response


@pytest.mark.parametrize("origin", ["http://localhost", DEV_ORIGIN, "https://deploy.staging.wersdoerfer.de"])
async def test_default_grants_no_cross_origin_access(app, valid_access_token_in_db, monkeypatch, origin):
    monkeypatch.setattr(settings, "origins", [])
    preflight, response = await requests_from(app, origin, valid_access_token_in_db)
    assert preflight.status_code != 200
    assert response.status_code == 200
    for answer in (preflight, response):
        assert not any(name.startswith("access-control-") for name in answer.headers)


@pytest.mark.parametrize("origins", [[], [DEV_ORIGIN]])
async def test_same_origin_works_as_before(app, valid_access_token_in_db, monkeypatch, origins):
    monkeypatch.setattr(settings, "origins", origins)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            "/services/", headers={"origin": "http://test", "authorization": f"Bearer {valid_access_token_in_db}"}
        )
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


async def test_explicit_origin_gets_preflight_and_response_headers(app, valid_access_token_in_db, monkeypatch):
    monkeypatch.setattr(settings, "origins", [DEV_ORIGIN])
    preflight, response = await requests_from(app, DEV_ORIGIN, valid_access_token_in_db)
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == DEV_ORIGIN
    assert preflight.headers["access-control-allow-credentials"] == "true"
    assert "authorization" in preflight.headers["access-control-allow-headers"].lower()
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == DEV_ORIGIN
    assert response.headers["access-control-allow-credentials"] == "true"
    # The private response policy keeps the CORS variation.
    assert {"origin", "authorization"} <= vary(response)
    assert response.headers["cache-control"] == "private, no-store"


async def test_explicit_origin_does_not_admit_others(app, valid_access_token_in_db, monkeypatch):
    monkeypatch.setattr(settings, "origins", [DEV_ORIGIN])
    preflight, response = await requests_from(app, "http://localhost", valid_access_token_in_db)
    assert preflight.status_code == 400
    assert "access-control-allow-origin" not in preflight.headers
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers
