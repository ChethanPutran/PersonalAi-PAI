"""Try one stage before asking (design PAI-ORCH-034, section 4.5).

When the planner is about to replace a plan with a question only because a value can come from a result (which file
the listing would show, the text an earlier step would return), and the request's strategy offers `plan.continue`, it
plans once more with the note below: plan ONLY the read-only steps that find the value, end with `plan.continue`, and
plan the rest from what they found (planning/staging.py). The question is asked only when that attempt fails too.

The probe stage runs before the user has seen anything, so it may hold only steps that read and never ask first
(`PROBE_CAPABILITY_IDS`, below HIGH static risk, no declared confirmation). Everything else about staged planning is
unchanged: stage results reach the next planner call as untrusted data and taint every task of the next stage. Pure
functions here, no I/O and no model.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pai.common.enums.permission import RiskLevel
from pai.orchestration.builtin_metadata import is_read_only
from pai.planning.models import TaskSpec
from pai.planning.staging import CONTINUE_CAPABILITY_ID
from pai.security.risk.registry import classify_risk

#: Found in the note below; how a later attempt of the same request knows the stage-first try was already made.
STAGE_FIRST_MARK = "is only known after a step has run"

#: Capabilities that only read the user's own data or compute from the plan, never change anything and never ask first.
#: The allow-list is the rule (a new reader is not a probe step until it is listed here); each must also stay below HIGH
#: in the static risk registry and declare no confirmation, so a manifest or registry change can only remove one.
PROBE_CAPABILITY_IDS = frozenset(
    {
        # files (desktop, phone, server plugins share the ids)
        "files.list",
        "files.stat",
        "files.read",
        "files.read_many",
        "files.grep",
        "files.hash",
        "files.count",
        "files.grep_groups",
        "files.diff",
        "files.du",
        # server health, repositories, containers (read-only ones)
        "system.info",
        "system.cpu",
        "system.memory",
        "system.disk",
        "service.status",
        "git.status",
        "git.branch",
        "git.log",
        "git.diff",
        "git.show",
        "docker.ps",
        "docker.stats",
        # web search built-ins (the URL readers that fetch a page ask first, so they are not here)
        "web.search",
        "web.search_news",
        "research.search_papers",
        "research.search_scholar",
        # pure-code built-ins
        "data.select",
        "text.format",
        "text.render_list",
        "time.now",
        "time.convert",
        "calc.eval",
        "device.list",
        "task.list",
        "schedule.list",
        "todo.list",
    }
)


def only_reads(capability: str) -> bool:
    """On the allow-list above, or a reading tool of a connected service."""
    return capability in PROBE_CAPABILITY_IDS or is_read_only(capability)


_TOO_RISKY = frozenset({RiskLevel.HIGH, RiskLevel.CRITICAL})


def stage_first_feedback(what: str) -> str:
    """The correction note for the stage-first attempt. ``what`` names the value that only a result can give."""
    return (
        f"Do not ask the user and do not write it yourself: {what} {STAGE_FIRST_MARK}. Plan ONLY the read-only steps "
        "that find it (list, read, search, select: nothing that writes, sends, deletes, runs a command or asks for "
        f"approval), then end the plan with `{CONTINUE_CAPABILITY_ID}` (a short `reason`, `depends_on` the last finding "
        "step) and no chat.reply. After those steps ran you will see their results and plan the rest with the real "
        "values."
    )


def tried_stage_first(feedback: Iterable[Any]) -> bool:
    """True when this request's planner feedback already carried the stage-first note."""
    return any(STAGE_FIRST_MARK in str(f) for f in feedback or ())


def probe_problems(tasks: Iterable[TaskSpec], entries: Mapping[str, Mapping[str, Any]] | None = None) -> list[str]:
    """Steps of a stage-first plan that may not run before the user is asked anything. Empty = the plan may run.

    ``entries``: the capability descriptions the planner was offered (capability id -> entry with
    ``requires_confirmation``), when known. chat.* and the `plan.continue` marker are not steps of the probe."""
    out: list[str] = []
    for t in tasks:
        cap = t.capability or ""
        if cap == CONTINUE_CAPABILITY_ID or cap.startswith("chat."):
            continue
        entry = (entries or {}).get(cap) or {}
        if (
            not only_reads(cap)
            or classify_risk(cap) in _TOO_RISKY
            or bool(entry.get("requires_confirmation"))
        ):
            out.append(f"{t.id} ({cap or 'no capability'})")
    return out
