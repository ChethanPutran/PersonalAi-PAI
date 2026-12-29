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


class CapabilityRetrievalMode(StrEnum):
    """Who chooses the tools the planner is shown (``orchestration.capability_retrieval_mode``).

    The names say the order. ``rag`` narrows the list by meaning, the others choose from what it left; ``keywords`` is
    word matching (``CapabilityWordRanking``), ``llm`` a small model. When one cannot tell, the next one is asked."""

    KEYWORDS = "keywords"
    LLM = "llm"  # keywords choose when the model does not
    HYBRID = "hybrid"  # keywords first; the model only when they cannot tell
    RAG = "rag"
    RAG_KEYWORDS = "rag_keywords"
    RAG_LLM_KEYWORDS = "rag_llm_keywords"


class CapabilityWordRanking(StrEnum):
    """How word matching scores a tool, in every mode that uses keywords."""

    WEIGHTED = "weighted"  # rare words count more, words of the tool's own name most
    BM25 = "bm25"  # the usual text-search ranking
