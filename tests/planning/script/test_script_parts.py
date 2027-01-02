"""A script that got the first part of a list does not say that it is all (PAI-ORCH-047, step 4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pai.common.extent import size_words
from pai.orchestration.script_reply import SaidAs, answer_of
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.calls import CallLog
from pai.planning.script.history import shown_results
from pai.planning.script.parts import part_words, wanted_a_part
from pai.planning.script.runner import ScriptRunner
from pai.planning.script.shell_names import FILE_TEXT, ResultView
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


def _read(returned: int, size: int) -> dict[str, Any]:
    return {"ok": True, "content": "x", "size": size, "part": True, "returned_bytes": returned, "truncated": False}


@pytest.mark.parametrize(
    ("outputs", "words"),
    [
        ([_read(250_000, 12_400_000)], "the first 250 KB of 12.4 MB"),
        ([_read(249_999, 249_999)], ""),
        ([_read(250_000, 2_000_000), _read(250_000, 3_000_000), _read(900, 900)], "the start of 2 of 3 files, 500 KB of 5 MB"),
        ([{"content": "x", "truncated": True}], "the rest was cut off"),
        ([{"content": "x", "truncated": True}, _read(900, 900)], "cut off in 1 of 2 results"),
    ],
)
def test_how_much_of_a_file_was_read(outputs: list[Any], words: str) -> None:
    assert part_words(FILE_TEXT, outputs) == words


@pytest.mark.parametrize(
    ("size", "words"), [(0, "0 bytes"), (999, "999 bytes"), (250_000, "250 KB"), (12_400_000, "12.4 MB"), (3 * 10**9, "3 GB")]
)
def test_a_size_in_words(size: int, words: str) -> None:
    assert size_words(size) == words


def test_the_model_is_told_that_a_text_is_only_the_start_of_the_file() -> None:
    entry = {"spec_id": "c1", "capability": "files.read", "success": True, "output": _read(250_000, 12_400_000)}
    assert "returned (the first 250 KB of 12.4 MB; what is not in it" in shown_results([entry], CallLog())
    assert "returned: " in shown_results([{**entry, "output": _read(9, 9)}], CallLog())
