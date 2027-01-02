"""Retry without replanning: "try again" reruns the same plan (PAI-ORCH-035 phase B, design section 4.3).

Behind ``orchestration.retry_without_replan`` (off by default). Pure decisions, no I/O; the orchestrator does the
reading (plan records) and the running (the resume machinery of PAI-ORCH-020).

* **Recognising it** (``is_retry_message``): only a message whose WHOLE content is a retry ("try again", "retry", "do it
  again", "again please", ...). "try again with the other folder" is a new request and is planned as today.
* **What can be retried** (``find_target``): the newest acting request of the same user in the same chat session (turns
  that only talked are skipped), if it ended ``failed`` or with a requirement the outcome check found not done, and it
  ended at most ``retry_window_minutes`` ago. Anything else: "try again" is planned from the history, as today.
* **Deciding** (``decide``), from the failure classes stored on the plan record (``pai.tasks.failure``):

  ============================================================  =============================================
  Failed steps' classes                                         Decision
  ============================================================  =============================================
  any ``permission``                                            ``denied``: explain, rerun only after "yes"
  any invalid_input / missing_dependency / verification_failed  ``replan`` (the plan was the problem)
  / plan_error / unknown, or a requirement not done
  (empty effect, ``ok: false``, not planned)
  any ``timeout`` of a step that is not safe to repeat          ``ask_first``: explain, rerun only after "yes"
  (not retryable, irreversible, or a built-in that asks first)
  all transient / network / rate_limit / external_service /     ``rerun`` the same plan
  executor_unavailable / device_lost / resource_exhausted /
  device_setting (something switched off on the device),
  or a timeout of a step that is safe to repeat
  ============================================================  =============================================

  A rerun is only possible for a single-stage plan (no ``plan.continue`` marker or later stage, no replacement plan, no
  hierarchical outline): anything else is planned again.
* **Rerunning** reuses resume: version N+1 of the same goal (``kind: retry``), completed steps' outputs carried over
  (never re-sent), steps an earlier run still owns joined, a fresh request id and ``pre_approved=False``, so every step
  that runs is authorized and confirmed exactly like a new request.
"""

from __future__ import annotations

import re
import time
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pai.planning.recovery import REPLANNABLE
from pai.planning.staging import CONTINUE_CAPABILITY_ID
from pai.security.risk.effects import safe_to_repeat
from pai.tasks.failure import FailureClass


class RetryDecision(StrEnum):
    """What "try again" does with the failed request."""

    RERUN = "rerun"  # the same plan: only the failed and unrun steps run
    REPLAN = "replan"  # plan again, told what happened
    DENIED = "denied"  # a step was denied: explain, rerun only after an explicit yes
    ASK_FIRST = "ask_first"  # a timed-out step may already have run and is not safe to repeat: explain, wait for yes


class RetryReason(StrEnum):
    """Why that decision (a closed set: traces and tests read it)."""

    NOT_THE_PLAN = "not_the_plan"  # every failure was a device / network / service problem
    TIMEOUT_SAFE = "timeout_safe"  # timed out, and the step is safe to send again
    TIMEOUT_UNSAFE = "timeout_unsafe"  # timed out, and repeating it could do it twice
    PLAN_FAILURE = "plan_failure"  # a failure the plan caused
    UNKNOWN_FAILURE = "unknown_failure"  # unclassified: the plan is not trusted to be right
    NOT_DONE = "not_done"  # completed, but the outcome check found a requirement not done
    PERMISSION = "permission"  # a step was denied
    NOT_RERUNNABLE = "not_rerunnable"  # staged / replaced / outline / not recorded: only a new plan can do it
    USER_SAID_YES = "user_said_yes"  # the explicit yes after a denied / ask-first explanation


