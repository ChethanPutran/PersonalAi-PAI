"""The planning strategy contract (PAI-ORCH-031): how a goal becomes a plan, and whether a finished stage asks for more.

A strategy decides HOW a plan is produced, never WHAT is allowed to run. It cannot execute anything: the orchestrator
runs every stage through ``_execute_plan`` (authorization, confirmation, audit), so a strategy never bypasses a gate.
Phase 1 wraps today's two code paths (one call; one call plus ``plan.continue`` stages). The loop that runs a stage and
plans the next stays in the orchestrator and asks the strategy only the questions below.
"""

from collections.abc import Iterable, Mapping
from typing import Any, Protocol

from pydantic import BaseModel, Field

from pai.common.enums.planning import PlanningStrategyName, StrategyChosenBy
from pai.planning.models import Plan


class FirstPlanner(Protocol):
    """What a strategy needs from the planner for the first plan of a goal (``Planner.create_plan``)."""

    async def create_plan(self, goal: str, context: dict[str, Any] | None = None) -> Plan: ...


class StrategyChoice(BaseModel, frozen=True):
    """Which strategy planned a request and why; recorded on the ``orchestrator.strategy`` trace span."""

    strategy: PlanningStrategyName
    chosen_by: StrategyChosenBy
    reason: str = Field(default="", max_length=200)


class PlanningStrategy(Protocol):
    """One way to plan a goal. Implementations are small, stateless apart from their limits, and safe to share."""

    name: PlanningStrategyName
    #: May the planner end a plan with ``plan.continue`` (the capability is offered only then)?
    offers_continue: bool
    #: Planning stages allowed per request (1 = one plan, nothing planned afterwards).
    max_stages: int

    async def plan_first(self, planner: FirstPlanner, goal: str, context: dict[str, Any]) -> Plan:
        """The first plan of the goal."""
        ...

    def wants_next_stage(
        self, tasks: Iterable[Any], result: Mapping[str, Any], *, stage: int, max_stages: int | None = None
    ) -> bool:
        """After ``stage`` ran: plan another one from its results? ``max_stages`` defaults to the strategy's own."""
        ...
