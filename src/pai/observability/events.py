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
    llm_calls: int = 0  # model calls made for this request (llm.request events), for the admin list's "LLM calls" column

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
