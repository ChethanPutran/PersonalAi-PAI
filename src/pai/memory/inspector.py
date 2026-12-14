"""Read-only views of every memory layer for ONE user (dev tools: the admin "Memory" tab).

Nothing here writes, deletes or recalls through the guard; it reads each store through the methods the stores already
have, so what an admin sees is what is stored. Quarantined rows stay hidden exactly as the stores hide them; the
guard's quarantine log is shown separately. Text is cut to ``MAX_TEXT_CHARS`` for the page.
"""

from __future__ import annotations

import json
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from loguru import logger
from pydantic import BaseModel, Field

from pai.memory.models import MemoryRecord

if TYPE_CHECKING:
    from pai.memory.manager import MemoryManager

MAX_TEXT_CHARS = 4000
MAX_ITEMS = 500
DEFAULT_ITEMS = 100


class InspectLayer(StrEnum):
    """The layers the tab can list (the string is the URL segment)."""

    SHORT_TERM = "short_term"
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    LONG_TERM = "long_term"
    PROCEDURAL = "procedural"
    KNOWLEDGE_GRAPH = "knowledge_graph"


class MemoryItemView(BaseModel):
    """One stored row of the short-term, episodic, semantic or long-term layer."""

    id: str | None = None
    key: str | None = None  # long-term preference name
    text: str
    created_at: str | None = None  # ISO 8601
    updated_at: str | None = None
    session_id: str | None = None
    importance: float | None = None
    distance: float | None = None
    # Stored metadata is free-form by design (provenance, outcomes, flags); shown as JSON, never interpreted.
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProcedureView(BaseModel):
    goal_pattern: str
    steps: list[str]
    successes: int
    failures: int
    success_rate: float
    pitfalls: list[str] = Field(default_factory=list)


class GraphEdgeView(BaseModel):
    relation: str
    labels: list[str] = Field(default_factory=list)
    entity_id: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)


class LayerView(BaseModel):
    """A layer's rows for one user, or the reason it cannot be shown."""

    layer: InspectLayer
    available: bool = True
    note: str | None = None  # why it is empty or unavailable
    total: int | None = None  # rows the store holds for this user, when it can say
    items: list[MemoryItemView] = Field(default_factory=list)
    procedures: list[ProcedureView] = Field(default_factory=list)
    edges: list[GraphEdgeView] = Field(default_factory=list)


class QuarantineView(BaseModel):
    """A write the guard refused (the raw payload is never kept, only a short sanitized preview)."""

    at: str
    layer: str
    source: str
    tags: list[str]
    risk: float
    preview: str


class MemoryOverview(BaseModel):
    user_id: str
    layers: list[LayerView]  # items left empty: only totals and availability
    quarantined_recent: int = 0
    recall_log_size: int = 0


def _cut(text: str) -> str:
    return (
        text
        if len(text) <= MAX_TEXT_CHARS
        else text[:MAX_TEXT_CHARS] + f"… [{len(text) - MAX_TEXT_CHARS} more characters]"
    )


def _text_of(content: Any) -> str:
    """Stored content is a string or a JSON-able structure: show it as text."""
    if isinstance(content, str):
        return content
    try:
        return json.dumps(content, ensure_ascii=False, default=str, indent=2)
    except (TypeError, ValueError):
        return str(content)


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    return None if value in (None, "") else str(value)


def _bounded_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """Metadata with every long string cut, so one stored blob cannot make the page enormous."""

    def walk(value: Any, depth: int = 0) -> Any:
        if isinstance(value, str):
            return _cut(value)
        if depth >= 4:  # noqa: PLR2004 - deep structures are summarized, not expanded
            return "…"
        if isinstance(value, dict):
            return {str(k): walk(v, depth + 1) for k, v in list(value.items())[:50]}
        if isinstance(value, (list, tuple)):
            return [walk(v, depth + 1) for v in list(value)[:50]]
        return value

    return {str(k): walk(v) for k, v in meta.items()}


def _record_view(rec: MemoryRecord) -> MemoryItemView:
    return MemoryItemView(
        id=rec.id,
        key=rec.key,
        text=_cut(_text_of(rec.content)),
        created_at=_iso(rec.created_at),
        updated_at=_iso(rec.updated_at),
        session_id=rec.session_id,
        importance=rec.importance,
        metadata=_bounded_meta(rec.metadata or {}),
    )


def _clamp(limit: int) -> int:
    return max(1, min(MAX_ITEMS, limit))


async def _short_term(mm: MemoryManager, user_id: str, limit: int, session_id: str | None) -> LayerView:
    recs = await mm.short_term.get_recent(limit=limit, user_id=user_id, session_id=session_id)
    return LayerView(layer=InspectLayer.SHORT_TERM, total=len(recs), items=[_record_view(r) for r in recs])


async def _episodic(mm: MemoryManager, user_id: str, limit: int) -> LayerView:
    recs = await mm.episodic.get_recent(limit=limit, user_id=user_id)
    return LayerView(
        layer=InspectLayer.EPISODIC,
        total=await mm.episodic.count(user_id),
        items=[_record_view(r) for r in recs],
    )


