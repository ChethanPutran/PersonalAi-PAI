"""The traces linked to one request ("the chain"), for the admin Traces overview.

Some work of one request is recorded under OTHER trace ids, so reading it used to mean opening several traces:

- an agent run (`agent.run`, trace `agent_<run id>`, one more per resume) traces each tool call as an `agent.tool_call`
  span whose `call_id` is the id of the `orchestrator.execute_action` trace that holds the call's input and output;
- a request whose plan ran `agent.start` started an agent run, which has its own trace;
- an `orchestrator.execute_action` trace made for an agent's tool call belongs to that agent's run.

`build_chain` follows those links from the stored traces only (read-only: nothing is executed, fetched or written) and
returns the linked traces' events as the store holds them, already masked and redacted when they were recorded. It does
not classify anything: the admin page's overview model does that for the trace and its links alike.
"""

from __future__ import annotations

from collections.abc import Iterator
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict

from pai.observability.events import EventKind, TraceEvent
from pai.observability.store import TraceStore
from pai.observability.tracer import lifecycle_trace_id

# Bounds: an agent can make many tool calls; the overview stays one bounded response.
MAX_LINKED_TRACES = 40
MAX_CHAIN_DEPTH = 3

AGENT_TOOL_CALL_SPAN = "agent.tool_call"
AGENT_START_CAPABILITY = "agent.start"
BUILTIN_EXECUTOR_SPAN = "executor.builtin.execute_task"
AGENT_RESUMED_INFIX = "_resumed_"
CALL_ID_SEPARATOR = ":"


class ChainRelation(StrEnum):
    """How a linked trace relates to the trace that links it."""

    AGENT_TOOL_CALL = "agent_tool_call"  # the execute_action trace of one agent tool call (child)
    AGENT_RUN = "agent_run"  # an agent run this request started with agent.start (child)
    PARENT_AGENT_RUN = "parent_agent_run"  # the agent run this execute_action trace belongs to (parent)


class LinkedTrace(BaseModel):
    """One trace linked to the requested one, with its events as stored."""

    model_config = ConfigDict(frozen=True)

    trace_id: str
    relation: ChainRelation
    parent_trace_id: str
    via_span_id: str | None = None
    label: str
    # TraceSummary.to_dict(): the same row the trace list shows.
    summary: dict[str, Any]
    # Stored span records; their attributes are free-form by design (whatever each span recorded).
    events: list[dict[str, Any]]


class TraceChain(BaseModel):
    """The requested trace's linked traces (not the trace itself: the page already has it)."""

    model_config = ConfigDict(frozen=True)

    trace_id: str
    linked: list[LinkedTrace]
    truncated: bool = False


class _Link(BaseModel):
    model_config = ConfigDict(frozen=True)

    trace_id: str
    relation: ChainRelation
    via_span_id: str | None
    label: str


def _ends(events: list[TraceEvent]) -> Iterator[TraceEvent]:
    """The span.end records (they carry every attribute the span set)."""
    return (e for e in events if e.kind == EventKind.SPAN_END.value)


def _agent_traces(store: TraceStore, run_id: str) -> list[str]:
    """The trace ids of one agent run: `agent_<id>` and one `agent_<id>_resumed_<time>` per resume, oldest first."""
    base = lifecycle_trace_id("agent", run_id)
    ids = [s.trace_id for s in store.list_traces(limit=store.max_traces)]
    found = [t for t in ids if t == base or t.startswith(f"{base}{AGENT_RESUMED_INFIX}")]
    return sorted(found, key=lambda t: (t != base, t))


def _children(store: TraceStore, events: list[TraceEvent]) -> list[_Link]:
    links: list[_Link] = []
    for ev in _ends(events):
        attrs = ev.attributes or {}
        if ev.name == AGENT_TOOL_CALL_SPAN and isinstance(attrs.get("call_id"), str):
            label = f"agent step {attrs.get('step', '?')} · {attrs.get('tool', '?')}"
            links.append(
                _Link(
                    trace_id=attrs["call_id"],
                    relation=ChainRelation.AGENT_TOOL_CALL,
                    via_span_id=ev.span_id,
                    label=label,
                )
            )
        elif ev.name == BUILTIN_EXECUTOR_SPAN and attrs.get("capability") == AGENT_START_CAPABILITY:
            result = attrs.get("result")
            agent_id = result.get("agent_id") if isinstance(result, dict) else None
            if isinstance(agent_id, str) and agent_id:
                for tid in _agent_traces(store, agent_id):
                    label = f"agent run {agent_id[:8]}" + (" (resumed)" if AGENT_RESUMED_INFIX in tid else "")
                    links.append(
                        _Link(trace_id=tid, relation=ChainRelation.AGENT_RUN, via_span_id=ev.span_id, label=label)
                    )
    return links


def _parents(store: TraceStore, trace_id: str) -> list[_Link]:
    """The agent run whose tool call this trace is (its id is the call id `<run id>:<step>:<suffix>`)."""
    if CALL_ID_SEPARATOR not in trace_id:
        return []
    run_id = trace_id.split(CALL_ID_SEPARATOR, 1)[0]
    for tid in _agent_traces(store, run_id):
        for ev in _ends(store.get_trace(tid)):
            if ev.name == AGENT_TOOL_CALL_SPAN and (ev.attributes or {}).get("call_id") == trace_id:
                return [
                    _Link(
                        trace_id=tid,
                        relation=ChainRelation.PARENT_AGENT_RUN,
                        via_span_id=ev.span_id,
                        label=f"agent run {run_id[:8]}",
                    )
                ]
    return []


def build_chain(store: TraceStore, trace_id: str) -> TraceChain:
    """Every trace linked to `trace_id` (children breadth first, up to MAX_CHAIN_DEPTH levels, plus its parent agent
    run), at most MAX_LINKED_TRACES. A link to a trace the store no longer holds is skipped."""
    seen = {trace_id}
    linked: list[LinkedTrace] = []
    truncated = False

    def add(link: _Link, parent: str) -> bool:
        nonlocal truncated
        if link.trace_id in seen:
            return False
        summary = store.get_summary(link.trace_id)
        if summary is None:
            return False
        if len(linked) >= MAX_LINKED_TRACES:
            truncated = True
            return False
        seen.add(link.trace_id)
        linked.append(
            LinkedTrace(
                trace_id=link.trace_id,
                relation=link.relation,
                parent_trace_id=parent,
                via_span_id=link.via_span_id,
                label=link.label,
                summary=summary.to_dict(),
                events=[e.to_dict() for e in store.get_trace(link.trace_id)],
            )
        )
        return True

    for link in _parents(store, trace_id):
        add(link, trace_id)
    frontier = [trace_id]
    for _depth in range(MAX_CHAIN_DEPTH):
        next_frontier: list[str] = []
        for parent in frontier:
            for link in _children(store, store.get_trace(parent)):
                if add(link, parent):
                    next_frontier.append(link.trace_id)
        frontier = next_frontier
        if not frontier:
            break
    return TraceChain(trace_id=trace_id, linked=linked, truncated=truncated)
