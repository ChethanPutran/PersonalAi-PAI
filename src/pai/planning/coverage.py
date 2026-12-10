"""Does the plan contain the kind of step the goal asks for?

A deterministic check (no model) that catches the plan that does only the first half of a goal: "open the page,
summarize it and save it in a file" planned as just ``browser.navigate``. The verifier reports a gap as an issue, so
a plan that cannot do what was asked is never executed and never reported as done.

Deliberately narrow: each rule needs unmistakable wording in the goal AND the absence of every capability that could
do the job. Anything doubtful passes (the reply step also refuses to claim work that did not run).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, List, Pattern, Tuple

from pai.planning.models import TaskSpec

CHAT_CAPABILITY = "chat.reply"
CHAT_ASK_CAPABILITY = "chat.ask"
CHAT_CAPABILITIES = (CHAT_CAPABILITY, CHAT_ASK_CAPABILITY)


@dataclass(frozen=True)
class CoverageRule:
    name: str
    wanted: Pattern[str]                 # wording in the goal that asks for this kind of step
    capabilities: Tuple[str, ...]        # any one of these satisfies it
    issue: str


_SAVE_VERB = r"(?:save|saved|saving|write|store|put|export|dump|persist)"
_SAVE_TARGET = r"(?:file|folder|director(?:y|ies)|disk|path|/[\w.~-]+)"

RULES: Tuple[CoverageRule, ...] = (
    CoverageRule(
        name="save_to_file",
        # "save ... in a file", "write it to /tmp/x", "store the summary under /home/pai/..." (same sentence-ish span)
        wanted=re.compile(rf"\b{_SAVE_VERB}\b[^.\n]{{0,120}}?(?:{_SAVE_TARGET})", re.I),
        capabilities=("files.write", "artifact.create", "files.copy", "files.move", "transfer.send", "shell.exec"),
        issue=("The goal asks to save something to a file or folder, but no step in the plan writes a file "
               "(expected one of: files.write, artifact.create, transfer.send). Plan the write as its own step."),
    ),
)


def coverage_issues(goal: str, tasks: Iterable[TaskSpec]) -> List[str]:
    """Issues for every rule the goal triggers that the plan does not cover. Empty = nothing to report."""
    text = (goal or "").strip()
    task_list = list(tasks)
    if not text or not task_list:
        return []
    # A plan that only asks the user a question is an honest answer: nothing is claimed, nothing runs.
    tool_tasks = [t for t in task_list if t.capability and t.capability not in CHAT_CAPABILITIES]
    if not tool_tasks and all(t.capability == CHAT_ASK_CAPABILITY for t in task_list):
        return []
    have = {t.capability for t in tool_tasks}
    return [r.issue for r in RULES if r.wanted.search(text) and not have.intersection(r.capabilities)]


_DEVICE_PREPOSITION = r"(?:in|on|at|to|into|onto|from|using|via|with|inside)"


def device_issues(goal: str, tasks: Iterable[TaskSpec], devices: Iterable[dict]) -> List[str]:
    """The goal names one of the user's devices ("save it in catanzaro") but no step is set to run there.

    ``devices`` are ``{"id", "name"}`` dicts (online devices). A device counts as named only after a preposition
    ("in/on/at ... <name>"), whole words, case-insensitive, so a name inside other words never matches. One step set to
    the device is enough: the user may have named it for just the part that matters (where the file goes)."""
    text = (goal or "").strip()
    tool_tasks = [t for t in tasks if t.capability and t.capability not in CHAT_CAPABILITIES]
    if not text or not tool_tasks:
        return []
    out: List[str] = []
    for d in devices or []:
        name = " ".join(str(d.get("name") or "").split())
        if len(name) < 3:
            continue
        pattern = rf"\b{_DEVICE_PREPOSITION}\s+(?:my\s+|the\s+)?{re.escape(name)}(?![\w-])"
        if re.search(pattern, text, re.I) and not any(t.preferred_device == d.get("id") for t in tool_tasks):
            out.append(f'The goal names the device "{name}", but no step is set to run on it. Add "device": "{name}" '
                       f"to the step(s) that must run there, and choose capabilities that device offers (see DEVICES).")
    return out
