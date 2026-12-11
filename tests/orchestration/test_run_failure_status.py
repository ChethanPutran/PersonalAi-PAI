"""A request that raises still ends its chat.status stream with `failed` (clients wait for an end)."""
import pytest

from pai.event_bus.events import EventType
from pai.orchestration.orchestrator import TaskOrchestrator


async def test_a_raising_request_publishes_failed_and_still_raises():
    orch = object.__new__(TaskOrchestrator)
    orch._initialized = True
    seen = []
    orch._emit = lambda event_type, data: seen.append((event_type, data))

    with pytest.raises(ValueError):
        await orch.run(user_id="u", goal="   ", session_id="s1", request_id="r1")

    assert seen == [(EventType.CHAT_STATUS,
                     {"session_id": "s1", "request_id": "r1", "stage": "failed", "message": "Failed"})]
