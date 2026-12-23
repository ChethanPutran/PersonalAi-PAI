"""Shared by the skill tests."""

from __future__ import annotations

from typing import Any

import pytest


@pytest.fixture
def quiet_reply(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The one model call of a run of fixed steps is its reply: replaced here, and every planner call is an error."""
    from pai.orchestration.orchestrator import TaskOrchestrator
    from pai.planning.planner import Planner

    replies: list[dict[str, Any]] = []

    async def reply(self: Any, **kwargs: Any) -> str:
        replies.append(kwargs)
        return "All done."

    async def no_planning(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a skill of fixed steps makes no planner call")

    monkeypatch.setattr(TaskOrchestrator, "_chat_reply", reply)
    monkeypatch.setattr(Planner, "create_plan", no_planning)
    return replies
