"""What happens to a plan whose reading steps failed: look around, then answer, ask or plan the rest (PAI-ORCH-038).

``ExploreFlow`` finds things out; this module merges what it found into the plan's results, and hands what must still be
done to ``RecoveryFlow``, which plans, taints and runs it like any replacement of a failed step.
"""

from __future__ import annotations

from typing import Any, Protocol

from loguru import logger

from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.explore_flow import ExploreFlow, ExploreHost
from pai.orchestration.recovery_flow import RecoveryFlow, RecoveryHost
from pai.planning.explore import ExploreEnd, ExploreLimits, ExploreOutcome, ExploreStop, may_explore
from pai.planning.goal_decomposer import CHAT_ASK_CAPABILITY_ID
from pai.planning.models import TaskSpec
from pai.planning.recovery import REPLAN_NOTE_CAPABILITY, carried_after_failure, failed_steps
from pai.planning.staging import CONTINUE_CAPABILITY_ID, has_continue
from pai.planning.strategies import PlanningStrategy

EXPLORE_NOTE_ID = "explore"
_MAX_MISSES = 5  # failed looks named in the note


class ExploreRun(Protocol):
    """The part of ``StageRun`` this module reads and changes."""

    plan: Any
    context: ExecutionContext
    stage: int
    tool_tasks: list[TaskSpec]
    chat_tasks: list[TaskSpec]
    results: list[dict[str, Any]]
    completed: list[str]
    failed: list[str]
    replanned: bool


class ExploreRepairHost(ExploreHost, RecoveryHost, Protocol):
    """What the repair needs from ``TaskOrchestrator``."""

    explore_limits: ExploreLimits | None

    def _request_strategy(self) -> PlanningStrategy: ...


class ExploreRepair:
    """Repairs a plan whose reading steps failed by looking around first."""

    def __init__(self, host: ExploreRepairHost) -> None:
        self.host = host

    async def repair(self, run: ExploreRun, context_outputs: dict[str, dict[str, Any]] | None) -> bool:
        """Returns True when the failure was dealt with (or must stand); False leaves it to an ordinary replan."""
        limits = self.host.explore_limits
        if limits is None or run.context.explored or not may_explore({"results": run.results}, run.context.origin):
            return False
        run.context.explored = True
        goal = getattr(run.plan, "goal", "") or ""
        outcome = await ExploreFlow(self.host, limits).explore(
            goal=goal,
            context=run.context,
            planning_context=getattr(run.plan, "context", None) or {},
            results=run.results,
            ran_specs=run.tool_tasks,
        )
        logger.info(
            "Explored for plan {}: {} after {} step(s), {} finding(s){}",
            self.host._get_id(run.plan),
            outcome.end.value,
            outcome.steps,
            len(outcome.results),
            f", stopped by {outcome.stopped_by.value}" if outcome.stopped_by else "",
        )
        if outcome.stopped_by in (ExploreStop.UNUSABLE, ExploreStop.LIMIT) and not outcome.results:
            return False  # nothing was learned: an ordinary replan may still try
        failed = failed_steps({"results": run.results})
        run.replanned = True  # the planner's pre-written answer no longer fits
        run.results.extend(outcome.results)
        run.completed.extend(str(r["spec_id"]) for r in outcome.results)
        if outcome.should_act and self._another_stage_follows(run):
            # That stage plans the rest from the findings. Acting here as well would plan the same actions twice.
            self._replace_failed(run, failed)
            run.results.append(self._note(outcome))
            return True
        if outcome.end in (ExploreEnd.ANSWERED, ExploreEnd.NEEDS_USER):
            self._replace_failed(run, failed)
            run.results.append(self._note(outcome))
            if outcome.end is ExploreEnd.NEEDS_USER:
                self._ask_instead(run, outcome.question)
            return True
        run.results.append(self._note(outcome))
        if outcome.should_act and not self.host.is_cancel_requested(run.context.request_id):
            flow = RecoveryFlow(self.host)
            await flow.replan(
                plan=run.plan,
                ran_specs=run.tool_tasks,
                failed=failed,
                context=run.context,
                stage=run.stage,
                attempt=1,
                all_results=run.results,
                all_completed=run.completed,
                all_failed=run.failed,
                context_outputs=context_outputs,
                explored=True,
            )
            if flow.said:  # nothing has to be done after all, or only the user can say how
                self._replace_failed(run, failed)
                asks = next((t for t in flow.said if t.capability == CHAT_ASK_CAPABILITY_ID), None)
                if asks is not None:
                    self._ask_instead(run, str(asks.parameters.get("question") or ""))
        return True

    def _another_stage_follows(self, run: ExploreRun) -> bool:
        """Staged planning: does this plan end by asking to be continued, now that its failure is made good?"""
        if not has_continue(run.plan.tasks):
            return False  # a wave of a hierarchical run goes on too, but with its next step, not with this one
        mended = {"status": "completed", "failed": []}
        return self.host._request_strategy().wants_next_stage(run.plan.tasks, mended, stage=run.stage)

    @staticmethod
    def _note(outcome: ExploreOutcome) -> dict[str, Any]:
        """What the exploration came to, for the planner and the reply. The model's words are data like any result."""
        return {
            "task_id": EXPLORE_NOTE_ID,
            "status": "completed",
            "capability": REPLAN_NOTE_CAPABILITY,
            "success": True,
            "output": {
                "looked_around": True,
                "summary": outcome.note,
                "did_not_work": outcome.did_not_work[:_MAX_MISSES],
                **({"stopped_by": outcome.stopped_by.value} if outcome.stopped_by else {}),
            },
        }

    def _replace_failed(self, run: ExploreRun, failed: list[dict[str, Any]]) -> None:
        """The findings stand in for the failed steps and for those skipped because of them."""
        skipped = {str(r.get("task_id")) for r in run.results if r.get("status") == "skipped"}
        gone = {str(f.get("spec_id") or f.get("task_id")) for f in failed} | skipped
        run.results[:] = carried_after_failure({"results": run.results}, failed)["results"]
        run.failed[:] = [i for i in run.failed if i not in gone]

    @staticmethod
    def _ask_instead(run: ExploreRun, question: str) -> None:
        """The reply becomes the one question only the user can answer; no stage runs before they did."""
        run.plan.tasks[:] = [t for t in run.plan.tasks if t.capability != CONTINUE_CAPABILITY_ID]
        step = run.chat_tasks[-1].id if run.chat_tasks else "ask"
        run.chat_tasks[:] = [TaskSpec(id=step, capability=CHAT_ASK_CAPABILITY_ID, parameters={"question": question})]


__all__ = ["ExploreRepair", "ExploreRepairHost", "ExploreRun"]
