"""The outline of the ``hierarchical`` strategy: a short list of steps in words, with dependencies (PAI-ORCH-031 4.3).

An outline is DATA and carries no authority. A step has a goal and an expectation in plain words and the ids of the
steps it needs: no capability, no parameter, no device. The tasks of a step are planned only when the step becomes
current (``HierarchicalRun``), through the normal planner and verifier, so a model-written outline can never make
anything run. Every model-written field is clipped and single-lined here, and the shape is checked (size, unknown
dependencies, cycles) before an outline is accepted. Pure: no I/O, no model.

A revision (``Outline.revised``) may reword, reorder (by dependencies), drop or add steps that have not started; it can
never change a step that is running or finished, or make a step wait for one that can no longer run.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

#: An outline shorter than this is not worth the extra calls: the strategy plans the goal in one shot instead.
OUTLINE_MIN_STEPS = 3
MAX_STEP_GOAL_CHARS = 300
MAX_STEP_EXPECTS_CHARS = 300
MAX_STEP_NOTE_CHARS = 300
_SPACES = re.compile(r"\s+")


def clip(text: object, limit: int) -> str:
    """Single-line, trimmed, length-bounded text: the only form in which model-written words enter an outline."""
    return _SPACES.sub(" ", str(text or "")).strip()[:limit]


class OutlineStepStatus(StrEnum):
    """Where a step is. ``expanding`` = its tasks are being planned, ``running`` = they were handed to the scheduler."""

    PENDING = "pending"
    EXPANDING = "expanding"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


#: Statuses a step cannot leave (a revision must not touch them, a dependant of a FAILED or SKIPPED step never runs).
FINAL_STATUSES = frozenset({OutlineStepStatus.DONE, OutlineStepStatus.FAILED, OutlineStepStatus.SKIPPED})


class OutlineProblem(StrEnum):
    """Why an outline or a revision was refused (stable codes for traces and tests)."""

    UNPARSABLE = "unparsable"
    TOO_FEW_STEPS = "too_few_steps"
    TOO_MANY_STEPS = "too_many_steps"
    EMPTY_GOAL = "empty_goal"
    UNKNOWN_DEPENDENCY = "unknown_dependency"
    SELF_DEPENDENCY = "self_dependency"
    CYCLE = "cycle"
    FINISHED_STEP_CHANGED = "finished_step_changed"
    DEPENDS_ON_DEAD_STEP = "depends_on_dead_step"


class OutlineError(ValueError):
    """An outline or a revision that cannot be accepted. ``problem`` is the stable code."""

    def __init__(self, problem: OutlineProblem, detail: str = "") -> None:
        self.problem = problem
        super().__init__(f"{problem.value}: {detail}" if detail else problem.value)


class StepTask(BaseModel, frozen=True):
    """One task a step ran: its id inside the step, the id it had in the combined run, and what it was.

    Kept so a resumed outline can rebuild the data the later steps read through ``$ref`` (their stored outputs)."""

    task: str
    wave_task: str
    capability: str


class OutlineStep(BaseModel):
    """One step of an outline: words, dependencies and where it stands."""

    model_config = ConfigDict(validate_assignment=True)

    id: int = Field(ge=1)
    goal: str = Field(min_length=1, max_length=MAX_STEP_GOAL_CHARS)
    expects: str = Field(default="", max_length=MAX_STEP_EXPECTS_CHARS)
    depends_on: list[int] = Field(default_factory=list)
    status: OutlineStepStatus = OutlineStepStatus.PENDING
    #: planned (or revised) from results an outsider may have written: every task of its expansion asks again, once
    tainted: bool = False
    #: expansions made for this step (1 = first, 2 = after a failure of its own call)
    attempts: int = Field(default=0, ge=0)
    #: why the step failed or was skipped, in plain words (never raw tool output)
    note: str = Field(default="", max_length=MAX_STEP_NOTE_CHARS)
    #: the stage number its tasks ran under and what they were (for resume)
    wave: int | None = None
    tasks: list[StepTask] = Field(default_factory=list)


class DraftStep(BaseModel):
    """A step as the model wrote it. Unknown keys (a model that adds ``capability``) are ignored and never used."""

    model_config = ConfigDict(extra="ignore")

    id: int | str | None = None
    goal: str = ""
    expects: str = ""
    depends_on: list[int | str] = Field(default_factory=list)


class OutlineDraft(BaseModel):
    """The outline call's answer: ``{"steps": [...]}``."""

    model_config = ConfigDict(extra="ignore")

    steps: list[DraftStep] = Field(default_factory=list)


