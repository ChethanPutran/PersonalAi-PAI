"""The planning strategy one request runs with, chosen when it starts and kept until it ends (PAI-ORCH-031)."""

from __future__ import annotations

from collections.abc import Mapping
from contextvars import ContextVar
from typing import Any

from pai.planning.strategies import (
    STRATEGY_OVERRIDE_KEY,
    AutoStrategy,
    PlanningStrategy,
    StagedStrategy,
    StrategyChoice,
    StrategyChosenBy,
    StrategyRegistry,
)
from pai.planning.strategies.hierarchical import HierarchicalStrategy
from pai.planning.strategies.single_shot import SingleShotStrategy

# The planning strategy this request started with (PAI-ORCH-031). A settings reload swaps `TaskOrchestrator.strategies`
# for new requests only: everything this request spawns (stages, replans) reads its own pinned choice from here.
REQUEST_STRATEGY: ContextVar[tuple[PlanningStrategy, StrategyChoice] | None] = ContextVar(
    "pai_request_strategy", default=None
)


def legacy_strategy(orchestrator: Any) -> PlanningStrategy:
    """The strategy the ``staged_planning`` / ``staged_max_stages`` attributes describe (an orchestrator without a
    registry: bare unit tests). ``orchestrator`` is untyped on purpose: those tests pass stand-ins."""
    if getattr(orchestrator, "staged_planning", False):
        return StagedStrategy(max_stages=getattr(orchestrator, "staged_max_stages", 2))
    return SingleShotStrategy()


async def choose_strategy(
    orchestrator: Any, user_id: str, context: Mapping[str, Any] | None
) -> tuple[PlanningStrategy, StrategyChoice]:
    """The planning strategy of one request, taken from the live registry now and kept for the whole request.

    The configured one, unless the context asks for another AND the caller may: dev tools on, a development
    environment and an admin account (the same gate as the Plugin Lab). Anyone else asking is ignored with a warning.
    A module function (not a method) because ``run`` is also called on stand-ins in unit tests."""
    registry: StrategyRegistry | None = getattr(orchestrator, "strategies", None)
    if registry is None:
        legacy = legacy_strategy(orchestrator)
        return legacy, StrategyChoice(strategy=legacy.name, chosen_by=StrategyChosenBy.CONFIG, reason="legacy flags")
    requested = (context or {}).get(STRATEGY_OVERRIDE_KEY)
    allowed = False
    if requested is not None and orchestrator.dev_tools_enabled() and orchestrator.is_admin_user is not None:
        allowed = await orchestrator.is_admin_user(user_id)
    return registry.choose(requested, override_allowed=allowed)


def settle_strategy(strategy: PlanningStrategy, goal: str, *, scripts: bool = False) -> PlanningStrategy:
    """What the request runs with, now that the goal to plan is known (an answer or "try again" stands for an earlier
    one): ``auto`` picks here and its pick is pinned for the rest of the request. Any other strategy is returned as is.
    ``scripts``: plans are written as scripts."""
    if not isinstance(strategy, AutoStrategy):
        return strategy
    picked = strategy.pick(goal, scripts=scripts)
    REQUEST_STRATEGY.set(picked)  # `run` resets it to what was there before the request
    return picked[0]


def own_steps(strategy: HierarchicalStrategy) -> tuple[PlanningStrategy, StrategyChoice]:
    """The pin of a run whose steps are given (a skill)."""
    return strategy, StrategyChoice(
        strategy=strategy.name, chosen_by=StrategyChosenBy.SKILL, reason="the steps of a skill"
    )
