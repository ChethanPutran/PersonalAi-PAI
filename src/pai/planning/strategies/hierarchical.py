"""``hierarchical``: an outline first, then ONE step at a time is planned, run and (rarely) revised (PAI-ORCH-031 4.3).

The loop, owned by ``HierarchicalRun`` (one per request):

1. ``start()``: one outline call (``outline.py``: steps in words, no capability) and the expansion of the steps that can
   start. The first plan returned is a normal verified plan of concrete tasks. An outline that is unusable (too few
   steps, a cycle, not JSON ...) means the goal is simply planned in one shot (``fallback_reason``).
2. The ORCHESTRATOR runs each plan through ``_execute_plan`` (authorization, confirmation, audit: this module never
   executes anything) and hands the result to ``advance()``.
3. ``advance()`` records what happened per step. A step whose tasks failed because of their own call is expanded once
   more with the failure as data; any other failure (a denial, a decline, a timeout, a lost device ...) stops the run
   cleanly, and a stopped run is never "repaired" by another expansion or a revision. When a finished step's result
   looks unexpected the planner is asked ONCE whether the steps that have not started still hold (``revise``). Then
   the next steps that have their inputs are expanded together into one plan, so independent steps run side by side
   under the scheduler's own limits.
4. When nothing is left, or a budget ran out, the run ends and the orchestrator composes ONE reply from every step's
   results (``carried``), which says plainly what ran and what did not.

What a result is allowed to do: it reaches the planner only as a bounded, boundary-escaped data block (the same channel
as staged planning) and as ``$ref`` labels (``s<step>_<task>``) the scheduler resolves. When an output an outsider may
have written feeds a step, every task of that step's expansion is marked tainted (once-only approval). The outline
never carries authority: every task still comes from the planner, passes the verifier and the approval gates.
"""

from __future__ import annotations

import asyncio
import dataclasses
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from loguru import logger

from pai.common.enums.planning import PlanningStrategyName
from pai.llm.limits import UsageLimitExceeded
from pai.planning.models import Plan, PlanStatus, TaskSpec
from pai.planning.output_shapes import resolve_shape
from pai.planning.recovery import (
    REPLAN_NOTE_CAPABILITY,
    failed_steps,
    failure_class_of,
    rename_tasks,
    repeated_calls,
    replan_decision,
)
from pai.planning.script.judgement import chose_nothing
from pai.planning.script.record import SCRIPT_KEY
from pai.planning.stage_refs import prior_outputs_for_next_stage, prior_task_map
from pai.planning.staging import (
    CONTINUE_CAPABILITY_ID,
    EXPAND_CONTEXT_KEY,
    EXPAND_MAX_TASKS_CONTEXT_KEY,
    OFFER_CONTINUE_CONTEXT_KEY,
    stage_digest,
    stage_untrusted,
    taint_stage,
)
from pai.planning.strategies.outline import (
    DROPPED_NOTE,
    Outline,
    OutlineError,
    OutlineRevision,
    OutlineStep,
    OutlineStepStatus,
    StepTask,
    clip,
)
from pai.security.risk.effects import CapabilityEffect, effect_of
from pai.tasks.private_data import EXPLORED_KEY
from pai_trace.tracer import get_tracer

CHAT_PREFIX = "chat."
CHAT_ASK_ID = "chat.ask"
OUTLINE_NOTE_CAPABILITY = "plan.outline"  # the result entry that says which steps ran (like plan.replan)
OUTLINE_NOTE_ID = "outline"  # its task id (also what a run that stopped early lists as failed)
SAID_CAPABILITY = "plan.said"  # the result entry with what the script of a step printed (not a runnable capability)
SAID_RECORD_KEY = "outline_said"  # where a plan record keeps these texts: no task has them
SAID_RESULT_KEY = "said"  # of a wave's result: what its script printed ...
QUESTION_RESULT_KEY = "question"  # ... or asks the user
MAX_SAID_CHARS = 4000
CHOSE_NOTHING_TEXT = "its conditions fitted nothing that is there, so nothing was done"
MAX_DATA_CHARS = 8000  # the whole data block of one expansion or revision
MAX_FAILURE_LINES = 6
MAX_FAILURE_TEXT = 200
MAX_EXPANSIONS_PER_STEP = 2  # the first, and one more after a failure of the step's own call
MAX_REVISIONS_PER_WAVE = 1


class StopReason(StrEnum):
    """Why a hierarchical run ended (trace attribute ``stopped_by``, and the reply's note)."""

    COMPLETED = "completed"
    STEP_FAILED = "step_failed"  # a step failed in a way another plan cannot fix (a denial, a timeout ...) or twice
    EXPANSION_FAILED = "expansion_failed"  # a step could not be turned into a valid plan
    PLANNER_CALL_BUDGET = "planner_call_budget"
    TASK_BUDGET = "task_budget"
    USAGE_LIMIT = "usage_limit"
    PLANNER_ERROR = "planner_error"
    CANCELLED = "cancelled"
    ASKED = "asked"  # the planner needs a value from the user: the run ends with the question
    CHECKPOINT = "checkpoint"  # the user wants to look before the next steps run (a skill)