RERUNNABLE_CLASSES = frozenset(
    {
        FailureClass.TRANSIENT,
        FailureClass.NETWORK,
        FailureClass.RATE_LIMIT,
        FailureClass.EXTERNAL_SERVICE,
        FailureClass.EXECUTOR_UNAVAILABLE,
        FailureClass.DEVICE_LOST,
        FailureClass.RESOURCE_EXHAUSTED,
        FailureClass.DEVICE_SETTING,  # the user may have switched it on since: "try again" says so
    }
)
REPLAN_CLASSES = REPLANNABLE | {FailureClass.UNKNOWN}
# Outcome-check reasons that mean the plan did not do the job although nothing failed (the failed / denied / skipped
# ones are already decided by the failure classes).
REPLAN_NOT_DONE_REASONS = frozenset({"empty_effect", "reported_failure", "not_planned"})
RERUNNABLE_KINDS = frozenset({"initial", "resume", "retry"})
RETRY_KIND = "retry"
FAILED_STATUS = "failed"
GOAL_NOT_MET = "false"
LIVE_STATUSES = frozenset({"created", "executing"})
SECONDS_PER_MINUTE = 60


@dataclass(frozen=True)
class RetryChoice:
    """The decision on one failed request, and the steps it is about (denied / timed out ones for the explanation)."""

    decision: RetryDecision
    reason: RetryReason
    steps: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ recognising a retry

_RETRY_CORE = frozenset(
    {
        "try again",
        "try it again",
        "try that again",
        "retry",
        "retry it",
        "retry that",
        "do it again",
        "do that again",
        "again",
        "one more time",
        "redo",
        "redo it",
        "run it again",
        "go again",
    }
)
_PREFIXES = ("please ", "pls ", "can you ", "could you ", "ok ", "okay ")
_SUFFIXES = (" please", " pls", " now")
_YES = frozenset(
    {
        "yes",
        "yes please",
        "go ahead",
        "yes go ahead",
        "ok go ahead",
        "okay go ahead",
        "yes ask me again",
        "yes try again",
        "yes try it again",
        "yes run it again",
        "yes do it again",
        "yes retry",
    }
)
_NOT_WORDS = re.compile(r"[^\w\s']+")
MAX_RETRY_CHARS = 40  # longer than any phrase above: a sentence is never a bare retry


def _normalise(text: str) -> str:
    cleaned = _NOT_WORDS.sub(" ", (text or "").lower().replace("’", "'"))
    return " ".join(cleaned.split())


def _strip_politeness(text: str) -> str:
    changed = True
    while changed:
        changed = False
        for p in _PREFIXES:
            if text.startswith(p):
                text, changed = text[len(p) :], True
        for s in _SUFFIXES:
            if text.endswith(s):
                text, changed = text[: -len(s)], True
    return text.strip()


def is_retry_message(text: str) -> bool:
    """True only when the whole message is a retry ("Try again!", "again please", "can you retry?"). Anything that adds
    a change ("try again with the other folder") is a new request."""
    if len(text or "") > MAX_RETRY_CHARS:
        return False
    return _strip_politeness(_normalise(text)) in _RETRY_CORE


def is_retry_yes(text: str) -> bool:
    """The explicit yes that reruns a request after a denied / ask-first explanation."""
    if len(text or "") > MAX_RETRY_CHARS:
        return False
    return _normalise(text) in _YES


# ------------------------------------------------------------------ what can be retried


def _as_utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _acts(row: Mapping[str, Any]) -> bool:
    """A plan that did something (a turn that only talked, or only explained a retry, is skipped)."""
    return any(not str((t or {}).get("capability") or "").startswith("chat.") for t in row.get("tasks") or [])


def within_window(row: Mapping[str, Any], *, now: datetime, window_minutes: int) -> bool:
    """Did the plan end (or start, when its end is unknown) at most ``window_minutes`` before ``now``?"""
    ended = _as_utc(row.get("updated_at")) or _as_utc(row.get("created_at"))
    return ended is not None and (now - ended).total_seconds() <= window_minutes * SECONDS_PER_MINUTE


def failed_or_not_met(row: Mapping[str, Any]) -> bool:
    """The plan ended failed, or the outcome check recorded that the goal was not met."""
    return row.get("status") == FAILED_STATUS or (row.get("outcome") or {}).get("goal_met") == GOAL_NOT_MET


