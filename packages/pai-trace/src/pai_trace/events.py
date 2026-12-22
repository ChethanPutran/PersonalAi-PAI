"""Trace event records (``TraceEvent``, ``TraceSummary``) and the ``EventKind`` names written to trace files."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any


class EventKind(StrEnum):
    TRACE_START = "trace.start"
    TRACE_END = "trace.end"
    SPAN_START = "span.start"
    SPAN_END = "span.end"
    LOG = "log"
    LLM_REQUEST = "llm.request"
    LLM_RESPONSE = "llm.response"
    TOOL_CALL = "tool.call"
    TOOL_RESULT = "tool.result"
    ERROR = "error"


class TraceChannel(StrEnum):
    """How a traced request arrived, as the admin Traces list shows it."""

    CHAT = "chat"
    VOICE = "voice"
    SCHEDULE = "schedule"
    AGENT = "agent"
    PLUGIN = "plugin"
    COMMAND = "command"
    ACTION = "action"
    SYSTEM = "system"


# trace.start names whose channel the name alone decides (they carry no origin attribute).
_CHANNEL_BY_TRACE_NAME: dict[str, TraceChannel] = {
    "agent.run": TraceChannel.AGENT,
    "scheduler.run": TraceChannel.SCHEDULE,
    "orchestrator.command": TraceChannel.COMMAND,
    "orchestrator.execute_action": TraceChannel.ACTION,
}
_CHANNEL_BY_ORIGIN: dict[str, TraceChannel] = {
    "user_direct": TraceChannel.CHAT,
    "voice": TraceChannel.VOICE,
    "scheduled": TraceChannel.SCHEDULE,
    "agent_autonomous": TraceChannel.AGENT,
    "plugin": TraceChannel.PLUGIN,
}


def trace_channel(name: str, attributes: dict[str, Any]) -> str:
    """The channel of a trace from its trace.start name and attributes; "" when nothing says (never guessed)."""
    if str(attributes.get("mode") or "") == TraceChannel.VOICE:
        return TraceChannel.VOICE
    origin = _CHANNEL_BY_ORIGIN.get(str(attributes.get("origin") or ""))
    if origin is not None:
        return origin
    if name in _CHANNEL_BY_TRACE_NAME:
        return _CHANNEL_BY_TRACE_NAME[name]
    if name.startswith("managed_server."):
        return TraceChannel.SYSTEM
    return ""


@dataclass
class TraceEvent:
    trace_id: str
    span_id: str
    parent_span_id: str | None
    kind: str
    name: str
    timestamp: float
    duration_ms: float | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TraceSummary:
    trace_id: str
    name: str
    user_id: str | None
    started_at: float
    ended_at: float | None
    duration_ms: float | None
    status: str
    event_count: int
    error_count: int
    has_llm: bool
    has_tool: bool
    # Summed over the trace's LLM calls. cost_usd counts only calls whose cost is known.
    total_tokens: int = 0
    cost_usd: float = 0.0
    goal: str = ""  # the request text (from the trace.start attributes), so the admin list can show it
    mode: str = ""  # how the request arrived: "voice" for a spoken turn, else "" (from the trace.start attributes)
    llm_calls: int = (
        0  # model calls made for this request (llm.request events), for the admin list's "LLM calls" column
    )
    # Where the request came from (TraceChannel value) and the device that sent it, both read from the trace.start
    # attributes the trace already records (ISS-0379), for the admin list's "id · channel · device" line.
    channel: str = ""
    device_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
