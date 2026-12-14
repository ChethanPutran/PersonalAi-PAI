"""A usage-limit refusal is not retried inside the agent loop (ISS-0178)."""

from __future__ import annotations

from agent_fakes import ScriptedLLM, finished, make_runtime

from pai.agent.models import AgentSpec, AgentState
from pai.llm.limits import UsageLimitExceeded


async def test_usage_limit_ends_the_run_as_limit_reached_without_retrying() -> None:
    # One scripted reply only: a retry would call the LLM again and trip the fake's "called too often" assertion.
    llm = ScriptedLLM(UsageLimitExceeded("user-1", 5.0, 5.0))
    rt = make_runtime(llm)
    info = await rt.spawn("user-1", AgentSpec(goal="g", tools=["browser.*"]), session_id="s")
    run = await finished(rt, "user-1", info.id)
    assert run.state is AgentState.FAILED
    assert "usage_limit_reached" in str(run.error or run.result or "")
    assert len(llm.calls) == 1