#: What the reply says for a stop; plain words, never raw model or tool text.
STOP_TEXT: dict[StopReason, str] = {
    StopReason.COMPLETED: "every step ran",
    StopReason.STEP_FAILED: "a step failed, so the steps after it were not run",
    StopReason.EXPANSION_FAILED: "a step could not be turned into a plan, so the steps after it were not run",
    StopReason.PLANNER_CALL_BUDGET: "the planning budget for one request was used up",
    StopReason.TASK_BUDGET: "the limit on the number of tasks for one request was reached",
    StopReason.USAGE_LIMIT: "your usage limit was reached while planning",
    StopReason.PLANNER_ERROR: "the planner failed, so the remaining steps were not run",
    StopReason.CANCELLED: "the request was cancelled",
    StopReason.ASKED: "a question to you is needed before going on",
    StopReason.CHECKPOINT: "it waits for your go-ahead before the next steps",
}


@dataclass(frozen=True)
class HierarchicalLimits:
    """The budgets of one request (``orchestration.hierarchical_*``)."""

    max_steps: int = 10
    max_tasks_per_step: int = 8
    max_total_tasks: int = 40
    max_planner_calls: int = 14
    revise: bool = True


class HierarchicalPlanner(Protocol):
    """What the run needs from the planner (``pai.planning.planner.Planner`` implements it; tests use a fake)."""

    async def create_outline(self, goal: str, context: dict[str, Any], *, max_steps: int) -> Outline: ...

    async def revise_outline(
        self, goal: str, context: dict[str, Any], outline: Outline, results_text: str, *, max_steps: int
    ) -> OutlineRevision: ...

    async def create_plan(self, goal: str, context: dict[str, Any] | None = None) -> Plan: ...

    def chat_only_plan(self, goal: str, context: dict[str, Any] | None = None) -> Plan: ...

    async def output_shapes(self, user_id: str | None) -> Mapping[str, dict[str, Any]]: ...


class OutlineObserver(Protocol):
    """Told after every change of a run's steps (the live checklist and the run record of a skill, PAI-ORCH-023)."""

    async def changed(self, run: HierarchicalRun) -> None: ...


@dataclass
class Expansion:
    """The outcome of planning one step: tasks, or why not."""

    step: OutlineStep
    tasks: list[TaskSpec] = field(default_factory=list)
    error: str = ""
    asked: Plan | None = None
    stop: StopReason | None = None
    script: dict[str, Any] | None = None  # the stored script the tasks belong to; it then is the only step of its wave
    said: str = ""  # the step needs no task: this is its result


def said_by_script(plan: Plan) -> str:
    """What the script of a step says that calls nothing; empty for every other plan."""
    if plan.metadata.get("planner") != "script" or len(plan.tasks) != 1:
        return ""
    return str(plan.tasks[0].parameters.get("answer") or "").strip()[:MAX_SAID_CHARS]


def _comparable(tasks: list[TaskSpec]) -> list[TaskSpec]:
    """The calls that would fail again when they are made with the same values. In a script not one whose values are worked
    out later, and not one behind a change: it may be just what was missing."""
    found = []
    for task in tasks:
        if task.script is None or not task.script.is_open:
            found.append(task)
        if task.script is not None and effect_of(task.capability or "", task.parameters) is not CapabilityEffect.READS:
            break
    return found


def _is_chat(task: Any) -> bool:
    return str(getattr(task, "capability", "") or "").startswith(CHAT_PREFIX)


def said_entry(step_id: int, text: str) -> dict[str, Any]:
    """What a step told, as one of its results: later steps and the reply have it."""
    return {
        "task_id": f"said_{step_id}",
        "spec_id": "said",
        "stage": step_id,
        "capability": SAID_CAPABILITY,
        "status": "completed",
        "success": True,
        "output": text,
    }