class OutlineRevision(BaseModel):
    """The revise call's answer: ``{"unchanged": true}`` or the full list of REMAINING steps."""

    model_config = ConfigDict(extra="ignore")

    unchanged: bool = False
    reason: str = ""
    steps: list[DraftStep] = Field(default_factory=list)


def _ident(value: object) -> str | None:
    """The name a model gave a step or a dependency ("2", "s2", "#2", "a"), compared as text; None when there is none."""
    text = str(value if value is not None else "").strip().lstrip("sS#").lower()
    return text or None


class Outline(BaseModel):
    """The steps of a goal, in the order the model wrote them, with their dependencies."""

    steps: list[OutlineStep]
    #: accepted revisions so far
    revisions: int = Field(default=0, ge=0)

    def check(self) -> Outline:
        """Raise ``OutlineError`` unless the shape is sound (unique ids, known dependencies, no cycle); returns self.

        Not a pydantic validator: pydantic would wrap the error, and callers need the stable ``problem`` code."""
        ids = [s.id for s in self.steps]
        if len(set(ids)) != len(ids):
            raise OutlineError(OutlineProblem.UNKNOWN_DEPENDENCY, "duplicate step ids")
        known = set(ids)
        for s in self.steps:
            if s.id in s.depends_on:
                raise OutlineError(OutlineProblem.SELF_DEPENDENCY, f"step {s.id} waits for itself")
            missing = [d for d in s.depends_on if d not in known]
            if missing:
                raise OutlineError(OutlineProblem.UNKNOWN_DEPENDENCY, f"step {s.id} waits for unknown {missing}")
        self._check_acyclic()
        return self

    def _check_acyclic(self) -> None:
        waits = {s.id: set(s.depends_on) for s in self.steps}
        while waits:
            free = [i for i, deps in waits.items() if not deps]
            if not free:
                raise OutlineError(OutlineProblem.CYCLE, f"steps {sorted(waits)} wait for each other")
            for i in free:
                del waits[i]
            for deps in waits.values():
                deps.difference_update(free)

    # ---- reading ----

    def step(self, step_id: int) -> OutlineStep:
        """The step with this id (KeyError if there is none)."""
        for s in self.steps:
            if s.id == step_id:
                return s
        raise KeyError(step_id)

    def with_status(self, *statuses: OutlineStepStatus) -> list[OutlineStep]:
        """The steps in any of ``statuses``, in outline order."""
        return [s for s in self.steps if s.status in statuses]

    def ready(self) -> list[OutlineStep]:
        """Pending steps whose every dependency is DONE, in outline order."""
        done = {s.id for s in self.steps if s.status is OutlineStepStatus.DONE}
        return [s for s in self.steps if s.status is OutlineStepStatus.PENDING and set(s.depends_on) <= done]

    def closure(self, step_id: int) -> list[int]:
        """Every step the given one needs, directly or not, in outline order."""
        wanted: set[int] = set()
        todo = list(self.step(step_id).depends_on)
        while todo:
            i = todo.pop()
            if i not in wanted:
                wanted.add(i)
                todo.extend(self.step(i).depends_on)
        return [s.id for s in self.steps if s.id in wanted]

    def active_count(self) -> int:
        """Steps that count against the size limit: everything except steps a revision dropped."""
        return sum(1 for s in self.steps if not (s.status is OutlineStepStatus.SKIPPED and s.note == DROPPED_NOTE))

    def view(self, current: set[int] | None = None) -> str:
        """The outline as bounded plain text for a prompt data block: one line per step."""
        lines = []
        for s in self.steps:
            mark = "CURRENT STEP" if current and s.id in current else s.status.value
            needs = f" (needs {', '.join(str(d) for d in s.depends_on)})" if s.depends_on else ""
            expects = f" -> expects: {s.expects}" if s.expects else ""
            lines.append(f"{s.id}. [{mark}] {s.goal}{needs}{expects}")
        return "\n".join(lines)

    def record(self) -> dict[str, Any]:
        """The outline as plain JSON for the plan record (``plans.extra``): what a resume needs."""
        return self.model_dump(mode="json")

    # ---- changing ----

    def revised(self, revision: OutlineRevision, *, max_steps: int) -> Outline:
        """A new outline with the revision applied to the steps that have not started.

        Steps named by their existing id keep it and may be reworded or re-wired; steps left out are dropped (kept in
        the outline as skipped, so the history shows it); steps with an unknown id are new and get the next free ids.
        Raises ``OutlineError`` (and changes nothing) when the result is not acceptable."""
        by_id = {s.id: s for s in self.steps}
        next_id = max(by_id, default=0) + 1
        mapping: dict[str, int] = {str(i): i for i in by_id}  # the model's name for a step -> the real id
        draft_steps: list[tuple[DraftStep, int]] = []
        for d in revision.steps:
            model_id = _ident(d.id)
            current = by_id.get(int(model_id)) if model_id is not None and model_id.isdigit() else None
            if current is not None:
                if current.status is not OutlineStepStatus.PENDING:
                    raise OutlineError(OutlineProblem.FINISHED_STEP_CHANGED, f"step {current.id} is {current.status}")
                real = current.id
            else:
                real = next_id
                next_id += 1
            if model_id is not None:
                mapping[model_id] = real
            draft_steps.append((d, real))
        if len({real for _, real in draft_steps}) != len(draft_steps):
            raise OutlineError(OutlineProblem.UNKNOWN_DEPENDENCY, "a step is listed twice")
        kept = {real for _, real in draft_steps}
        rest = [s.model_copy(deep=True) for s in self.steps if s.id not in kept]
        for s in rest:
            if s.status is OutlineStepStatus.PENDING:
                s.status, s.note = OutlineStepStatus.SKIPPED, DROPPED_NOTE
        written: list[OutlineStep] = []
        for d, real in draft_steps:
            goal = clip(d.goal, MAX_STEP_GOAL_CHARS)
            if not goal:
                raise OutlineError(OutlineProblem.EMPTY_GOAL, "a revised step has no goal")
            deps: list[int] = []
            for raw in d.depends_on:
                ref = _ident(raw)
                dep = mapping.get(ref) if ref is not None else None
                if dep is None:
                    raise OutlineError(OutlineProblem.UNKNOWN_DEPENDENCY, f"revised step waits for unknown {raw!r}")
                if dep not in deps:
                    deps.append(dep)
            old = by_id.get(real)
            written.append(
                OutlineStep(
                    id=real,
                    goal=goal,
                    expects=clip(d.expects, MAX_STEP_EXPECTS_CHARS),
                    depends_on=deps,
                    tainted=old.tainted if old else False,
                    attempts=old.attempts if old else 0,
                )
            )
        # finished and dropped steps keep their place at the front; the steps the model wrote follow in its order
        steps = [*rest, *written]
        outline = Outline(steps=steps, revisions=self.revisions + 1).check()
        for s in outline.steps:
            if s.status is OutlineStepStatus.PENDING:
                for dep in s.depends_on:
                    if outline.step(dep).status in (OutlineStepStatus.FAILED, OutlineStepStatus.SKIPPED):
                        raise OutlineError(OutlineProblem.DEPENDS_ON_DEAD_STEP, f"step {s.id} waits for step {dep}")
        if outline.active_count() > max_steps:
            raise OutlineError(OutlineProblem.TOO_MANY_STEPS, f"{outline.active_count()} steps, at most {max_steps}")
        return outline


