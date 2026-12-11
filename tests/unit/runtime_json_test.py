"""Smoke checks for the JSON contracts in a frozen runtime install."""

import json
import re
from datetime import datetime, timezone
from importlib.metadata import requires
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import tomllib
from httpx import ASGITransport, AsyncClient

from deploy.adapters.websocket import ConnectionManager
from deploy.domain.events import StepProcessed
from deploy.entrypoints.fastapi_app import app


def test_runtime_omits_orjson() -> None:
    # Check the declared and locked dependencies, not the local environment,
    # which can keep packages from earlier installs.
    declared = {
        re.split(r"[\s<>=!~;\[(]", requirement, maxsplit=1)[0].lower() for requirement in requires("fastdeploy") or []
    }
    assert "orjson" not in declared
    lock = tomllib.loads((Path(__file__).parents[2] / "uv.lock").read_text(encoding="utf-8"))
    assert "orjson" not in {package["name"] for package in lock["package"]}


@pytest.mark.asyncio
async def test_runtime_json_contracts() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/livez")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}

    manager = ConnectionManager()
    socket = AsyncMock()
    client_id = uuid4()
    await manager.connect(client_id, socket)
    manager.active_connections[client_id] = socket
    event = StepProcessed(
        id=1,
        deployment_id=2,
        name="build",
        state="running",
        message="Grün",
        started=datetime(2026, 12, 1, tzinfo=timezone.utc),
        finished=None,
    )
    await manager.broadcast(event)
    socket.send_text.assert_awaited_once()
    assert json.loads(socket.send_text.await_args.args[0]) == {
        "type": "step",
        "id": 1,
        "deployment_id": 2,
        "name": "build",
        "state": "running",
        "message": "Grün",
        "started": "2026-12-01T00:00:00Z",
        "finished": None,
        "deleted": False,
    }
