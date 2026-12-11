"""Smoke checks for the JSON contracts in a frozen runtime install."""

import json
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from deploy.adapters.websocket import ConnectionManager
from deploy.domain.events import StepProcessed
from deploy.entrypoints.fastapi_app import app


def test_runtime_omits_orjson() -> None:
    with pytest.raises(PackageNotFoundError):
        version("orjson")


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
