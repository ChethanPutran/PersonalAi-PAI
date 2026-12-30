"""Which tools the planner is shown for one request: runs the choosers of a ``CapabilityRetrievalMode`` in order.

``rag`` (``capability_index.py``) narrows the list; ``keywords`` (``capability_select.py``) and ``llm``
(``llm_capability_select.py``) choose from what is left. ``tools`` (``tool_pick.py``) uses words and meaning together and
picks single tools. The first one that is confident decides. When none is, the
narrowed list is shown, or everything if nothing narrowed it: a doubt never hides a tool.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pai.common.enums.planning import CapabilityRetrievalMode, CapabilityWordRanking
from pai.planning.capability_index import CapabilityIndex, parts_of
from pai.planning.capability_select import Selection, restrict, select_capabilities
from pai.planning.llm_capability_select import FAILED_REASONS, LLMCapabilitySelector
from pai.planning.tool_pick import MAX_PARTS, pick_tools, without_paths
from pai_trace.tracer import get_tracer


class Chooser(StrEnum):
    """Who chose (``by`` / ``retrieval_by`` in the trace)."""

    KEYWORDS = "keywords"
    LLM = "llm"
    RAG = "rag"
    TOOLS = "tools"


STEPS: dict[CapabilityRetrievalMode, tuple[Chooser, ...]] = {
    CapabilityRetrievalMode.KEYWORDS: (Chooser.KEYWORDS,),
    CapabilityRetrievalMode.LLM: (Chooser.LLM, Chooser.KEYWORDS),
    CapabilityRetrievalMode.HYBRID: (Chooser.KEYWORDS, Chooser.LLM),
    CapabilityRetrievalMode.RAG: (Chooser.RAG,),
    CapabilityRetrievalMode.RAG_KEYWORDS: (Chooser.RAG, Chooser.KEYWORDS),
    CapabilityRetrievalMode.RAG_LLM_KEYWORDS: (Chooser.RAG, Chooser.LLM, Chooser.KEYWORDS),
    CapabilityRetrievalMode.TOOLS: (Chooser.TOOLS,),
}


@dataclass(frozen=True)
class FilterStep:
    """What one chooser did with the tools it was given."""

    by: Chooser
    selection: Selection
    offered: tuple[str, ...]
    ms: float

    def trace(self) -> dict[str, Any]:
        """For the trace. A chooser that could not tell filtered nothing: its list is not repeated."""
        out: dict[str, Any] = {
            "by": self.by,
            "reason": self.selection.reason,
            "confident": self.selection.confident,
            "offered": len(self.offered),
            "ms": round(self.ms, 1),
        }
        if self.selection.confident:
            kept = set(self.selection.ids)
            out["kept"] = sorted(kept)
            out["left_out"] = sorted(set(self.offered) - kept)
        return out


@dataclass(frozen=True)
class Choice:
    """The tools to show, who chose them, and what each chooser said (for the trace)."""

    selection: Selection
    by: Chooser
    notes: dict[str, Any] = field(default_factory=dict)
    steps: tuple[FilterStep, ...] = ()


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
        steps: list[FilterStep] = []
        for step in STEPS[self.mode]:
            started, offered = time.perf_counter(), tuple(pool)
            if step is Chooser.RAG:
                if self.index is None or depends_on_history:
                    notes["rag_reason"] = "rag_follow_up" if depends_on_history else "rag_unavailable"
                    continue
                async with get_tracer().span("capability_selector.rag", offered=len(capabilities)):
                    selection, by = await self.index.narrow(goal, capabilities, sticky=sticky), step
                steps.append(FilterStep(step, selection, offered, (time.perf_counter() - started) * 1000))
                notes.update(rag_confident=selection.confident, rag_reason=selection.reason)
                if selection.confident:
                    narrowed, pool = selection, restrict(capabilities, selection)
                    notes["rag_kept"] = len(pool)
                continue
            if step is Chooser.TOOLS:
                selection, by = await self._pick(goal, capabilities, sticky, depends_on_history, notes), step
                steps.append(FilterStep(step, selection, offered, (time.perf_counter() - started) * 1000))
                break
            if step is Chooser.LLM:
                if self.llm is None:
                    continue
                selection = await self.llm.select(goal, pool, history=history, sticky=sticky)
                steps.append(FilterStep(step, selection, offered, (time.perf_counter() - started) * 1000))
                if not selection.confident and selection.reason not in FAILED_REASONS:
                    by = step
                    break  # the model did answer: it needs (nearly) all of them
            else:
                async with get_tracer().span("capability_selector.keywords", offered=len(pool)):
                    selection = select_capabilities(
                        goal, pool, top_families=self.keyword_families, sticky=sticky, ranking=self.ranking
                    )
                steps.append(FilterStep(step, selection, offered, (time.perf_counter() - started) * 1000))
                notes.update(keywords_confident=selection.confident, keywords_reason=selection.reason)
            by = step
            if selection.confident:
                break
            failed = failed or selection.reason
        if failed and selection.confident:
            notes["fallback_from"] = failed
        if not selection.confident and narrowed is not None:
            selection, by = narrowed, Chooser.RAG
        return Choice(selection, by, notes, tuple(steps))

    async def _pick(
        self,
        goal: str,
        capabilities: Mapping[str, Mapping[str, Any]],
        sticky: Sequence[str],
        depends_on_history: bool,
        notes: dict[str, Any],
    ) -> Selection:
        """Single tools by words and meaning; by words alone while the index is not ready."""
        if depends_on_history and not sticky:  # "and another one" means what the history says, not what it spells
            return Selection(sorted(capabilities), False, "short_followup")
        parts = parts_of(without_paths(goal), MAX_PARTS)
        async with get_tracer().span("capability_selector.pick", offered=len(capabilities), parts=len(parts)):
            similarities = None
            notes["rag_reason"] = "rag_unavailable"
            if self.index is not None:
                similarities, notes["rag_reason"] = await self.index.tool_similarities(parts, capabilities)
            return pick_tools(parts, capabilities, similarities=similarities, sticky=sticky)
