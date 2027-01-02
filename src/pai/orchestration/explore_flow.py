"""Runs an exploration inside a request (design PAI-ORCH-038; the rules are in ``planning/explore.py``).

A look is one ordinary read-only step (``orchestration/looks.py``): checked like a planned step and run by the
same scheduler, so authorization, approvals, folder rules, audit, taint and the chat's step lines are the ones every plan
has. Nothing here can change anything; what must be done afterwards is planned by ``RecoveryFlow`` from the findings.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Protocol

from loguru import logger

from pai.common.enums.llm import LLMRouteName
from pai.llm.models import LLMMessage, LLMRequest
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.looks import LookRunner, LookState
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.explore import (
    MAX_BAD_REPLIES,
    MAX_NOTE_CHARS,
    MAX_QUESTION_CHARS,
    ExploreEnd,
    ExploreLimits,
    ExploreOutcome,
    ExploreReply,
    ExploreReplyError,
    ExploreStop,
    folders_named,
    may_look,
    parse_explore_reply,
    tools_to_show,
)
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.models import TaskSpec
from pai.planning.planner import Planner
from pai.planning.recovery import fingerprint
from pai.planning.staging import stage_digest
from pai.tasks.manager import TaskManager
from pai_trace.tracer import get_tracer

EXPLORE_PROMPT_ID = "planning.explore"
_CHARS_PER_TOKEN = 4  # rough, for the budget only
_REPLY_TOKENS = 800
_TEMPERATURE = 0.1
_SELF = "self"  # the device id of a built-in: it runs on the server


class ExploreHost(Protocol):
    """What exploring needs from ``TaskOrchestrator``."""

    planner: Planner
    dag_scheduler: DAGScheduler
    task_manager: TaskManager

    def _emit_status(self, context: ExecutionContext, stage: str, message: str, **details: Any) -> None: ...

    def is_cancel_requested(self, request_id: str) -> bool: ...


class ExploreFlow:
    """Looks around with read-only tools until the model has what the request needs, or a limit ends it."""

    def __init__(self, host: ExploreHost, limits: ExploreLimits) -> None:
        self.host = host
        self.limits = limits

    @property
    def looks(self) -> LookRunner:
        return LookRunner(self._decomposer, self.host.task_manager, self._execute)

    async def _execute(self, specs: list[TaskSpec], context: ExecutionContext) -> dict[str, dict[str, Any]]:
        done = await self.host.dag_scheduler.execute(specs, context=context)
        return {str(r.model_dump().get("spec_id")): r.model_dump(mode="json") for r in done.results}

    async def explore(
        self,
        *,
        goal: str,
        context: ExecutionContext,
        planning_context: Mapping[str, Any],
        results: list[dict[str, Any]],
        ran_specs: list[TaskSpec],
    ) -> ExploreOutcome:
        """Find out what the request needs, starting from what the plan's steps returned. Never raises for a model or a
        tool that fails: the outcome says why it ended."""
        async with get_tracer().span("orchestrator.explore", goal=goal[:200], max_steps=self.limits.max_steps) as span:
            self.host._emit_status(context, "exploring", "That did not work as planned; taking a closer look...")
            try:
                state = await self._start(goal, context, planning_context, results, ran_specs)
                outcome = await self._loop(state, stage_digest(results, ran_specs))
            except Exception as exc:  # noqa: BLE001 - exploring is a repair attempt: the original failure still gets its reply
                logger.warning("Exploring for request {} failed: {}", context.request_id, exc)
                span.set_error(f"explore_failed: {exc}")
                return ExploreOutcome(end=ExploreEnd.GAVE_UP, stopped_by=ExploreStop.UNUSABLE)
            span.set_attribute("end", outcome.end.value)
            span.set_attribute("stopped_by", outcome.stopped_by.value if outcome.stopped_by else "")
            span.set_attribute("steps", outcome.steps)
            span.set_attribute("looks", state.looks)
            span.set_attribute("prompt_tokens_estimated", state.prompt_tokens)
            span.set_attribute("worked_seconds", round(state.worked_seconds, 1))
            span.set_attribute("folders_approved", len(state.approved))
            return outcome

    # ── the loop ─────────────────────────────────────────────────────────

    async def _start(
        self,
        goal: str,
        context: ExecutionContext,
        planning_context: Mapping[str, Any],
        results: list[dict[str, Any]],
        ran_specs: list[TaskSpec],
    ) -> LookState:
        decomposer = self._decomposer
        offered = await decomposer.capability_router.describe_capabilities_with_schema(context.user_id)
        allowed = {c: e for c, e in offered.items() if may_look(c)}
        tried = [str(r.get("capability") or "") for r in results if r.get("success") is False]
        used = [str(r["device_id"]) for r in results if r.get("device_id") not in (None, _SELF)]
        return LookState(
            goal=goal,
            context=context,
            planning_context={**planning_context, "user_id": context.user_id},
            allowed=allowed,
            shown=tools_to_show(goal, allowed, first=tried),
            devices=await decomposer._online_devices(context.user_id),
            default_device=used[-1] if used else None,
            # The user's own message only: a folder a model wrote (a pending question, a plan) is not one they named.
            folders=folders_named(context.goal or ""),
            calls={fingerprint(t.capability, t.parameters) for t in ran_specs},
        )

    async def _loop(self, state: LookState, digest: str) -> ExploreOutcome:
        history = [LLMMessage(role="user", content=self._prompt(state, digest))]
        bad = 0
        for step in range(1, self.limits.max_steps + 1):
            if self.host.is_cancel_requested(state.context.request_id):
                return self._end(state, step - 1, ExploreStop.CANCELLED)
            text = await self._ask(state, history)
            if text is None:
                return self._end(state, step - 1, state.stop)
            try:
                reply = parse_explore_reply(text)
            except ExploreReplyError as err:
                bad += 1
                if bad >= MAX_BAD_REPLIES:
                    return self._end(state, step, ExploreStop.UNUSABLE)
                history += self._turn(text[:500], f"Your answer could not be used: {err}. Answer with one JSON object.")
                continue
            bad = 0
            if reply.finish is not None:
                return self._finished(state, step, reply)
            told = (
                self.looks.more_tools(state, reply.find_tools) if reply.find_tools else await self.looks.look(state, reply.looks)
            )
            if state.stop is not None:
                return self._end(state, step, state.stop)
            left = self.limits.max_steps - step
            history += self._turn(reply.model_dump_json(exclude_defaults=True), f"{told}\n\nAnswers left: {left}.")
        return self._end(state, self.limits.max_steps, ExploreStop.LIMIT)

    @staticmethod
    def _turn(answer: str, told: str) -> list[LLMMessage]:
        return [LLMMessage(role="assistant", content=answer), LLMMessage(role="user", content=told)]

    @staticmethod
    def _end(state: LookState, steps: int, stop: ExploreStop | None) -> ExploreOutcome:
        return ExploreOutcome(
            end=ExploreEnd.GAVE_UP,
            stopped_by=stop,
            results=state.results,
            did_not_work=state.did_not_work,
            steps=steps,
        )

    def _finished(self, state: LookState, steps: int, reply: ExploreReply) -> ExploreOutcome:
        end = reply.finish or ExploreEnd.GAVE_UP
        if end is ExploreEnd.ANSWERED and not state.results:
            end = ExploreEnd.GAVE_UP  # an answer no look returned is not evidence
        return ExploreOutcome(
            end=end,
            note=self.looks.cleaned(reply.note)[:MAX_NOTE_CHARS],
            question=self.looks.cleaned(reply.question)[:MAX_QUESTION_CHARS],
            results=state.results,
            did_not_work=state.did_not_work,
            steps=steps,
        )

    # ── the model ────────────────────────────────────────────────────────

    @property
    def _decomposer(self) -> GoalDecomposer:
        return self.host.planner.goal_decomposer

    def _prompt(self, state: LookState, digest: str) -> str:
        d = self._decomposer
        rendered: str = d.prompts.get(EXPLORE_PROMPT_ID).render(
            tools_block=self.looks.tools_block(state, state.shown),
            other_tools=", ".join(c for c in sorted(state.allowed) if c not in state.shown),
            devices_block=d._devices_block(state.devices),
            goal=d.prompt_guard.inspect_request(user_text=state.goal).user_text,
            results_block=self.looks.data(digest),
            user_tz=state.planning_context.get("timezone") or "UTC",
            current_time=datetime.now(UTC).isoformat(timespec="minutes"),
        )
        return rendered

    async def _ask(self, state: LookState, history: list[LLMMessage]) -> str | None:
        """The model's next answer, or None with ``state.stop`` set."""
        state.prompt_tokens += sum(len(m.content) for m in history) // _CHARS_PER_TOKEN
        left = self.limits.max_seconds - state.worked_seconds
        if left <= 0 or state.prompt_tokens > self.limits.max_prompt_tokens:
            state.stop = ExploreStop.LIMIT
            return None
        started = time.monotonic()
        try:
            request = LLMRequest(messages=list(history), temperature=_TEMPERATURE, max_tokens=_REPLY_TOKENS)
            response = await asyncio.wait_for(
                self._decomposer.llm.generate_request(request, route=LLMRouteName.PLANNER_EXPLORE), timeout=left
            )
        except TimeoutError:
            state.stop = ExploreStop.LIMIT
            return None
        except Exception as exc:  # noqa: BLE001 - the findings so far still count
            logger.warning("Exploring: the model call failed: {}", exc)
            state.stop = ExploreStop.UNUSABLE
            return None
        finally:
            state.worked_seconds += time.monotonic() - started
        return response.content or ""



__all__ = ["EXPLORE_PROMPT_ID", "ExploreFlow", "ExploreHost"]
