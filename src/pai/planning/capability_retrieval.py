"""Which tools the planner is shown for one request: runs the choosers of a ``CapabilityRetrievalMode`` in order.

``rag`` (``capability_index.py``) narrows the list; ``keywords`` (``capability_select.py``) and ``llm``
(``llm_capability_select.py``) choose from what is left. The first one that is confident decides. When none is, the
narrowed list is shown, or everything if nothing narrowed it: a doubt never hides a tool.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pai.common.enums.planning import CapabilityRetrievalMode, CapabilityWordRanking
from pai.planning.capability_index import CapabilityIndex
from pai.planning.capability_select import Selection, restrict, select_capabilities
from pai.planning.llm_capability_select import FAILED_REASONS, LLMCapabilitySelector
from pai_trace.tracer import get_tracer


class Chooser(StrEnum):
    """Who chose (``by`` / ``retrieval_by`` in the trace)."""

    KEYWORDS = "keywords"
    LLM = "llm"
    RAG = "rag"


STEPS: dict[CapabilityRetrievalMode, tuple[Chooser, ...]] = {
    CapabilityRetrievalMode.KEYWORDS: (Chooser.KEYWORDS,),
    CapabilityRetrievalMode.LLM: (Chooser.LLM, Chooser.KEYWORDS),
    CapabilityRetrievalMode.HYBRID: (Chooser.KEYWORDS, Chooser.LLM),
    CapabilityRetrievalMode.RAG: (Chooser.RAG,),
    CapabilityRetrievalMode.RAG_KEYWORDS: (Chooser.RAG, Chooser.KEYWORDS),
    CapabilityRetrievalMode.RAG_LLM_KEYWORDS: (Chooser.RAG, Chooser.LLM, Chooser.KEYWORDS),
}


@dataclass(frozen=True)
class Choice:
    """The tools to show, who chose them, and what each chooser said (for the trace)."""

    selection: Selection
    by: Chooser
    notes: dict[str, Any] = field(default_factory=dict)


@dataclass
class CapabilityRetriever:
    """The configured way to choose. A chooser that is not available (no model, no index) is passed over."""

    mode: CapabilityRetrievalMode = CapabilityRetrievalMode.KEYWORDS
    ranking: CapabilityWordRanking = CapabilityWordRanking.WEIGHTED
    keyword_families: int = 4
    llm: LLMCapabilitySelector | None = None
    index: CapabilityIndex | None = None

    async def choose(
        self,
        goal: str,
        capabilities: Mapping[str, Mapping[str, Any]],
        *,
        history: str = "",
        sticky: Sequence[str] = (),
        depends_on_history: bool = False,
    ) -> Choice:
        """``depends_on_history``: the request is a short follow-up ("another one"), which the index cannot place."""
        pool: Mapping[str, Mapping[str, Any]] = capabilities
        narrowed: Selection | None = None
        notes: dict[str, Any] = {}
        selection = Selection(sorted(capabilities), False, "no_chooser")
        by = Chooser.KEYWORDS
        failed = ""
        for step in STEPS[self.mode]:
            if step is Chooser.RAG:
                if self.index is None or depends_on_history:
                    notes["rag_reason"] = "rag_follow_up" if depends_on_history else "rag_unavailable"
                    continue
                async with get_tracer().span("capability_selector.rag", offered=len(capabilities)):
                    selection, by = await self.index.narrow(goal, capabilities, sticky=sticky), step
                notes.update(rag_confident=selection.confident, rag_reason=selection.reason)
                if selection.confident:
                    narrowed, pool = selection, restrict(capabilities, selection)
                    notes["rag_kept"] = len(pool)
                continue
            if step is Chooser.LLM:
                if self.llm is None:
                    continue
                selection = await self.llm.select(goal, pool, history=history, sticky=sticky)
                if not selection.confident and selection.reason not in FAILED_REASONS:
                    by = step
                    break  # the model did answer: it needs (nearly) all of them
            else:
                async with get_tracer().span("capability_selector.keywords", offered=len(pool)):
                    selection = select_capabilities(
                        goal, pool, top_families=self.keyword_families, sticky=sticky, ranking=self.ranking
                    )
                notes.update(keywords_confident=selection.confident, keywords_reason=selection.reason)
            by = step
            if selection.confident:
                break
            failed = failed or selection.reason
        if failed and selection.confident:
            notes["fallback_from"] = failed
        if not selection.confident and narrowed is not None:
            selection, by = narrowed, Chooser.RAG
        return Choice(selection, by, notes)
