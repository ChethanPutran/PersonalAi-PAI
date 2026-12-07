"""ServerExecutor never reports success for something it did not run."""
from __future__ import annotations

import pytest

from pai.executors.server import ServerExecutor


@pytest.mark.asyncio
@pytest.mark.parametrize("task", [
    {"type": "one_shot", "capability": "mystery.thing"},
    {"type": "one_shot", "capability": "browser.navigate", "plugin": "browser_linux"},   # a device plugin, not ours
])
async def test_a_capability_with_no_handler_fails_instead_of_faking_success(task):
    ex = ServerExecutor(device_manager=None)
    await ex.start()
    r = await ex.execute_task(task)
    assert r["status"] == "failed"
    assert "no_handler_for_capability" in r["error"] and task["capability"] in r["error"]
    assert r["retryable"] is False
