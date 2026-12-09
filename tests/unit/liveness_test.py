import pytest
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient

from deploy.entrypoints import fastapi_app as entrypoint


class UnreadableSettings:
    def __getattr__(self, name):
        raise AssertionError(f"liveness read settings.{name}")


def liveness_route() -> APIRoute:
    (route,) = [r for r in entrypoint.app.routes if isinstance(r, APIRoute) and r.path == entrypoint.LIVENESS_PATH]
    return route


def test_liveness_route_has_no_dependencies():
    """No database session, bus, authentication or settings dependency can run for the probe."""
    route = liveness_route()
    assert route.methods == {"GET", "HEAD"}
    assert route.dependant.dependencies == []
    assert route.dependant.query_params == route.dependant.header_params == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers, root_path", [({}, ""), ({"Authorization": "Bearer not-a-token"}, ""), ({}, "/fastdeploy")]
)
async def test_liveness_answers_without_database_or_credentials(monkeypatch, headers, root_path):
    # The client does not run the app's lifespan: no database engine exists.
    # Any settings read on the way through the middleware fails the request.
    monkeypatch.setattr(entrypoint, "settings", UnreadableSettings())
    transport = ASGITransport(app=entrypoint.app, root_path=root_path)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"{root_path}/livez", headers=headers)
        head = await client.head(f"{root_path}/livez")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["cache-control"] == "no-store"
    assert head.status_code == 200
    assert head.content == b""


@pytest.mark.asyncio
async def test_liveness_refuses_mutations_and_stays_out_of_the_schema():
    async with AsyncClient(transport=ASGITransport(app=entrypoint.app), base_url="http://test") as client:
        post = await client.post("/livez")
        openapi = await client.get("/openapi.json")
    assert post.status_code == 405
    assert "/livez" not in openapi.json()["paths"]


@pytest.mark.asyncio
async def test_docs_probe_keeps_working_during_the_transition():
    async with AsyncClient(transport=ASGITransport(app=entrypoint.app), base_url="http://test") as client:
        response = await client.get("/docs")
    assert response.status_code == 200
    assert "swagger" in response.text.lower()
