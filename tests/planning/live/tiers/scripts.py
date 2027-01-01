"""Scores plans written as scripts (``PAI_LIVE_PLAN_LANGUAGE=script``, PAI-ORCH-044).

The request is planned the way PAI does it with ``orchestration.plan_language: script``: a script first, and JSON for what
scripts cannot do yet. Scored are the steps of the finished plan: tools, devices, nothing forbidden, whether it asks.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from pai.common.enums.planning import PlanLanguage
from pai.planning.goal_decomposer import CHAT_ASK_CAPABILITY_ID, CHAT_CAPABILITY_IDS
from pai.planning.models import Plan
from pai.planning.script.record import SCRIPT_KEY
from pai.planning.script.shell_names import LEFT_OUT
from tests.planning.live import fleet
from tests.planning.live.tiers.spec import Code, Expect, Failure

SCRIPT_ROUTE = "planner_script"


def writes_scripts() -> bool:
    """Whether the live runs plan with scripts."""
    return os.environ.get("PAI_LIVE_PLAN_LANGUAGE", PlanLanguage.JSON) == PlanLanguage.SCRIPT


@dataclass(frozen=True)
class ScriptStep:
    """One step of the plan: the capability and the id of its device (None: it needs none)."""

    capability: str
    device_id: str | None


async def plan_script(planner: Any, goal: str, context: dict[str, Any], expect: Expect) -> tuple[str, list[Failure]]:
    """Plan and score one request. Returns what was planned, as text, and what is wrong with it."""
    planner.plan_language = PlanLanguage.SCRIPT
    planner.script_changing_loops = True
    plan: Plan = await planner.create_plan(goal, context)
    steps = [
        ScriptStep(task.capability or "", task.preferred_device)
        for task in plan.tasks
        if task.capability not in CHAT_CAPABILITY_IDS
    ]
    asks = any(task.capability == CHAT_ASK_CAPABILITY_ID for task in plan.tasks)
    return _shown(plan), _score(expect, steps, asks)


def _shown(plan: Plan) -> str:
    """The script, or the steps of a plan that is none. The first line says which."""
    if SCRIPT_KEY in plan.metadata:
        return f"# script\n{plan.metadata[SCRIPT_KEY]['text']}"
    steps = "\n".join(f"{task.capability} {task.parameters}" for task in plan.tasks)
    return f"# {'a script without steps' if plan.metadata.get('planner') == 'script' else 'json'}\n{steps}"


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
