"""The vector store closes its database only when no call is using it: anything else crashes the process (ISS-0426)."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

from pai.memory.vector_store import VectorStore


async def test_shutdown_waits_for_a_call_whose_caller_gave_up() -> None:
    order: list[str] = []
    started, go_on = threading.Event(), threading.Event()

    def count() -> int:
        started.set()
        go_on.wait(5)
        order.append("counted")
        return 1

    store = VectorStore("unused", "c", "m")
    store.collection = SimpleNamespace(count=count)
    store.client = SimpleNamespace(_system=SimpleNamespace(stop=lambda: order.append("closed")))
    asking = asyncio.create_task(store.count())
    await asyncio.to_thread(started.wait, 5)
    asking.cancel()

    closing = asyncio.create_task(store.shutdown())
    await asyncio.sleep(0.1)
    assert not closing.done() and order == []
    go_on.set()
    await asyncio.wait_for(closing, 5)
    assert order == ["counted", "closed"]
    assert await store.count() == 0, "and it can still be asked"
