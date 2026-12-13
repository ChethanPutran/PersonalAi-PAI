"""Shared dataclasses for memory items (MemoryRecord) and the UTC clock helper."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(slots=True)
class MemoryRecord:
    """
    Common representation of a memory item.
    """

    content: Any

    id: str = field(default_factory=lambda: str(uuid4()))
    memory_type: str = "generic"

    user_id: str | None = None
    session_id: str | None = None

    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)

    importance: float = 0.5

    metadata: dict[str, Any] = field(default_factory=dict)

    # Long-term preferences only: the preference name.
    key: str | None = None

    def __post_init__(self) -> None:
        self.importance = max(0.0, min(1.0, float(self.importance)))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "memory_type": self.memory_type,
            "content": self.content,
            "user_id": self.user_id,
            "session_id": self.session_id,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "importance": self.importance,
            "metadata": self.metadata,
            "key": self.key,
        }
