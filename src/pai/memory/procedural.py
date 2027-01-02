"""Procedural memory: reusable workflows (capability sequences) learned per user.

Per-user on purpose (one user's learned procedures must never steer another's
plans) and typed: a procedure is a list of capability ids taken from a plan that
the server validated and ran, never free text from the user, the LLM or a tool.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

from loguru import logger
from pydantic import BaseModel, Field, ValidationError

from pai.memory.utils import keyword_tokens
from pai.planning.lessons import MAX_PITFALLS, Pitfall
from pai_trace.tracer import get_tracer

_CAPABILITY_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_MAX_STEPS = 20
_MAX_WORKFLOWS_PER_USER = 200


class ProcedureStep(BaseModel):
    capability: str = Field(pattern=_CAPABILITY_ID.pattern)


class WorkflowSource(BaseModel):
    """What the runs of one chat session taught about a workflow (PAI-MEM-012)."""

    session_id: str = ""  # "" = unknown: learned before sessions were recorded, or outside a chat
    steps: list[ProcedureStep]
    successes: int = 0
    failures: int = 0
    pitfalls: list[Pitfall] = Field(default_factory=list)


class Workflow(BaseModel):
    goal_pattern: str
    steps: list[ProcedureStep]
    successes: int = 0
    failures: int = 0
    pitfalls: list[Pitfall] = Field(default_factory=list)  # what an earlier plan for this goal got wrong (a closed set)
    #: One entry per session, the latest run last. Empty for a workflow stored before sessions were recorded.
    sources: list[WorkflowSource] = Field(default_factory=list)

    def ensure_sources(self) -> None:
        """Give a workflow stored before sessions were recorded one entry of unknown origin."""
        if not self.sources and self.successes + self.failures:
            self.sources = [
                WorkflowSource(
                    steps=self.steps, successes=self.successes, failures=self.failures, pitfalls=list(self.pitfalls)
                )
            ]

    def rebuild(self) -> None:
        """Set the totals, steps and pitfalls from the sources (the latest source says the steps)."""
        self.steps = self.sources[-1].steps
        self.successes = sum(s.successes for s in self.sources)
        self.failures = sum(s.failures for s in self.sources)
        seen = dict.fromkeys(code for s in self.sources for code in s.pitfalls)
        self.pitfalls = list(seen)[-MAX_PITFALLS:]

    @property
    def success_rate(self) -> float:
        total = self.successes + self.failures
        return self.successes / total if total else 0.0


class WorkflowFile(BaseModel):
    """On-disk format: {"version": 2, "users": {user_id: {goal_pattern: Workflow}}}."""

    version: int = 2
    users: dict[str, dict[str, Workflow]] = Field(default_factory=dict)


_MAX_SOURCES = 50  # sessions remembered per workflow; the oldest go first
_MIN_SHARED_WORDS = 2
_MIN_SHARED_RATIO = 0.8


class ProceduralMemory:
    def __init__(self, path: str = "./data/procedural.json") -> None:
        self.path = Path(path)
        self.data = WorkflowFile()
        self._lock = asyncio.Lock()

    async def initialize(self) -> None:
        tracer = get_tracer()
        async with tracer.span("procedural.initialize", path=str(self.path)) as span:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.data = self._load()
            span.set_attribute("user_count", len(self.data.users))

    def _load(self) -> WorkflowFile:
        if not self.path.exists():
            return WorkflowFile()
        try:
            return WorkflowFile.model_validate_json(self.path.read_text(encoding="utf-8"))
        except (ValidationError, json.JSONDecodeError, OSError):
            # Legacy (v1, global/ownerless) or corrupt: we cannot attribute it to a user,
            # so it is dropped rather than shared with everyone.
            logger.warning("procedural memory file unreadable or legacy format — starting empty")
            return WorkflowFile()

    async def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(self.data.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(self.path)

    async def add_workflow(
        self,
        user_id: str,
        goal_pattern: str,
        steps: list[ProcedureStep],
        *,
        success: bool = True,
        pitfalls: list[Pitfall] | None = None,
        session_id: str | None = None,
    ) -> None:
        if not user_id:
            raise ValueError("user_id is required")
        goal_pattern = goal_pattern.strip().lower()
        if not goal_pattern:
            raise ValueError("goal_pattern cannot be empty")
        if not steps or len(steps) > _MAX_STEPS:
            raise ValueError(f"a workflow needs 1..{_MAX_STEPS} steps")

        codes = [Pitfall(c) for c in pitfalls or []]  # ValueError for anything outside the closed set
        tracer = get_tracer()
        async with tracer.span(
            "procedural.add_workflow", side_effect=True, step_count=len(steps), success=success
        ) as span:
            t0 = time.perf_counter()
            async with self._lock:
                mine = self.data.users.setdefault(user_id, {})
                if goal_pattern not in mine and len(mine) >= _MAX_WORKFLOWS_PER_USER:
                    oldest = next(iter(mine))  # insertion order = age
                    del mine[oldest]
                wf = mine.setdefault(goal_pattern, Workflow(goal_pattern=goal_pattern, steps=steps))
                wf.ensure_sources()
                sid = session_id or ""
                source = next((s for s in wf.sources if s.session_id == sid), None) or WorkflowSource(
                    session_id=sid, steps=steps
                )
                source.steps = steps
                source.pitfalls += [c for c in dict.fromkeys(codes) if c not in source.pitfalls]
                if success:
                    source.successes += 1
                else:
                    source.failures += 1
                wf.sources = [*(s for s in wf.sources if s is not source), source][-_MAX_SOURCES:]
                wf.rebuild()
                await self._save()
            span.set_attribute("persist_ms", round((time.perf_counter() - t0) * 1000, 1))

    async def get_workflow(self, user_id: str, goal: str) -> Workflow | None:
        """Best workflow of this user whose pattern appears in ``goal``."""
        if not user_id:
            raise ValueError("user_id is required")
        goal_tokens = set(keyword_tokens(goal, max_tokens=24))
        best, best_key = None, None
        for pattern, wf in self.data.users.get(user_id, {}).items():
            tokens = set(keyword_tokens(pattern, max_tokens=24))
            shared = len(tokens & goal_tokens)
            # Same task if they share >=2 content words covering >=80% of the shorter one.
            if shared >= _MIN_SHARED_WORDS and shared / max(1, min(len(tokens), len(goal_tokens))) >= _MIN_SHARED_RATIO:
                key = (shared, wf.success_rate)
                if best_key is None or key > best_key:
                    best, best_key = wf, key
        return best

    async def pitfalls_of(self, user_id: str) -> list[tuple[str, list[Pitfall]]]:
        """The user's kinds of request that an earlier plan got wrong."""
        if not user_id:
            raise ValueError("user_id is required")
        return [(p, list(wf.pitfalls)) for p, wf in self.data.users.get(user_id, {}).items() if wf.pitfalls]

    async def forget_pitfalls(self, user_id: str, goal_pattern: str) -> int:
        """Forget what went wrong for one kind of request; the steps that worked are kept."""
        if not user_id:
            raise ValueError("user_id is required")
        async with self._lock:
            wf = self.data.users.get(user_id, {}).get(goal_pattern)
            if wf is None or not wf.pitfalls:
                return 0
            wf.ensure_sources()
            for source in wf.sources:
                source.pitfalls = []
            wf.pitfalls = []
            await self._save()
            return 1

    async def forget_user(self, user_id: str) -> int:
        """Delete every learned workflow of one user (account deletion). Returns workflows removed."""
        if not user_id:
            raise ValueError("user_id is required")
        async with self._lock:
            removed = self.data.users.pop(user_id, None)
            if removed is not None:
                await self._save()
            return len(removed or {})

    async def forget_session(self, user_id: str, session_id: str, legacy_patterns: list[str]) -> int:
        """Take back what one chat session taught; a workflow no other session taught is deleted.

        ``legacy_patterns``: the goal patterns the session ran, one per run. They are subtracted from runs of unknown
        origin, so a workflow stored before sessions were recorded goes too when only this session ran it. Returns the
        number of workflows changed or deleted."""
        if not user_id or not session_id:
            raise ValueError("user_id and session_id are required")
        async with self._lock:
            mine = self.data.users.get(user_id, {})
            changed = 0
            for pattern, wf in list(mine.items()):
                wf.ensure_sources()
                kept = [s for s in wf.sources if s.session_id != session_id]
                touched = len(kept) != len(wf.sources)
                runs = 0 if touched else legacy_patterns.count(pattern)
                unknown = next((s for s in kept if not s.session_id), None)
                if runs and unknown is not None:
                    touched = True
                    unknown.successes -= runs
                    if unknown.successes + unknown.failures <= 0:
                        kept.remove(unknown)
                    else:
                        unknown.successes = max(0, unknown.successes)
                if not touched:
                    continue
                changed += 1
                if kept:
                    wf.sources = kept
                    wf.rebuild()
                else:
                    del mine[pattern]
            if changed:
                await self._save()
            return changed

    async def shutdown(self) -> None:
        async with self._lock:
            try:
                await self._save()
            except Exception as exc:  # noqa: BLE001 - boundary: logged or fallback returned
                logger.warning("Failed to persist procedural memory on shutdown: {}", exc)
