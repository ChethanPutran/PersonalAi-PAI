"""The traces linked to one request ("the chain"), for the admin Traces overview.

Some work of one request is recorded under OTHER trace ids, so reading it used to mean opening several traces:

- an agent run (`agent.run`, trace `agent_<run id>`, one more per resume) traces each tool call as an `agent.tool_call`
  span whose `call_id` is the id of the `orchestrator.execute_action` trace that holds the call's input and output;
- a request whose plan ran `agent.start` started an agent run, which has its own trace;
- an `orchestrator.execute_action` trace made for an agent's tool call belongs to that agent's run;
- a request can continue an EARLIER request: it answers the question that request asked (`chat.ask`), it is the short
  correction after that request failed, it is a "try again" of its failed plan, or it resumes its interrupted plan. The
  orchestrator writes one `orchestrator.follow_up` span (`record_follow_up`) into the new request's trace naming the earlier
  request id; the earlier trace is found from it, and the later ones by scanning the traces that started after it.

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
from pai.observability.tracer import get_tracer, lifecycle_trace_id

# Bounds: an agent can make many tool calls; the overview stays one bounded response.
MAX_LINKED_TRACES = 40
MAX_CHAIN_DEPTH = 3
# Finding the requests that followed one up reads the traces that started after it, oldest first: at most this many.
# Follow-ups come soon after (an open question lives 30 minutes, a "try again" offer an hour), so the bound loses little.
MAX_FOLLOW_UP_SCAN = 200
SHORT_ID_CHARS = 8

FOLLOW_UP_SPAN = "orchestrator.follow_up"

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
    FOLLOWS_UP = "follows_up"  # the earlier request this one continues (listed, not merged)
    FOLLOWED_UP_BY = "followed_up_by"  # a later request that continued this one (listed, not merged)


class FollowUpKind(StrEnum):
    """How a request continues an earlier one."""

    ANSWER = "answer"  # it answers the question (chat.ask) the earlier request asked
    CORRECTION = "correction"  # the short message after the earlier request failed, planned as a correction of it
    RETRY = "retry"  # "try again" of the earlier request's failed plan (rerun, plan again, or the explanation first)
    RESUME = "resume"  # it runs what was left of the earlier request's interrupted plan


# Labels of the linked trace, seen from the trace being viewed.
_EARLIER_LABEL = {
    FollowUpKind.ANSWER: "request whose question this answers",
    FollowUpKind.CORRECTION: "failed request this corrects",
    FollowUpKind.RETRY: "failed request this tries again",
    FollowUpKind.RESUME: "interrupted request this resumes",
}
_LATER_LABEL = {
    FollowUpKind.ANSWER: "answer to its question",
    FollowUpKind.CORRECTION: "correction after it failed",
    FollowUpKind.RETRY: "try again",
    FollowUpKind.RESUME: "resumed run",
}


class LinkedTrace(BaseModel):
    """One trace linked to the requested one, with its events as stored."""

    model_config = ConfigDict(frozen=True)

    trace_id: str
    relation: ChainRelation
    parent_trace_id: str
    via_span_id: str | None = None
    label: str
    follow_up: FollowUpKind | None = None  # set for FOLLOWS_UP / FOLLOWED_UP_BY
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
    follow_up: FollowUpKind | None = None


def record_follow_up(kind: FollowUpKind, earlier_request_id: str | None, *, plan_id: str | None = None) -> None:
    """Write into the CURRENT trace that this request continues `earlier_request_id` (nothing without an active trace or
    an id). Only ids go in: the earlier request's text and results stay in its own trace."""
    if not earlier_request_id:
        return
    attributes: dict[str, str] = {"follow_up": kind.value, "earlier_request_id": earlier_request_id}
    if plan_id:
        attributes["plan_id"] = plan_id
    with get_tracer().span(FOLLOW_UP_SPAN, **attributes):
        pass


def _follow_up_of(ev: TraceEvent) -> tuple[FollowUpKind, str] | None:
    """(kind, earlier request id) of a follow-up span's end record, else None (another span, or attributes not ours)."""
    if ev.name != FOLLOW_UP_SPAN:
        return None
    attrs = ev.attributes or {}
    earlier = attrs.get("earlier_request_id")
    try:
        kind = FollowUpKind(str(attrs.get("follow_up")))
    except ValueError:
        return None
    return (kind, earlier) if isinstance(earlier, str) and earlier else None


def _short(trace_id: str) -> str:
    return trace_id[:SHORT_ID_CHARS]


def _earlier(events: list[TraceEvent]) -> list[_Link]:
    """The earlier requests this trace says it continues."""
    links: list[_Link] = []
    for ev in _ends(events):
        found = _follow_up_of(ev)
        if found is not None:
            kind, earlier = found
            links.append(
                _Link(
                    trace_id=earlier,
                    relation=ChainRelation.FOLLOWS_UP,
                    via_span_id=ev.span_id,
                    label=f"{_EARLIER_LABEL[kind]} · {_short(earlier)}",
                    follow_up=kind,
                )
            )
    return links


def _later(store: TraceStore, trace_id: str) -> list[_Link]:
    """The later requests whose follow-up span names `trace_id`: the traces that started after it, oldest first, at
    most MAX_FOLLOW_UP_SCAN of them (the store keeps only its most recent traces anyway)."""
    summary = store.get_summary(trace_id)
    if summary is None:
        return []
    after = [
        s.trace_id
        for s in sorted(store.list_traces(limit=store.max_traces), key=lambda s: s.started_at)
        if s.started_at >= summary.started_at and s.trace_id != trace_id
    ][:MAX_FOLLOW_UP_SCAN]
    links: list[_Link] = []
    for tid in after:
        for ev in _ends(store.get_trace(tid)):
            found = _follow_up_of(ev)
            if found is not None and found[1] == trace_id:
                links.append(
                    _Link(
                        trace_id=tid,
                        relation=ChainRelation.FOLLOWED_UP_BY,
                        via_span_id=ev.span_id,
                        label=f"{_LATER_LABEL[found[0]]} · {_short(tid)}",
                        follow_up=found[0],
                    )
                )
                break
    return links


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
    """Every trace linked to `trace_id` (its parent agent run, the earlier request it continues, children breadth first
    up to MAX_CHAIN_DEPTH levels, then the later requests that continued it), at most MAX_LINKED_TRACES. A link to a
    trace the store no longer holds is skipped. Follow-ups are one level only: their own links are not followed."""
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
                follow_up=link.follow_up,
                summary=summary.to_dict(),
                events=[e.to_dict() for e in store.get_trace(link.trace_id)],
            )
        )
        return True

    for link in _parents(store, trace_id):
        add(link, trace_id)
    for link in _earlier(store.get_trace(trace_id)):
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
    for link in _later(store, trace_id):
        add(link, trace_id)
    return TraceChain(trace_id=trace_id, linked=linked, truncated=truncated)
