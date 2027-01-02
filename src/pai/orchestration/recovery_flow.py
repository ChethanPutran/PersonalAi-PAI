"""Replacing the part of a plan that failed because of its own call (moved here by PAI-ORCH-037 step 4).

``pai.planning.recovery`` decides whether a failure may be replanned; this module asks the planner, runs the replacement
and merges what came of it.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Protocol

from loguru import logger

from pai.event_bus.events import EventType
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.failure_report import explain_failures
from pai.orchestration.repair_learning import remember_replacements
from pai.planning.dag_models import DagResult, DagStatus
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.lessons import MAX_PITFALLS, from_failure_classes
from pai.planning.models import TaskSpec
from pai.planning.planner import Planner
from pai.planning.recovery import (
    MAX_REPEAT_REASKS,
    carried_after_failure,
    failure_class_of,
    rename_tasks,
    repeat_refused_note,
    repeated_calls,
    replan_stage,
)
from pai.planning.stage_refs import prior_outputs_for_next_stage, prior_task_map
from pai.planning.staging import CONTINUE_CAPABILITY_ID, stage_digest, taint_stage
from pai.tasks.private_data import EXPLORED_KEY
from pai_trace.tracer import get_tracer


class RecoveryHost(Protocol):
    """What replanning needs from ``TaskOrchestrator``."""

    planner: Planner
    dag_scheduler: DAGScheduler
    staged_max_stages: int

    def _emit(
        self,
        event_type: EventType,
        data: dict[str, Any] | None = None,
        *,
        distributed: bool = False,
    ) -> None: ...

    async def _record_plan_started(self, plan: Any, context: ExecutionContext, stage: int) -> None: ...

    async def _record_plan_ended(self, plan: Any, status: str, result: dict[str, Any] | None) -> None: ...

    def _get_id(self, value: Any) -> str: ...

    def _is_chat_task(self, task: Any) -> bool: ...


class RecoveryFlow:
    """Asks the planner to replace failed steps, and runs the replacement."""

    def __init__(self, host: RecoveryHost) -> None:
        self.host = host
        self.said: list[TaskSpec] = []  # the reply or question the planner gave when it saw nothing left to run

    async def replan(
        self,
        *,
        plan: Any,
        ran_specs: list[TaskSpec],
        failed: list[dict[str, Any]],
        context: ExecutionContext,
        stage: int,
        attempt: int,
        all_results: list[dict[str, Any]],
        all_completed: list[str],
        all_failed: list[str],
        context_outputs: dict[str, dict[str, Any]] | None = None,
        explored: bool = False,
    ) -> list[TaskSpec] | None:
        """Ask the planner to replace the steps that failed because of their own call, run the replacement, and merge
        the outcome into the plan's results IN PLACE. Returns the replacement steps that ran, or None when nothing was
        run (the planner failed, offered no step, or only repeated a call that already failed): the failures stand.

        What carries over: the steps that worked keep their results; the replaced failures (and the steps skipped
        because of them) are dropped and one ``plan.replan`` note says which and why, so the reply can be honest about it.
        Safety: the planner sees the outputs and the failures only as the boundary-escaped data block staging uses; every
        replacement step is marked tainted (no remembered grant, no pre-approval: each asks again, once) and goes through
        the normal authorization path; a replacement that repeats a failed call exactly is refused.

        ``explored``: the results hold what was found by looking around (PAI-ORCH-038). The planner may then reference them,
        and a search in the replacement asks first when files were read."""
        tracer = get_tracer()
        failed_ids = [str(f.get("spec_id") or f.get("task_id")) for f in failed]
        async with tracer.span(
            "orchestrator.replan", plan_id=self.host._get_id(plan), attempt=attempt, failed_steps=failed_ids
        ) as span:
            self.host._emit(
                EventType.CHAT_STATUS,
                {
                    "session_id": context.session_id,
                    "request_id": context.request_id,
                    "stage": "replanning",
                    "message": "A step could not be done as planned; trying another way...",
                },
            )
            planning_context = {
                **(getattr(plan, "context", None) or {}),
                "stage": self.host.staged_max_stages,
                "max_stages": self.host.staged_max_stages,
                "stage_results": stage_digest(all_results, ran_specs),
                "recovery": True,
            }
            if explored:
                prior = prior_outputs_for_next_stage(all_results)
                planning_context["prior_tasks"] = prior_task_map(prior)
                context_outputs = {**(context_outputs or {}), **prior}
            failed_specs = [t for t in ran_specs if t.id in set(failed_ids)]
            for ask in range(MAX_REPEAT_REASKS + 1):
                try:
                    new_plan = await self.host.planner.create_plan(getattr(plan, "goal", "") or "", planning_context)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Replan {} of plan {} could not be planned: {}", attempt, self.host._get_id(plan), exc
                    )
                    span.set_error(f"replan_failed: {exc}")
                    return None
                tool_new = [
                    t
                    for t in new_plan.tasks
                    if not self.host._is_chat_task(t) and t.capability != CONTINUE_CAPABILITY_ID
                ]
                if not tool_new:
                    span.set_attribute("outcome", "nothing_to_run")
                    self.said = [t for t in new_plan.tasks if self.host._is_chat_task(t)]
                    return None
                repeated = repeated_calls(tool_new, failed_specs)
                if not repeated:
                    break
                span.set_attribute("repeated_calls", repeated)
                logger.info("Replan {} repeats failed call(s) {}: not run", attempt, repeated)
                if ask >= MAX_REPEAT_REASKS:
                    # asked once more with only that fact and it repeated again: the failures stand and the reply says
                    # what failed. The repeat is never run (it would fail the same way).
                    span.set_attribute("outcome", "no_progress")
                    return None
                span.set_attribute("repeat_reasked", True)
                planning_context = {
                    **planning_context,
                    "stage_results": f"{planning_context['stage_results']}\n{repeat_refused_note(repeated, tool_new)}",
                }
            tool_new = taint_stage(rename_tasks(tool_new, f"r{attempt}_"))
            if explored:
                for t in tool_new:
                    t.metadata[EXPLORED_KEY] = True
            new_stage = replan_stage(stage, attempt)
            new_plan.tasks = tool_new
            new_plan.metadata.update(
                {
                    "goal_id": context.request_id,
                    "parent_plan_id": self.host._get_id(plan),
                    "kind": "replan",
                    "version": attempt + 1,
                }
            )
            ctx = dataclasses.replace(context, stage=new_stage)
            await self.host._record_plan_started(new_plan, ctx, new_stage)
            span.set_attribute("replacement_plan_id", new_plan.id)
            span.set_attribute("replacement_steps", [t.id for t in tool_new])
            try:
                dag_result = await self.host.dag_scheduler.execute(
                    tool_new, context=ctx, context_outputs=context_outputs
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("Replacement plan {} failed to run: {}", new_plan.id, exc)
                dag_result = DagResult(status=DagStatus.FAILED, failed=[t.id for t in tool_new])
                extra = [
                    {
                        "task_id": t.id,
                        "status": "failed",
                        "capability": t.capability,
                        "error": str(exc) or type(exc).__name__,
                    }
                    for t in tool_new
                ]
            else:
                extra = []
            carried = carried_after_failure({"results": all_results}, failed)
            note = carried["results"][-1]
            gone = {
                id(r)
                for r in all_results
                if isinstance(r, dict)
                and (r.get("status") == "skipped" or (r.get("spec_id") or r.get("task_id")) in failed_ids)
            }
            skipped_ids = {
                str(r.get("task_id")) for r in all_results if isinstance(r, dict) and r.get("status") == "skipped"
            }
            all_results[:] = [r for r in all_results if id(r) not in gone]
            all_failed[:] = [i for i in all_failed if i not in set(failed_ids) and i not in skipped_ids]
            all_results.append(note)
            all_results.extend(r.model_dump(mode="json") for r in dag_result.results)
            all_results.extend(extra)
            explain_failures(all_results)
            all_completed.extend(dag_result.completed)
            all_failed.extend(dag_result.failed + dag_result.skipped)
            ok = not dag_result.failed and not dag_result.skipped and not extra
            await remember_replacements(
                getattr(self.host, "memory_manager", None),
                context,
                failed_specs=failed_specs,
                failed=failed,
                replacements=tool_new,
                results=dag_result.results,
                explored=all_results if explored else [],
            )
            # What had to be repaired, as closed-set codes: kept with the goal's procedure only if the whole run then
            # succeeds (memory stores pitfalls only for a successful run) and only when plan_lessons is on.
            learned = [p.value for p in from_failure_classes(failure_class_of(f).value for f in failed)]
            if learned and isinstance(getattr(plan, "metadata", None), dict):
                have = list(plan.metadata.get("corrections") or [])
                plan.metadata["corrections"] = (have + [c for c in learned if c not in have])[:MAX_PITFALLS]
            await self.host._record_plan_ended(
                new_plan,
                "completed" if ok else "failed",
                {"completed": list(dag_result.completed), "failed": list(dag_result.failed) + list(dag_result.skipped)},
            )
            span.set_attribute("outcome", "completed" if ok else "failed")
            return tool_new
