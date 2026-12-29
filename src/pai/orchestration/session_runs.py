"""One user's goals in one chat session: what to do when a new message arrives while an earlier one is still running.

Policy ``orchestrator.busy_session_policy``:
  allow  today's behaviour: every message starts its own run, concurrently (nothing here is used).
  amend  a message that arrives while the earlier goal is still being PLANNED (or is itself waiting) replaces it: the
         earlier run is stopped before it acts and the new run plans both messages together. A message that arrives
         while the earlier goal is already ACTING waits for it to finish (bounded), so nothing runs twice or over the
         top of a half-done plan; after ``busy_session_wait_seconds`` it goes ahead anyway.

No I/O here: plain state the orchestrator drives. All decisions happen without an ``await`` between reading and
registering, so two messages cannot both believe they are first.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import StrEnum

MAX_MERGED_GOAL_CHARS = 4000


class Phase(StrEnum):
    WAITING = "waiting"  # queued behind a run that is acting
    PLANNING = "planning"
    ACTING = "acting"

    def __str__(self) -> str:
        return self.value


@dataclass(eq=False)
class ActiveRun:
    key: tuple[str, str]
    goal: str
    phase: Phase = Phase.PLANNING
    behind: ActiveRun | None = None  # the acting run this one waits for
    superseded: asyncio.Event = field(default_factory=asyncio.Event)
    finished: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def replaceable(self) -> bool:
        return self.phase in (Phase.PLANNING, Phase.WAITING)


def merge_goals(earlier: str, later: str) -> str:
    """The text the planner sees when a message arrives while the earlier one was still being planned."""
    merged = f"{earlier.strip()}\n\nThe user then added: {later.strip()}"
    return merged if len(merged) <= MAX_MERGED_GOAL_CHARS else merged[-MAX_MERGED_GOAL_CHARS:]


class SessionRuns:
    def __init__(self) -> None:
        self._active: dict[tuple[str, str], ActiveRun] = {}

    def enter(self, user_id: str, session_id: str | None, goal: str) -> tuple[ActiveRun, str]:
        """Register a new run; returns it and the goal to plan (merged when it amends a run still being planned)."""
        key = (user_id, session_id or "")
        prev = self._active.get(key)
        run = ActiveRun(key=key, goal=goal)
        planned_goal = goal
        if prev is not None and not prev.finished.is_set():
            if prev.replaceable:
                prev.superseded.set()
                planned_goal = merge_goals(prev.goal, goal)
                run.goal = planned_goal
                run.behind = prev.behind  # still behind the same acting run, if it was queued
            else:
                run.behind = prev
            if run.behind is not None:
                run.phase = Phase.WAITING
        self._active[key] = run
        return run, planned_goal

    def leave(self, run: ActiveRun) -> None:
        run.finished.set()
        if self._active.get(run.key) is run:
            del self._active[run.key]

    def is_active(self, user_id: str, session_id: str) -> bool:
        """Whether a request of this chat is still running."""
        return (user_id, session_id) in self._active

    def stop_planning(self, user_id: str, session_id: str) -> None:
        """End a request that has not acted yet, as if a newer message had replaced it (its chat was deleted)."""
        run = self._active.get((user_id, session_id))
        if run is not None and run.replaceable:
            run.superseded.set()

    def active_count(self) -> int:
        return len(self._active)
