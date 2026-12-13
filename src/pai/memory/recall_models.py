"""Typed results of MemoryManager.recall (replaces the untyped dict of lists)."""

from __future__ import annotations

from pydantic import BaseModel, Field

from pai.memory.safety.models import MemoryLayer, ToolOutcome, Trust


class RecalledMemory(BaseModel):
    """One remembered interaction. ``text`` is already sanitized for prompt use."""

    id: str | None = None
    layer: MemoryLayer
    text: str
    created_at: float | None = None  # unix seconds
    trust: Trust = Trust.UNTRUSTED
    failed: bool = False
    outcomes: list[ToolOutcome] = Field(default_factory=list)


class RecalledPreference(BaseModel):
    key: str
    value: str
    importance: float = 0.5
    trust: Trust = Trust.UNTRUSTED


class RecalledProcedure(BaseModel):
    goal_pattern: str
    steps: list[str]
    success_rate: float
    pitfalls: list[str] = Field(default_factory=list)  # closed-set codes (planning/lessons.py), never free text


class RecallResult(BaseModel):
    short_term: list[RecalledMemory] = Field(default_factory=list)
    episodic: list[RecalledMemory] = Field(default_factory=list)
    semantic: list[RecalledMemory] = Field(default_factory=list)
    long_term: list[RecalledPreference] = Field(default_factory=list)
    procedural: RecalledProcedure | None = None

    def counts(self) -> dict[str, int]:
        return {
            "short_term": len(self.short_term),
            "episodic": len(self.episodic),
            "semantic": len(self.semantic),
            "long_term": len(self.long_term),
            "procedural": 1 if self.procedural else 0,
        }
