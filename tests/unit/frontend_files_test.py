"""The web interface below /static/ survives reloads and bookmarks of its pages.

The client router runs with base /static/, so the browser asks the server for
paths such as /static/deployments/5. These tests need no database: the client
does not run the app's lifespan and no request reaches a unit of work.
"""

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from starlette.routing import Mount

from deploy.entrypoints import fastapi_app as entrypoint

INDEX = b"<!doctype html><title>FastDeploy</title><div id=app></div>"
ASSET = b"console.log('synthetic bundle');"


@pytest.fixture
def frontend_dist(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_bytes(INDEX)
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "index-abc123.js").write_bytes(ASSET)
    (mount,) = [r for r in entrypoint.app.routes if isinstance(r, Mount) and r.path == "/static"]
    assert isinstance(mount.app, entrypoint.FrontendFiles)
    monkeypatch.setattr(mount.app, "all_directories", [str(tmp_path)])
    return tmp_path


@pytest_asyncio.fixture
async def client(frontend_dist):
    async with AsyncClient(transport=ASGITransport(app=entrypoint.app), base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/static/",
        "/static/index.html",
        "/static/login",
        "/static/deployments",
        "/static/deployments/5",
        "/static/services/3",
        "/static/deployments?serviceId=7",
        "/static/assets",
    ],
)
async def test_interface_pages_are_answered_with_index_html(client, path):
    response = await client.get(path)
    assert response.status_code == 200
    assert response.content == INDEX
    assert response.headers["content-type"].startswith("text/html")


@pytest.mark.asyncio
async def test_existing_files_are_served_unchanged(client):
    response = await client.get("/static/assets/index-abc123.js")
    head = await client.head("/static/assets/index-abc123.js")
    assert response.status_code == 200
    assert response.content == ASSET
    assert "javascript" in response.headers["content-type"]
    assert head.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/static/assets/missing.js", "/static/favicon.ico", "/static/deployments/5.json"])
async def test_missing_files_with_an_extension_stay_404(client, path):
    response = await client.get(path)
    assert response.status_code == 404
    assert response.content != INDEX


@pytest.mark.asyncio
async def test_only_get_and_head_reach_the_interface(client):
    response = await client.post("/static/deployments/5")
    assert response.status_code == 405


@pytest.mark.asyncio
async def test_start_page_redirects_into_the_interface(client):
    response = await client.get("/")
    assert response.status_code == 307
    assert response.headers["location"] == "/static/"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/deployments/", "/services/", "/steps/"])
async def test_api_routes_are_unchanged(client, path):
    response = await client.get(path)
    assert response.status_code == 401
    assert response.headers["content-type"] == "application/json"
