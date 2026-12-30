"""Several devices offer one tool: whose description the planner is shown must not change with a restart (ISS-0516)."""

import asyncio
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

from tests.planning.live import harness


def _described(tmp: Path, devices: Iterable[tuple[Any, ...]], enabled: list[str]) -> dict[str, dict[str, Any]]:
    async def run() -> dict[str, dict[str, Any]]:
        router = await harness.build_router(tmp, tuple(devices))
        router._user_enabled_plugin_ids = AsyncMock(return_value=enabled)  # in this order, as a set might give them
        return await router.describe_capabilities_with_schema(harness.USER_ID)

    return asyncio.run(run())


def test_the_order_of_plugins_and_devices_changes_nothing(tmp_path: Path) -> None:
    enabled = sorted(harness.USER_ENABLED_PLUGINS)
    one = _described(tmp_path, harness.DEVICES, enabled)
    other = _described(tmp_path, reversed(harness.DEVICES), enabled[::-1])
    assert any(len(entry["targets"]) > 1 for entry in one.values())
    assert list(one) == list(other)
    assert one == other
