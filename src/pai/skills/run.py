"""One run of a skill: the outline engine (``HierarchicalRun``) with the user's steps as the outline (PAI-ORCH-023 5.3).

What differs from a planned outline: no model writes, rewords, drops or adds a step; a fixed step (``do``) becomes its
task by code, so it costs no planner call; a step may let the run go on after it failed. What does not differ: every
task passes the verifier and then authorization, confirmation and audit in the orchestrator. Nothing here executes or
approves anything.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, cast

from pydantic import BaseModel, ConfigDict, Field

from pai.common.enums.planning import PlanLanguage
from pai.common.enums.skills import OnFailure
from pai.planning.models import Plan, TaskSpec
from pai.planning.recovery import REPLAN_NOTE_CAPABILITY
from pai.planning.references import find_refs
from pai.planning.script.given import GIVEN_CONTEXT_KEY, GivenResults
from pai.planning.stage_refs import prior_outputs_for_next_stage, prior_task_map
from pai.planning.staging import stage_digest, stage_untrusted
from pai.planning.strategies.hierarchical import (
    MAX_FAILURE_TEXT,
    OUTLINE_NOTE_ID,
    Expansion,
    HierarchicalLimits,
    HierarchicalPlanner,
    HierarchicalRun,
    HierarchicalStrategy,
    OutlineObserver,
    StopReason,
)
from pai.planning.strategies.outline import (
    MAX_STEP_GOAL_CHARS,
    Outline,
    OutlineStep,
    OutlineStepStatus,
    clip,
)
from pai.skills.lint import step_waits
from pai.skills.models import MAX_PARAMETERS, MAX_STEPS, ParameterValue, Skill, SkillStep
from pai.skills.placeholders import PlaceholderError, fill, fill_text
from pai_trace.tracer import get_tracer

#: key of the plan record (``plans.extra``) that holds the launch; the ``outline`` prefix is what a resume carries over
LAUNCH_RECORD_KEY = "outline_skill"
#: the step whose checkpoint stopped the run, and the engine's own record of how many waves ran
WAITING_RECORD_KEY = "outline_waiting"
WAVE_RECORD_KEY = "outline_wave_no"
#: the id of a fixed step's one task inside its step
FIXED_TASK_ID = "task_1"
_SETTLED = frozenset({OutlineStepStatus.DONE, OutlineStepStatus.FAILED, OutlineStepStatus.SKIPPED})


class LaunchStep(BaseModel):
    """A step with every value filled in and its links as step numbers."""

    model_config = ConfigDict(frozen=True)

    goal: str
    do: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)  # Any: a capability's own JSON parameters
    after: list[int] = Field(default_factory=list)
    reads: list[int] = Field(default_factory=list)  # the steps whose results its parameters take
    on_failure: OnFailure = OnFailure.STOP
    expects: str = ""
    checkpoint: str = ""


class SkillLaunch(BaseModel):
    """Everything one run needs, fixed when it starts: editing the skill meanwhile changes nothing."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    goal_id: str = ""  # the request that started it: every request of the run files its plans under this id
    skill_id: str
    slug: str
    name: str
    version: int
    guidance: str = ""
    parameters: dict[str, ParameterValue] = Field(default_factory=dict, max_length=MAX_PARAMETERS)
    steps: list[LaunchStep] = Field(min_length=1, max_length=MAX_STEPS)

    @property
    def goal(self) -> str:
        """The request in words: what the reply is written for and what the history shows."""
        lines = [f'Run my skill "{self.name}":']
        lines += [f"{number}. {step.goal}" for number, step in enumerate(self.steps, start=1)]
        if self.guidance:
            lines += ["", self.guidance]
        return "\n".join(lines)

    def outline(self) -> Outline:
        """The steps as the outline the engine walks through."""
        return Outline(
            steps=[
                OutlineStep(id=number, goal=step.goal, expects=step.expects, depends_on=list(step.after))
                for number, step in enumerate(self.steps, start=1)
            ]
        ).check()


