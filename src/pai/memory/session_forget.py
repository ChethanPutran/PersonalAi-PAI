"""Take back everything one chat session left in memory (PAI-MEM-012), when the user deletes that chat.

What a session wrote whole (short-term records, episodes, their index entries) is deleted. What it only contributed to
(a fact, a graph node or edge, a procedure) loses that contribution: with no other source left it is deleted, otherwise
it goes back to what the newest remaining session said.

Memories stored before sessions were recorded name no session. They are matched through the session's own episodes: the
fact's evidence, or the entity's name, is in a message of the session and it was written right after that message.

Every step can be repeated, and one that fails is reported as ``-1`` while the others still run: the caller
(``pai.chat_deletion``) tries again. Episodes go last, because the matching reads them.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from loguru import logger

from pai.memory.extraction import ExtractedFact, FactKind
from pai.memory.models import MemoryRecord
from pai.memory.safety import MemorySource, Provenance
from pai.memory.sources import (
    PURGE_ERRORS,
    SOURCES_KEY,
    FactSource,
    fact_node_id,
    goal_pattern_of,
    known_sources,
    with_sources,
)

if TYPE_CHECKING:
    from pai.memory.manager import MemoryManager

FAILED = -1
#: A turn is learned from in the background right after it: a memory written later than this is not from that turn.
_LEARNED_WITHIN = timedelta(minutes=10)
_CLOCK_SLACK = timedelta(seconds=5)


def _norm(text: object) -> str:
    return " ".join(str(text or "").lower().split())


def _query_of(episode: MemoryRecord) -> str:
    content = episode.content
    return str(content.get("query") or "") if isinstance(content, dict) else ""


class _Turns:
    """The session's messages, to recognise memories that were stored without a session."""

    def __init__(self, episodes: list[MemoryRecord]) -> None:
        self._turns = [(e.created_at, _norm(_query_of(e))) for e in episodes]
        # Only a turn that worked taught a procedure.
        self.goals = [goal_pattern_of(_query_of(e)) for e in episodes if not e.metadata.get("failed")]

    def taught(self, words: str, written_at: datetime) -> bool:
        """Whether ``words`` are in a message of the session and were written right after it."""
        words = _norm(words)
        return bool(words) and any(
            words in text and said - _CLOCK_SLACK <= written_at <= said + _LEARNED_WITHIN for said, text in self._turns
        )


async def _facts(memory: MemoryManager, user_id: str, session_id: str, turns: _Turns) -> int:
    """Facts: drop the session's word on each; delete the fact, or restore what was known without it."""
    changed = 0
    for record in await memory.long_term.all_for_user(user_id):
        sources = known_sources(record)
        kept = [
            s
            for s in sources
            if s.session_id != session_id
            and not (not s.session_id and turns.taught(str(s.metadata.get("evidence") or ""), s.at))
        ]
        if len(kept) == len(sources):
            if SOURCES_KEY not in record.metadata:  # the index may still hold an older value of it (ISS-0462)
                await _restore(memory, record, kept, user_id)
            continue
        changed += 1
        if not kept or not await _restore(memory, record, kept, user_id):
            if memory.vector_store is not None:
                await memory.vector_store.delete_many([record.id], strict=True)  # first: a retry finds the row again
            await memory.long_term.delete(record.id, user_id=user_id)
    return changed


async def _restore(memory: MemoryManager, record: MemoryRecord, kept: list[FactSource], user_id: str) -> bool:
    """Write back what the newest remaining source said. ``False`` when the guard no longer accepts it."""
    said, key = kept[-1], record.key or ""
    verdict = memory.guard.inspect_preference(
        key, said.value, provenance=_provenance(said, user_id), importance=said.importance
    )
    if not verdict.allowed:
        return False
    stored = await memory.long_term.set_preference(
        key,
        verdict.text,
        user_id=user_id,
        importance=min(said.importance, verdict.importance),
        metadata=with_sources(said.metadata, kept),
    )
    await memory.index_fact(stored.id, key, verdict, user_id)
    return True


def _provenance(source: FactSource, user_id: str) -> Provenance:
    try:
        author = MemorySource(source.metadata.get("source") or MemorySource.USER)
    except ValueError:
        author = MemorySource.USER
    return Provenance(source=author, user_id=user_id, session_id=source.session_id or None, created_at=source.at)


async def _graph(memory: MemoryManager, user_id: str, session_id: str, turns: _Turns) -> int:
    """The graph: take the session off nodes and edges, then make the copies of facts match the facts again."""
    graph = memory.knowledge_graph
    if graph is None:
        return 0
    if not await graph.forget_session(user_id, session_id):
        return FAILED
    doomed = [
        str(node["id"])
        for node in await graph.nodes_without_session(user_id)
        if node.get("name") and turns.taught(str(node["name"]), _when(node.get("updated_at")))
    ]
    facts: dict[str, list[MemoryRecord]] = {}
    for record in await memory.long_term.all_for_user(user_id):
        kind = str(record.metadata.get("kind") or "")
        facts.setdefault(fact_node_id(user_id, kind, record.key or ""), []).append(record)
    for node in await graph.fact_nodes(user_id):
        records = facts.get(str(node["id"]))
        if records is None:
            doomed.append(str(node["id"]))
        elif all(str(r.content) != str(node.get("value")) for r in records):
            await _mirror(memory, records[-1], user_id)
    return len(doomed) if await graph.delete_nodes(user_id, doomed) else FAILED


