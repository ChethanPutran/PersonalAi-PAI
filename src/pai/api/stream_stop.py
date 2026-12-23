"""Wait for a stream's next item, but wake at once when the server starts shutting down.

Long-lived streams (SSE bodies, WebSocket pumps) wait for their next event with a timeout so they can send
keep-alives. Checking ``context.shutting_down`` only between those waits left an idle stream asleep for up to a
whole slice after shutdown began, and the shutdown report then listed it as a task still running (ISS-0445).
``wait_or_stop`` races the wait against the shutdown event, so an idle stream ends as soon as it is told to.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable
from typing import Any


async def wait_or_stop[T](waiter: Awaitable[T], *, timeout: float | None, stop: asyncio.Event | None) -> T | None:
    """The result of ``waiter``, or ``None`` when ``timeout`` passed or ``stop`` was set first.

    ``waiter`` is cancelled when it loses, so it must be safe to cancel (``Queue.get`` and
    ``Condition.wait_for`` are: an item is only taken by a wait that completes). A result that is ready in the
    same moment as ``stop`` is still returned, so nothing already dequeued is dropped.
    """
    task: asyncio.Future[T] = asyncio.ensure_future(waiter)
    if stop is None:
        done, _ = await asyncio.wait({task}, timeout=timeout)
    else:
        stopper: asyncio.Future[bool] = asyncio.ensure_future(stop.wait())
        racers: set[asyncio.Future[Any]] = {task, stopper}  # Any: the two futures have different result types
        done, _ = await asyncio.wait(racers, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        if not stopper.done():
            stopper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await stopper
    if task in done:
        return task.result()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    if task.cancelled():
        return None
    return task.result()  # finished while being cancelled: keep the item rather than lose it
