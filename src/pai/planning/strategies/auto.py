"""``auto``: pick the strategy that fits one goal, from its words, without a model call (PAI-ORCH-031 section 4.4).

The rule follows the live comparison (section 11): ``staged`` is the strategy that gets goals right whose later step
depends on what an earlier one FINDS ("the newest PDF ... its hash"), at almost the cost of one planner call; on every
other kind of goal ``single_shot`` does as well. ``hierarchical`` is never picked: it needs 2 to 4 times the planner
calls and was not better on any class of goal. It stays selectable by name.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Any

from pai.common.enums.planning import PlanningStrategyName, StrategyChosenBy
from pai.planning.models import Plan
from pai.planning.strategies.base import FirstPlanner, PlanningStrategy, StrategyChoice
from pai.planning.strategies.staged import StagedStrategy


class AutoReason(StrEnum):
    """Why ``auto`` picked a strategy (trace attribute ``reason``; fixed text, never words of the goal)."""

    PICKS_FROM_RESULTS = "a later step depends on what an earlier one finds"
    SCRIPT_MAY_LOOK = "a script decides itself whether it has to look first"
    KNOWN_UP_FRONT = "every step can be planned up front"


# A choice only the results can settle. Picking `staged` needlessly costs next to nothing (the planner ends with
# `plan.continue` only when it needs to), missing one loses the plan, so doubtful wording counts.
_PICKS_FROM_RESULTS = re.compile(
    # the newest / biggest / nearest ... one
    r"\b(?:newest|latest|oldest|most recent|biggest|largest|smallest|longest|shortest|nearest|closest|cheapest|fastest"
    r"|slowest|busiest|highest|lowest|best|worst|heaviest)\b"
    r"|\b(?:using|uses|with|has|have|takes|taking)\s+the\s+(?:most|least|fewest)\b"
    # find X ... and do something with it / the one that ...
    r"|\b(?:find|look\s+up|locate|identify|figure\s+out|check\s+which|see\s+which)\b.{3,160}?"
    r"(?:\band\b|\bthen\b|[,;.])"
    r"|\bwhich(?:ever)?\s+(?:\w+\s+){0,3}?(?:is|are|has|have|was|were|failed|exited|crashed)\b"
    r"|\bthe\s+ones?\s+(?:that|which|with|using)\b"
    r"|\bthat\s+(?:has|have|is|are)\s+(?:exited|failed|crashed|stopped|down|full|running)\b"
    # a result names the next target, or decides whether there is a next step
    r"|\b(?:it|which|that)\s+(?:names?|mentions?|lists?|points?\s+to|refers?\s+to|says?|contains?)\b"
    r"|\b(?:names|mentions|lists)\s+(?:a|an|the|another|some)\b"
    r"|\b(?:found|listed|named|mentioned|written|given)\s+(?:by|in|on|at)\b"
    r"|\b(?:exited|failed|crashed|stopped)\s+(?:\w+\s+)?(?:containers?|services?|jobs?|builds?|tasks?|process(?:es)?)\b"
    r"|\b(?:depending|based)\s+on\b"
    r"|\bif\s+(?:it|any|one|there|they|that)\b",
    re.IGNORECASE | re.DOTALL,
)


def picks_from_results(goal: str) -> bool:
    """Whether a step of ``goal`` can only be written once an earlier step has run (judged by its words, English)."""
    return bool(_PICKS_FROM_RESULTS.search(goal or ""))


class AutoStrategy:
    """Chooses per goal (``pick``). It plans nothing itself: the orchestrator runs the request with what it picked."""

    name: PlanningStrategyName = PlanningStrategyName.AUTO

    def __init__(self, single_shot: PlanningStrategy, staged: StagedStrategy) -> None:
        self.single_shot = single_shot
        self.staged = staged
        # Asked only outside a request (resuming a stored plan), where there is no goal to judge: a plan that ends with
        # `plan.continue` was made by `staged`, and no other plan is affected by its answers.
        self.offers_continue = staged.offers_continue
        self.max_stages = staged.max_stages

    def pick(self, goal: str, *, scripts: bool = False) -> tuple[PlanningStrategy, StrategyChoice]:
        """The strategy for ``goal`` and why. ``scripts``: plans are written as scripts. Those may always look first
        (``more(...)``): it costs a few lines of the prompt, and the words of a goal often do not show the need."""
        strategy: PlanningStrategy = self.staged
        if picks_from_results(goal):
            reason = AutoReason.PICKS_FROM_RESULTS
        elif scripts:
            reason = AutoReason.SCRIPT_MAY_LOOK
        else:
            strategy, reason = self.single_shot, AutoReason.KNOWN_UP_FRONT
        return strategy, StrategyChoice(strategy=strategy.name, chosen_by=StrategyChosenBy.AUTO, reason=reason.value)

    async def plan_first(self, planner: FirstPlanner, goal: str, context: dict[str, Any]) -> Plan:
        """The first plan, made by the strategy that fits ``goal``."""
        return await self.pick(goal)[0].plan_first(planner, goal, context)

    def wants_next_stage(
        self, tasks: Iterable[Any], result: Mapping[str, Any], *, stage: int, max_stages: int | None = None
    ) -> bool:
        """As ``staged``: only a plan ending with ``plan.continue`` asks for more."""
        return self.staged.wants_next_stage(tasks, result, stage=stage, max_stages=max_stages)
