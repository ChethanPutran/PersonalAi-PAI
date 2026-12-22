"""The orchestrator's side of the ``hierarchical`` planning strategy (PAI-ORCH-031 4.3).

``HierarchicalRun`` (``pai.planning.strategies.hierarchical``) decides WHAT to plan next; this module hands each plan to
the orchestrator's own ``_execute_plan`` (authorization, confirmation, audit: nothing here executes anything), reports
progress, composes the ONE reply from every step's results at the end, and continues an interrupted outline after a
restart. It holds no state of its own: it is created per call around the orchestrator.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from loguru import logger

from pai.event_bus.events import EventType
from pai.llm.cost import current_user
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.streaming import ReplySink
from pai.planning.models import Plan, TaskSpec
from pai.planning.strategies.hierarchical import (
    STOP_TEXT,
    HierarchicalRun,
    HierarchicalStrategy,
    StopReason,
)
from pai.planning.strategies.outline import Outline, OutlineError, OutlineStepStatus
from pai.plans.resume import ResumeJob, request_ids_of
from pai_trace.tracer import get_tracer

#: ``plan.failed`` / ``chat.status`` stage names added by this strategy (additive: a client that does not know them ignores them)
STAGE_OUTLINE = "outline"
STAGE_STEP_DONE = "step_done"
MAX_REPLY_STEPS = 12


class FlowHost(Protocol):
    """What the flow needs from ``TaskOrchestrator`` (its own methods, so every gate is the one every plan passes)."""

    planner: Any
    plan_repo: Any
    task_manager: Any
    strategies: Any

    async def _execute_plan(
        self,
        *,
        plan: Any,
        task_specs: list[TaskSpec],
        context: ExecutionContext,
        reply_sink: ReplySink | None = None,
        stage: int = 1,
        carried: dict[str, Any] | None = None,
        prior_outputs: dict[str, dict[str, Any]] | None = None,
        context_outputs: dict[str, dict[str, Any]] | None = None,
        allow_replan: bool = True,
    ) -> dict[str, Any]: ...

    def is_cancel_requested(self, request_id: str) -> bool: ...

    def _emit(self, event_type: Any, payload: dict[str, Any]) -> None: ...

    async def _say_directly(
        self, *, answer: str, context: ExecutionContext, reply_sink: ReplySink | None = None
    ) -> str: ...

    async def _publish(self, event_name: str, payload: dict[str, Any]) -> None: ...


@dataclass
class HierarchicalStart:
    """The first plan of a request and the run that continues it (None: the goal is planned in one shot)."""

    plan: Plan
    run: HierarchicalRun | None
    fallback_reason: str | None = None
    #: the run ended before anything could be planned: ``plan`` is only its closing reply, which ``drive`` composes
    nothing_ran: bool = False


def usage_stop_text(run: HierarchicalRun) -> str:
    """What the user is told when the usage limit stopped the run: the limit message and what ran before it."""
    done = [s for s in (run.outline.steps if run.outline else []) if s.status is OutlineStepStatus.DONE]
    lines = [run.stop_detail or STOP_TEXT[StopReason.USAGE_LIMIT]]
    if done:
        lines.append("What was done before that:")
        lines += [f"- {s.goal}" for s in done[:MAX_REPLY_STEPS]]
    left = [s for s in (run.outline.steps if run.outline else []) if s.status is OutlineStepStatus.SKIPPED]
    if left:
        lines.append("What was not done:")
        lines += [f"- {s.goal}" for s in left[:MAX_REPLY_STEPS]]
    return "\n".join(lines)


class HierarchicalFlow:
    """Runs a hierarchical request for the orchestrator."""

    def __init__(self, host: FlowHost) -> None:
        self.host = host

    # ------------------------------------------------------------------ first plan

    async def start(
        self, strategy: HierarchicalStrategy, goal: str, planning_context: dict[str, Any]
    ) -> HierarchicalStart:
        """The outline and the first plan; the goal planned in one shot when the outline is not usable."""
        run = strategy.new_run(self.host.planner, goal, planning_context)
        plan = await run.start()
        await run.notify()
        if plan is None and run.fallback_reason is None and run.stop is not None:
            return HierarchicalStart(run.reply_plan(), run, nothing_ran=True)
        if plan is None:
            logger.info("Hierarchical: planning in one shot ({})", run.fallback_reason)
            return HierarchicalStart(
                await strategy.plan_first(self.host.planner, goal, planning_context), None, run.fallback_reason
            )
        if run.outline is not None:
            self._emit_status(
                planning_context,
                STAGE_OUTLINE,
                f"Plan: {len(run.outline.steps)} step(s)",
                outline=[{"step": s.id, "goal": s.goal} for s in run.outline.steps],
            )
        return HierarchicalStart(plan, run)

    # ------------------------------------------------------------------ the loop

    async def drive(
        self,
        run: HierarchicalRun,
        plan: Plan,
        result: dict[str, Any],
        *,
        context: ExecutionContext,
        reply_sink: ReplySink | None = None,
    ) -> tuple[Plan, list[TaskSpec], dict[str, Any]]:
        """Everything after the first plan: record it, plan and run the next steps, then compose the one reply.

        Returns the last plan, its tasks and the final result (all steps' results and the reply)."""
        host = self.host
        async with get_tracer().span("orchestrator.hierarchical") as span:
            last_plan, last_result = plan, result
            while not run.asked:
                if host.is_cancel_requested(context.request_id):
                    run.cancel(last_result)
                    await run.notify()
                    break
                nxt = await run.advance(last_result)
                await run.notify()
                await self._report(run, context, reply_sink)
                if nxt is None:
                    break
                stage = run.wave + (1 if run.asked else 0)
                last_result = await host._execute_plan(
                    plan=nxt,
                    task_specs=nxt.tasks,
                    context=context,
                    reply_sink=reply_sink,
                    stage=stage,
                    carried=run.carried() if run.asked else None,
                    context_outputs=run.context_outputs(),
                    allow_replan=False,  # the strategy re-expands a failed step itself, under its own rules
                )
                last_plan = nxt
            if run.outline is not None:
                span.set_attribute("outline", run.outline.record())
            span.set_attribute("stopped_by", (run.stop or StopReason.COMPLETED).value)
            span.set_attribute("planner_calls", run.planner_calls)
            span.set_attribute("total_tasks", run.total_tasks)
            if run.asked:  # the question carries the reply (and everything the steps did before it)
                return last_plan, last_plan.tasks, last_result
            if run.stop is StopReason.CANCELLED:
                return last_plan, last_plan.tasks, self._cancelled_result(run, last_result)
            if run.stop is StopReason.USAGE_LIMIT:
                return last_plan, last_plan.tasks, await self._usage_result(run, last_plan, context, reply_sink)
            reply = run.reply_plan()
            final = await host._execute_plan(
                plan=reply,
                task_specs=reply.tasks,
                context=context,
                reply_sink=reply_sink,
                stage=run.wave + 1,
                carried=run.carried(),
                allow_replan=False,
            )
            return reply, reply.tasks, final

    @staticmethod
    def _cancelled_result(run: HierarchicalRun, last: Mapping[str, Any]) -> dict[str, Any]:
        """A cancelled run ends with what the steps did so far and no reply (as a cancelled staged run does)."""
        carried = run.carried()
        return {**last, "status": "failed", "cancelled": True, **carried}

    async def _usage_result(
        self, run: HierarchicalRun, last_plan: Plan, context: ExecutionContext, reply_sink: ReplySink | None
    ) -> dict[str, Any]:
        """The usage limit stopped planning: say so directly (a model call would be refused too) and end as failed."""
        carried = run.carried()
        reply = await self.host._say_directly(answer=usage_stop_text(run), context=context, reply_sink=reply_sink)
        reply_id = "task_reply"
        results = [
            *carried["results"],
            {"task_id": reply_id, "status": "completed", "capability": "chat.reply", "reply": reply},
        ]
        result = {
            "request_id": context.request_id,
            "plan_id": last_plan.id,
            "status": "failed",
            "results": results,
            "session_id": context.session_id,
            "completed": [*carried["completed"], reply_id],
            "failed": carried["failed"] or ["outline"],
            "undo": [],
            "errors": [],
        }
        await self.host._publish("plan.failed", result)
        return result

    async def _report(self, run: HierarchicalRun, context: ExecutionContext, reply_sink: ReplySink | None) -> None:
        """One progress message per finished step: a chat status event and, when the sink takes them, a sink call."""
        total = len(run.outline.steps) if run.outline else 0
        for step_id, status in run.take_progress():
            goal = run.outline.step(step_id).goal if run.outline else ""
            verb = "done" if status is OutlineStepStatus.DONE else status.value
            message = f"Step {step_id} of {total} {verb}: {goal}"
            self._emit_status(
                {"session_id": context.session_id, "request_id": context.request_id},
                STAGE_STEP_DONE,
                message,
                outline_step=step_id,
                outline_total=total,
                outline_status=status.value,
            )
            progress = getattr(reply_sink, "on_progress", None)
            if callable(progress):
                try:
                    await progress(message)
                except Exception as exc:  # noqa: BLE001 - a progress line must never fail the request
                    logger.debug("Reply sink refused a progress message: {}", exc)

    def _emit_status(self, ids: Mapping[str, Any], stage: str, message: str, **extra: Any) -> None:
        self.host._emit(
            EventType.CHAT_STATUS,
            {
                "session_id": ids.get("session_id"),
                "request_id": ids.get("request_id"),
                "stage": stage,
                "message": message,
                **extra,
            },
        )

    # ------------------------------------------------------------------ resume

    async def resume(self, job: ResumeJob, strategy: HierarchicalStrategy) -> dict[str, Any] | None:
        """Continue an interrupted outline: run the interrupted wave's remaining tasks, then the rest of the steps.

        Returns None when the plan is not part of an outline (the caller resumes it as a plain plan). What is carried
        over is the stored output of every task that completed; no approval is."""
        meta = job.row.get("extra") or {}
        if not meta.get("outline"):
            return None
        try:
            outline = Outline.model_validate(meta["outline"]).check()
        except (OutlineError, ValueError) as exc:
            logger.warning(
                "Resume: the stored outline of plan {} is unusable ({}); resuming the wave only", job.row["id"], exc
            )
            return None
        host = self.host
        context = job.context
        planning_context = {
            **context.to_dict(),
            "user_id": context.user_id,
            "source_device_id": context.source_device_id,
        }
        restored = await self._restore_results(job, outline)
        run = strategy.restore_run(
            host.planner,
            job.row["goal"],
            planning_context,
            meta,
            outline=outline,
            wave_specs=job.specs,
            results=restored,
        )
        run.set_parent(job.plan.id)
        token = current_user.set(context.user_id)  # the planner calls of the rest of the outline are this user's
        try:
            result = await host._execute_plan(
                plan=job.plan,
                task_specs=job.specs,
                context=context,
                stage=job.row["stage"],
                prior_outputs=job.prior,
                context_outputs=run.context_outputs(),
                allow_replan=False,
            )
            _plan, _specs, final = await self.drive(run, job.plan, result, context=context)
            logger.info("Resume: outline of plan {} finished as {}", job.row["id"], final.get("status"))
            return {
                **final,
                "resumed_from": job.row["id"],
                "reused": sorted(job.prior),
                "adopted": sorted(job.adopted),
            }
        finally:
            current_user.reset(token)

    async def _restore_results(self, job: ResumeJob, outline: Outline) -> list[dict[str, Any]]:
        """The results of the steps that finished before the restart, rebuilt from the stored outputs of their tasks,
        so later steps can still read them (``$ref``) and the reply can still report them."""
        host = self.host
        attempts = getattr(host.task_manager, "attempt_repo", None)
        if host.plan_repo is None or attempts is None:
            return []
        rows = await host.plan_repo.list_for_goal(job.row["goal_id"], user_id=job.row["user_id"])
        request_ids = request_ids_of(rows, job.row["goal_id"])
        restored: list[dict[str, Any]] = []
        for step in outline.with_status(OutlineStepStatus.DONE):
            if step.wave is None:
                continue
            found = await attempts.latest_completed_outputs(request_ids, user_id=job.row["user_id"], stage=step.wave)
            for t in step.tasks:
                hit = found.get(t.wave_task)
                if hit is None:
                    continue
                restored.append(
                    {
                        "task_id": hit.get("task_id"),
                        "spec_id": t.task,
                        "stage": step.id,
                        "capability": t.capability,
                        "success": True,
                        "status": "completed",
                        "output": hit["output"],
                        "device_id": hit.get("device_id"),
                    }
                )
        return restored


__all__ = ["HierarchicalFlow", "HierarchicalStart", "usage_stop_text"]
