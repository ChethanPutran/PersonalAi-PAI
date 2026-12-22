"""The span vocabulary the graph builder reads: which spans are tasks, decisions, the plan and the state snapshot.

The builder knows nothing about any one application. It is told, through a ``TraceSchema``, which span names and which
attributes carry the meaning it needs. ``DEFAULT_SCHEMA`` is a small convention another project can follow by naming its
spans that way (see the package README for a worked example); an application with its own names builds its own schema.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pai_causal.graph import CausalGraph


@dataclass
class BuildContext:
    """What the builder knows about the trace, handed to an application's edge hooks.

    ``starts`` / ``ends``: span id -> its ``span.start`` / ``span.end`` event (as a dict). ``node_of``: span id -> the
    graph node id. ``attempts``: task id -> node ids of its attempts, first to last (``task:<id>``, ``task:<id>#2`` ...).
    """

    schema: TraceSchema
    starts: dict[str, dict[str, Any]]
    ends: dict[str, dict[str, Any]]
    node_of: dict[str, str]
    attempts: dict[str, list[str]]

    def span_ids(self) -> set[str]:
        """Every span id seen, started or ended."""
        return set(self.starts) | set(self.ends)

    def event(self, span_id: str) -> dict[str, Any]:
        """The end event of a span if there is one, else its start event."""
        return self.ends.get(span_id) or self.starts[span_id]

    def attributes(self, span_id: str) -> dict[str, Any]:
        """The span's start attributes overlaid by its end attributes."""
        return {
            **((self.starts.get(span_id) or {}).get("attributes") or {}),
            **((self.ends.get(span_id) or {}).get("attributes") or {}),
        }


#: An application hook that adds its own edges once the generic ones are in place.
EdgeHook = Callable[["CausalGraph", BuildContext], None]


@dataclass(frozen=True)
class TraceSchema:
    """Which span names and attributes carry the meaning the builder and the analyzer read.

    Every name is matched exactly unless it is a ``*_prefixes`` tuple (``str.startswith``). ``None`` turns a feature off.
    """

    # ---- tasks: one planned step of the work
    task_prefixes: tuple[str, ...] = ("task:",)  # span names that are a task
    task_id_attribute: str = "task_id"  # the task id on a task span (several spans with one id = retries)
    capability_attribute: str = "capability"  # what the task does ("files.read"); else the span name after ":"
    device_attribute: str = "device_id"  # where it ran (on the task span or any span under it)
    result_attribute: str = "result"  # a dict with `success: false` and `error` marks the task failed

    # ---- the plan: the span that lists every planned task, so steps that never ran show up as skipped
    plan_span: str | None = "plan"
    plan_tasks_attribute: str = "tasks"  # list of {id, capability, depends_on}
    spec_id_key: str = "id"
    spec_capability_key: str = "capability"
    spec_depends_key: str = "depends_on"
    spec_attribute: str = "task"  # where a skipped task's spec is kept on its node

    # ---- decisions and state
    decision_prefixes: tuple[str, ...] = ("decision.",)  # span names that record a choice the system made
    state_span: str | None = "state.snapshot"  # the span that records the system state when the work was planned
    state_attribute: str = "snapshot"  # its attribute holding the state (a dict)

    # ---- data lineage: a task's record of which earlier task's output it read
    inputs_attribute: str = "inputs"  # list of {from_task: <task id>, ...}
    input_source_key: str = "from_task"

    # ---- replanning: a span naming the steps it replaced and the steps it ran instead
    replan_span: str | None = "replan"
    replan_failed_attribute: str = "failed_steps"
    replan_replacement_attribute: str = "replacement_steps"

    # ---- work done only for its effect (publish, persist): flagged, not part of the flow
    side_effect_attribute: str = "side_effect"

    # ---- application edges added after the generic ones
    edge_hooks: tuple[EdgeHook, ...] = field(default=())

    def is_task(self, name: str) -> bool:
        """A span with this name is a task."""
        return name.startswith(self.task_prefixes)

    def is_decision(self, name: str) -> bool:
        """A span with this name is a decision."""
        return bool(self.decision_prefixes) and name.startswith(self.decision_prefixes)

    def task_name(self, capability: object) -> str:
        """The name a planned-but-never-run task gets: the first task prefix plus its capability."""
        return f"{self.task_prefixes[0] if self.task_prefixes else ''}{capability}"


DEFAULT_SCHEMA = TraceSchema()
