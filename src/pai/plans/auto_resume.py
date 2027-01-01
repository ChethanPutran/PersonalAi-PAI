"""Which interrupted plans may be resumed automatically after a restart (PAI-ORCH-025 5.3).

Pure functions: the decision is made from what the plan row stores plus two facts the caller looks up (which steps
already completed, which capabilities are declared ``irreversible``). Conservative on purpose: anything doubtful
returns a reason and the plan stays ``interrupted`` for the user's manual resume. Nothing here runs a step.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from pai.security.risk.effects import safe_to_repeat

# Origins an automatic resume may serve: the user typed or tapped it. Voice (can be spoofed), agents (own their state),
# schedules and plugins are never resumed on their own; a plan from before origins were recorded has none: not resumed.
RESUMABLE_ORIGINS = frozenset({"user_direct"})


def _aware(dt: Any) -> datetime | None:
    if not isinstance(dt, datetime):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def ineligible_reason(
    row: dict[str, Any],
    *,
    now: datetime,
    max_age_minutes: int,
    completed: Iterable[str],
    irreversible: Iterable[str],
    unavailable: Iterable[str] = (),
    last_activity: Any = None,
) -> str | None:
    """None when the plan may be resumed automatically, else a short stable reason code (logged)."""
    extra = row.get("extra") or {}
    if row.get("status") != "interrupted":
        return "not_interrupted"
    if not row.get("user_id"):
        return "no_owner"
    if not row.get("tasks"):
        return "no_steps"
    if extra.get("origin") not in RESUMABLE_ORIGINS:
        return "origin_not_resumable"
    # A resume that was itself interrupted is not replayed again: a crash loop must not run a plan forever.
    if row.get("kind") == "resume" or extra.get("resumed") or extra.get("auto_resume"):
        return "already_resumed_once"
    # Age counts from the newest sign of life (a finished step), else from the plan's creation: the startup sweep
    # stamps every interrupted plan with "now", so its own timestamp cannot say when the plan stopped.
    stamp = max([d for d in (_aware(row.get("created_at")), _aware(last_activity)) if d is not None], default=None)
    if stamp is None or now - stamp > timedelta(minutes=max_age_minutes):
        return "too_old"
    done = set(completed)
    risky, gone = set(irreversible), set(unavailable)
    for step in row["tasks"]:
        if step.get("id") in done:
            continue
        capability = str(step.get("capability") or "")
        if capability in risky or not safe_to_repeat(capability, step.get("parameters")):
            return "irreversible_step_left"
        if step.get("capability") in gone:
            return "capability_unavailable"
    return None