def said_entries(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The texts a plan record kept."""
    return [said_entry(int(step), str(text)) for step, text in (record.get(SAID_RECORD_KEY) or {}).items()]


def _entry_key(entry: Mapping[str, Any]) -> str:
    return str(entry.get("spec_id") or entry.get("task_id") or "")


def _is_failed(entry: Mapping[str, Any]) -> bool:
    return entry.get("success") is False or entry.get("status") in ("failed", "cancelled")


def _is_empty(value: object) -> bool:
    """Nothing useful in a result: no value, empty text, an empty list or object, or an object whose lists are all empty
    (a search that found nothing: ``{"results": [], "total": 0}``)."""
    if value is None or value == "" or value == [] or value == {}:
        return True
    if isinstance(value, dict):
        lists = [v for v in value.values() if isinstance(v, list)]
        if lists and all(not v for v in lists):
            return True
        return all(_is_empty(v) for v in value.values())
    return False


def output_as_expected(entry: Mapping[str, Any], shapes: Mapping[str, dict[str, Any]] | None = None) -> bool:
    """Did a finished task return what a step needs: something, in the declared shape when the capability declares one
    (``outputSchema`` / built-in ``output``: every top-level field of the result must be one the shape lists)?"""
    output = entry.get("output")
    if _is_empty(output):
        return False
    schema = (shapes or {}).get(str(entry.get("capability") or ""))
    if schema and isinstance(output, dict):
        return all(resolve_shape(schema, f"/{key}")[0] for key in output)
    return True


class HierarchicalRun:
    """The state and the decisions of one hierarchical request. It plans; it never runs a task."""

    def __init__(
        self,
        planner: HierarchicalPlanner,
        limits: HierarchicalLimits,
        goal: str,
        context: dict[str, Any],
        *,
        outline: Outline | None = None,
        results: list[dict[str, Any]] | None = None,
        wave: int = 0,
        planner_calls: int = 0,
        total_tasks: int = 0,
    ) -> None:
        self.planner = planner
        self.limits = limits
        self.goal = goal
        self.context = context
        self.outline: Outline | None = outline
        #: the kept results of every step that ran: ``stage`` = the step id, ``spec_id`` = the task id inside the step
        self.results: list[dict[str, Any]] = list(results or [])
        self.wave = wave  # waves handed to the orchestrator so far; also the runtime stage number of the last one
        self.planner_calls = planner_calls
        self.total_tasks = total_tasks
        self.stop: StopReason | None = None
        self.stop_detail = ""
        self.fallback_reason: str | None = None  # set when the goal is better planned in one shot
        self.asked = False  # the last plan returned is the planner's question (it carries the reply)
        self.progress: list[tuple[int, OutlineStepStatus]] = []  # finished steps, taken by ``take_progress``
        self._wave_done: list[int] = []  # steps that finished in the wave just absorbed
        self._wave_retried = False  # a step of that wave is to be planned again after a failure
        self._wave_map: dict[str, tuple[int, str]] = {}  # task id in the running wave -> (step, task id in the step)
        self._wave_stage = 0
        self._failures: dict[int, str] = {}  # step -> what its failed attempt did (data for the re-expansion)
        self._failed_specs: dict[int, list[TaskSpec]] = {}  # step -> the tasks that failed (never repeated)
        self._ran: dict[int, list[TaskSpec]] = {}  # step -> its tasks of the attempt that ran
        self._last_plan_id: str | None = None
        self._shapes: Mapping[str, dict[str, Any]] | None = None
        self.observer: OutlineObserver | None = None

    @classmethod
    def from_record(
        cls,
        planner: HierarchicalPlanner,
        limits: HierarchicalLimits,
        goal: str,
        context: dict[str, Any],
        meta: Mapping[str, Any],
        *,
        outline: Outline,
        wave_specs: list[TaskSpec],
        results: list[dict[str, Any]],
    ) -> HierarchicalRun:
        """Rebuild a run from what a wave's plan record kept (``plans.extra``) after a restart. ``wave_specs`` are the
        resumed wave's tasks (their ids carry the step prefix); ``results`` are the restored results of finished steps."""
        wave = int(meta.get("outline_wave_no") or 0)
        run = cls(
            planner,
            limits,
            goal,
            context,
            outline=outline,
            results=[*results, *said_entries(meta)],
            wave=wave,
            planner_calls=int(meta.get("outline_planner_calls") or 0),
            total_tasks=int(meta.get("outline_total_tasks") or 0),
        )
        run._wave_stage = wave
        run._wave_map = {str(pid): (int(v[0]), str(v[1])) for pid, v in (meta.get("outline_wave") or {}).items()}
        by_id = {spec.id: spec for spec in wave_specs}
        for pid, (step_id, task_id) in run._wave_map.items():
            spec = by_id.get(pid)
            if spec is not None:
                run._ran.setdefault(step_id, []).append(dataclasses.replace(spec, id=task_id))
        return run

    def set_parent(self, plan_id: str) -> None:
        """The plan record the next plan is a child of (a resumed wave has a new id)."""
        self._last_plan_id = plan_id

    # ------------------------------------------------------------------ what a run with given steps changes (skills)

    def _needs_planner(self, step: OutlineStep) -> bool:
        """Does planning this step take a model call? A step without one costs no budget and is never planned again
        (the same call would fail the same way)."""
        return True

    def _goal_for(self, step: OutlineStep) -> str:
        """The goal the planner reads while it plans ``step``."""
        return self.goal

    def _ready(self) -> list[OutlineStep]:
        """The steps that can start now."""
        assert self.outline is not None
        return self.outline.ready()

    def _given_to(self, step: OutlineStep, needed: list[dict[str, Any]]) -> dict[str, Any]:
        """More planner context for ``step``, which needs these results."""
        return {}

    def _pauses(self) -> bool:
        """Whether the run stops here until the user has looked (it sets ``stop`` then)."""
        return False

    def _step_failed(self, step: OutlineStep, reason: StopReason, detail: str) -> None:
        """A step failed for good. By default nothing after it is run."""
        self._halt(reason, detail)

    async def notify(self) -> None:
        """Tell the observer that steps may have changed; a failing observer never disturbs the run."""
        if self.observer is None:
            return
        try:
            await self.observer.changed(self)
        except Exception as exc:  # noqa: BLE001 - boundary: progress reporting is optional
            logger.warning("Hierarchical: the step observer failed: {}", exc)

    # ------------------------------------------------------------------ public

    async def start(self) -> Plan | None:
        """The outline and the first plan. None = plan the goal in one shot instead (``fallback_reason`` says why)."""
        async with get_tracer().span("hierarchical.outline") as span:
            try:
                self.planner_calls += 1
                outline = await self.planner.create_outline(self.goal, self.context, max_steps=self.limits.max_steps)
            except OutlineError as exc:
                span.set_attribute("fallback", exc.problem.value)
                self.fallback_reason = exc.problem.value
                return None
            except UsageLimitExceeded:
                raise
            except Exception as exc:  # noqa: BLE001 - boundary: the goal is planned in one shot instead
                logger.warning("Hierarchical: the outline call failed ({}); planning in one shot", exc)
                span.set_error(f"outline_failed: {exc}")
                self.fallback_reason = "outline_call_failed"
                return None
            self.outline = outline
            span.set_attribute("steps", len(outline.steps))
            span.set_attribute("outline", outline.record())
        plan = await self._plan_wave()
        stopped: StopReason | None = self.stop  # _plan_wave sets it; widen so the check below is not narrowed away
        if plan is None and stopped in (StopReason.EXPANSION_FAILED, StopReason.PLANNER_ERROR) and not self.results:
            # nothing ran and the first step could not be planned: a single plan for the whole goal is still possible
            self.fallback_reason = stopped.value
            self.stop, self.stop_detail, self.outline = None, "", None
        return plan

    def _halted(self) -> bool:
        """Whether the run has a reason to stop (a method, so a type checker does not assume it stayed unset)."""
        return self.stop is not None

    async def advance(self, result: Mapping[str, Any]) -> Plan | None:
        """Take what the last plan did; return the next plan to run, or None when the run is over (``stop`` says why)."""
        assert self.outline is not None  # start() came first
        self._absorb(result)
        if self.stop is None and (question := result.get(QUESTION_RESULT_KEY)):
            return self._ask(question, str(result.get(SAID_RESULT_KEY) or ""))
        if self.stop is not None or self._pauses():
            return None
        await self._maybe_revise()
        if self._halted():
            return None
        return await self._plan_wave()

    def cancel(self, result: Mapping[str, Any] | None = None) -> None:
        """The request was cancelled: nothing more is planned. ``result`` is what the plan that was running did before
        it stopped; it is kept (a step that did not finish is reported as it ended) and never planned again."""
        if result is not None and self.outline is not None and self.stop is None:
            self._absorb(result, final=True)
        if self.outline is not None:
            self._halt(StopReason.CANCELLED)

    def take_progress(self) -> list[tuple[int, OutlineStepStatus]]:
        """Steps that finished since the last call, for the progress messages."""
        out, self.progress = self.progress, []
        return out

    def context_outputs(self) -> dict[str, dict[str, Any]]:
        """label (``s<step>_<task>``) -> what the scheduler needs to resolve a ``$ref`` to a finished task."""
        return prior_outputs_for_next_stage(self.results)

    def reply_plan(self) -> Plan:
        """The plan that composes the one reply: a lone ``chat.reply``, run with ``carried()``."""
        plan = self.planner.chat_only_plan(self.goal, self.context)
        plan.metadata.update(self._record_metadata())
        if self._last_plan_id:
            plan.metadata["parent_plan_id"] = self._last_plan_id
        return plan

    def carried(self) -> dict[str, Any]:
        """Everything the steps did, in the shape ``_execute_plan(carried=...)`` takes, plus one ``plan.outline`` note
        when something did not run (so the reply can say what was and was not done)."""
        results = [dict(r) for r in self.results]
        outline = self.outline
        if outline is not None and (
            self.stop not in (None, StopReason.COMPLETED)
            or any(s.status is not OutlineStepStatus.DONE for s in outline.steps if s.note != DROPPED_NOTE)
        ):
            results.append(
                {
                    "task_id": OUTLINE_NOTE_ID,
                    "status": "completed",
                    "capability": OUTLINE_NOTE_CAPABILITY,
                    "success": True,
                    "output": self.summary(),
                }
            )
        # accounts of the run, not tasks that completed
        notes = (OUTLINE_NOTE_CAPABILITY, REPLAN_NOTE_CAPABILITY, SAID_CAPABILITY)
        done = [
            _entry_key(r)
            for r in results
            if not _is_failed(r) and r.get("status") != "skipped" and r.get("capability") not in notes
        ]
        failed = [
            _entry_key(r) for r in results if (_is_failed(r) or r.get("status") == "skipped") and not r.get("handled")
        ]
        if self.stop not in (None, StopReason.COMPLETED, StopReason.ASKED, StopReason.CHECKPOINT) and OUTLINE_NOTE_ID not in failed:
            failed.append(OUTLINE_NOTE_ID)  # steps that did not run make the request a failure, whatever else succeeded
        return {"results": results, "completed": done, "failed": failed}

    def summary(self) -> dict[str, Any]:
        """The honest account of the run: every step with its status, why it ended, and how much planning it took."""
        assert self.outline is not None
        stop = self.stop or StopReason.COMPLETED
        return {
            "strategy": PlanningStrategyName.HIERARCHICAL.value,
            "stopped_by": stop.value,
            "stopped_because": STOP_TEXT[stop],
            "steps": [
                {"step": s.id, "goal": s.goal, "status": s.status.value, **({"note": s.note} if s.note else {})}
                for s in self.outline.steps
            ],
            "planner_calls": self.planner_calls,
        }

    # ------------------------------------------------------------------ bookkeeping of a finished plan

    def _absorb(self, result: Mapping[str, Any], *, final: bool = False) -> None:
        """Map the results of the plan that ran back to its steps and decide, per step: done, try once more, or stop."""
        assert self.outline is not None
        handled, not_needed = set(result.get("handled") or ()), set(result.get("not_needed") or ())  # only of a script
        by_step: dict[int, list[dict[str, Any]]] = {}
        self._wave_done = []
        for raw in result.get("results") or []:
            if not isinstance(raw, Mapping):
                continue
            step_id, task_id = self._wave_map.get(_entry_key(raw), (0, ""))
            if not step_id:
                continue
            entry = {**raw, "stage": step_id, "spec_id": task_id}
            if task_id in handled:  # its script had an answer to the failure
                entry["handled"] = True
            by_step.setdefault(step_id, []).append(entry)
        retry: list[int] = []
        for step in self.outline.with_status(OutlineStepStatus.RUNNING):
            entries = by_step.get(step.id, [])
            bad = [e for e in entries if (_is_failed(e) or e.get("status") == "skipped") and not e.get("handled")]
            ran = {_entry_key(e) for e in entries} | not_needed
            never_ran = [t.id for t in self._ran.get(step.id, []) if t.id not in ran]
            asks = bool(result.get(QUESTION_RESULT_KEY))  # a script that asks did not choose yet
            if not bad and not asks and chose_nothing(self._ran.get(step.id, []), not_needed, step.goal):
                self._after_nothing(step, entries, retry, final=final)
                continue
            if not bad and not never_ran and (entries or not_needed):
                self._is_done(step, entries, str(result.get(SAID_RESULT_KEY) or ""))
                continue
            self._after_failure(step, entries, retry, final=final)
        self._wave_retried = bool(retry)
        for step_id in retry:
            step = self.outline.step(step_id)
            step.status = OutlineStepStatus.PENDING

    def _is_done(self, step: OutlineStep, entries: list[dict[str, Any]], said: str) -> None:
        self.results.extend(entries)
        if said.strip():
            self.results.append(said_entry(step.id, said.strip()[:MAX_SAID_CHARS]))
        step.status = OutlineStepStatus.DONE
        self._wave_done.append(step.id)
        self.progress.append((step.id, step.status))

    def _after_nothing(
        self, step: OutlineStep, entries: list[dict[str, Any]], retry: list[int], *, final: bool
    ) -> None:
        """A script that should have changed something and came to none of it. Written once more after it saw what there
        is; then the step has failed, and is not called done."""
        self.results.extend(entries)
        if not final and self._may_plan_again(step):
            self._failures[step.id] = f"- {CHOSE_NOTHING_TEXT}"
            self._failed_specs[step.id] = []
            retry.append(step.id)
            return
        step.status, step.note = OutlineStepStatus.FAILED, CHOSE_NOTHING_TEXT
        self.progress.append((step.id, step.status))
        self._step_failed(step, StopReason.STEP_FAILED, f"step {step.id}: {CHOSE_NOTHING_TEXT}")

    def _may_plan_again(self, step: OutlineStep) -> bool:
        return (
            self._needs_planner(step)
            and step.attempts < MAX_EXPANSIONS_PER_STEP
            and self.planner_calls < self.limits.max_planner_calls
        )

    def _ask(self, question: str, before: str) -> Plan:
        """The plan that asks what a script asks: the run ends with it, as with a question of the planner."""
        plan = self.planner.chat_only_plan(self.goal, self.context)
        plan.tasks[0].capability, plan.tasks[0].parameters = CHAT_ASK_ID, {"question": question, "before": before}
        self.asked, self.stop = True, StopReason.ASKED
        plan.metadata.update(self._record_metadata())
        if self._last_plan_id:
            plan.metadata["parent_plan_id"] = self._last_plan_id
        self._last_plan_id = plan.id
        return plan

    def _after_failure(
        self, step: OutlineStep, entries: list[dict[str, Any]], retry: list[int], *, final: bool = False
    ) -> None:
        """A step whose tasks did not all succeed. Only a failure of the step's own call earns another expansion."""
        assert self.outline is not None
        failed = failed_steps({"results": entries}) or [dict(e) for e in entries if e.get("status") == "skipped"]
        # the class of the failure decides first (a denial, a decline, a timeout is never planned around); the attempt
        # count and the budget only limit what a failure of the step's own call may cost
        decision = replan_decision({"results": entries}, replans_used=0, max_replans=1)
        can_retry = decision.allowed and not final and self._may_plan_again(step)
        if can_retry:
            # the failed tasks (and whatever was skipped behind them) are replaced, not kept: a note says so
            self._failures[step.id] = self._describe_failure(failed)
            self._failed_specs[step.id] = [
                t for t in self._ran.get(step.id, []) if t.id in {_entry_key(f) for f in failed}
            ]
            kept = [e for e in entries if not (_is_failed(e) or e.get("status") == "skipped")]
            self.results.extend(kept)
            self.results.append(
                {
                    "task_id": f"replan_step_{step.id}",
                    "status": "completed",
                    "capability": REPLAN_NOTE_CAPABILITY,
                    "success": True,
                    "stage": step.id,
                    "spec_id": f"replan_{step.attempts}",
                    "output": {
                        "replaced_steps": sorted(_entry_key(f) for f in failed),
                        "why": [f"{_entry_key(f)}: {clip(f.get('error'), 160)}" for f in failed],
                    },
                }
            )
            retry.append(step.id)
            return
        self.results.extend(entries)
        step.status = OutlineStepStatus.FAILED
        step.note = clip(
            (failed[0].get("user_message") or failed[0].get("error") or "its tasks did not succeed")
            if failed
            else "no task ran",
            200,
        )
        self.progress.append((step.id, step.status))
        reason = decision.reason if not decision.allowed else "it failed again after a second plan"
        if decision.allowed and not self._needs_planner(step):
            reason = "its call failed"
        if decision.allowed and final:
            reason = "the request was cancelled"
        self._step_failed(step, StopReason.STEP_FAILED, f"step {step.id}: {reason}")

    @staticmethod
    def _describe_failure(failed: list[dict[str, Any]]) -> str:
        lines = []
        for f in failed[:MAX_FAILURE_LINES]:
            cls = failure_class_of(f)
            lines.append(
                f"- {f.get('capability') or '?'} failed ({cls.value}): {clip(f.get('error'), MAX_FAILURE_TEXT)}"
            )
        return "\n".join(lines)

    # ------------------------------------------------------------------ revision

    async def _maybe_revise(self) -> None:
        """After a wave: if a step that finished returned something unexpected, ask once whether the rest still holds."""
        assert self.outline is not None
        outline = self.outline
        if not self.limits.revise or not outline.with_status(OutlineStepStatus.PENDING):
            return
        if self.planner_calls >= self.limits.max_planner_calls or self._wave_retried:
            return  # a failure is never repaired by rewriting the outline
        finished = set(self._wave_done)
        if not finished or self._smooth(finished):
            return
        self.planner_calls += 1
        results_text = stage_digest(self.results)[:MAX_DATA_CHARS]
        async with get_tracer().span("hierarchical.revise", finished=sorted(finished)) as span:
            try:
                revision = await self.planner.revise_outline(
                    self.goal, self.context, outline, results_text, max_steps=self.limits.max_steps
                )
                if revision.unchanged or not revision.steps:
                    span.set_attribute("changed", False)
                    return
                revised = outline.revised(revision, max_steps=self.limits.max_steps)
            except UsageLimitExceeded as exc:
                self._halt(StopReason.USAGE_LIMIT, str(exc))
                return
            except OutlineError as exc:
                span.set_attribute("refused", exc.problem.value)
                logger.info("Hierarchical: a revision was refused ({}); the outline stands", exc)
                return
            except Exception as exc:  # noqa: BLE001 - optional step: the outline stands
                logger.warning("Hierarchical: the revise call failed ({}); the outline stands", exc)
                span.set_error(f"revise_failed: {exc}")
                return
            if stage_untrusted(self.results):
                # the new words were written after reading something an outsider may have written
                for s in revised.steps:
                    if s.status is OutlineStepStatus.PENDING:
                        s.tainted = True
            self.outline = revised
            span.set_attribute("changed", True)
            span.set_attribute("outline", revised.record())

    def _smooth(self, finished: set[int]) -> bool:
        """Every task of the finished steps returned something in the declared shape: nothing to revise."""
        return all(
            output_as_expected(e, self._shapes)
            for e in self.results
            if e.get("stage") in finished and not str(e.get("capability") or "").startswith(("plan.", CHAT_PREFIX))
        )

    # ------------------------------------------------------------------ planning the next wave

    async def _plan_wave(self) -> Plan | None:
        """Expand every step that has its inputs, together, into ONE plan. None = nothing to run (``stop`` says why)."""
        assert self.outline is not None
        outline = self.outline
        if self._shapes is None:
            try:
                self._shapes = await self.planner.output_shapes(self.context.get("user_id"))
            except Exception as exc:  # noqa: BLE001 - optional: without shapes only emptiness is checked
                logger.debug("Hierarchical: output shapes unavailable: {}", exc)
                self._shapes = {}
        ready = self._ready()
        if not ready:
            blocked = outline.with_status(OutlineStepStatus.PENDING)
            if blocked:
                self._halt(StopReason.STEP_FAILED, "the remaining steps wait for a step that cannot run")
            else:
                self.stop = StopReason.COMPLETED
            return None
        left = self.limits.max_planner_calls - self.planner_calls
        batch: list[OutlineStep] = []
        for step in ready:
            if self._needs_planner(step):
                if left <= 0:
                    continue
                left -= 1
                self.planner_calls += 1
            batch.append(step)
        if not batch:
            self._halt(StopReason.PLANNER_CALL_BUDGET)
            return None
        for step in batch:
            step.status = OutlineStepStatus.EXPANDING
        expansions = await asyncio.gather(*(self._expand(step) for step in batch))
        for e in expansions:  # a step that could not be planned gets one more try, with the reason as data
            if (
                e.error
                and not e.stop
                and self._needs_planner(e.step)
                and e.step.attempts < MAX_EXPANSIONS_PER_STEP
            ):
                if self.planner_calls >= self.limits.max_planner_calls:
                    e.stop = StopReason.PLANNER_CALL_BUDGET
                    continue
                self.planner_calls += 1
                self._failures[e.step.id] = f"- planning this step failed: {e.error}"
                again = await self._expand(e.step)
                e.tasks, e.error, e.asked, e.stop = again.tasks, again.error, again.asked, again.stop
                e.script, e.said = again.script, again.said
        for e in expansions:
            if e.stop is not None:
                e.step.status = OutlineStepStatus.PENDING
                self._halt(e.stop, e.error or f"step {e.step.id}")
                return None
            if e.error:
                e.step.status = OutlineStepStatus.FAILED
                e.step.note = clip(e.error, 200)
                self.progress.append((e.step.id, e.step.status))
                self._step_failed(e.step, StopReason.EXPANSION_FAILED, f"step {e.step.id}: {e.error}")
                if self._halted():
                    return None
        expansions = [e for e in expansions if not e.error]
        self._wave_done = []
        for e in expansions:
            if e.said:
                self._is_done(e.step, [], e.said)
        expansions = [e for e in expansions if not e.said]
        if not expansions:  # no step of this wave has anything to run, and none of them stops the run
            return None if self._pauses() else await self._plan_wave()
        asked = next((e for e in expansions if e.asked is not None), None)
        if asked is not None and asked.asked is not None:
            self.asked = True
            self.stop = StopReason.ASKED
            asked.step.status = OutlineStepStatus.DONE
            asked.asked.metadata.update(self._record_metadata())
            self._last_plan_id = asked.asked.id
            return asked.asked
        return self._build_wave(expansions)

    async def _expand(self, step: OutlineStep) -> Expansion:
        """Ask the planner for the tasks of ONE step. Never raises: the outcome says what happened."""
        assert self.outline is not None
        out = Expansion(step=step)
        step.attempts += 1
        retry = step.attempts > 1
        closure = self.outline.closure(step.id)
        needed = [r for r in self.results if r.get("stage") in set(closure)]
        prior = prior_outputs_for_next_stage(needed)
        untrusted = step.tainted or stage_untrusted(needed)
        data = self._data_block(step, needed)
        ctx = {
            **self.context,
            EXPAND_CONTEXT_KEY: step.goal,
            EXPAND_MAX_TASKS_CONTEXT_KEY: self.limits.max_tasks_per_step,
            OFFER_CONTINUE_CONTEXT_KEY: False,
            "stage_results": data,
            "prior_tasks": prior_task_map(prior),
            **self._given_to(step, needed),
        }
        async with get_tracer().span(
            "hierarchical.expand", step=step.id, attempt=step.attempts, step_goal=step.goal[:200], untrusted=untrusted
        ) as span:
            try:
                plan = await self.planner.create_plan(self._goal_for(step), ctx)
            except UsageLimitExceeded as exc:
                out.stop, out.error = StopReason.USAGE_LIMIT, str(exc)
                return out
            except ValueError as exc:  # an invalid plan after the planner's own corrections: a failure of the plan
                out.error = clip(f"the plan was rejected: {exc}", MAX_FAILURE_TEXT)
                span.set_error(out.error)
                return out
            except Exception as exc:  # noqa: BLE001 - boundary: the run stops cleanly
                logger.warning("Hierarchical: step {} could not be planned: {}", step.id, exc)
                span.set_error(f"expand_failed: {exc}")
                out.stop, out.error = StopReason.PLANNER_ERROR, clip(str(exc) or type(exc).__name__, MAX_FAILURE_TEXT)
                return out
            asks = [t for t in plan.tasks if t.capability == CHAT_ASK_ID]
            if asks:
                out.asked = Plan(goal=self.goal, tasks=asks[:1], context={}, metadata=dict(plan.metadata))
                out.asked.status = PlanStatus.VERIFIED
                return out
            tasks = [t for t in plan.tasks if not _is_chat(t) and t.capability != CONTINUE_CAPABILITY_ID]
            span.set_attribute("tasks", [t.id for t in tasks])
            out.script = plan.metadata.get(SCRIPT_KEY)
            if not tasks and (said := said_by_script(plan)):
                out.said = said
                return out
            if not tasks:
                out.error = "the planner offered nothing to run for this step"
                return out
            if len(tasks) > self.limits.max_tasks_per_step:
                out.error = f"the plan had {len(tasks)} tasks, at most {self.limits.max_tasks_per_step} are allowed"
                return out
            if self.total_tasks + len(tasks) > self.limits.max_total_tasks:
                out.stop, out.error = StopReason.TASK_BUDGET, f"{self.total_tasks + len(tasks)} tasks in total"
                return out
            repeated = repeated_calls(_comparable(tasks), self._failed_specs.get(step.id, []))
            if repeated:
                out.error = "the new plan repeats a call that already failed"
                span.set_attribute("repeated_calls", repeated)
                return out
            if retry and out.script is None:  # the steps of a script have the names their script knows
                tasks = rename_tasks(tasks, f"r{step.attempts - 1}_")
            if untrusted or retry:  # a re-expansion is always tainted, as a replan is
                taint_stage(tasks)
            if out.script is not None and needed:  # the model read results: a search asks before words of them leave
                for t in tasks:
                    t.metadata = {**(t.metadata or {}), EXPLORED_KEY: True}
            self.total_tasks += len(tasks)
            out.tasks = tasks
            return out

    def _data_block(self, step: OutlineStep, needed: list[dict[str, Any]]) -> str:
        """The untrusted data of one expansion: the outline, the current step, what the steps it needs returned and,
        for a second attempt, what went wrong. Bounded here and escaped by the prompt guard in the planner."""
        assert self.outline is not None
        parts = [
            "OUTLINE (status of every step):",
            self.outline.view(current={step.id}),
            "",
            f"CURRENT STEP {step.id}: {step.goal}",
        ]
        if step.expects:
            parts.append(f"It should leave behind: {step.expects}")
        digest = stage_digest(needed)
        parts += ["", "WHAT THE STEPS IT NEEDS RETURNED:", digest or "(it needs nothing from earlier steps)"]
        failure = self._failures.get(step.id)
        if failure:
            parts += ["", "AN EARLIER ATTEMPT AT THIS STEP FAILED:", failure]
        return "\n".join(parts)[:MAX_DATA_CHARS]

    def _build_wave(self, expansions: list[Expansion]) -> Plan:
        """One plan out of the expanded steps: every task id gets its step's prefix so they cannot collide."""
        assert self.outline is not None
        self.wave += 1
        self._wave_stage = self.wave
        tasks: list[TaskSpec] = []
        self._wave_map = {}
        self._ran = {}
        for e in expansions:
            step = e.step
            prefix = f"h{step.id}_"
            renamed = e.tasks if e.script is not None else rename_tasks(e.tasks, prefix)
            self._ran[step.id] = e.tasks
            step.status = OutlineStepStatus.RUNNING
            step.wave = self.wave
            step.tasks = [
                StepTask(task=o.id, wave_task=n.id, capability=str(o.capability))
                for o, n in zip(e.tasks, renamed, strict=True)
            ]
            for old, new in zip(e.tasks, renamed, strict=True):
                self._wave_map[new.id] = (step.id, old.id)
            tasks.extend(renamed)
        plan = Plan(
            id=f"plan_{uuid.uuid4().hex[:12]}",
            goal=self.goal,
            tasks=tasks,
            context={},
            metadata={"planner": "hierarchical", **self._record_metadata()},
        )
        script = next((e.script for e in expansions if e.script is not None), None)  # such a step runs alone
        if script is not None:
            plan.metadata[SCRIPT_KEY] = script
        plan.status = PlanStatus.VERIFIED
        if self._last_plan_id:
            plan.metadata["parent_plan_id"] = self._last_plan_id
        self._last_plan_id = plan.id
        return plan

    def _record_metadata(self) -> dict[str, Any]:
        """What the plan record keeps (``plans.extra``): enough for a restart to continue the outline."""
        assert self.outline is not None
        return {
            "outline": self.outline.record(),
            "outline_wave": {pid: list(v) for pid, v in self._wave_map.items()},
            "outline_wave_no": self._wave_stage,
            "outline_planner_calls": self.planner_calls,
            "outline_total_tasks": self.total_tasks,
            **({SAID_RECORD_KEY: said} if (said := self._said()) else {}),
        }

    def _said(self) -> dict[str, str]:
        return {str(r["stage"]): str(r["output"]) for r in self.results if r.get("capability") == SAID_CAPABILITY}

    def _halt(self, reason: StopReason, detail: str = "") -> None:
        """End the run: every step that has not started is skipped, and the reason is recorded."""
        assert self.outline is not None
        self.stop, self.stop_detail = reason, detail
        why = STOP_TEXT[reason]
        for s in self.outline.steps:
            if s.status in (OutlineStepStatus.PENDING, OutlineStepStatus.EXPANDING):
                s.status, s.note = OutlineStepStatus.SKIPPED, clip(f"not run: {why}", 200)


class HierarchicalStrategy:
    """The strategy object the registry holds: its limits, and the fallback hooks the orchestrator's loop reads."""

    name: PlanningStrategyName = PlanningStrategyName.HIERARCHICAL
    offers_continue: bool = False  # steps are planned by the outline, never by plan.continue
    max_stages = 1
    own_outline: bool = False  # True: the steps are given (a skill), so there is nothing to classify or to outline

    def __init__(self, limits: HierarchicalLimits | None = None) -> None:
        self.limits = limits or HierarchicalLimits()

    async def plan_first(self, planner: Any, goal: str, context: dict[str, Any]) -> Plan:
        """The goal planned in ONE call: used when the outline is not worth it (too few steps, unusable answer)."""
        plan: Plan = await planner.create_plan(goal, context)
        return plan

    def wants_next_stage(
        self, tasks: Iterable[Any], result: Mapping[str, Any], *, stage: int, max_stages: int | None = None
    ) -> bool:
        """A plan without a reply is one wave of a hierarchical run: the run is not over, so no ``plan.completed`` yet.
        (The final reply plan, a question and the one-shot fallback all contain a chat task.)"""
        return not any(_is_chat(t) for t in tasks)

    def new_run(self, planner: HierarchicalPlanner, goal: str, context: dict[str, Any]) -> HierarchicalRun:
        """A fresh run for one request."""
        return HierarchicalRun(planner, self.limits, goal, context)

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
    ) -> HierarchicalRun:
        """The run a restart interrupted, rebuilt from its plan record."""
        return HierarchicalRun.from_record(
            planner, self.limits, goal, context, meta, outline=outline, wave_specs=wave_specs, results=results
        )


WaveRunner = Callable[[Plan, int], Awaitable[dict[str, Any]]]


async def drive(
    run: HierarchicalRun, runner: WaveRunner, *, cancelled: Callable[[], bool] = lambda: False
) -> dict[str, Any] | None:
    """Run a hierarchical request to its end with ``runner`` (plan, stage -> result dict) and return what the steps did
    (``HierarchicalRun.carried``), or None when the goal is better planned in one shot. The orchestrator has its own
    loop (it also traces and records the plans); this one serves the comparison runner and the tests."""
    plan = await run.start()
    if plan is None:
        return None
    while plan is not None:
        result = await runner(plan, run.wave)
        if run.asked:
            return run.carried()
        if cancelled():
            run.cancel(result)
            break
        plan = await run.advance(result)
    return run.carried()


__all__ = [
    "QUESTION_RESULT_KEY",
    "SAID_CAPABILITY",
    "SAID_RESULT_KEY",
    "Expansion",
    "HierarchicalLimits",
    "HierarchicalPlanner",
    "HierarchicalRun",
    "HierarchicalStrategy",
    "OutlineObserver",
    "StopReason",
    "drive",
    "output_as_expected",
    "said_entries",
]
