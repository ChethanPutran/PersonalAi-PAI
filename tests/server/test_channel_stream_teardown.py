"""A viewer of a log stream that vanishes at the worst moment: it is always taken off the channel (ISS-0414)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import anyio
import pytest
from starlette.websockets import WebSocket, WebSocketDisconnect

from pai.api.routes.channels import channel_stream


class Channels:
    """The channel service, with one viewer and nothing to send."""

    def __init__(self) -> None:
        self.viewers: list[object] = []

    def redeem(self, ticket: str, channel_id: str) -> str:
        return "ana"

    async def attach(self, user_id: str, channel_id: str, *, from_seq: int) -> object:
        viewer = SimpleNamespace(next=asyncio.Event().wait)
        self.viewers.append(viewer)
        return viewer

    async def detach(self, channel_id: str, viewer: object) -> None:
        await asyncio.sleep(0)  # the real one waits for a lock
        self.viewers.remove(viewer)


class Socket:
    """A browser that leaves as soon as it is connected."""

    query_params = {"ticket": "t"}

    def __init__(self, channels: Channels) -> None:
        self.app = SimpleNamespace(state=SimpleNamespace(context=SimpleNamespace(channels=channels)))

    async def accept(self) -> None: ...

    async def close(self, **_: Any) -> None: ...

    async def receive_text(self) -> str:
        raise WebSocketDisconnect(1000)


@pytest.mark.parametrize("steps", range(3, 12))
async def test_a_viewer_is_taken_off_whenever_the_server_cancels_the_stream(steps: int) -> None:
    channels = Channels()
    scope = anyio.CancelScope()

    async def handler() -> None:
        with scope:  # how the server (and the test client) ends a handler; it must not see a foreign cancellation
            await channel_stream(cast(WebSocket, Socket(channels)), "c1")

    task = asyncio.create_task(handler())
    for _ in range(steps):
        await asyncio.sleep(0)
    scope.cancel()
    await task
    for _ in range(3):
        await asyncio.sleep(0)
    assert channels.viewers == []
