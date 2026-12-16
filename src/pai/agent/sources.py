"""Adapters that connect the agent runtime to the rest of PAI.

Kept separate from the loop so the loop and runtime can be tested with fakes and never import
the orchestrator.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pai.common.enums.llm import LLMRouteName
from pai.llm.breakdown import TOOL_DATA, role_breakdown
from pai.llm.models import LLMMessage, LLMRequest

MAX_TRACKED_AGENTS = 512  # bounded: the oldest agents are forgotten beyond this


class OrchestratorCapabilitySource:
    """The user's live capabilities, run through the normal orchestrator action path."""

    def __init__(self, orchestrator: Any) -> None:
        self._o = orchestrator
        self._tools: dict[str, list[str]] = {}

    def register_agent(self, agent_id: str, tools: list[str]) -> None:
        """The runtime tells us each agent's granted tools, so an approval prompt can offer to cover them all."""
        self._tools[agent_id] = list(tools)
        if len(self._tools) > MAX_TRACKED_AGENTS:  # bounded: forget the oldest agents
            self._tools.pop(next(iter(self._tools)))

    async def describe(self, user_id: str) -> dict[str, dict[str, Any]]:
        caps = await self._o.capability_router.describe_capabilities_with_schema(user_id)
        return {
            cid: {
                "description": (info or {}).get("description", ""),
                "parameters": (info or {}).get("parameters") or {"type": "object", "properties": {}},
            }
            for cid, info in caps.items()
        }

    async def execute(
        self,
        *,
        user_id: str,
        capability: str,
        params: dict[str, Any],
        call_id: str,
        session_id: str | None,
        agent_id: str,
        device_id: str | None,
        source_device_id: str | None = None,
    ) -> dict[str, Any]:
        # execute_action authorises (as an autonomous agent: sensitive actions need on-screen
        # approval), selects the device, creates a tracked task and waits for its result.
        # call_id is the request id: unique per call, so identical repeated actions really run.
        out = await self._o.execute_action(
            user_id=user_id,
            capability=capability,
            params=params,
            device_id=device_id,
            session_id=session_id,
            source_device_id=source_device_id,
            request_id=call_id,
            agent_id=agent_id,
            agent_tools=self._tools.get(agent_id),
        )
        return unwrap_action_result(out)


class ToolFailed(RuntimeError):
    """The capability ran but reported failure (the agent sees this as an error, not as data)."""


def unwrap_action_result(out: dict[str, Any]) -> dict[str, Any]:
    """execute_action returns {"status": "completed", "result": <TaskResult>, ...} even when the
    task itself failed. Give the model the executor's output, not a repr of the whole TaskResult,
    and turn a reported failure into an error the loop shows as one."""
    res: Any = out.get("result")
    if hasattr(res, "success") and hasattr(res, "output"):  # a TaskResult
        if not res.success:
            raise ToolFailed(str(getattr(res, "error", None) or "the action failed"))
        res = res.output
    return {"status": out.get("status"), "result": res, "device_id": out.get("device_id")}


class RouterLLMClient:
    def __init__(self, router: Any, route: LLMRouteName) -> None:
        self._router = router
        self._route = route

    async def complete(self, messages: list[LLMMessage], *, temperature: float, max_tokens: int) -> str:
        response = await self._router.generate_request(
            LLMRequest(
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                # user-role messages in an agent run are the tool results fed back (plus the odd live message)
                breakdown=role_breakdown(messages, {"user": TOOL_DATA}),
            ),
            route=self._route,
        )
        content: str = response.content
        return content


def guard_filters(prompt_guard: Any) -> tuple[Callable[[str], str], Callable[[str], str]]:
    """(observation_filter, response_filter) backed by PromptGuard.

    Observations (tool output) are inspected like any tool-results block; what the agent says to
    the user is sanitised like a chat reply (secrets redacted, stray tool-call syntax removed).
    """

    def observation(text: str) -> str:
        filtered: str = prompt_guard.inspect_request(user_text="", tool_results_block=text).tool_results_block
        return filtered

    def response(text: str) -> str:
        clean: str = prompt_guard.sanitize_response(raw_text=text).clean_text
        return clean

    return observation, response