def _launch_step(
    step: SkillStep, waits: list[str], numbers: Mapping[str, int], values: Mapping[str, ParameterValue], now: datetime
) -> LaunchStep:
    goal = clip(fill_text(step.label, values, now), MAX_STEP_GOAL_CHARS + 1)
    if len(goal) > MAX_STEP_GOAL_CHARS:
        raise PlaceholderError(f"step {step.id} is too long once the values are filled in")
    refs = find_refs(step.arguments)
    arguments = fill({k: v for k, v in step.arguments.items() if k not in refs}, values, now)
    for name, ref in refs.items():
        label = f"s{numbers[ref.task]}_{FIXED_TASK_ID}"
        arguments[name] = {"$ref": {**ref.to_dict()["$ref"], "task": label}}
    return LaunchStep(
        goal=goal,
        do=step.do,
        arguments=arguments,
        after=[numbers[w] for w in waits],
        reads=sorted({numbers[r.task] for r in refs.values()}),
        on_failure=step.on_failure,
        expects=clip(fill_text(step.expects, values, now), MAX_STEP_GOAL_CHARS),
        checkpoint=clip(fill_text(step.checkpoint, values, now), MAX_STEP_GOAL_CHARS),
    )


def build_launch(skill: Skill, values: Mapping[str, ParameterValue], *, run_id: str, now: datetime) -> SkillLaunch:
    """The run of ``skill`` with these parameter values. ``PlaceholderError`` when a value cannot be used."""
    numbers = {step.id: number for number, step in enumerate(skill.steps, start=1)}
    waits = step_waits(skill.steps)
    return SkillLaunch(
        run_id=run_id,
        skill_id=skill.id,
        slug=skill.slug,
        name=skill.name,
        version=skill.version,
        guidance=skill.body.strip(),
        parameters=dict(values),
        steps=[_launch_step(step, waits[step.id], numbers, values, now) for step in skill.steps],
    )


@dataclass(frozen=True)
class PausedRun:
    """A run that stopped at a checkpoint, as its records kept it."""

    launch: SkillLaunch
    outline: Outline
    step: int  # the step the user looked at
    wave: int
    results: list[dict[str, Any]]
    note: str = ""  # what the user wants changed in that step; "" = go on


class SkillPlanner(HierarchicalPlanner, Protocol):
    """What a skill run needs from the planner."""

    plan_language: PlanLanguage

    async def create_fixed_plan(
        self, capability: str, parameters: dict[str, Any], context: dict[str, Any], *, title: str
    ) -> Plan: ...