async def _mirror(memory: MemoryManager, record: MemoryRecord, user_id: str) -> None:
    said, key, kind = known_sources(record)[-1], record.key or "", FactKind(record.metadata["kind"])
    provenance = _provenance(said, user_id)
    verdict = memory.guard.inspect_preference(key, record.content, provenance=provenance)
    if verdict.allowed:
        fact = ExtractedFact(kind=kind, key=key, value=str(record.content))
        await memory.mirror_to_graph(fact, verdict, provenance)


def _when(stamp: object) -> datetime:
    try:
        return datetime.fromisoformat(str(stamp))
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)


async def _index(memory: MemoryManager, user_id: str, session_id: str) -> int:
    if memory.vector_store is None:
        return 0
    where: dict[str, Any] = {"$and": [{"user_id": {"$eq": user_id}}, {"session_id": {"$eq": session_id}}]}
    return int(await memory.vector_store.delete_by_metadata(where, strict=True))


def _logs(memory: MemoryManager, user_id: str, session_id: str) -> int:
    """The in-process logs an admin can read: recalls (any may show a deleted memory) and refused writes."""
    refused = [q for q in memory.quarantine_log if q.user_id != user_id or q.session_id != session_id]
    dropped = len(memory.quarantine_log) - len(refused)
    memory.quarantine_log.clear()
    memory.quarantine_log.extend(refused)
    return dropped + memory.recall_log.forget_user(user_id)


async def forget_session(memory: MemoryManager, user_id: str, session_id: str) -> dict[str, int]:
    """Run every step; returns how many items each layer deleted or changed, ``-1`` for a layer that failed.

    The caller holds the manager's fact lock (``MemoryManager.forget_session``)."""
    if not user_id or not session_id:
        raise ValueError("user_id and session_id are required")
    try:
        turns = _Turns(await memory.episodic.for_session(user_id, session_id))
    except PURGE_ERRORS as exc:
        logger.warning("forget_session: could not read the session's episodes: {}", exc)
        return {"episodic": FAILED}  # deleting without them would leave the older memories behind for good
    steps: list[tuple[str, Callable[[], Awaitable[int]]]] = [
        ("short_term", lambda: memory.short_term.forget_session(user_id, session_id)),
        ("long_term", lambda: _facts(memory, user_id, session_id, turns)),
        ("knowledge_graph", lambda: _graph(memory, user_id, session_id, turns)),
        ("procedural", lambda: memory.procedural.forget_session(user_id, session_id, turns.goals)),
        ("vector", lambda: _index(memory, user_id, session_id)),
        ("episodic", lambda: memory.episodic.forget_session(user_id, session_id)),
    ]
    if (lessons := memory.repair_lessons) is not None:
        steps.append(("repair_lessons", lambda: lessons.forget_session(user_id, session_id)))
    if (names := memory.known_names) is not None:
        steps.append(("known_names", lambda: names.forget_session(user_id, session_id)))
    result: dict[str, int] = {"logs": _logs(memory, user_id, session_id)}
    for name, step in steps:
        try:
            result[name] = await step()
        except PURGE_ERRORS as exc:  # one failing layer must not keep the rest from being purged
            logger.warning("forget_session: {} failed: {}", name, exc)
            result[name] = FAILED
    return result


async def forget_requests(memory: MemoryManager, user_id: str, session_id: str, request_ids: set[str]) -> dict[str, int]:
    """Drop what some requests of a chat left in the layers that quote a turn (short-term records, episodes and their
    index entries): the user edited the message, so those turns are no longer part of the chat (ISS-0507).

    What was learned about the user from them (facts, graph, procedures) stays; a newer value replaces it as always."""
    if not user_id or not session_id:
        raise ValueError("user_id and session_id are required")

    async def episodes() -> int:
        doomed = [
            e.id
            for e in await memory.episodic.for_session(user_id, session_id)
            if e.metadata.get("request_id") in request_ids
        ]
        if doomed and memory.vector_store is not None:
            await memory.vector_store.delete_many(doomed, strict=True)  # first: a retry finds the episodes again
        return await memory.episodic.delete_many(user_id, doomed) if doomed else 0

    steps: list[tuple[str, Callable[[], Awaitable[int]]]] = [
        ("short_term", lambda: memory.short_term.forget_requests(user_id, session_id, request_ids)),
        ("episodic", episodes),
    ]
    result: dict[str, int] = {}
    for name, step in steps:
        try:
            result[name] = await step()
        except PURGE_ERRORS as exc:
            logger.warning("forget_requests: {} failed: {}", name, exc)
            result[name] = FAILED
    return result
