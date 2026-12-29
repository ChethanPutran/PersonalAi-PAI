"""Typed vocabulary of the memory safety layer (no raw dicts)."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class MemorySource(StrEnum):
    """Who authored the content. Drives what it is allowed to do."""

    USER = "user"  # typed/spoken by the authenticated user
    ASSISTANT = "assistant"  # LLM-generated text (can echo attacker content)
    TOOL = "tool"  # output of a device/plugin call
    EXTERNAL = "external"  # web pages, emails, files... anything fetched
    SYSTEM = "system"  # produced by trusted server code
    SUMMARY = "summary"  # a model-written summary of earlier turns: made from untrusted text, so untrusted itself


class MemoryLayer(StrEnum):
    SHORT_TERM = "short_term"
    EPISODIC = "episodic"
    SEMANTIC = "semantic"  # vector index
    LONG_TERM = "long_term"  # preferences / profile facts
    PROCEDURAL = "procedural"
    KNOWLEDGE_GRAPH = "knowledge_graph"
    SESSION_SUMMARY = "session_summary"  # one running summary per chat session (PAI-MEM-008)


class Trust(StrEnum):
    TRUSTED = "trusted"
    UNTRUSTED = "untrusted"
    QUARANTINED = "quarantined"


class Verdict(StrEnum):
    ALLOW = "allow"
    QUARANTINE = "quarantine"
    REJECT = "reject"


class Finding(BaseModel):
    model_config = ConfigDict(frozen=True)
    tag: str  # e.g. "instruction_override", "zero_width", "secret:openai_key"
    weight: float  # contribution to the risk score


class ScanReport(BaseModel):
    """Result of scanning one piece of text."""

    findings: list[Finding] = Field(default_factory=list)
    risk: float = 0.0  # 0..1
    sanitized: str = ""  # control chars stripped, boundary tokens + secrets neutralized
    truncated: bool = False

    @property
    def tags(self) -> list[str]:
        return [f.tag for f in self.findings]


class Provenance(BaseModel):
    """Where a memory came from. Stored with every item and checked on recall."""

    model_config = ConfigDict(frozen=True)
    source: MemorySource
    user_id: str | None = None
    session_id: str | None = None
    request_id: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class WriteVerdict(BaseModel):
    verdict: Verdict
    text: str = ""  # what may be stored (sanitized)
    trust: Trust = Trust.UNTRUSTED
    importance: float = 0.5  # possibly clamped
    reason: str = ""
    findings: list[Finding] = Field(default_factory=list)
    content_sha256: str = ""

    @property
    def allowed(self) -> bool:
        return self.verdict == Verdict.ALLOW


class ToolOutcome(BaseModel):
    """Sanitized summary of one tool/task result (replaces the raw result blob)."""

    capability: str = "task"
    status: str = "completed"
    error: str | None = None  # scanned + truncated
    reply: str | None = None  # assistant reply (chat task), scanned + truncated
    detail: str | None = None  # whitelisted result bits ("path=...") scanned + truncated


class QuarantineRecord(BaseModel):
    """What we keep about a blocked write (never the raw payload)."""

    user_id: str | None
    layer: MemoryLayer
    source: MemorySource
    tags: list[str]
    risk: float
    content_sha256: str
    preview: str  # sanitized, ≤120 chars
    session_id: str | None = None  # the chat it came from: the record goes when that chat is deleted
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))