class SkillRun(HierarchicalRun):
    """The state of one skill run."""

    launch: SkillLaunch
    waiting: int | None = None  # the step whose checkpoint stopped the run
    _redo: tuple[int, str, str] | None = None  # step, what the user wants changed, what it returned before

    @classmethod
    def going_on(
        cls, paused: PausedRun, planner: HierarchicalPlanner, limits: HierarchicalLimits, context: dict[str, Any]
    ) -> SkillRun:
        """The run after its checkpoint: from the next step, or that step once more with the user's note."""
        results = paused.results
        outline = paused.outline.model_copy(deep=True)
        redo = None
        if paused.note:
            seen = [r for r in results if r.get("stage") == paused.step]
            results = [r for r in results if r.get("stage") != paused.step]
            step = outline.step(paused.step)
            step.status, step.attempts = OutlineStepStatus.PENDING, 0
            step.tainted = step.tainted or stage_untrusted(seen)
            redo = (paused.step, paused.note, stage_digest(seen))
        run = cls(planner, limits, paused.launch.goal, context, outline=outline, results=results, wave=paused.wave)
        run.launch, run._redo = paused.launch, redo
        return run

    @classmethod
    def for_launch(
        cls, launch: SkillLaunch, planner: HierarchicalPlanner, limits: HierarchicalLimits, context: dict[str, Any]
    ) -> SkillRun:
        """A fresh run of ``launch``."""
        run = cls(planner, limits, launch.goal, context, outline=launch.outline())
        run.launch = launch
        return run

    async def start(self) -> Plan | None:
        """The first plan. There is no outline to make; None = nothing could be planned (``stop`` says why)."""
        return await self._plan_wave()

    # ------------------------------------------------------------------ the engine's hooks

    def _spec(self, step: OutlineStep) -> LaunchStep:
        return self.launch.steps[step.id - 1]

    def _needs_planner(self, step: OutlineStep) -> bool:
        return self._spec(step).do is None

    def _goal_for(self, step: OutlineStep) -> str:
        """Only this step's words and the guidance: a device or file another step names must not steer this one."""
        about = f'(This is step {step.id} of {len(self.launch.steps)} of my skill "{self.launch.name}".)'
        change = ""
        if self._redo is not None and self._redo[0] == step.id:
            change = f"I saw the earlier result of this step and want it changed: {self._redo[1]}"
        return "\n\n".join(part for part in (step.goal, change, about, self.launch.guidance) if part)

    def _data_block(self, step: OutlineStep, needed: list[dict[str, Any]]) -> str:
        """With the earlier result of a step the user wants changed: it is data, like every result."""
        block = super()._data_block(step, needed)
        if self._redo is None or self._redo[0] != step.id:
            return block
        return f"{block}\n\nWHAT THIS STEP RETURNED BEFORE THE USER ASKED FOR A CHANGE:\n{self._redo[2]}"

    def _pauses(self) -> bool:
        assert self.outline is not None
        asking = [n for n in self._wave_done if self.launch.steps[n - 1].checkpoint]
        if not asking or not self.outline.with_status(OutlineStepStatus.PENDING):
            return False
        self.waiting, self.stop = asking[-1], StopReason.CHECKPOINT
        return True

    @property
    def question(self) -> str | None:
        """What the run waits for the user to answer."""
        return self.launch.steps[self.waiting - 1].checkpoint if self.waiting is not None else None

    @property
    def can_change(self) -> bool:
        """Whether the user may ask for another version of what they look at: a fixed step has only one."""
        return self.waiting is not None and self.launch.steps[self.waiting - 1].do is None

    def reply_plan(self) -> Plan:
        """At a checkpoint the reply shows what the user has to judge, not a summary of the whole skill."""
        plan = super().reply_plan()
        if self.waiting is not None:
            plan.goal = (
                f'My skill "{self.launch.name}" paused after step {self.waiting} so I can check it. Show me in full what '
                f"that step produced ({self.launch.steps[self.waiting - 1].goal}). The later steps have not run."
            )
        return plan

    def _ready(self) -> list[OutlineStep]:
        """A step waits for the steps before it to be over. One that failed counts as over: had it been one that stops
        the run, the run would have ended."""
        assert self.outline is not None
        over = {s.id for s in self.outline.steps if s.status in _SETTLED}
        ready = [s for s in self.outline.with_status(OutlineStepStatus.PENDING) if set(s.depends_on) <= over]
        if not self._writes_scripts:
            return ready
        # A plan has one script, so a worded step runs alone, after the fixed ones that can run beside each other.
        return [s for s in ready if not self._needs_planner(s)] or ready[:1]

    @property
    def _writes_scripts(self) -> bool:
        return cast("SkillPlanner", self.planner).plan_language is PlanLanguage.SCRIPT

    def _given_to(self, step: OutlineStep, needed: list[dict[str, Any]]) -> dict[str, Any]:
        """The results a script can use by name: of the steps before, and of an earlier try of this one."""
        if not self._writes_scripts:
            return {}
        before = [r for r in self.results if r.get("stage") == step.id and r.get("capability") != REPLAN_NOTE_CAPABILITY]
        notes = []
        if failure := self._failures.get(step.id):
            notes.append(f"AN EARLIER TRY OF THIS STEP FAILED:\n{failure}")
        if self._redo is not None and self._redo[0] == step.id:
            notes.append(f"WHAT THIS STEP RETURNED BEFORE THE USER ASKED FOR A CHANGE:\n{self._redo[2]}")
        given = GivenResults(
            entries=tuple([*needed, *before]), notes="\n\n".join(notes), first_call=self._next_call(step.id)
        )
        return {GIVEN_CONTEXT_KEY: given}

    def _next_call(self, step_id: int) -> int:
        """A second script of a step counts on, so that no result of the first is taken for one of its own."""
        made = [int(t.id[1:]) for t in self._ran.get(step_id, []) if t.script is not None]
        return max(made, default=0) + 1

    def _step_failed(self, step: OutlineStep, reason: StopReason, detail: str) -> None:
        if self._spec(step).on_failure is OnFailure.STOP:
            super()._step_failed(step, reason, detail)
            return
        self._skip_readers_of(step.id)

    def _skip_readers_of(self, step_id: int) -> None:
        """Skip the steps that take a value from a step that has none."""
        assert self.outline is not None
        for step in self.outline.with_status(OutlineStepStatus.PENDING):
            if step_id in self._spec(step).reads:
                step.status = OutlineStepStatus.SKIPPED
                step.note = f"not run: it needs the result of step {step_id}"
                self._skip_readers_of(step.id)

    async def _expand(self, step: OutlineStep) -> Expansion:
        spec = self._spec(step)
        if spec.do is None:
            return await super()._expand(step)
        assert self.outline is not None
        out = Expansion(step=step)
        step.attempts += 1
        if self.total_tasks >= self.limits.max_total_tasks:
            out.stop, out.error = StopReason.TASK_BUDGET, f"{self.total_tasks + 1} tasks in total"
            return out
        needed = [r for r in self.results if r.get("stage") in set(self.outline.closure(step.id))]
        context = {**self.context, "prior_tasks": prior_task_map(prior_outputs_for_next_stage(needed))}
        async with get_tracer().span("skill.fixed_step", step=step.id, capability=spec.do) as span:
            try:
                plan = await cast("SkillPlanner", self.planner).create_fixed_plan(
                    spec.do, dict(spec.arguments), context, title=step.goal
                )
            except ValueError as exc:  # the call does not fit the capability as it is offered now
                out.error = clip(exc, MAX_FAILURE_TEXT)
                span.set_error(out.error)
                return out
        self.total_tasks += len(plan.tasks)
        out.tasks = plan.tasks
        return out

    # ------------------------------------------------------------------ what is reported and kept

    def carried(self) -> dict[str, Any]:
        """A step that failed without stopping the run still makes the request one that did not fully succeed."""
        out = super().carried()
        assert self.outline is not None
        incomplete = self.outline.with_status(OutlineStepStatus.FAILED, OutlineStepStatus.SKIPPED)
        if incomplete and not self.asked and OUTLINE_NOTE_ID not in out["failed"]:
            out["failed"].append(OUTLINE_NOTE_ID)
        return out

    def _record_metadata(self) -> dict[str, Any]:
        record = {**super()._record_metadata(), LAUNCH_RECORD_KEY: self.launch.model_dump(mode="json")}
        if self.launch.goal_id:
            record["goal_id"] = self.launch.goal_id
        if self.waiting is not None:
            record[WAITING_RECORD_KEY] = self.waiting
        return record


