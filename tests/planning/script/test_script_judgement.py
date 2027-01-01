"""The hints a script gets that answers a question of judgement with a word, or asks what it read (PAI-ORCH-044, 7)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from pai.common.enums.planning import PlanLanguage
from pai.planning.planner import Planner
from pai.planning.script.author import MAX_CORRECTIONS, ScriptAuthor
from pai.planning.script.calls import CallLog
from pai.planning.script.history import ScriptSoFar, WrittenAgain
from pai.planning.script.judgement import answer_in_question, invented_criterion
from pai.planning.script.record import SCRIPT_KEY
from pai.planning.staging import OFFER_CONTINUE_CONTEXT_KEY
from tests.planning.live import fleet, harness
from tests.planning.script.kit import program
from tests.planning.script.test_script_author import Model

A = "/var/log/app.log"
GOAL = f"which looks worst, {A} or /var/log/web.log on the server"
COUNTED = f'print(server.grep_count("ERROR", "{A}"))'
READ = f'print(server.cat("{A}"))\nmore("which looks worst")'
WRONG = f'print(server.grep_count("ERROR", "{A}").nme)'
HINT = "the goal needs a judgement"


@pytest.mark.parametrize(
    "script",
    [
        COUNTED,
        f'import re\nprint(re.findall(r"ERROR|FATAL", server.cat("{A}")))',
        f'print(server.cat("{A}").count("ERROR"))',
        f'if "ERROR" in server.cat("{A}"):\n    print("bad")',
        f'if "ERROR" not in server.cat("{A}"):\n    print("fine")',
    ],
)
def test_a_word_the_user_never_said_is_an_invented_criterion(script: str) -> None:
    found = invented_criterion(program(script), GOAL)
    assert found is not None
    assert "ERROR" in found[0]


@pytest.mark.parametrize(
    ("script", "said"),
    [
        (f'print(server.grep_count("FATAL", "{A}"))', f"how many errors has {A}"),  # asks for no judgement
        (COUNTED, f"which looks worst, the log with more ERROR lines? {A}"),  # the user's own criterion
        (f'print(server.cat("{A}").count(","))', GOAL),  # no word
        (f'print(server.cat("{A}").split("ERROR"))', GOAL),  # does not search
        (f'print(len(server.cat("{A}")) > 10)', GOAL),
        (f'word = "ERROR"\nprint(server.grep_count(word, "{A}"))', GOAL),  # only what is written out is looked at
    ],
)
def test_anything_else_is_none(script: str, said: str) -> None:
    assert invented_criterion(program(script), said) is None


RESULTS = '- c1 (files.list {"path": "/a"}) returned: {"items": [{"name": "inv-001.txt"}, {"name": "inv-002.txt"}]}'


@pytest.mark.parametrize(
    ("script", "name"),
    [
        ('ask("Which invoice is meant? (e.g. inv-002.txt)")', "inv-002.txt"),
        ('n = 1\nask(f"Is it inv-002.txt or another of the {n}?")', "inv-002.txt"),
        ('ask("Which one: inv-001.txt or inv-002.txt?")', None),  # a choice
        ('ask("Which invoice is meant?")', None),
        ('ask("Do you mean inv-777.txt?")', None),  # nobody returned that
        ('print("inv-002.txt is from Acme")', None),
    ],
)
def test_a_question_that_holds_its_answer(script: str, name: str | None) -> None:
    found = answer_in_question(program(script), RESULTS)
    assert (found[0] if found else None) == name


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def planner(tmp_path_factory: pytest.TempPathFactory) -> AsyncIterator[Planner]:
    made = await fleet.build_fleet_planner(tmp_path_factory.mktemp("fleet"), "keywords")
    made.plan_language = PlanLanguage.SCRIPT
    yield made


async def _written(planner: Planner, *scripts: str, goal: str = GOAL, stages: bool = True) -> tuple[str, list[str]]:
    """The script the planner took, and what the model was told in between."""
    model = planner.goal_decomposer.llm = Model(*(f"```python\n{text}\n```" for text in scripts))
    context = {"user_id": harness.USER_ID, "session_id": "s", "source_device_id": fleet.LAPTOP}
    if stages:
        context |= {OFFER_CONTINUE_CONTEXT_KEY: True, "max_stages": 2}
    plan = await planner.create_plan(goal, context)
    return plan.metadata[SCRIPT_KEY]["text"], [asked[-1].content for asked in model.asked[1:]]


@pytest.mark.asyncio(loop_scope="module")
async def test_the_model_is_told_to_read(planner: Planner) -> None:
    text, told = await _written(planner, COUNTED, READ)
    assert text == READ
    assert len(told) == 1
    assert HINT in told[0]


@pytest.mark.asyncio(loop_scope="module")
async def test_it_is_told_once(planner: Planner) -> None:
    """A model that keeps its script has it its way."""
    text, told = await _written(planner, COUNTED, COUNTED)
    assert text == COUNTED
    assert len(told) == 1


@pytest.mark.asyncio(loop_scope="module")
async def test_it_goes_along_with_other_mistakes(planner: Planner) -> None:
    text, told = await _written(planner, WRONG, READ)
    assert text == READ
    assert "nme" in told[0]


@pytest.mark.asyncio(loop_scope="module")
async def test_a_hint_never_costs_the_script(planner: Planner) -> None:
    """What comes after the hint is wrong to the end: the script before it was fine and is used."""
    text, _ = await _written(planner, COUNTED, *[WRONG] * MAX_CORRECTIONS)
    assert text == COUNTED


@pytest.mark.asyncio(loop_scope="module")
async def test_no_hint_for_the_last_script(planner: Planner) -> None:
    text, told = await _written(planner, *["print(nothing)"] * MAX_CORRECTIONS, COUNTED)
    assert text == COUNTED
    assert not any(HINT in one for one in told)


@pytest.mark.asyncio(loop_scope="module")
async def test_no_hint_when_nothing_can_follow(planner: Planner) -> None:
    text, told = await _written(planner, COUNTED, stages=False)
    assert text == COUNTED
    assert told == []


@pytest.mark.asyncio(loop_scope="module")
async def test_after_reading_it_decides_itself(planner: Planner) -> None:
    """It read the texts and still counts a word: told once to write its own verdict."""
    verdict = 'print("app.log looks worst")'
    model = planner.goal_decomposer.llm = Model(f"```python\n{COUNTED}\n```", f"```python\n{verdict}\n```")
    so_far = ScriptSoFar(
        script=READ,
        results="- c1 (files.read) returned: ok",
        calls=CallLog(),
        next_call=2,
        reason=WrittenAgain.ASKED_FOR_MORE,
    )
    context = {"user_id": harness.USER_ID, "session_id": "s", "source_device_id": fleet.LAPTOP}
    written = await ScriptAuthor(planner.goal_decomposer).write(GOAL, context, None, so_far)
    assert written.text == verdict
    assert "you have read the texts, so decide yourself" in model.asked[1][-1].content
