"""Fan-out over a list known only at run time: `foreach` phase A (design PAI-ORCH-006, adopted by PAI-ORCH-034 4.3).

A plan step may carry ``"foreach": {"task": "<id>", "path": "/items"}``; a parameter ``{"$item": "/name"}`` is the
value at that pointer inside the current item. The DAG scheduler runs the step once per item as child steps ``<id>#0``,
``<id>#1`` ... through the ordinary ``TaskManager.run`` path, so authorization, audit, retries and traces are those of
any step. A later step reads every item's result with ``{"$ref": {"task": "<id>", "path": "/content",
"aggregate": "collect"}}`` (references.Aggregator: a fixed code table, ADR-0003).

How the item reaches the child: each ``$item`` becomes an ordinary ``$ref`` to the list's producer at the item's own
pointer (``/items/3/name``). Every reference rule therefore applies unchanged: ``ref_denied``, the file-handle rule
(a selected listing name is a file on the listing device for a FILE parameter only), the declared-type check, the
64 KiB bound, taint (an item from untrusted output taints the child, and the fan-out's result).

Phase A only (what this module refuses, and why):

* only capabilities that read and never ask first: the probe allow-list of staged planning
  (``stage_first.PROBE_CAPABILITY_IDS``), below HIGH static risk, not ``BOUND_PARAMETERS``, not a ``$ref``-denied
  family, no manifest confirmation. N items of something that asks would be N dialogs; batch approval is phase B;
* a child that would still need the user's approval at run time is failed by the task manager instead of asking
  (``FOREACH_CHILD_KEY``), so phase A never shows one dialog per item;
* ``collect`` only, depth 1 (no fan-out over a fan-out), a fixed number of fan-out steps per plan, and a list longer than
  the cap is refused at run time (never cut).

Pure: no I/O, no model.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from pai.common.enums.permission import RiskLevel
from pai.planning.models import ForeachSpec, TaskSpec
from pai.planning.output_shapes import output_reference_problem
from pai.planning.references import (
    NO_REF_FAMILIES,
    REF_KEY,
    RefError,
    TaskRef,
    find_items,
    item_pointer,
    ref_denied,
)
from pai.planning.stage_first import only_reads
from pai.security.consent.binding import BOUND_PARAMETERS
from pai.security.risk.registry import classify_risk

#: Metadata of a CHILD step (set by the scheduler, never by the planner): ``{"parent", "index", "of"}``.
FOREACH_CHILD_KEY = "foreach_child"
#: Separates a fan-out step's id from the index of its child (``heads#3``).
CHILD_SEPARATOR = "#"
#: Longest text of an item value kept in the fan-out result (which item a result belongs to; never the whole value).
ITEM_PREVIEW_CHARS = 200
#: Longest error text kept per failed item.
ITEM_ERROR_CHARS = 300

_TOO_RISKY = frozenset({RiskLevel.HIGH, RiskLevel.CRITICAL})
#: Planner metadata key saying the manifest declares a confirmation (goal_decomposer.MANIFEST_ASKS_KEY).
_MANIFEST_ASKS_KEY = "manifest_asks"


class ForeachErrorCode(StrEnum):
    """Stable codes of a fan-out that cannot run (the parent step fails with one of these; nothing has started)."""

    DISABLED = "foreach_disabled"
    NOT_ALLOWED = "foreach_not_allowed"
    NOT_A_LIST = "foreach_not_a_list"
    TOO_MANY = "foreach_too_many"
    ALL_FAILED = "foreach_all_failed"
    NEEDS_CONFIRMATION = "foreach_needs_confirmation"


class ForeachLimits(BaseModel):
    """The fan-out caps (security.authorization.foreach_*, ADR-0004). A plan can only ask for less."""

    model_config = ConfigDict(frozen=True)

    max_items: int = Field(default=20, ge=1)
    max_concurrency: int = Field(default=4, ge=1)
    max_per_plan: int = Field(default=2, ge=1)

    @classmethod
    def from_config(cls, authorization: Any) -> ForeachLimits:
        """The limits from a ``security.authorization`` config object."""
        return cls(
            max_items=authorization.foreach_max_items,
            max_concurrency=authorization.foreach_max_concurrency,
            max_per_plan=authorization.foreach_max_per_plan,
        )

    def items_for(self, spec: ForeachSpec) -> int:
        """The effective item cap of one fan-out: the planner's own ceiling, never above the setting."""
        return min(spec.max_items or self.max_items, self.max_items)

    def concurrency_for(self, spec: ForeachSpec) -> int:
        """The effective concurrency of one fan-out."""
        return min(spec.max_concurrency or self.max_concurrency, self.max_concurrency)


