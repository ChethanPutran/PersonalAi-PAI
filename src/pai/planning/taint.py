"""Taint tracking for task references (design_docs/01_orchestration/dag_planner/task_references_design.md, sections 9.5 and 23).

A value is *untrusted* when it was produced from content somebody else wrote: a web page, a file, an e-mail, a
notification, the clipboard, or model text derived from them. Taint follows `$ref`s: a task that reads a tainted value
produces tainted output itself. A tainted value that reaches a capability that needs the user's approval forces a fresh,
once-only approval: no remembered approval and no pre-approval covers it, because the person approved a plan, not the
text an outsider put into it. This module is pure (no I/O, no model).

Which outputs are trusted is a short allow-list here, not a manifest field: everything else is untrusted (the safe
default, design section 17.4). To trust a new capability, add it to `TRUSTED_OUTPUT_IDS` / `TRUSTED_OUTPUT_PREFIXES` (device plugins) or declare `trusted_output=` on its BuiltinPlugin (built-ins).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pai.orchestration.builtin_metadata import output_trusted

#: Set on a task's metadata by the DAG scheduler (never by the planner): the parameters that hold tainted values.
TAINTED_INPUTS_KEY = "tainted_inputs"
#: Among them, instead of a parameter: whether the step runs at all was decided by what an outsider wrote.
CONDITION = "condition"

#: Outputs that describe the user's own system or are computed from literals in the plan.
TRUSTED_OUTPUT_IDS = frozenset(
    {
        "device.info",
        "location.get",
        "input.status",
        "app.list",
        "flashlight.set",
        "audio.volume",
    }
)
TRUSTED_OUTPUT_PREFIXES = ("computer.status", "computer.apps.")
#: Pure-code steps that only pick or arrange what they were given (design PAI-ORCH-034): their result is exactly as
#: trusted as their inputs. Where only the capability id is known (a stage digest, an earlier stage's output) they
#: count as untrusted, the safe default; `output_tainted` decides with the inputs at hand.
PASS_THROUGH_OUTPUT_IDS = frozenset({"data.select", "text.format"})
# Back-end (built-in) families declare their own trusted outputs on their BuiltinPlugin (`trusted_output=`), read through
# `pai.orchestration.builtin_metadata`; only DEVICE plugin ids stay here.


def output_untrusted(capability: str | None) -> bool:
    """True when what this capability returns may contain text an outsider wrote (the default)."""
    cap = capability or ""
    if cap in TRUSTED_OUTPUT_IDS or cap.startswith(TRUSTED_OUTPUT_PREFIXES) or output_trusted(cap):
        return False
    return True


def output_tainted(capability: str | None, *, reads_tainted: bool) -> bool:
    """Whether a step's result is tainted, given whether any value it read (by `$ref`, or a stage hand-over) was.

    A pass-through step is tainted only through what it read; every other step also by what it is."""
    if (capability or "") in PASS_THROUGH_OUTPUT_IDS:
        return reads_tainted
    return reads_tainted or output_untrusted(capability)


def tainted_inputs(inputs: Iterable[Mapping[str, Any]], tainted_tasks: set[str]) -> list[str]:
    """Parameter names whose value came from a task in `tainted_tasks` (records as `resolve_parameters` returns them)."""
    return [str(i["param"]) for i in inputs if i.get("from_task") in tainted_tasks]


def mark_inputs(inputs: list[dict[str, Any]], tainted_tasks: set[str]) -> list[dict[str, Any]]:
    """The same input records with `untrusted: true` on those that carry taint (for traces and the causal graph)."""
    return [{**i, "untrusted": True} if i.get("from_task") in tainted_tasks else i for i in inputs]
