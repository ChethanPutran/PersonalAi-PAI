"""What a "try again" message does (PAI-ORCH-035 phase B).

Decided in code from the stored plan record (``retry_request.py``), never by a model. A rerun is a new request in every
way that matters: each step that runs is authorized and confirmed again.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any, Protocol

from loguru import logger

from pai.observability.chain import FollowUpKind, record_follow_up
from pai.orchestration.capability_effects import repeat_needs_user
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.pending_question import Pending, resume_goal
from pai.orchestration.resume_flow import carried_state
from pai.orchestration.retry_request import (
    RETRY_KIND,
    RetryChoice,
    RetryDecision,
    RetryOffers,
    RetryReason,
    RetryTurn,
    decide,
    explanation,
    find_target,
    is_retry_message,
    is_retry_yes,
    replan_note,
    rerunnable,
    unsafe_timeouts,
)
from pai.planning.models import Plan
from pai.planning.script.record import SCRIPT_KEY
from pai.planning.script.runner import ScriptRunner, StoredScriptError
from pai.plans.record import spec_from_record
from pai.plans.resume import request_id_of
from pai_trace.tracer import get_tracer

RETRY_SCAN_LIMIT = 50  # newest plan records read to find the request "try again" refers to


class RetryHost(Protocol):
    """What "try again" needs from ``TaskOrchestrator``."""

    plan_repo: Any
    task_manager: Any
    plugin_manager: Any
    retry_window_minutes: int
    _retry_offer_store: RetryOffers | None


class RetryFlow:
    """Turns "try again" into a rerun, a new plan or an explanation."""

    def __init__(self, host: RetryHost) -> None:
        self.host = host

    def _offers(self) -> RetryOffers:
        """The explanations waiting for a yes (created on first use, so an orchestrator built without __init__ works)."""
        offers = getattr(self.host, "_retry_offer_store", None)
        if offers is None:
            offers = RetryOffers(ttl_seconds=getattr(self.host, "retry_window_minutes", 60) * 60.0)
            self.host._retry_offer_store = offers
        return offers

    async def turn(self, goal: str, context: ExecutionContext) -> RetryTurn | None:
        """What a "try again" message turns this request into, or None (not a retry, nothing to retry, switch off):
        the request is then planned as today. Decided in code from the stored plan record (retry_request.py); never a
        model call, and never an approval: a rerun runs under this request's fresh id with ``pre_approved`` False."""
        if not getattr(self.host, "retry_without_replan", False) or context.agent_id or self.host.plan_repo is None:
            return None
        offer = self._offers().take(context.user_id, context.session_id)  # any message consumes the offer
        said_yes = offer is not None and is_retry_yes(goal)
        if not said_yes and not is_retry_message(goal):
            return None
        tracer = get_tracer()
        async with tracer.span("orchestrator.retry", said_yes=said_yes) as span:
            try:
                turn = await self._decide(goal, context, offer.plan_id if said_yes and offer else None)
            except Exception as exc:  # noqa: BLE001 - boundary: "try again" then goes the old way (planned)
                logger.warning("try again: could not decide, planning as usual: {}", exc)
                span.set_error(f"retry_failed: {exc}")
                return None
            if turn is None:
                span.set_attribute("decision", "none")
                return None
            span.set_attribute("decision", turn.choice.decision.value)
            span.set_attribute("reason", turn.choice.reason.value)
            span.set_attribute("parent_plan_id", turn.parent_plan_id)
            record_follow_up(FollowUpKind.RETRY, turn.parent_request_id, plan_id=turn.parent_plan_id)
            if turn.choice.steps:
                span.set_attribute("steps", turn.choice.steps)
            if turn.plan is not None:
                span.set_attribute("plan_id", turn.plan.id)
                span.set_attribute("reused", sorted(turn.prior))
                span.set_attribute("adopted", sorted(turn.adopted))
            return turn

    async def _decide(self, goal: str, context: ExecutionContext, yes_plan_id: str | None) -> RetryTurn | None:
        repo = self.host.plan_repo
        if repo is None:
            return None
        if yes_plan_id is not None:
            row = await repo.get(yes_plan_id, user_id=context.user_id)
            if row is None or row.get("status") != "failed" or row.get("session_id") != context.session_id:
                return None
            return await self._rerun(goal, row, RetryChoice(RetryDecision.RERUN, RetryReason.USER_SAID_YES), context)
        rows = await repo.list_recent(context.user_id, limit=RETRY_SCAN_LIMIT)
        row = find_target(
            rows, session_id=context.session_id, now=datetime.now(UTC), window_minutes=self.host.retry_window_minutes
        )
        if row is None:
            return None
        row = dict(row)
        outcome = row.get("outcome") or {}
        classes = outcome.get("failure_classes") or {}
        unsafe = unsafe_timeouts(classes, row.get("tasks") or [], repeat_needs_user(self.host))
        choice = decide(classes, not_done=outcome.get("not_done") or [], unsafe_steps=unsafe)
        if choice is None:  # failed, but no class was recorded (an older record): the plan is not trusted
            choice = RetryChoice(RetryDecision.REPLAN, RetryReason.UNKNOWN_FAILURE)
        if choice.decision is RetryDecision.RERUN:
            return await self._rerun(goal, row, choice, context)
        if choice.decision is RetryDecision.REPLAN:
            return self._replan(goal, row, choice)
        # denied / ask first: say what happened and wait for an explicit yes (a denial is never worked around)
        self._offers().remember(context.user_id, context.session_id, row["id"], choice.decision)
        caps = {str(t.get("id")): str(t.get("capability")) for t in row.get("tasks") or [] if isinstance(t, dict)}
        return RetryTurn(
            choice=choice,
            parent_plan_id=row["id"],
            explain=explanation(choice, caps),
            parent_request_id=request_id_of(row),
        )

    @staticmethod
    def _replan(goal: str, row: dict[str, Any], choice: RetryChoice) -> RetryTurn:
        """Plan the request again, told what happened (capability ids and failure codes only, as the correction of a
        failed run is: ``pending_question.resume_goal``)."""
        original, happened = replan_note(str(row.get("goal") or ""), row)
        pending = Pending(goal=original, question="", at=time.monotonic(), failed=happened)
        return RetryTurn(
            choice=choice,
            parent_plan_id=row["id"],
            planning_goal=resume_goal(pending, goal),
            parent_request_id=request_id_of(row),
        )

    async def _rerun(
        self, goal: str, row: dict[str, Any], choice: RetryChoice, context: ExecutionContext
    ) -> RetryTurn | None:
        """Claim the failed plan and build its rerun: version N+1 of the same goal (``kind: retry``), the outputs of its
        completed steps carried over, steps an earlier run still owns joined. A plan that cannot be rerun as one plan
        (staged, replaced, an outline, nothing recorded) is planned again instead. None = another request claimed it."""
        repo = self.host.plan_repo
        if repo is None:
            return None
        attempts = getattr(self.host.task_manager, "attempt_repo", None)
        goal_rows = await repo.list_for_goal(row["goal_id"], user_id=context.user_id)
        if attempts is None or not rerunnable(goal_rows):
            return self._replan(goal, row, RetryChoice(RetryDecision.REPLAN, RetryReason.NOT_RERUNNABLE))
        script = (row.get("extra") or {}).get(SCRIPT_KEY)
        try:
            ScriptRunner.of_plan(row.get("extra"))
        except StoredScriptError:
            return self._replan(goal, row, RetryChoice(RetryDecision.REPLAN, RetryReason.NOT_RERUNNABLE))
        specs = [spec_from_record(t) for t in row["tasks"]]
        prior, adopted = await carried_state(self.host.task_manager, row, goal_rows, specs, user_id=context.user_id)
        if not await repo.claim_failed(row["id"]):
            return None
        plan = Plan(
            goal=row["goal"],
            tasks=specs,
            metadata={
                "goal_id": row["goal_id"],
                "parent_plan_id": row["id"],
                "kind": RETRY_KIND,
                "version": int(row.get("version") or 1) + 1,
                "retry_reason": choice.reason.value,
                **({SCRIPT_KEY: script} if script is not None else {}),
            },
        )
        # Trusted server code only: join what an earlier run still owns. pre_approved stays False: every step that runs
        # is authorized and confirmed like a new request; nothing approved for the failed run carries over.
        context.adopted_tasks = dict(adopted)
        return RetryTurn(
            choice=choice,
            parent_plan_id=row["id"],
            plan=plan,
            prior=prior,
            adopted=adopted,
            parent_request_id=request_id_of(row),
        )
