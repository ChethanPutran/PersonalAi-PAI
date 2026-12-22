"""What changed between two runs of the same kind of request ("the last success and this failure")?

A pure diff of what the traces recorded. It states differences, not causes: a difference is a lead for a person (or the
analyzer), never a verdict. Built in: each planned task's outcome (``task_changes``) and the top-level keys of the state
snapshot (``snapshot_changes``). An application with a richer snapshot or its own decision records passes its own
``differs`` (each ``(good, bad) -> list[Change]``); task changes always come last.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from pai_causal.analyzer import capability_of, snapshot_of
from pai_causal.graph import CausalGraph
from pai_causal.models import CausalNode, NodeKind


@dataclass
class Change:
    """One difference between the earlier run and this one."""

    area: str  # "state" | "prompt" | "routing" | "task" | anything an application's differ uses
    subject: str
    before: Any
    after: Any
    note: str

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready."""
        return asdict(self)


#: (good run, bad run) -> the differences it knows how to find
Differ = Callable[[CausalGraph, CausalGraph], list[Change]]


def snapshot_changes(good: CausalGraph, bad: CausalGraph) -> list[Change]:
    """Every top-level key of the state snapshot whose value differs (a key one run did not record is a change too)."""
    a, b = snapshot_of(good), snapshot_of(bad)
    return [
        Change("state", key, a.get(key), b.get(key), f"{key} changed")
        for key in sorted(set(a) | set(b))
        if a.get(key) != b.get(key)
    ]


def _tasks(graph: CausalGraph) -> dict[str, CausalNode]:
    out: dict[str, CausalNode] = {}
    for n in graph.nodes:
        if n.kind == NodeKind.TASK:
            out[str(n.attributes.get(graph.schema.task_id_attribute) or n.id)] = n  # a retry overwrites: last counts
    return out


def task_changes(good: CausalGraph, bad: CausalGraph) -> list[Change]:
    """Steps that used another capability, ended differently, or exist in only one of the runs."""
    ta, tb = _tasks(good), _tasks(bad)

    def cap_a(n: CausalNode) -> str:
        return capability_of(n, good.schema)

    def cap_b(n: CausalNode) -> str:
        return capability_of(n, bad.schema)

    out: list[Change] = []
    for tid in sorted(set(ta) & set(tb)):
        a, b = ta[tid], tb[tid]
        if cap_a(a) != cap_b(b):
            out.append(Change("task", tid, cap_a(a), cap_b(b), "the plan used a different capability"))
        elif a.status != b.status:
            out.append(
                Change(
                    "task",
                    f"{tid} ({cap_b(b)})",
                    a.status.value,
                    b.status.value,
                    "outcome changed" + (f": {b.error}" if b.error else ""),
                )
            )
    for tid in sorted(set(tb) - set(ta)):
        out.append(Change("task", tid, None, cap_b(tb[tid]), "a step that the earlier run did not have"))
    for tid in sorted(set(ta) - set(tb)):
        out.append(Change("task", tid, cap_a(ta[tid]), None, "a step that this run does not have"))
    return out


DEFAULT_DIFFERS: tuple[Differ, ...] = (snapshot_changes,)


def compare(good: CausalGraph, bad: CausalGraph, *, differs: Sequence[Differ] = DEFAULT_DIFFERS) -> list[Change]:
    """What changed from `good` to `bad`: each differ's findings in order, then the task changes."""
    out: list[Change] = []
    for differ in differs:
        out += differ(good, bad)
    out += task_changes(good, bad)
    return out
