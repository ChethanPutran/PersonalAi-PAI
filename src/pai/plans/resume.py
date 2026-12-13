"""Resuming an interrupted plan.

A plan that was running when the server stopped is recorded as ``interrupted`` (``pai.plans``). Resuming it runs only
what is left: steps that completed keep the output their attempt recorded (``task_attempts``) and are not run again,
every other step runs through the normal task path, so authorization, the confirmation dialog and the audit log apply
exactly as for any request. Nothing is carried over from the interrupted run except those stored outputs: an approval
the user gave before the restart does not exist any more.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List


class PlanResumeError(Exception):
    """A plan cannot be resumed. ``code`` is stable (clients show their own text), ``status`` is the HTTP status."""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def request_ids_of(rows: List[Dict[str, Any]], goal_id: str) -> List[str]:
    """Every request id that ran (part of) this goal: the original request and each resume's own."""
    ids = [goal_id]
    for r in rows:
        rid = (r.get("extra") or {}).get("request_id")
        if rid and rid not in ids:
            ids.append(rid)
    return ids


@dataclass
class ResumeJob:
    """A resume that has been validated and CLAIMED (the interrupted plan is already ``superseded``), not yet run."""
    row: Dict[str, Any]                  # the interrupted plan's record
    plan: Any                            # the new Plan (parent = the interrupted one, version + 1)
    specs: List[Any]
    prior: Dict[str, Dict[str, Any]]     # step id -> stored output of a step that already completed
    context: Any                         # ExecutionContext of the resumed run (fresh request id, no approvals)
    adopted: Dict[str, str] = field(default_factory=dict)   # step id -> runtime task an earlier run still owns (joined, not re-sent)
