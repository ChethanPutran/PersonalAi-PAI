"""A script that got the first part of a list does not say that it is all (PAI-ORCH-047, step 4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pai.orchestration.script_reply import SaidAs, answer_of
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.parts import wanted_a_part
from pai.planning.script.runner import ScriptRunner
from pai.planning.script.shell_names import ResultView
from tests.planning.live.execution.world import Home
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_compile import compiled
from tests.planning.script.world import run


@pytest.fixture
async def inputs(tmp_path: Path) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path)


def _home(root: Path, notes: int) -> Home:
    home = Home(root=root)
    for number in range(notes):
        home.notes_create(None, title=f"Note {number}", body="tea")
    return home


@pytest.mark.parametrize(
    ("notes", "call", "said"),
    [
        (12, "notes.list()", SaidAs.REPLY),  # all of them
        (30, "notes.list()", SaidAs.REPLY),  # the tool gives 20 by itself: without a limit PAI asks for all
        (230, "notes.list()", SaidAs.MATERIAL),  # more than one call can give
        (30, "notes.list(limit=5)", SaidAs.REPLY),  # five were asked for
        (30, "notes.list(limit=200)", SaidAs.REPLY),  # all of them
        (230, "notes.list(limit=200)", SaidAs.MATERIAL),  # who asks for the most there is wants all
    ],
)
async def test_a_number_of_a_part_is_not_the_answer(
    notes: int, call: str, said: SaidAs, inputs: PlanningInputs, tmp_path: Path
) -> None:
    script = compiled(f'print(f"You have {{len({call}["notes"])}} notes.")', inputs)
    ran = await run(script, _home(tmp_path, notes))
    outcome: Any = type("Run", (), {})()
    outcome.tool_tasks, outcome.failed, outcome.handled = script.tasks, [], []
    outcome.outcomes = ran.result.outcomes
    answer = await answer_of(ScriptRunner.from_record(script.record), outcome, not_done=False)
    assert answer.said_as is said


@pytest.mark.parametrize(
    ("parameters", "largest", "part"),
    [
        ({}, 200, False),
        ({"limit": 5}, 200, True),
        ({"limit": 200}, 200, False),
        ({"limit": 500}, 200, False),
        ({"limit": 5}, 0, True),  # a tool that does not say how much it takes
        ({"limit": 200, "head": 10}, 200, True),
        ({"tail": 10}, 0, True),
        ({"query": "tea"}, 200, False),
    ],
)
def test_what_a_call_asks_for(parameters: dict[str, Any], largest: int, part: bool) -> None:
    assert wanted_a_part(parameters, ResultView(largest_limit=largest)) is part