class SkillStrategy(HierarchicalStrategy):
    """Pinned for one run, whatever ``orchestration.planning_strategy`` says."""

    own_outline = True

    def __init__(
        self,
        launch: SkillLaunch,
        limits: HierarchicalLimits,
        observer: OutlineObserver | None = None,
        paused: PausedRun | None = None,
    ) -> None:
        super().__init__(limits)
        self.launch = launch
        self.paused = paused
        self.run: SkillRun | None = None  # the run of this request, once it started
        self.observer = observer

    def new_run(self, planner: HierarchicalPlanner, goal: str, context: dict[str, Any]) -> SkillRun:
        """The run of the launch (``goal`` is the launch's own)."""
        if self.paused is not None:
            run = SkillRun.going_on(self.paused, planner, self.limits, context)
        else:
            run = SkillRun.for_launch(self.launch, planner, self.limits, context)
        return self._following(run)

    def _following(self, run: SkillRun) -> SkillRun:
        run.observer = self.observer
        self.run = run
        return run

    @property
    def waiting_question(self) -> str | None:
        """What the run asked when it stopped at a checkpoint; None when it did not."""
        return self.run.question if self.run is not None else None

    def restore_run(
        self,
        planner: HierarchicalPlanner,
        goal: str,
        context: dict[str, Any],
        meta: Mapping[str, Any],
        *,
        outline: Outline,
        wave_specs: list[TaskSpec],
        results: list[dict[str, Any]],
    ) -> SkillRun:
        """The interrupted run, with the steps it started with."""
        run = cast(
            "SkillRun",
            SkillRun.from_record(
                planner, self.limits, goal, context, meta, outline=outline, wave_specs=wave_specs, results=results
            ),
        )
        run.launch = self.launch
        return self._following(run)


def skill_limits(launch: SkillLaunch, configured: HierarchicalLimits) -> HierarchicalLimits:
    """The budgets of a skill run: one planner call and one correction for each worded step, and no revision."""
    worded = sum(1 for step in launch.steps if step.do is None)
    return HierarchicalLimits(
        max_steps=MAX_STEPS,
        max_tasks_per_step=configured.max_tasks_per_step,
        max_total_tasks=max(configured.max_total_tasks, len(launch.steps)),
        max_planner_calls=2 * worded,
        revise=False,
    )
