"""A bounded, in-memory log of what each memory recall returned (dev tools: "what context did this call get?").

``MemoryManager`` appends one :class:`RecallRecord` per recall. The log lives only in the process (lost on restart, never
written to disk) and holds already-sanitized recall output, the same text a prompt could receive. Only the dev-only admin
"Memory" tab reads it.
"""

from __future__ import annotations

import time
import uuid
from collections import deque

from pydantic import BaseModel, Field

from pai.memory.recall_models import RecallResult

MAX_RECORDS = 200
MAX_PROMPT_BLOCK_CHARS = 8000  # a prompt block is capped far lower by the orchestrator; this only bounds the log


class FilteredCounts(BaseModel):
    """What ``recall_for_prompt`` dropped from the recalled items before formatting them."""

    failed: int = 0
    stale: int = 0
    duplicate: int = 0


class RecallRecord(BaseModel):
    """One recall: the question, the per-layer results and (when asked for a prompt) the text that was formatted."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    at: float = Field(default_factory=time.time)  # unix seconds
    user_id: str
    session_id: str | None = None
    trace_id: str | None = None  # links to the admin Traces tab
    query: str
    limit: int
    exclude_session: bool = False
    duration_ms: float = 0.0
    result: RecallResult
    dropped_quarantined: int = 0  # cumulative sanitizer counters at the time of the call
    dropped_risky: int = 0
    prompt_block: str | None = (
        None  # set by recall_for_prompt: exactly what was offered to the prompt (before the caller's cut)
    )
    include_failed: bool | None = None
    filtered: FilteredCounts | None = None


class RecallLog:
    """Ring buffer of :class:`RecallRecord`, newest last."""

    def __init__(self, maxlen: int = MAX_RECORDS, *, enabled: bool = False) -> None:
        self._records: deque[RecallRecord] = deque(maxlen=maxlen)
        # Off by default: a production server must not keep recalled text in RAM for a screen nobody can open.
        self.enabled = enabled

    def add(self, record: RecallRecord) -> None:
        if self.enabled:
            self._records.append(record)

    def attach_prompt(
        self, record: RecallRecord, *, block: str, include_failed: bool, filtered: FilteredCounts
    ) -> None:
        """Add the formatted prompt text to a record (the record may already have rotated out; then nothing is lost)."""
        record.prompt_block = block[:MAX_PROMPT_BLOCK_CHARS]
        record.include_failed = include_failed
        record.filtered = filtered

    def list(self, *, user_id: str | None = None, limit: int = 50) -> list[RecallRecord]:
        """Newest first, optionally for one user."""
        rows = [r for r in reversed(self._records) if user_id is None or r.user_id == user_id]
        return rows[: max(0, limit)]

    def get(self, record_id: str) -> RecallRecord | None:
        return next((r for r in self._records if r.id == record_id), None)

    def forget_user(self, user_id: str) -> int:
        """Drop every record of one user: any of them may show a memory that was just deleted."""
        before = len(self._records)
        self._records = deque((r for r in self._records if r.user_id != user_id), maxlen=self._records.maxlen)
        return before - len(self._records)

    def clear(self) -> int:
        n = len(self._records)
        self._records.clear()
        return n
