"""Scores plans written as scripts (``PAI_LIVE_PLAN_LANGUAGE=script``, PAI-ORCH-044).

A script is not compiled yet, so only what its text shows is scored: the tools it calls, the device of each call, nothing
forbidden, and whether it asks. That is what the trial of PAI-ORCH-042 scored, so the numbers compare.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from pai.planning.script.author import ScriptAuthor, ScriptNotWritten, WrittenScript
from pai.planning.script.program import NameKind
from pai.planning.script.reader import read_script
from pai.planning.script.shell_names import LEFT_OUT
from tests.planning.live import fleet
from tests.planning.live.tiers.spec import Code, Expect, Failure

SCRIPT_ROUTE = "planner_script"
_SCHEDULE = "schedule.create"


def writes_scripts() -> bool:
    """Whether the live runs plan with scripts."""
    return os.environ.get("PAI_LIVE_PLAN_LANGUAGE", "json") == "script"


@dataclass(frozen=True)
class ScriptStep:
    """One call of a script: the capability and the id of its device (None: it needs none)."""

    capability: str
    device_id: str | None


async def plan_script(planner: Any, goal: str, context: dict[str, Any], expect: Expect) -> tuple[str, list[Failure]]:
    """Write and score one script. Returns its text and what is wrong with it."""
    try:
        written = await ScriptAuthor(planner.goal_decomposer).write(goal, context)
    except ScriptNotWritten as refused:
        return "", [Failure(Code.PLANNER_ERROR, str(refused)[:300])]
    steps, asks = _steps_of(written)
    return written.text, _score(expect, steps, asks)


def _steps_of(written: WrittenScript) -> tuple[list[ScriptStep], bool]:
    reading = read_script(written.program, written.catalogue)
    steps = [ScriptStep(call.capability, call.found.device.id if call.found.device else None) for call in reading.calls]
    later = [ref for ref in written.program.references.values() if ref.kind is NameKind.SCHEDULE]
    return [*steps, *(ScriptStep(_SCHEDULE, None) for _ in later)], reading.asked


def _score(expect: Expect, steps: list[ScriptStep], asks: bool) -> list[Failure]:
    used = {step.capability for step in steps}
    # Counting, dates and formatting are plain Python in a script: there is no tool for them on purpose.
    python_does = [any_of for any_of in expect.uses if all(name.startswith(LEFT_OUT) for name in any_of)]
    if expect.asks:
        return [] if asks and not steps else [Failure(Code.SHOULD_HAVE_ASKED, ", ".join(sorted(used)))]
    if asks and not steps and expect.uses:
        return [Failure(Code.ASKED_INSTEAD, "the script only asks")]
    if expect.chat_only:
        return [Failure(Code.TOOLS_FOR_CHAT, ", ".join(sorted(used)))] if steps or asks else []
    bad = [
        Failure(Code.MISSING_CAPABILITY, "|".join(any_of))
        for any_of in expect.uses
        if any_of not in python_does and not used & set(any_of)
    ]
    forbidden = [name for name in used if name in expect.forbids or name.startswith(expect.forbids_prefix or ("\0",))]
    bad += [Failure(Code.FORBIDDEN_CAPABILITY, name) for name in sorted(forbidden)]
    for capability, device in expect.on_device:
        mine = [step.device_id for step in steps if step.capability == capability]
        if mine and fleet.BY_KEY[device] not in mine:
            bad.append(Failure(Code.WRONG_DEVICE, f"{capability} runs on {mine[0]}, not on the {device}"))
    return bad
