"""An agent whose device went offline is paused (not killed) and says why, so the app can ask the user."""
import pytest

from pai.agent.models import AgentSpec, AgentState
from pai.agent.run import AgentRun
from pai.agent.runtime import AgentRuntime
from pai.agent.tools import ToolRegistry


def _runtime():
    rt = AgentRuntime.__new__(AgentRuntime)
    rt._runs = {}
    return rt


def _run(rid, user, device, state=AgentState.RUNNING):
    run = AgentRun(id=rid, user_id=user, session_id=None,
                   spec=AgentSpec(goal="open settings", tools=["computer.*"], device_id=device),
                   tools=ToolRegistry(), hook=None)
    run.state = state
    return run


@pytest.mark.asyncio
async def test_only_that_users_agents_on_that_device_are_paused():
    rt = _runtime()
    mine = _run("a1", "u1", "phone")
    other_dev = _run("a2", "u1", "desktop")
    other_user = _run("a3", "u2", "phone")
    done = _run("a4", "u1", "phone", AgentState.COMPLETED)
    rt._runs = {r.id: r for r in (mine, other_dev, other_user, done)}

    assert await rt.pause_for_offline_device("u1", "phone") == ["a1"]
    assert mine.state is AgentState.PAUSED and mine.pause_reason == "device_offline"
    assert mine.info().pause_reason == "device_offline" and mine.info().device_id == "phone"
    assert other_dev.state is AgentState.RUNNING and other_user.state is AgentState.RUNNING

    await mine.resume()                       # the user chose "Continue"
    assert mine.state is AgentState.RUNNING and mine.pause_reason is None
