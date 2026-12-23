"""Runs PAI's own MCP servers inside this process and gives HTTP clients a way to reach them.

To the rest of PAI such a server is like any other: an address, a sign-in, tools. The address ends in ``.pai.invalid``, a
name that never exists on a network, and a client reaches it only through ``mounts``: nothing else on this machine or
outside it can call the server.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import AsyncExitStack

import httpx2
from starlette.applications import Starlette

LOCAL_SUFFIX = ".pai.invalid"


class LocalServers:
    """The running servers. ``apps``: origin (``https://name.pai.invalid``) -> its web application."""

    def __init__(self, apps: Mapping[str, Starlette]) -> None:
        self._apps = apps
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    @property
    def mounts(self) -> dict[str, httpx2.AsyncBaseTransport]:
        """For ``httpx2.AsyncClient(mounts=...)``: these addresses go to the servers here, all others to the network."""
        return {origin: httpx2.ASGITransport(app=app) for origin, app in self._apps.items()}

    async def start(self) -> None:
        """Start all of them; raises when one cannot start."""
        started: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._stop.clear()
        self._task = asyncio.create_task(self._run(started), name="integrations.local_servers")
        await started

    async def shutdown(self) -> None:
        """Stop them. Safe to call when they never started."""
        self._stop.set()
        if self._task is not None:
            await self._task
            self._task = None

    async def _run(self, started: asyncio.Future[None]) -> None:
        # One task opens and closes the servers, because their task groups demand it.
        try:
            async with AsyncExitStack() as stack:
                for app in self._apps.values():
                    await stack.enter_async_context(app.router.lifespan_context(app))
                started.set_result(None)
                await self._stop.wait()
        except Exception as err:
            if started.done():
                raise
            started.set_exception(err)
