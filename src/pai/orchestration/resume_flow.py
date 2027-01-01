"""Resuming a plan the server stopped in the middle of (PAI-ORCH-025).

``ResumeFlow`` works through its host's own ``_execute_plan``, so authorization, confirmation and the audit log are the
ones every plan passes; nothing here starts a step by another way.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from loguru import logger

from pai.common.enums.permission import Origin
from pai.common.enums.planning import PlanningStrategyName
from pai.observability.chain import FollowUpKind, record_follow_up
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.failure_report import outcome_for_trace
from pai.orchestration.hierarchical_flow import HierarchicalFlow
from pai.orchestration.request_strategy import REQUEST_STRATEGY, own_steps
from pai.planning.foreach import child_id
from pai.planning.models import Plan, ScriptCallForm, TaskSpec
from pai.planning.recovery import REPLAN_KIND
from pai.planning.script.record import SCRIPT_KEY
from pai.planning.script.runner import ScriptRunner, StoredScriptError
from pai.planning.strategies import StrategyChoice, StrategyChosenBy, StrategyRegistry
from pai.planning.strategies.hierarchical import HierarchicalStrategy
from pai.plans.record import spec_from_record
from pai.plans.resume import PlanResumeError, ResumeJob, request_id_of, request_ids_of
from pai.security.risk.effects import CapabilityEffect, effect_of
from pai.skills.run import LAUNCH_RECORD_KEY, SkillStrategy
from pai_trace.tracer import get_tracer

NOT_USABLE = "This plan was written for an earlier version of PAI."
ASK_AGAIN = "This plan was the second try of a request and cannot be resumed. Please ask again."
#: As many rounds as ``security.authorization.foreach_max_items`` can allow a loop that changes something.
MAX_ROUNDS = 100
OnDone = Callable[[ResumeJob, Any], Awaitable[None]]


class ResumeHost(Protocol):
    """What resuming needs from ``TaskOrchestrator``."""

    plan_repo: Any
    task_manager: Any
    skills: Any
    _tracker: Any

    @property
    def _hier(self) -> HierarchicalFlow: ...

    async def _execute_plan(
        self,
        *,
        plan: Any,
        task_specs: list[TaskSpec],
        context: ExecutionContext,
        stage: int = 1,
        prior_outputs: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]: ...

    async def _following_skill[ResultT: dict[str, Any] | None](
        self, user_id: str, strategy: SkillStrategy, running: Awaitable[ResultT]
    ) -> ResultT: ...


async def carried_state(
    task_manager: Any,
    row: dict[str, Any],
    rows: list[dict[str, Any]],
    specs: list[TaskSpec],
    *,
    user_id: str,
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """What a resume or a retry carries over from earlier runs of the goal: the stored output of every step that
    completed (``prior``), and the runtime task of every other step an earlier run still owns (``adopted``: recovery
    re-queued it after a restart, it finished, or recovery refused to re-send it), which is joined, never sent again
    under the new run's idempotency key (ISS-0269). Also the rounds of a loop that changes something: what was
    changed once is not changed again."""
    request_ids = request_ids_of(rows, row["goal_id"])
    found = await task_manager.attempt_repo.latest_completed_outputs(request_ids, user_id=user_id, stage=row["stage"])
    prior = {sid: v for sid, v in found.items() if sid in {s.id for s in specs}}
    adopted: dict[str, str] = {}
    adopt = getattr(task_manager, "adoptable_tasks", None)
    if callable(adopt):
        adopted = await adopt(
            request_ids,
            [name for s in specs if s.id not in prior for name in (s.id, *_rounds_that_change(s))],
            stage=row["stage"],
            user_id=user_id,
            session_id=row["session_id"],
        )
    return prior, adopted


def _rounds_that_change(spec: TaskSpec) -> list[str]:
    """The ids the rounds of a step in a loop can have, when it changes something."""
    if spec.script is None or spec.script.form is not ScriptCallForm.EACH:
        return []
    if effect_of(spec.capability or "", spec.parameters) is CapabilityEffect.READS:
        return []
    return [child_id(spec.id, index) for index in range(MAX_ROUNDS)]


class ResumeFlow:
    """Claims an interrupted plan and runs what is left of it."""

    def __init__(self, host: ResumeHost) -> None:
        self.host = host

    async def prepare(
        self, *, plan_id: str, user_id: str, source_device_id: str | None = None, auto: bool = False
    ) -> ResumeJob:
        """Validate a resume and claim the plan. Raises ``PlanResumeError`` (stable code + HTTP status) when it cannot.

        Only a plan that is ``interrupted`` (the server stopped while it ran) can be resumed. The claim moves it to
        ``superseded`` atomically, so two resumes cannot both run it. What is carried over: the stored output of every
        step that completed. What is not: any approval (every remaining step goes through authorization and the
        confirmation dialog as for a new request)."""
        repo = self.host.plan_repo
        attempts = getattr(self.host.task_manager, "attempt_repo", None)
        if repo is None or attempts is None:
            raise PlanResumeError("not_recorded", "Plans are not recorded on this server.", 503)
        row = await repo.get(plan_id, user_id=user_id)
        if row is None:
            raise PlanResumeError("not_found", "Plan not found.", 404)
        if row["status"] != "interrupted":
            raise PlanResumeError(
                "not_interrupted", f"Only an interrupted plan can be resumed (this one is {row['status']})."
            )
        if not row["tasks"]:
            raise PlanResumeError("not_resumable", "The steps of this plan were not kept, so it cannot be resumed.")
        extra = row.get("extra") or {}
        if row.get("kind") == REPLAN_KIND and SCRIPT_KEY in extra:
            # It used results of the script before it, which are not kept: what is done would be done again.
            raise PlanResumeError("not_resumable", ASK_AGAIN)
        try:
            ScriptRunner.of_plan(extra)
        except StoredScriptError as err:
            raise PlanResumeError("not_resumable", f"{NOT_USABLE} Please ask again.") from err
        specs = [spec_from_record(t) for t in row["tasks"]]
        rows = await repo.list_for_goal(row["goal_id"], user_id=user_id)
        prior, adopted = await carried_state(self.host.task_manager, row, rows, specs, user_id=user_id)
        if not await repo.set_status(plan_id, "superseded", {"resumed": True}):
            raise PlanResumeError("already_taken", "This plan was just resumed or changed by another request.")
        plan = Plan(
            goal=row["goal"],
            tasks=specs,
            metadata={
                "goal_id": row["goal_id"],
                "parent_plan_id": row["id"],
                "kind": "resume",
                "version": row["version"] + 1,
                **({"auto_resume": True} if auto else {}),
                # a wave of a hierarchical outline keeps what the rest of the outline needs (no approval is carried)
                **{k: v for k, v in (row.get("extra") or {}).items() if k.startswith("outline") or k == SCRIPT_KEY},
            },
        )
        context = ExecutionContext(
            user_id=user_id,
            session_id=row["session_id"],
            origin=Origin.USER_DIRECT,
            source_device_id=source_device_id,
            goal=row["goal"],
            adopted_tasks=dict(adopted),
        )
        return ResumeJob(row=row, plan=plan, specs=specs, prior=prior, context=context, adopted=adopted)

    async def run(self, job: ResumeJob) -> dict[str, Any]:
        """Run a claimed resume: the steps that did not complete run through the normal path; the others are reused.
        A plan that was one wave of a hierarchical outline then carries on with the steps that had not started.

        Traced under the resume's own request id (`orchestrator.resume`), linked to the interrupted request's trace."""
        ctx = job.context
        with get_tracer().start_trace(
            "orchestrator.resume",
            trace_id=ctx.request_id,
            attributes={
                "user_id": ctx.user_id,
                "session_id": ctx.session_id,
                "source_device_id": ctx.source_device_id,
                "goal": str(job.row.get("goal") or "")[:500],
                "request_id": ctx.request_id,
                "plan_id": job.plan.id,
                "resumed_from": job.row["id"],
                "auto_resume": bool((job.plan.metadata or {}).get("auto_resume")),
            },
        ) as trace_session:
            record_follow_up(FollowUpKind.RESUME, request_id_of(job.row), plan_id=job.row["id"])
            result = await self._run_body(job)
            trace_session.set_status(result.get("status", "completed"), **outcome_for_trace(result))
            return result

    async def _run_body(self, job: ResumeJob) -> dict[str, Any]:
        outline_result = await self._run_outline(job)
        if outline_result is not None:
            return outline_result
        result = await self.host._execute_plan(
            plan=job.plan, task_specs=job.specs, context=job.context, stage=job.row["stage"], prior_outputs=job.prior
        )
        return {**result, "resumed_from": job.row["id"], "reused": sorted(job.prior), "adopted": sorted(job.adopted)}

    async def _run_outline(self, job: ResumeJob) -> dict[str, Any] | None:
        """``run`` for a wave of a hierarchical outline (None: not one). The strategy is pinned for the run, since
        a resume has no request of its own to choose it."""
        registry: StrategyRegistry | None = getattr(self.host, "strategies", None)
        extra = job.row.get("extra") or {}
        if registry is None or not extra.get("outline"):
            return None
        if extra.get(LAUNCH_RECORD_KEY) and self.host.skills is not None:
            skill = await self.host.skills.relaunch(extra)
            token = REQUEST_STRATEGY.set(own_steps(skill))
            try:
                return await self.host._following_skill(job.context.user_id, skill, self.host._hier.resume(job, skill))
            finally:
                REQUEST_STRATEGY.reset(token)
        strategy = registry.strategies.get(PlanningStrategyName.HIERARCHICAL)
        if not isinstance(strategy, HierarchicalStrategy):
            return None
        choice = StrategyChoice(
            strategy=strategy.name, chosen_by=StrategyChosenBy.CONFIG, reason="resume of an outline"
        )
        token = REQUEST_STRATEGY.set((strategy, choice))
        try:
            return await self.host._hier.resume(job, strategy)
        finally:
            REQUEST_STRATEGY.reset(token)

    def spawn(self, job: ResumeJob, on_done: OnDone) -> None:
        """Run a claimed resume in the background (tracked: shutdown cancels it and its plan closes as ``interrupted``)
        and hand the outcome to ``on_done(job, result_or_exception)``."""

        async def _go() -> None:
            try:
                outcome: Any = await self.run(job)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.exception("Resumed plan {} failed: {}", job.plan.id, exc)
                outcome = exc
            await on_done(job, outcome)

        self.host._tracker.spawn(_go(), name=f"resume:{job.plan.id}")
