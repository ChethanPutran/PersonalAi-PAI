"""The capability list a user is offered is cached; a switch flipped while it is being built must not be lost."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from pai.orchestration.capability_router import CapabilityRouter, CapabilityTarget


@pytest.mark.parametrize("whose", ["ana", None])
async def test_a_list_built_while_something_was_switched_is_not_kept(
    monkeypatch: pytest.MonkeyPatch, whose: str | None
) -> None:
    router = CapabilityRouter(MagicMock(), MagicMock())
    offered: dict[str, list[CapabilityTarget]] = {}
    reading, switched, builds = asyncio.Event(), asyncio.Event(), 0

    async def build(user_id: str) -> dict[str, list[CapabilityTarget]]:
        nonlocal builds
        builds += 1
        found = dict(offered)
        if builds == 1:
            reading.set()
            await switched.wait()
        return found

    monkeypatch.setattr(router, "_build_index", build)
    early = asyncio.create_task(router._get_index("ana"))
    await reading.wait()
    offered["box.note"] = []
    router.invalidate(whose)
    switched.set()
    assert await early == {}
    assert "box.note" in await router._get_index("ana"), "the next request sees what was switched on"
    await router._get_index("ana")
    assert builds == 2, "and an undisturbed list is kept"