async def _long_term(mm: MemoryManager, user_id: str, limit: int) -> LayerView:
    recs = await mm.long_term.retrieve({"user_id": user_id, "key_prefix": "", "limit": limit})
    return LayerView(
        layer=InspectLayer.LONG_TERM,
        total=await mm.long_term.count_preferences(user_id),
        items=[_record_view(r) for r in recs],
    )


async def _semantic(mm: MemoryManager, user_id: str, limit: int, query: str | None) -> LayerView:
    store = mm.vector_store
    if store is None:
        return LayerView(
            layer=InspectLayer.SEMANTIC, available=False, note="The vector store is disabled in the config."
        )
    where = {"user_id": {"$eq": user_id}}
    total = await store.count(where=where)
    if query:  # a real similarity search, to see what a question would pull
        docs = await store.search(query, limit=limit, where=where)
    else:
        docs = await store.get_by_metadata(where, limit=limit)
    items = [
        MemoryItemView(
            id=d.get("id"),
            text=_cut(_text_of(d.get("text"))),
            distance=d.get("distance"),
            session_id=(d.get("metadata") or {}).get("session_id"),
            metadata=_bounded_meta(d.get("metadata") or {}),
        )
        for d in docs
    ]
    return LayerView(layer=InspectLayer.SEMANTIC, total=total, items=items)


async def _procedural(mm: MemoryManager, user_id: str) -> LayerView:
    workflows = mm.procedural.data.users.get(user_id, {})
    procs = [
        ProcedureView(
            goal_pattern=_cut(wf.goal_pattern),
            steps=[s.capability for s in wf.steps],
            successes=wf.successes,
            failures=wf.failures,
            success_rate=round(wf.success_rate, 3),
            pitfalls=[p.value for p in wf.pitfalls],
        )
        for wf in workflows.values()
    ]
    procs.sort(key=lambda p: p.successes + p.failures, reverse=True)
    return LayerView(layer=InspectLayer.PROCEDURAL, total=len(procs), procedures=procs)


async def _graph(mm: MemoryManager, user_id: str, limit: int) -> LayerView:
    kg = mm.knowledge_graph
    if kg is None:
        return LayerView(
            layer=InspectLayer.KNOWLEDGE_GRAPH, available=False, note="The knowledge graph is disabled in the config."
        )
    if not getattr(kg, "_available", False):
        return LayerView(
            layer=InspectLayer.KNOWLEDGE_GRAPH, available=False, note="The graph database (Neo4j) is not reachable."
        )
    rows = await kg.get_user_graph(user_id, limit=limit)
    edges = [
        GraphEdgeView(
            relation=str(r.get("relation")),
            labels=[str(x) for x in (r.get("labels") or [])],
            entity_id=r.get("entity_id"),
            properties=_bounded_meta(r.get("properties") or {}),
        )
        for r in rows
    ]
    return LayerView(layer=InspectLayer.KNOWLEDGE_GRAPH, total=len(edges), edges=edges)


async def read_layer(
    mm: MemoryManager,
    layer: InspectLayer,
    user_id: str,
    *,
    limit: int = DEFAULT_ITEMS,
    query: str | None = None,
    session_id: str | None = None,
) -> LayerView:
    """Rows of one layer for one user. A store that fails reports the error in ``note`` instead of failing the page."""
    limit = _clamp(limit)
    try:
        if layer is InspectLayer.SHORT_TERM:
            return await _short_term(mm, user_id, limit, session_id)
        if layer is InspectLayer.EPISODIC:
            return await _episodic(mm, user_id, limit)
        if layer is InspectLayer.LONG_TERM:
            return await _long_term(mm, user_id, limit)
        if layer is InspectLayer.SEMANTIC:
            return await _semantic(mm, user_id, limit, query)
        if layer is InspectLayer.PROCEDURAL:
            return await _procedural(mm, user_id)
        return await _graph(mm, user_id, limit)
    except Exception as exc:  # noqa: BLE001 - boundary: a broken store must not blank the whole tab
        logger.warning("memory inspector: {} read failed: {}", layer.value, exc)
        return LayerView(layer=layer, available=False, note=f"{type(exc).__name__}: {exc}")


async def overview(mm: MemoryManager, user_id: str) -> MemoryOverview:
    """Totals and availability per layer (no rows), for the tab's summary cards."""
    layers: list[LayerView] = []
    for layer in InspectLayer:
        view = await read_layer(mm, layer, user_id, limit=1)
        layers.append(view.model_copy(update={"items": [], "edges": [], "procedures": []}))
    return MemoryOverview(
        user_id=user_id,
        layers=layers,
        quarantined_recent=len(mm.recent_quarantines(user_id)),
        recall_log_size=len(mm.recall_log.list(user_id=user_id, limit=10_000)),
    )


def quarantine_views(mm: MemoryManager, user_id: str) -> list[QuarantineView]:
    """What the write guard refused for this user (kept in memory by the manager, newest first)."""
    return [
        QuarantineView(
            at=q.at.isoformat(), layer=q.layer.value, source=q.source.value, tags=q.tags, risk=q.risk, preview=q.preview
        )
        for q in reversed(mm.recent_quarantines(user_id))
    ]
