"""A real model writes the worded steps of skills as scripts, each from what the steps before returned (PAI-ORCH-044,
section 7). Simulated devices.

Deselected by default. Run: ``PAI_LIVE_LLM_URL=... PAI_LIVE_LLM_API_KEY=... .venv/bin/python -m pytest
tests/planning/live/test_skill_steps_live.py -m live_llm -q -o addopts=""``
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
import pytest_asyncio

from pai.common.enums.planning import PlanLanguage
from pai.planning.planner import Planner
from tests.orchestration.test_skill_steps_as_scripts import Ran, run_skill
from tests.planning.live import fleet
from tests.planning.live.test_script_looks_first_live import INVOICES, Office
from tests.planning.script.world import LOGS

pytestmark = pytest.mark.live_llm


class Site(Office):
    """Here a container can also be stopped and started, and a file sent to a folder."""

    def transfer_send(self, device: None, path: str, to_device: str, from_device: str, **_: Any) -> dict[str, Any]:
        return super().transfer_send(device, path, to_device, from_device)

    def docker_stop(self, _device: str, container: str) -> dict[str, Any]:
        return {"container": container}

    def docker_start(self, device: str, container: str) -> dict[str, Any]:
        return self.docker_restart(device, container)


@dataclass(frozen=True)
class Case:
    """The steps of a skill, and what has to be so at the end."""

    name: str
    steps: list[dict[str, Any] | str]
    reached: Callable[[Office, Ran], bool]


def _calls(world: Office, capability: str) -> list[dict[str, Any]]:
    return [spec.parameters for spec in world.specs.values() if spec.capability == capability]


CASES = [
    Case(
        "the_biggest_of_a_listing",
        [f"List the logs in {LOGS} on my server", "Show the last 5 lines of the biggest one"],
        lambda world, _: [one["path"] for one in _calls(world, "files.read")] == [f"{LOGS}/app.log"],
    ),
    Case(
        "after_a_fixed_step",
        [{"do": "docker.ps", "with": {"all": True}}, "Restart the container that is not up"],
        lambda world, _: world.restarted == ["web"],
    ),
    Case(
        "judge_then_act",
        [
            f"Read the logs in {LOGS} on my server",
            "Say in one sentence which log reports the most serious problem",
            "Send that sentence to my phone as a notification",
        ],
        lambda world, _: len(world.notified) == 1 and "billing" in " ".join(world.notified[0]).lower(),
    ),
    Case(
        "a_file_found_by_its_text",
        [f"Read the invoices in {INVOICES} on my server", "Copy the invoice from Acme to my phone"],
        lambda world, _: [path for _, path, _ in world.sent] == [f"{INVOICES}/inv-002.txt"],
    ),
    Case(
        "nothing_to_do",
        [f"List the logs in {LOGS} on my server", "Delete those bigger than 1 GB, if there are any"],
        lambda world, _: not world.made,
    ),
    Case(
        "a_sum_and_a_note",
        [f"Read the invoices in {INVOICES} on my server", "Save a note called Invoices with the total of all of them"],
        lambda world, _: len(world.notes) == 1 and "209" in world.notes[0][1],
    ),
]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def fleet_planner(tmp_path_factory: pytest.TempPathFactory) -> Planner:
    made = await fleet.build_fleet_planner(tmp_path_factory.mktemp("fleet"), "keywords")
    made.plan_language = PlanLanguage.SCRIPT
    return made


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
@pytest.mark.asyncio(loop_scope="module")
async def test_the_steps_build_on_each_other(case: Case, fleet_planner: Planner) -> None:
    """Three tries: one answer of a model is a sample."""
    good, seen = 0, []
    for _ in range(3):
        world = Site()
        ran = await run_skill(fleet_planner, case.steps, world)
        good += set(ran.steps) == {"done"} and case.reached(world, ran)
        seen.append((ran.steps, world.calls, ran.said, [p.metadata.get("script", {}).get("text") for p in ran.plans]))
    assert good >= 2, seen
