"""``staged``: plan what can be known now, run it, plan the rest from the real results (PAI-ORCH-031 section 4.2).

This is today's ``orchestration.staged_planning`` behaviour under a name. The stage logic itself stays in
``planning/staging.py`` (``should_continue``) and ``TaskOrchestrator._run_next_stage``; this class only answers the
strategy questions by delegating to them.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from pai.common.enums.planning import PlanningStrategyName
from pai.planning.models import Plan
from pai.planning.staging import should_continue
from pai.planning.strategies.base import FirstPlanner


class StagedStrategy:
    """First plan as usual, with ``plan.continue`` offered; further stages while the plan asks for them."""

    name: PlanningStrategyName = PlanningStrategyName.STAGED
    offers_continue: bool = True

    def __init__(self, max_stages: int) -> None:
        self.max_stages = max_stages  # orchestration.staged_planning_max_stages

    async def plan_first(self, planner: FirstPlanner, goal: str, context: dict[str, Any]) -> Plan:
        """One ``create_plan`` call (the planner offers ``plan.continue`` because the context says so)."""
        return await planner.create_plan(goal, context)

    def wants_next_stage(
        self, tasks: Iterable[Any], result: Mapping[str, Any], *, stage: int, max_stages: int | None = None
    ) -> bool:
        """The stage ended with ``plan.continue``, everything succeeded and the stage budget allows another."""
        return should_continue(tasks, result, stage=stage, max_stages=max_stages or self.max_stages)
