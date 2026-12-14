"""CapabilityResolver.get_status returns data, not un-awaited coroutines (ISS-0047)."""

from __future__ import annotations

from typing import Any, cast

from pai.orchestration.capability_resolver import CapabilityResolver


class _Part:
    def __init__(self, name: str) -> None:
        self._name = name

    async def get_status(self, *, user_id: str | None = None) -> dict[str, Any]:
        return {"name": self._name, "user": user_id}


async def test_status_holds_the_awaited_results() -> None:
    resolver = CapabilityResolver(plugin_manager=cast(Any, _Part("pm")), capability_router=cast(Any, _Part("router")))
    assert await resolver.get_status(user_id="u1") == {
        "plugin_manager": {"name": "pm", "user": "u1"},
        "capability_router": {"name": "router", "user": "u1"},
    }
