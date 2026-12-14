"""The live set of planning strategies and the choice of one per request (PAI-ORCH-031 sections 5 and 6).

A ``StrategyRegistry`` is immutable. A settings reload builds a new one and swaps the reference in one assignment
(``pai.config.reload``), so a request that already took its strategy keeps it and nothing is ever half applied.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from loguru import logger

from pai.common.enums.planning import (
    IMPLEMENTED_PLANNING_STRATEGIES,
    PlanningStrategyName,
    StrategyChosenBy,
)
from pai.config.models.orchestration import OrchestratorConfig
from pai.planning.strategies.base import PlanningStrategy, StrategyChoice
from pai.planning.strategies.hierarchical import HierarchicalLimits, HierarchicalStrategy
from pai.planning.strategies.single_shot import SingleShotStrategy
from pai.planning.strategies.staged import StagedStrategy

#: The context key of the per-request override. Honoured only by ``StrategyRegistry.choose`` when the caller was
#: allowed (dev tools on, development environment, admin user): see the orchestrator.
STRATEGY_OVERRIDE_KEY = "planning_strategy"

#: Value of ``StrategyChoice.reason`` for the common cases.
REASON_CONFIGURED = "configured"
REASON_ALIAS = "staged_planning alias"
REASON_OVERRIDE = "dev override"
REASON_OVERRIDE_REFUSED = "override refused (needs dev tools, development environment and an admin)"
REASON_OVERRIDE_INVALID = "override is not a strategy name"
REASON_NOT_IMPLEMENTED = "not implemented yet, using single_shot"


@dataclass(frozen=True)
class StrategyRegistry:
    """Every available strategy plus the configured default."""

    strategies: Mapping[PlanningStrategyName, PlanningStrategy]
    default: PlanningStrategyName
    default_reason: str = REASON_CONFIGURED

    def get(self, name: PlanningStrategyName) -> PlanningStrategy:
        """The strategy called ``name``; a name that is not implemented yet falls back to single_shot with a warning."""
        found = self.strategies.get(name)
        if found is not None:
            return found
        logger.warning("planning strategy '{}' is not implemented yet; using single_shot", name)
        return self.strategies[PlanningStrategyName.SINGLE_SHOT]

    def choose(
        self, requested: object | None = None, *, override_allowed: bool = False
    ) -> tuple[PlanningStrategy, StrategyChoice]:
        """The strategy for one request: the dev override when it is allowed and valid, else the configured default.

        An override that is refused or invalid never fails the request: the default is used and the reason says why.
        """
        if requested is not None:
            if not override_allowed:
                logger.warning("planning strategy override ignored: only an admin on a development server may set it")
                return self._configured(REASON_OVERRIDE_REFUSED)
            try:
                name = PlanningStrategyName(str(requested))
            except ValueError:
                logger.warning("planning strategy override ignored: '{}' is not a strategy name", str(requested)[:40])
                return self._configured(REASON_OVERRIDE_INVALID)
            if name not in self.strategies:
                strategy = self.get(name)  # logs the warning
                return strategy, StrategyChoice(
                    strategy=strategy.name, chosen_by=StrategyChosenBy.OVERRIDE, reason=REASON_NOT_IMPLEMENTED
                )
            return self.strategies[name], StrategyChoice(
                strategy=name, chosen_by=StrategyChosenBy.OVERRIDE, reason=REASON_OVERRIDE
            )
        return self._configured(self.default_reason)

    def _configured(self, reason: str) -> tuple[PlanningStrategy, StrategyChoice]:
        strategy = self.get(self.default)
        return strategy, StrategyChoice(strategy=strategy.name, chosen_by=StrategyChosenBy.CONFIG, reason=reason)


def build_registry(config: OrchestratorConfig) -> StrategyRegistry:
    """The registry for an orchestrator configuration (startup and every reload).

    ``staged_planning: true`` with ``planning_strategy: single_shot`` selects ``staged`` and logs a deprecation line.
    """
    strategies: dict[PlanningStrategyName, PlanningStrategy] = {
        PlanningStrategyName.SINGLE_SHOT: SingleShotStrategy(),
        PlanningStrategyName.STAGED: StagedStrategy(max_stages=config.staged_planning_max_stages),
        PlanningStrategyName.HIERARCHICAL: HierarchicalStrategy(
            HierarchicalLimits(
                max_steps=config.hierarchical_max_steps,
                max_tasks_per_step=config.hierarchical_max_tasks_per_step,
                max_total_tasks=config.hierarchical_max_total_tasks,
                max_planner_calls=config.hierarchical_max_planner_calls,
                revise=config.hierarchical_revise,
            )
        ),
    }
    default = config.effective_planning_strategy()
    reason = REASON_CONFIGURED
    if config.uses_staged_planning_alias():
        logger.warning(
            "orchestration.staged_planning is deprecated: set orchestration.planning_strategy: staged instead"
        )
        reason = REASON_ALIAS
    if default not in IMPLEMENTED_PLANNING_STRATEGIES:  # the config validator refuses it; a model_construct could not
        logger.warning("planning strategy '{}' is not implemented yet; using single_shot", default)
        default = PlanningStrategyName.SINGLE_SHOT
        reason = REASON_NOT_IMPLEMENTED
    return StrategyRegistry(strategies=strategies, default=default, default_reason=reason)
