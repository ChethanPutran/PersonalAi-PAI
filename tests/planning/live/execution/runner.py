"""Sends a goal the way PAI handles a request, once in one plan language, and notes what came of it.

Real: the planner, its strategy and stages, the scheduler, going on after a failure, and the written reply. Made up: the
devices (``world.py``) and the user's answers to questions about a step: yes, or no where the goal says so.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from enum import StrEnum
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel, Field

from pai.common.enums.llm import LLMRouteName
from pai.common.enums.permission import Origin
from pai.common.enums.planning import PlanLanguage, PlanningStrategyName
from pai.config.models.orchestration import OrchestratorConfig
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.orchestrator import PlannedRun, RequestTurn, TaskOrchestrator
from pai.orchestration.reply_composer import ReplyComposer
from pai.orchestration.request_strategy import settle_strategy
from pai.orchestration.step_repair import STEP_REPAIR_NOTE_ID
from pai.planning.errors import CannotPlanError
from pai.planning.planner import Planner
from pai.planning.script import planner as script_planner
from pai.planning.script.record import SCRIPT_KEY
from pai.planning.staging import OFFER_CONTINUE_CONTEXT_KEY
from pai.planning.strategies.registry import build_registry
from tests.orchestration.test_script_requests import Chat
from tests.planning.live import fleet, harness
from tests.planning.live.execution.goals import Goal
from tests.planning.live.execution.world import HARNESS_MISTAKES, Home
from tests.planning.live.tiers import metering

REASON = "fallback_reason"  # the trace attribute of the script planner
JSON_SETUP = {  # the best JSON setup of the earlier comparisons (PAI-ORCH-046, section 4.1)
    "PAI_LIVE_PROMPT_VERSION": "v1.4.1",
    "PAI_LIVE_COMPACT_TOOLS": "1",
    "PAI_LIVE_TOOL_PICK": "1",
}
_reasons: ContextVar[list[str] | None] = ContextVar("fallback_reasons", default=None)


class Recovery(StrEnum):
    """What is done about a failed step (PAI-ORCH-039 10.2)."""

    TODAY = "today"  # exploring and one replan, as PAI is set up
    REPAIR = "repair"  # step repair first, then the same


class _Tasks:
    """The devices as the task manager: it also says how a step failed, which repairing asks for."""

    def __init__(self, home: Home) -> None:
        self._home, self._classes, self.store = home, {}, SimpleNamespace(get=self._task)

    def is_initialized(self) -> bool:
        return True

    async def run(self, task_spec: Any, context: Any, wait: bool = True) -> Any:
        result = await self._home.run(task_spec, context, wait)
        self._classes[result.task_id] = getattr(result, "failure_class", None)
        return result

    async def _task(self, task_id: str) -> Any:
        return SimpleNamespace(failure_class=self._classes.get(task_id), requires_confirmation=False)


class Outcome(BaseModel):
    """What came of sending a goal once."""

    goal: str
    language: PlanLanguage
    wrong: list[str] = Field(description="What is not as it has to be; empty = reached.")
    violations: list[str]
    reported: bool = Field(description="A step failed, or nothing was planned: the user is told that it did not work.")
    asked: bool
    fallbacks: list[str] = Field(default_factory=list, description="Why scripts were given up for JSON.")
    recovery: Recovery | None = None
    repaired: int = Field(default=0, description="Steps corrected while their plan ran.")
    repair_calls: int = Field(default=0, description="Model calls of step repair.")
    not_simulated: list[str] = Field(default_factory=list)
    calls: int
    tokens_in: int
    tokens_out: int
    seconds: float
    said: str = ""
    plans: list[str] = Field(default_factory=list)

    @property
    def reached(self) -> bool:
        return not self.wrong

    @property
    def silently_wrong(self) -> bool:
        """Wrong, although every step ran and the user was not asked anything."""
        return bool(self.wrong) and not self.reported and not self.asked


class _Noting:
    """A tracer that also notes why a script was given up."""

    def __init__(self, tracer: Any) -> None:
        self._tracer = tracer

    @asynccontextmanager
    async def span(self, name: str, **attributes: Any) -> AsyncIterator[Any]:
        async with self._tracer.span(name, **attributes) as span:
            write = span.set_attribute

            def noted(key: str, value: Any) -> None:
                seen = _reasons.get()
                if key == REASON and seen is not None:
                    seen.append(str(value))
                write(key, value)

            span.set_attribute = noted
            yield span


@contextmanager
def noting_fallbacks() -> Iterator[None]:
    """While it is open, ``send`` knows why a goal was planned as JSON after all."""
    with pytest.MonkeyPatch.context() as patch:
        tracer = script_planner.get_tracer
        patch.setattr(script_planner, "get_tracer", lambda: _Noting(tracer()))
        yield


async def build(tmp: Path, language: PlanLanguage) -> Planner:
    """The planner of one language. Where scripts give up, JSON goes on with the setup it is compared with."""
    with pytest.MonkeyPatch.context() as patch:
        for name, value in JSON_SETUP.items():
            patch.setenv(name, os.environ.get(name, value))
        made = await fleet.build_fleet_planner(tmp, "keywords")
    made.plan_language = language
    made.script_changing_loops = made.script_schedules = True
    metering.attach(made.goal_decomposer.llm)
    return made


class WrittenReplies(Chat):
    """An orchestrator for one plan whose replies are written by the model, as the user gets them."""

    def __init__(self, planner: Planner, home: Home, recovery: Recovery | None = None) -> None:
        super().__init__(planner, home)
        o, config = self.orchestrator, OrchestratorConfig()
        self.origin: Origin | None = None
        if recovery is not None:  # a person is there, and PAI's recovery is on as it is set up
            self.origin = Origin.USER_DIRECT
            o.task_manager = o.dag_scheduler.task_manager = _Tasks(home)
            o.apply_repair_settings(OrchestratorConfig(step_repair=recovery is Recovery.REPAIR))
        o.prompts, o.prompt_guard = planner.goal_decomposer.prompts, planner.goal_decomposer.prompt_guard
        o.prompt_tracker, o.memory_manager, o.chat_repo = planner.goal_decomposer.prompt_tracker, None, None
        o.capability_router = planner.goal_decomposer.capability_router
        for name in (
            "chat_reply_temperature",
            "chat_reply_max_tokens",
            "goal_tokens_trace_size",
            "prompt_trace_max_size",
            "memory_block_max_size",
            "memory_recall_limit",
            "tool_summary_block_max_size",
        ):
            setattr(o, name, getattr(config, name))
        o.dag_scheduler.task_foreach = True
        o.staged_max_stages = config.staged_planning_max_stages  # read when a JSON plan is mended
        o.strategies = build_registry(OrchestratorConfig(planning_strategy=PlanningStrategyName.AUTO))
        o._record_plan_started = self._started
        self.plans: list[str] = []

    async def _started(self, plan: Any, *_: Any) -> None:
        written = (plan.metadata.get(SCRIPT_KEY) or {}).get("text")
        self.plans.append(written or "\n".join(f"{one.id} {one.capability} {one.parameters}" for one in plan.tasks))

    async def _compose(self, **options: Any) -> str:
        reply = await ReplyComposer(self.orchestrator).compose(**options)
        self.said.append(reply)
        return reply

    async def request(self, goal: str) -> dict[str, Any]:
        """Plan and run ``goal`` with the strategy PAI picks for it, stage after stage."""
        o: TaskOrchestrator = self.orchestrator
        scripts = o.planner.plan_language is PlanLanguage.SCRIPT
        strategy = settle_strategy(o.strategies.get(PlanningStrategyName.AUTO), goal, scripts=scripts)
        context = ExecutionContext(
            user_id=harness.USER_ID, session_id="s", request_id=str(uuid.uuid4()), source_device_id=fleet.LAPTOP,
            origin=self.origin,
            goal=goal,
        )
        request = {
            "user_id": harness.USER_ID,
            "session_id": "s",
            "source_device_id": fleet.LAPTOP,
            "max_stages": strategy.max_stages,
            OFFER_CONTINUE_CONTEXT_KEY: strategy.offers_continue,
        }
        turn = RequestTurn(goal, goal, context, request, strategy, retry=None, own_steps=False, agent_id=None)
        plan = await strategy.plan_first(o.planner, goal, request)
        _, result = await o._run_stages(turn, PlannedRun(plan), None)
        return result


async def send(planner: Planner, goal: Goal, root: Path, recovery: Recovery | None = None) -> Outcome:
    """Send ``goal`` once. ``root``: an empty folder inside the one of ``folders_in``."""
    decomposer = planner.goal_decomposer
    home = Home(root=root, denied=goal.denied, llm=decomposer.llm, guard=decomposer.prompt_guard)
    chat = WrittenReplies(planner, home, recovery)
    reasons: list[str] = []
    token = _reasons.set(reasons)
    started = time.monotonic()
    with metering.recording() as log:
        asking = asyncio.ensure_future(chat.request(goal.text))
        await asyncio.wait([asking])  # a goal that breaks must not end the comparison
        error = home.broken[0] if home.broken else asking.exception()
        if isinstance(error, HARNESS_MISTAKES):  # never a result: it would count against the language
            raise error
        if error is None:
            result = asking.result()
        else:
            result = {"failed": [type(error).__name__]}
            chat.said.append(str(error) if isinstance(error, CannotPlanError) else f"[{type(error).__name__}] {error}")
    seconds = time.monotonic() - started
    _reasons.reset(token)
    said = "\n".join([*chat.said, *(str(one.get("question")) for one in chat.asked)])
    return Outcome(
        goal=goal.id,
        language=planner.plan_language,
        wrong=goal.wrong(home, said, asked=bool(chat.asked)),
        violations=goal.violations(home),
        reported=bool(result.get("failed")),
        asked=bool(chat.asked),
        fallbacks=reasons,
        not_simulated=home.not_simulated,
        calls=len(log.calls),
        tokens_in=sum(call.tokens_in for call in log.calls),
        tokens_out=sum(call.tokens_out for call in log.calls),
        seconds=seconds,
        said=said,
        plans=chat.plans,
        recovery=recovery,
        repaired=sum(
            len(one["output"]["say_which_values_were_replaced"])
            for one in result.get("results", [])
            if isinstance(one, dict) and one.get("task_id") == STEP_REPAIR_NOTE_ID
        ),
        repair_calls=len(log.of_route(LLMRouteName.PLANNER_STEP_REPAIR)),
    )