def find_target(
    rows: Iterable[Mapping[str, Any]], *, session_id: str | None, now: datetime, window_minutes: int
) -> Mapping[str, Any] | None:
    """The plan record "try again" refers to: the newest ACTING plan of this session (``rows`` are the user's own,
    newest first), if it failed or did not meet the goal and ended inside the window; else None."""
    if not session_id:
        return None
    for row in rows:
        if row.get("session_id") != session_id or not _acts(row):
            continue
        if row.get("status") in LIVE_STATUSES or not failed_or_not_met(row):
            return None  # the newest acting request is running or went fine: "try again" means something else
        return row if within_window(row, now=now, window_minutes=window_minutes) else None
    return None


def rerunnable(goal_rows: Iterable[Mapping[str, Any]]) -> bool:
    """Can the request be rerun as one plan? Only when every plan of it was a single first stage (an original, a resume
    or an earlier retry): a staged request, a replacement plan or a hierarchical outline needs the planner again."""
    rows = list(goal_rows)
    return bool(rows) and all(
        r.get("stage") == 1
        and r.get("kind") in RERUNNABLE_KINDS
        and r.get("tasks")
        and not (r.get("extra") or {}).get("outline")
        # a first stage that ends with plan.continue needs the planner for what follows it
        and not any(str((t or {}).get("capability")) == CONTINUE_CAPABILITY_ID for t in r.get("tasks") or [])
        for r in rows
    )


# ------------------------------------------------------------------ deciding


def _class(value: Any) -> FailureClass:
    try:
        return FailureClass(str(value))
    except ValueError:
        return FailureClass.UNKNOWN


def decide(
    failure_classes: Mapping[str, Any], *, not_done: Iterable[str] = (), unsafe_steps: Iterable[str] = ()
) -> RetryChoice | None:
    """The decision table (module docstring). ``failure_classes``: step -> class of each failed step; ``not_done``: the
    outcome check's reasons; ``unsafe_steps``: steps that are not safe to send twice. None = nothing failed."""
    classes = {step: _class(c) for step, c in failure_classes.items()}
    denied = sorted(s for s, c in classes.items() if c is FailureClass.PERMISSION)
    if denied:
        return RetryChoice(RetryDecision.DENIED, RetryReason.PERMISSION, denied)
    if any(c in REPLAN_CLASSES for c in classes.values()):
        known = any(c in REPLANNABLE for c in classes.values())
        reason = RetryReason.PLAN_FAILURE if known else RetryReason.UNKNOWN_FAILURE
        return RetryChoice(RetryDecision.REPLAN, reason)
    if any(r in REPLAN_NOT_DONE_REASONS for r in not_done):
        return RetryChoice(RetryDecision.REPLAN, RetryReason.NOT_DONE)
    if not classes:
        return None
    unsafe = set(unsafe_steps)
    timed_out = sorted(s for s, c in classes.items() if c is FailureClass.TIMEOUT)
    risky = [s for s in timed_out if s in unsafe]
    if risky:
        return RetryChoice(RetryDecision.ASK_FIRST, RetryReason.TIMEOUT_UNSAFE, risky)
    reason = RetryReason.TIMEOUT_SAFE if timed_out else RetryReason.NOT_THE_PLAN
    return RetryChoice(RetryDecision.RERUN, reason)


def unsafe_timeouts(
    failure_classes: Mapping[str, Any], tasks: Iterable[Mapping[str, Any]], unsafe_capabilities: set[str]
) -> list[str]:
    """Timed-out steps whose outcome is unknown and that must not be sent twice unasked: the step is not retryable, or
    its capability is irreversible / a built-in that asks first."""
    by_id = {str(t.get("id")): t for t in tasks if isinstance(t, Mapping)}
    out = []
    for step, cls in failure_classes.items():
        if _class(cls) is not FailureClass.TIMEOUT:
            continue
        task = by_id.get(step) or {}
        capability = str(task.get("capability") or "")
        unsafe = capability in unsafe_capabilities or not safe_to_repeat(capability, task.get("parameters"))
        if unsafe or task.get("retryable") is False:
            out.append(step)
    return sorted(out)


