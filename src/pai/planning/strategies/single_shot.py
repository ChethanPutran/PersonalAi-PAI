"""``single_shot``: one planner call writes the whole plan (today's default behaviour, PAI-ORCH-031 section 4.1)."""

from collections.abc import Iterable, Mapping
from typing import Any

from pai.common.enums.planning import PlanningStrategyName
from pai.planning.models import Plan
from pai.planning.strategies.base import FirstPlanner


class SingleShotStrategy:
    """Delegates to ``Planner.create_plan`` and never asks for a second stage (``plan.continue`` is not offered)."""

    name: PlanningStrategyName = PlanningStrategyName.SINGLE_SHOT
    offers_continue: bool = False
    max_stages: int = 1

    async def plan_first(self, planner: FirstPlanner, goal: str, context: dict[str, Any]) -> Plan:
        """One ``create_plan`` call."""
        return await planner.create_plan(goal, context)

    def wants_next_stage(
        self, tasks: Iterable[Any], result: Mapping[str, Any], *, stage: int, max_stages: int | None = None
    ) -> bool:
        """Never: the single plan is the whole plan."""
        return False
