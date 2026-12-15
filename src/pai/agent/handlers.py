"""Built-in capabilities that let PAI itself start and talk to agents.

The planner can plan ``agent.start`` when a goal is open-ended and needs observe/act loops
(browse for a playlist, fill in a web form). Spawned agents cannot call ``agent.*`` themselves.
"""

from __future__ import annotations

from typing import Any

from pai.agent.errors import AgentError
from pai.agent.models import AgentLimits, AgentSpec, AgentState
from pai.agent.runtime import AgentRuntime
from pai.common.ref_match import AmbiguousRef, resolve_ref
from pai.orchestration.builtin_capabilities import BuiltinCapability


def _tools(value: Any) -> list[str]:
    if isinstance(value, str):  # planners sometimes emit "a.b, c.*"
        value = [v for v in value.replace(",", " ").split() if v]
    if not isinstance(value, (list, tuple)):
        return []
    return [str(v) for v in value]


def build_agent_capabilities(runtime: AgentRuntime) -> list[BuiltinCapability]:
    async def _start(params: dict[str, Any], *, user_id: str, task: Any = None, **_: Any) -> dict[str, Any]:
        goal = str(params.get("goal") or "").strip()
        if not goal:
            raise ValueError("agent.start needs a goal")
        limits: dict[str, Any] = {}
        if params.get("max_steps") is not None:
            limits["max_steps"] = int(params["max_steps"])
        origin = (getattr(task, "metadata", None) or {}).get("source_device_id")
        try:
            spec = AgentSpec(
                goal=goal,
                tools=_tools(params.get("tools")),
                name=params.get("name") or None,
                # a device named in the request wins; else the one the request came from (where the user is)
                device_id=params.get("device_id") or origin or None,
                origin_device_id=origin or None,
                limits=AgentLimits(**limits),
            )
        except Exception as exc:
            raise ValueError(f"invalid agent request: {exc}") from exc
        try:
            info = await runtime.spawn(user_id, spec, session_id=getattr(task, "session_id", None))
        except AgentError as exc:
            raise ValueError(str(exc)) from exc
        return {
            "agent_id": info.id,
            "name": info.name,
            "state": info.state.value,
            "tools": info.tools,
            "hint": "The agent works in the background. Follow it live in the app; send it a "
            "message with agent.message, stop it with agent.cancel.",
        }

    def _aid(user_id: str, ref: Any) -> str:
        """An agent's id from its id or its name (the planner cannot know the generated id)."""
        try:
            hit = resolve_ref(
                ref, runtime.list(user_id), id_of=lambda i: i.id, name_of=lambda i: i.name or "", noun="agent"
            )
        except AmbiguousRef as exc:
            raise ValueError(str(exc)) from exc
        return hit.id if hit is not None else str(ref)  # unknown stays as given: the runtime says "not found"

    async def _message(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        try:
            await runtime.send(user_id, _aid(user_id, params["agent_id"]), str(params.get("text") or ""))
        except AgentError as exc:
            raise ValueError(str(exc)) from exc
        return {"delivered": True}

    async def _status(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        try:
            run = runtime.get(user_id, _aid(user_id, params["agent_id"]))
        except AgentError as exc:
            raise ValueError(str(exc)) from exc
        recent = [e.wire() for e in run.log.snapshot(limit=int(params.get("events", 10) or 10))]
        return {**run.info().model_dump(mode="json"), "recent_events": recent}

    async def _cancel(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        try:
            info = await runtime.cancel(user_id, _aid(user_id, params["agent_id"]))
        except AgentError as exc:
            raise ValueError(str(exc)) from exc
        return {"agent_id": info.id, "state": info.state.value}

    async def _list(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        state = AgentState(params["state"]) if params.get("state") else None
        return {
            "agents": [
                i.model_dump(mode="json", include={"id", "name", "goal", "state", "steps", "created_at"})
                for i in runtime.list(user_id, state)
            ]
        }

    agent_id = {"agent_id": {"type": "string", "description": "Id (from agent.list) or the agent's name."}}
    _s = {"type": "string"}
    _info = {"id": _s, "name": _s, "goal": _s, "state": _s, "steps": {"type": "integer"}, "created_at": _s}
    caps = [
        BuiltinCapability(
            id="agent.start",
            description=(
                "Start a background agent that works step by step toward a goal (looking at the "
                "result of each action before choosing the next) using only the capabilities listed "
                "in `tools`. Use it for open-ended multi-step tasks that need observing and acting "
                "in a loop, e.g. browsing a site for a specific playlist or filling in a web form. "
                "The user can talk to the agent while it works. `tools` are capability ids or "
                "prefix globs like 'browser.*' that the user actually has."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "goal": {"type": "string", "description": "What the agent must achieve, in plain words."},
                    "tools": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Capability ids or prefix globs the agent may use.",
                    },
                    "name": {
                        "type": "string",
                        "description": "Optional short label (at most 80 characters) to refer to the agent by later.",
                    },
                    "max_steps": {"type": "integer", "description": "Step budget (default 25, max 100)."},
                    "device_id": {"type": "string", "description": "Preferred device for the agent's actions."},
                },
                "required": ["goal", "tools"],
            },
            output={
                "type": "object",
                "properties": {
                    "agent_id": _s,
                    "name": _s,
                    "state": _s,
                    "tools": {"type": "array", "items": _s},
                    "hint": _s,
                },
            },
            handler=_start,
        ),
        BuiltinCapability(
            id="agent.message",
            description="Send a message to a running agent (answer its question or change its course).",
            parameters={
                "type": "object",
                "properties": {
                    **agent_id,
                    "text": {
                        "type": "string",
                        "description": "The message, delivered to the agent as the user's words.",
                    },
                },
                "required": ["agent_id", "text"],
            },
            output={"type": "object", "properties": {"delivered": {"type": "boolean"}}},
            handler=_message,
        ),
        BuiltinCapability(
            id="agent.status",
            description=(
                "Show one of the user's agents: its state, goal, steps taken, result or error, any question it is "
                "waiting on, and its most recent events (oldest first)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    **agent_id,
                    "events": {
                        "type": "integer",
                        "default": 10,
                        "description": "How many of the latest events to include (default 10).",
                    },
                },
                "required": ["agent_id"],
            },
            output={
                "type": "object",
                "additionalProperties": True,
                "properties": {
                    **_info,
                    "result": _s,
                    "error": _s,
                    "pending_question": _s,
                    "recent_events": {"type": "array"},
                },
            },
            handler=_status,
        ),
        BuiltinCapability(
            id="agent.cancel",
            description=(
                "Stop one of the user's running agents by id or name; returns its id and the state it ended in "
                "(cancelled, or already finished)."
            ),
            parameters={"type": "object", "properties": agent_id, "required": ["agent_id"]},
            output={"type": "object", "properties": {"agent_id": _s, "state": _s}},
            handler=_cancel,
        ),
        BuiltinCapability(
            id="agent.list",
            description=(
                "List the user's agents, running and recently finished: id, name, goal, state, steps taken and "
                "creation time. Optionally only those in one state."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "state": {
                        "type": "string",
                        "description": (
                            "Only agents in this state: pending, running, waiting_user, paused, completed, failed or "
                            "cancelled. Omit for all."
                        ),
                    }
                },
            },
            output={
                "type": "object",
                "properties": {"agents": {"type": "array", "items": {"type": "object", "properties": _info}}},
            },
            handler=_list,
        ),
    ]
    return caps  # the `agent` family is user-switched (PLUGIN.info): BuiltinPlugin.stamped marks them