class ForeachItemResult(BaseModel):
    """What one item produced: its output, or why it has none (a failed item is reported, never hidden)."""

    model_config = ConfigDict(frozen=True)

    index: int = Field(ge=0)
    round: tuple[int, ...] | None = Field(  # of the loops around the call, in a plan that is a script
        default=None, exclude_if=lambda value: value is None
    )
    ok: bool
    item: dict[str, Any] = Field(default_factory=dict)  # parameter -> the item value it received (shortened)
    output: Any = None  # the step's output (free-form: whatever the capability returns)
    error: str | None = None
    failure_class: str | None = None


class ForeachResult(BaseModel):
    """The output of a fan-out step: one entry per item, in input order (`references.collect_values` reads it)."""

    model_config = ConfigDict(frozen=True)

    count: int = Field(ge=0)
    ok: int = Field(ge=0)
    failed: int = Field(ge=0)
    results: list[ForeachItemResult] = Field(default_factory=list)


def is_fan_out_result(output: Any) -> bool:  # Any: what a step returned
    """Whether an output is that of a step that ran several times, and not of the capability itself."""
    return isinstance(output, Mapping) and output.keys() == ForeachResult.model_fields.keys()


def capability_problem(capability: str | None, entry: Mapping[str, Any] | None = None) -> str | None:
    """Why this capability may not fan out in phase A (None = it may). ``entry``: its planner description, when known
    (``requires_confirmation`` from the manifest)."""
    cap = capability or ""
    if cap.startswith(NO_REF_FAMILIES) or cap in BOUND_PARAMETERS:
        return f"{cap} runs only with parameters the user can see in the plan, so it cannot run once per item"
    if not only_reads(cap) or classify_risk(cap) in _TOO_RISKY:
        return (
            f"{cap} cannot run once per item: only steps that read and never ask first can (such as files.read, "
            "files.stat, files.hash, git.log, web.search, data.select). Write one step per item instead, or ask"
        )
    if (entry or {}).get("requires_confirmation"):
        return f"{cap} asks the user first, so it cannot run once per item (that would be one question per item)"
    return None


def spec_problem(spec: TaskSpec) -> str | None:
    """The static part of `capability_problem` for a planned step (the manifest flag the planner recorded)."""
    why = capability_problem(spec.capability)
    if why is None and (spec.metadata or {}).get(_MANIFEST_ASKS_KEY):
        why = f"{spec.capability} asks the user first, so it cannot run once per item"
    return why