#: ``OutlineStep.note`` of a step a revision removed (a dropped step does not count against the size limit).
DROPPED_NOTE = "dropped by a revision"


def outline_from_draft(draft: OutlineDraft, *, min_steps: int = OUTLINE_MIN_STEPS, max_steps: int) -> Outline:
    """Validate the model's first outline and number its steps 1..N in the order written.

    Raises ``OutlineError``: too few or too many steps, a step with no goal, a dependency on a step that does not exist
    (or on itself), a cycle."""
    if len(draft.steps) < min_steps:
        raise OutlineError(OutlineProblem.TOO_FEW_STEPS, f"{len(draft.steps)} steps, at least {min_steps}")
    if len(draft.steps) > max_steps:
        raise OutlineError(OutlineProblem.TOO_MANY_STEPS, f"{len(draft.steps)} steps, at most {max_steps}")
    mapping: dict[str, int] = {}
    for position, d in enumerate(draft.steps, start=1):
        mapping[_ident(d.id) or f"#{position}"] = position
    steps = []
    for position, d in enumerate(draft.steps, start=1):
        goal = clip(d.goal, MAX_STEP_GOAL_CHARS)
        if not goal:
            raise OutlineError(OutlineProblem.EMPTY_GOAL, f"step {position} has no goal")
        deps: list[int] = []
        for raw in d.depends_on:
            ref = _ident(raw)
            dep = mapping.get(ref) if ref is not None else None
            if dep is None:
                raise OutlineError(OutlineProblem.UNKNOWN_DEPENDENCY, f"step {position} waits for unknown {raw!r}")
            if dep not in deps:
                deps.append(dep)
        steps.append(
            OutlineStep(id=position, goal=goal, expects=clip(d.expects, MAX_STEP_EXPECTS_CHARS), depends_on=deps)
        )
    return Outline(steps=steps).check()
