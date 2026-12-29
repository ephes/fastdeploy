"""The other websocket tests call the app directly; only a real server needs uvicorn's websocket library."""

import asyncio
import socket

import pytest
import uvicorn
from websockets.asyncio.client import connect


async def echo(scope, receive, send):
    assert (await receive())["type"] == "websocket.connect"
    await send({"type": "websocket.accept"})
    message = await receive()
    await send({"type": "websocket.send", "text": message["text"]})
    await send({"type": "websocket.close", "code": 1000})


@pytest.mark.asyncio
async def test_installed_uvicorn_serves_websockets():
    server = uvicorn.Server(uvicorn.Config(echo, lifespan="off", log_config=None))
    with socket.create_server(("127.0.0.1", 0)) as listener:  # listens already: the client needs no wait
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with connect(f"ws://127.0.0.1:{listener.getsockname()[1]}", proxy=None) as client:
                await client.send("hello")
                assert await client.recv() == "hello"
        finally:
            server.should_exit = True
            await serving