# ------------------------------------------------------------------ explaining (denied / ask first)


def explanation(choice: RetryChoice, capabilities: Mapping[str, str]) -> str:
    """The reply for a request that is not rerun until the user says yes. Built from capability ids only."""
    names = ", ".join(sorted({capabilities.get(s) or s for s in choice.steps})) or "a step"
    if choice.decision is RetryDecision.DENIED:
        return (
            f"Last time {names} was not allowed (it was declined or a rule blocked it), so that request did not finish. "
            "If I try again I will ask you again for that step, and nothing is approved in advance. "
            'Say "yes" if you want me to run it again.'
        )
    return (
        f"Last time {names} timed out, so it may already have happened, and it is not safe to repeat without you. "
        'Steps that already finished will not run again. Say "yes" if you want me to run the rest again.'
    )


def replan_note(goal: str, row: Mapping[str, Any]) -> tuple[str, str]:
    """(goal, what happened) for planning the request again: the stored goal and a code-built summary of the failure
    (capability ids, failure classes and outcome codes; never tool output)."""
    outcome = row.get("outcome") or {}
    caps = {str(t.get("id")): str(t.get("capability")) for t in row.get("tasks") or [] if isinstance(t, Mapping)}
    parts = [f"{caps.get(s, s)} failed ({c})" for s, c in sorted((outcome.get("failure_classes") or {}).items())]
    parts += [f"a step was not done ({r})" for r in outcome.get("not_done") or [] if r in REPLAN_NOT_DONE_REASONS]
    return goal, "; ".join(parts) or "a step did not succeed"


# ------------------------------------------------------------------ the pending offer (denied / ask first)


@dataclass(frozen=True)
class RetryOffer:
    """An explanation was given for this plan; the user's explicit yes reruns it."""

    plan_id: str
    decision: RetryDecision
    at: float


class RetryOffers:
    """Per (user, session): the plan an explanation offered to rerun. In memory, bounded, consumed by the next message
    (any other message drops it), and it expires with the retry window."""

    def __init__(self, ttl_seconds: float, max_entries: int = 256) -> None:
        self.ttl = ttl_seconds
        self.max_entries = max_entries
        self._items: OrderedDict[tuple[str, str], RetryOffer] = OrderedDict()

    def remember(self, user_id: str, session_id: str | None, plan_id: str, decision: RetryDecision) -> None:
        if not session_id:
            return
        self._items.pop((user_id, session_id), None)
        self._items[(user_id, session_id)] = RetryOffer(plan_id, decision, time.monotonic())
        while len(self._items) > self.max_entries:
            self._items.popitem(last=False)

    def forget(self, user_id: str, session_id: str) -> int:
        """Drop the offer of this chat (the chat was deleted)."""
        return int(self._items.pop((user_id, session_id), None) is not None)

    def take(self, user_id: str, session_id: str | None) -> RetryOffer | None:
        item = self._items.pop((user_id, session_id or ""), None)
        if item is None or time.monotonic() - item.at > self.ttl:
            return None
        return item


@dataclass
class RetryTurn:
    """What a recognised "try again" (or the yes after an explanation) turns this request into. Exactly one of
    ``plan`` (rerun), ``planning_goal`` (plan again) or ``explain`` (a reply, nothing runs) is set."""

    choice: RetryChoice
    parent_plan_id: str
    plan: Any = None  # the rerun Plan (version N+1, kind retry)
    prior: dict[str, dict[str, Any]] = field(default_factory=dict)  # step id -> carried output of a completed step
    adopted: dict[str, str] = field(default_factory=dict)  # step id -> runtime task an earlier run still owns
    planning_goal: str | None = None
    explain: str | None = None
    parent_request_id: str | None = None  # the request that ran the failed plan (its trace is linked, PAI-OBS-009)
