"""Which chat sessions a remembered fact came from (PAI-MEM-012), so deleting a chat can take back what it taught.

A long-term fact is one row per key and a newer value replaces the older one. The row's metadata therefore keeps one
:class:`FactSource` per session that stated it, newest last. Deleting a session removes its entry: with none left the
fact goes, otherwise the newest remaining entry says what the fact was without that session.

A row written before sources were recorded gets one entry without a session (``session_id == ""``) the first time it is
updated, so a later deletion restores the old value and never deletes something the deleted chat did not teach.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, datetime
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field, ValidationError

from pai.memory.models import MemoryRecord

SOURCES_KEY = "sources"
#: Entry of a fact whose session is unknown (older than this feature) or that no chat taught (a settings page).
NO_SESSION = ""
#: Most sessions remembered per fact; the oldest entries go first.
MAX_SOURCES = 50

#: What a memory layer may raise while data is purged: bad input, a closed store, disk and SQLite errors.
PURGE_ERRORS = (ValueError, RuntimeError, OSError, sqlite3.Error)


def slug(text: str, limit: int = 40) -> str:
    """Plain id part of a key or a name."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:limit]


def fact_node_id(user_id: str, kind: str, key: str) -> str:
    """Graph node of a fact, namespaced per user so two users' facts can never merge."""
    return f"{user_id}:{kind}:{slug(key)}"


def goal_pattern_of(goal: str) -> str:
    """The key a goal's procedure is kept under."""
    return re.sub(r"\s+", " ", goal.lower()).strip()[:80]


class FactSource(BaseModel):
    """What one session said about a fact: the value and everything stored beside it."""

    session_id: str = NO_SESSION
    value: Any
    importance: float = 0.5
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    metadata: dict[str, Any] = Field(default_factory=dict)  # the row's metadata as this session wrote it


def sources_of(record: MemoryRecord) -> list[FactSource]:
    """The recorded sources, oldest first; empty for a fact written before they were recorded."""
    found: list[FactSource] = []
    for raw in record.metadata.get(SOURCES_KEY) or []:
        try:
            found.append(FactSource.model_validate(raw))
        except ValidationError as exc:
            logger.warning("memory {}: unreadable source entry skipped: {}", record.id, exc)
    return found


def plain_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """The metadata without the source list (what one source keeps)."""
    return {k: v for k, v in metadata.items() if k != SOURCES_KEY}


def with_sources(metadata: dict[str, Any], sources: list[FactSource]) -> dict[str, Any]:
    """``metadata`` plus the newest :data:`MAX_SOURCES` sources."""
    return {
        **plain_metadata(metadata),
        SOURCES_KEY: [s.model_dump(mode="json") for s in sources[-MAX_SOURCES:]],
    }


def known_sources(record: MemoryRecord) -> list[FactSource]:
    """The recorded sources, or one entry of unknown session for a fact written before they were recorded."""
    return sources_of(record) or [
        FactSource(
            value=record.content,
            importance=record.importance,
            at=record.updated_at,
            metadata=plain_metadata(record.metadata),
        )
    ]


def add_source(existing: MemoryRecord | None, new: FactSource) -> list[FactSource]:
    """The sources after ``new`` was said: one entry per session, the session's latest word, newest last."""
    known = known_sources(existing) if existing is not None else []
    return [s for s in known if s.session_id != new.session_id] + [new]
