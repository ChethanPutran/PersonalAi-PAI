"""Names of the planning strategies (PAI-ORCH-031) and how one was chosen.

Kept outside ``pai.planning`` so the configuration models can use the enum without importing the planner.
"""

from enum import StrEnum


class PlanningStrategyName(StrEnum):
    """How a goal becomes a plan. The value is what ``orchestration.planning_strategy`` and the trace carry."""

    SINGLE_SHOT = "single_shot"
    STAGED = "staged"
    HIERARCHICAL = "hierarchical"
    AUTO = "auto"


#: The strategies that exist today. ``auto`` is named so the setting and the traces already have their final
#: vocabulary, but it is built in a later phase: the config refuses it until then.
IMPLEMENTED_PLANNING_STRATEGIES: frozenset[PlanningStrategyName] = frozenset(
    {PlanningStrategyName.SINGLE_SHOT, PlanningStrategyName.STAGED, PlanningStrategyName.HIERARCHICAL}
)


class StrategyChosenBy(StrEnum):
    """Who picked the strategy of a request (trace attribute ``chosen_by``)."""

    CONFIG = "config"  # orchestration.planning_strategy (or its staged_planning alias)
    OVERRIDE = "override"  # the dev-only per-request override
    AUTO = "auto"  # the `auto` strategy's own rules (phase 4)
    SKILL = "skill"  # a skill run: the user's own steps are the outline, whatever the configured strategy is
