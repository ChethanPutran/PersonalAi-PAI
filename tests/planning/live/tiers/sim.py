"""Fake executors for the tiers: run a plan with canned outputs, no device and no model.

`run_plan` walks a plan in dependency order, resolves every `$ref` against the outputs produced so far with the real
`pai.planning.references.resolve_parameters` (so a pointer that does not exist in the producer's output fails here,
as it would on a real run) and returns result entries shaped like the orchestrator's (`spec_id`, `capability`,
`success`, `output`, `stage`, `failure_class`, `error`), ready for `stage_digest` and `replan_decision`.
A step without a canned output gets one built from the capability's declared result shape (`catalog.synthesize`).
The pure-code built-ins (`data.select`, `text.format`) really run on their resolved parameters, so a selection that
finds nothing, or a template that cannot be filled, fails here as it would on a real run.
"""

from __future__ import annotations

from typing import Any

from pai.dataops.format import FORMAT_ID, format_text, format_values
from pai.dataops.select import SELECT_ID, select_items
from pai.planning.references import RefError, find_refs, resolve_parameters
from tests.planning.live import harness
from tests.planning.live.tiers import catalog
from tests.planning.live.tiers.spec import Code, Failing, Failure, Graph


def _pure(capability: str | None, params: dict[str, Any]) -> Any:
    """The real result of a pure-code built-in, or None for any other capability. Raises ValueError like the step."""
    if capability == SELECT_ID:
        return select_items(
            params.get("items"),
            where=params.get("where"),
            sort_by=params.get("sort_by"),
            order=params.get("order"),
            first=params.get("first"),
        ).model_dump()
    if capability == FORMAT_ID:
        return format_text(params.get("template"), format_values(params), max_chars=params.get("max_chars")).model_dump()
    return None


def _order(graph: Graph) -> list:
    """Steps in an order where every step comes after what it waits for or reads (the plan is already acyclic)."""
    done: list = []
    seen: set[str] = set()

    def visit(task) -> None:
        if task.id in seen:
            return
        seen.add(task.id)
        for dep in sorted(graph.direct(task)):
            visit(graph.by_id[dep])
        done.append(task)

    for task in graph.view.tasks:
        visit(task)
    return done


def looked_up_first(view: harness.PlanView, fail: Failing) -> bool:
    """Whether the step meant to fail reads its value from a lookup (`Failing.not_after`) that returns the real name."""
    lookups = {t.id for t in view.tasks if fail.not_after and t.capability == fail.not_after}
    step = next(t for t in view.tasks if fail.matches(t.capability))
    return any(ref.task in lookups for ref in find_refs(step.parameters or {}).values())


def run_plan(
    view: harness.PlanView,
    outputs: dict[str, Any],
    fail: Failing | None = None,
    *,
    stage: int = 1,
    carried: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[Failure]]:
    """Run the tool steps of `view` with fake results. Returns (result entries, problems with the plan itself).

    `carried`: outputs of earlier stages by label (``s1_task_1``) that a step of this plan may `$ref`."""
    graph = Graph(view)
    results: list[dict[str, Any]] = []
    problems: list[Failure] = []
    produced: dict[str, Any] = dict(carried or {})
    broken: set[str] = set()
    failed_once = False
    known = catalog.capabilities()
    for task in _order(graph):
        if not graph.is_tool(task):
            continue
        entry: dict[str, Any] = {
            "spec_id": task.id,
            "task_id": f"fake-{task.id}",
            "capability": task.capability,
            "stage": stage,
            "device_id": task.preferred_device,
        }
        if graph.direct(task) & broken:
            broken.add(task.id)
            results.append({**entry, "success": False, "status": "skipped", "error": "a step it needs failed"})
            continue
        try:
            resolved, _ = resolve_parameters(task.parameters or {}, produced)
        except RefError as exc:
            problems.append(Failure(Code.SIM_REF_UNRESOLVED, f"{task.id} ({task.capability}): {exc}"))
            broken.add(task.id)
            results.append(
                {**entry, "success": False, "status": "failed", "failure_class": "invalid_input", "error": str(exc)}
            )
            continue
        if fail and not failed_once and fail.matches(task.capability):
            failed_once = True
            broken.add(task.id)
            results.append(
                {
                    **entry,
                    "success": False,
                    "status": "failed",
                    "failure_class": fail.failure_class,
                    "error": fail.error,
                }
            )
            continue
        try:
            output = _pure(task.capability, resolved)
        except ValueError as exc:
            problems.append(Failure(Code.SIM_STEP_INVALID, f"{task.id} ({task.capability}): {exc}"))
            broken.add(task.id)
            results.append(
                {**entry, "success": False, "status": "failed", "failure_class": "invalid_input", "error": str(exc)}
            )
            continue
        if output is None:
            output = outputs.get(task.capability)
        if output is None:
            info = known.get(task.capability or "")
            output = catalog.synthesize(info.output if info else None)
        produced[task.id] = output
        results.append({**entry, "success": True, "status": "completed", "output": output})
    return results, problems