def plan_foreach(
    task_id: str,
    capability: str,
    raw_foreach: Any,
    params: Mapping[str, Any],
    entry: Mapping[str, Any] | None,
    *,
    enabled: bool,
    earlier: Mapping[str, TaskSpec],
    prior: Mapping[str, str],
    shape_of: Callable[[str], dict[str, Any] | None],
) -> tuple[ForeachSpec | None, dict[str, TaskRef]]:
    """The plan-time check of one planned step's ``foreach`` and ``$item`` values. Raises ValueError (the planner's
    plan is rejected with this text, which it reads on its retry).

    Returns the parsed ``foreach`` (None for an ordinary step) and, per ``$item`` parameter, the reference it stands for
    on item 0 (``/items/0/name``), so the caller checks it with every rule a reference to that producer gets."""
    try:
        items = find_items(params)
    except RefError as exc:
        raise ValueError(f"Task {task_id}: {exc}") from exc
    if raw_foreach is None:
        if items:
            raise ValueError(
                f'Task {task_id}: {{"$item": ...}} is only for a step with "foreach" (it is the current item of that '
                "list); in any other step reference a result with $ref"
            )
        return None, {}
    if not enabled:
        raise ValueError(
            f"Task {task_id}: running one step once per item (foreach) is not available here; write one step per "
            "item, or use a step that takes the whole list"
        )
    try:
        spec = ForeachSpec.model_validate(raw_foreach)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ())) or "foreach"
        raise ValueError(
            f'Task {task_id}: "foreach" is {{"task": "<earlier step id>", "path": "/<its list>"}}'
            f" (optional max_items, max_concurrency); {where}: {first.get('msg')}"
        ) from exc
    why = capability_problem(capability, entry)
    if why:
        raise ValueError(f"Task {task_id}: {why}")
    if spec.task == task_id:
        raise ValueError(f"Task {task_id}: foreach runs over an EARLIER step's list, not its own")
    source = earlier.get(spec.task)
    if source is None and spec.task not in prior:
        raise ValueError(f"Task {task_id}: foreach names {spec.task!r}, which is not an earlier step of the plan")
    if source is not None and source.foreach is not None:
        raise ValueError(
            f"Task {task_id}: {spec.task} already runs once per item; a step cannot run once per item of that (one "
            'level only): read its results with {"$ref": {"task": "' + spec.task + '", "path": "/...", '
            '"aggregate": "collect"}} in a step without foreach'
        )
    why = output_reference_problem(shape_of(spec.task), spec.path, "array")
    if why:
        raise ValueError(f"Task {task_id}: foreach reads {spec.task}: {why}")
    if not items:
        raise ValueError(
            f'Task {task_id}: a step with "foreach" takes the current item in at least one parameter, as '
            '{"$item": "/<field>"} ({"$item": ""} for the whole item)'
        )
    props = ((entry or {}).get("parameters") or {}).get("properties")
    refs: dict[str, TaskRef] = {}
    for param, pointer in items.items():
        if props and param not in props:
            raise ValueError(f"{capability}: unknown parameter {param!r} cannot hold an item")
        why = ref_denied(capability, param)
        if why:
            raise ValueError(f"Task {task_id}: {why}")
        refs[param] = TaskRef(task=spec.task, pointer=item_pointer(spec.path, 0, pointer))
    return spec, refs


def child_id(parent_id: str, index: int) -> str:
    """The spec id of item ``index`` of fan-out step ``parent_id``."""
    return f"{parent_id}{CHILD_SEPARATOR}{index}"


def child_spec(parent: TaskSpec, index: int, count: int) -> TaskSpec:
    """Item ``index`` of ``count`` as an ordinary step: each ``$item`` becomes a ``$ref`` to the list's producer at
    that item's pointer, so the scheduler resolves (and checks, and taints) it like any reference."""
    source = parent.foreach
    if source is None:
        raise ValueError(f"step {parent.id!r} does not fan out")
    params = dict(parent.parameters)
    for param, pointer in find_items(parent.parameters).items():
        params[param] = {REF_KEY: {"task": source.task, "path": item_pointer(source.path, index, pointer)}}
    metadata = {
        **(parent.metadata or {}),
        FOREACH_CHILD_KEY: {"parent": parent.id, "index": index, "of": count},
    }
    return dataclasses.replace(
        parent,
        id=child_id(parent.id, index),
        foreach=None,
        parameters=params,
        depends_on=list(dict.fromkeys([*parent.depends_on, source.task])),
        metadata=metadata,
    )


def expected_item_types(params: Mapping[str, Any], schema: Mapping[str, Any]) -> dict[str, str]:
    """The declared JSON-schema type of each ``$item`` parameter (checked on the real value at run time)."""
    props = schema.get("properties") if isinstance(schema, Mapping) else None
    out: dict[str, str] = {}
    for param in find_items(params):
        decl = (props or {}).get(param)
        if isinstance(decl, Mapping) and isinstance(decl.get("type"), str):
            out[param] = decl["type"]
    return out


def preview(value: Any) -> Any:
    """An item value as kept in the fan-out result: scalars as they are (text shortened), anything else by kind."""
    if isinstance(value, str):
        return value[:ITEM_PREVIEW_CHARS]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return f"<{type(value).__name__}>"


def failure_entry(index: int, item: dict[str, Any], error: str, failure_class: str | None) -> ForeachItemResult:
    """A failed item, with a shortened error and its class."""
    return ForeachItemResult(
        index=index, ok=False, item=item, error=error[:ITEM_ERROR_CHARS], failure_class=failure_class
    )


__all__ = [
    "CHILD_SEPARATOR",
    "FOREACH_CHILD_KEY",
    "ForeachErrorCode",
    "ForeachItemResult",
    "ForeachLimits",
    "ForeachResult",
    "capability_problem",
    "child_id",
    "child_spec",
    "expected_item_types",
    "failure_entry",
    "is_fan_out_result",
    "plan_foreach",
    "preview",
    "spec_problem",
]
