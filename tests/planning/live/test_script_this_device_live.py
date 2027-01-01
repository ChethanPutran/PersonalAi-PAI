"""A real model plans goals that say "this device" (PAI-ORCH-045, section 6). Nothing runs.

Deselected by default. Run: ``PAI_LIVE_LLM_URL=... PAI_LIVE_LLM_API_KEY=... .venv/bin/python -m pytest
tests/planning/live/test_script_this_device_live.py -m live_llm -q -o addopts=""``. The prompt is changed for the goals of
``CASES`` only; those of ``HELD_OUT`` show whether it holds for others.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
import pytest_asyncio

from pai.common.enums.planning import PlanLanguage
from pai.planning.models import Plan
from pai.planning.planner import Planner
from pai.planning.script.this_device import Unclear
from tests.planning.live import fleet, harness

pytestmark = pytest.mark.live_llm


def _way(source: str, to: str) -> str:
    """From which device to which, by their names: a transfer runs on neither of them."""
    return f"{fleet.NAMES[source]} to {fleet.NAMES[to]}"


@dataclass(frozen=True)
class Case:
    """A goal, the device it is said on, and what has to come of it: calls on devices, or a question."""

    name: str
    goal: str
    said_on: str | None
    calls: frozenset[tuple[str, str | None]] = frozenset()  # capability and device
    asked: Unclear | None = None


CASES = [
    Case(
        "downloads_here",
        "what are the three biggest files in the downloads of this device?",
        fleet.PHONE,
        frozenset({("files.list", fleet.PHONE)}),
    ),
    Case(
        "lights_on",
        "turn on the flashlight of this phone",
        fleet.PHONE,
        frozenset({("flashlight.set", fleet.PHONE)}),
    ),
    Case(
        "send_here",
        "send /data/pai/reports/march.pdf from my server to this laptop",
        fleet.LAPTOP,
        frozenset({("transfer.send", _way(fleet.SERVER, fleet.LAPTOP))}),
    ),
    Case(
        "send_from_here",
        "send /storage/emulated/0/Pictures/cat.jpg from this phone to my laptop",
        fleet.PHONE,
        frozenset({("transfer.send", _way(fleet.PHONE, fleet.LAPTOP))}),
    ),
    Case(
        "picture_here",
        "take a screenshot of this laptop and tell me what it shows",
        fleet.LAPTOP,
        frozenset({("screen.capture", fleet.LAPTOP), ("image.describe", None)}),
    ),
    Case(
        "my_phone",
        "list the pictures on my phone",
        fleet.LAPTOP,
        frozenset({("files.list", fleet.PHONE)}),
    ),
    Case("web", "list the downloads on this device", None, asked=Unclear.UNKNOWN),
    Case("other_kind", "list the downloads on this laptop", fleet.PHONE, asked=Unclear.OTHER_KIND),
    Case("cannot", "which containers are running on this device?", fleet.PHONE, asked=Unclear.CANNOT),
    Case("no_this", "which containers are running?", fleet.LAPTOP, frozenset({("docker.ps", fleet.SERVER)})),
]
HELD_OUT = [
    Case(
        "screenshot",
        "take a screenshot of this computer and describe what is on it",
        fleet.LAPTOP,
        frozenset({("screen.capture", fleet.LAPTOP)}),
    ),
    Case(
        "from_here",
        "copy the file /storage/emulated/0/Documents/list.txt from this phone to my laptop",
        fleet.PHONE,
        frozenset({("transfer.send", _way(fleet.PHONE, fleet.LAPTOP))}),
    ),
    Case("web_laptop", "delete the file notes.tmp in the documents of this laptop", None, asked=Unclear.UNKNOWN),
    Case("no_contacts", "find Anna in the contacts on this device", fleet.LAPTOP, asked=Unclear.CANNOT),
]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def fleet_planner(tmp_path_factory: pytest.TempPathFactory) -> Planner:
    made = await fleet.build_fleet_planner(tmp_path_factory.mktemp("fleet"), "keywords")
    made.plan_language = PlanLanguage.SCRIPT
    return made


def fits(case: Case, plan: Plan) -> bool:
    """Whether the plan does what the goal says, on the device it means."""
    if plan.metadata.get("planner") != "script":
        return False
    if case.asked is not None:
        return plan.metadata.get("asked") == case.asked
    made = {(task.capability, task.preferred_device) for task in plan.tasks}
    made |= {
        ("transfer.send", f"{task.parameters['from_device']} to {task.parameters['to_device']}")
        for task in plan.tasks
        if task.capability == "transfer.send"
    }
    return case.calls <= made


@pytest.mark.parametrize("case", [*CASES, *HELD_OUT], ids=lambda case: case.name)
@pytest.mark.asyncio(loop_scope="module")
async def test_this_device_is_the_one_the_goal_is_said_on(case: Case, fleet_planner: Planner) -> None:
    """Three tries: one answer of a model is a sample."""
    context = {"user_id": harness.USER_ID, "session_id": "s", "source_device_id": case.said_on}
    plans = [await fleet_planner.create_plan(case.goal, dict(context)) for _ in range(3)]
    shown = [(plan.metadata, [task.to_dict() for task in plan.tasks]) for plan in plans]
    assert sum(fits(case, plan) for plan in plans) >= 2, shown
