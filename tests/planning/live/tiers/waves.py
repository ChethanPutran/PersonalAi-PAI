"""Merge the waves of a hierarchical run into the one plan the scenario checks expect (PAI-ORCH-033, scoring).

A hierarchical run plans one wave per group of ready outline steps. Inside a wave every task id carries its step
(``h<step>_<id>``); a later wave reaches an earlier step's output with the label ``s<step>_<id>`` (the scheduler resolves
it from the finished steps), and it waits for the earlier waves because the outline says so, not because a task lists
a ``depends_on``. The checks (`spec.check`) read ONE plan: a ``$ref`` must name a step of the plan that the reader
waits for. Scored on the raw waves, a correct multi-wave run looked like ``no_ref_handoff`` / ``wrong_order``.

``merge_waves`` rewrites the labels to the merged ids and adds the waits the outline implies (a task waits for every
task of the steps its step needs, and for the producer of any ``$ref`` it reads), so a correct multi-wave plan passes
exactly the checks a correct single plan passes, and a wrong one still fails. Pure functions; no model.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from pai.planning.models import TaskSpec

_WAVE_ID = re.compile(r"^h(?P<step>\d+)_(?P<rest>.+)$")
_LABEL = re.compile(r"^s(?P<step>\d+)_(?P<rest>.+)$")


def step_of(task_id: str) -> int | None:
    """The outline step a merged task id belongs to (``h2_task_1`` -> 2), None for an id without a step prefix."""
    found = _WAVE_ID.match(task_id)
    return int(found["step"]) if found else None


def _rewrite(value: Any, labels: Mapping[str, str]) -> Any:
    """``$ref`` objects whose task is a ``s<step>_<id>`` label of a merged task, pointing at the merged id instead."""
    if isinstance(value, dict):
        ref = value.get("$ref")
        if set(value) == {"$ref"} and isinstance(ref, dict) and ref.get("task") in labels:
            return {"$ref": {**ref, "task": labels[ref["task"]]}}
        return {k: _rewrite(v, labels) for k, v in value.items()}
    if isinstance(value, list):
        return [_rewrite(v, labels) for v in value]
    return value


def _ref_tasks(value: Any) -> set[str]:
    if isinstance(value, dict):
        ref = value.get("$ref")
        if set(value) == {"$ref"} and isinstance(ref, dict) and ref.get("task"):
            return {str(ref["task"])}
        return {t for v in value.values() for t in _ref_tasks(v)}
    if isinstance(value, list):
        return {t for v in value for t in _ref_tasks(v)}
    return set()


def merge_waves(waves: Sequence[Sequence[TaskSpec]], step_needs: Mapping[int, Collection[int]]) -> list[TaskSpec]:
    """One task list for all the waves, in wave order.

    ``step_needs``: outline step -> the steps it needs (``OutlineStep.depends_on``). Tasks whose id has no step prefix
    are kept as they are."""
    tasks = [t for wave in waves for t in wave]
    labels: dict[str, str] = {}
    by_step: dict[int, list[str]] = {}
    for t in tasks:
        found = _WAVE_ID.match(t.id)
        if found:
            labels[f"s{found['step']}_{found['rest']}"] = t.id
            by_step.setdefault(int(found["step"]), []).append(t.id)
    merged: list[TaskSpec] = []
    for t in tasks:
        params = _rewrite(t.parameters or {}, labels)
        waits = list(t.depends_on or [])
        step = step_of(t.id)
        wanted = [w for need in sorted(step_needs.get(step, ())) if step is not None for w in by_step.get(need, ())]
        wanted += [p for p in sorted(_ref_tasks(params)) if p != t.id]
        for w in wanted:
            if w != t.id and w not in waits:
                waits.append(w)
        merged.append(dataclasses.replace(t, parameters=params, depends_on=waits))
    return merged


__all__ = ["merge_waves", "step_of"]
