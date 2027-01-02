"""Which parts a request needs (PAI-MEM-013 5.4), and that such a request is not answered as small talk."""

from __future__ import annotations

import pytest

from pai.orchestration.fast_route import FastRouter, TurnRoute
from pai.situation.models import SituationPart
from pai.situation.select import POINTED_PARTS, asks_about_now, wanted_parts


@pytest.mark.parametrize(
    "goal",
    ["is anything wrong?", "What is going on?", "what did I miss", "is everything ok?", "what's running right now"],
)
def test_an_overview_question_wants_everything(goal: str):
    assert wanted_parts(goal) == frozenset(SituationPart)


@pytest.mark.parametrize(
    "goal",
    [
        "stop it",
        "Stop that one, please",
        "how is it going?",
        "how's the other one doing",
        "is it done yet?",
        "can you cancel it",
    ],
)
def test_pointing_at_something_wants_what_can_be_running(goal: str):
    assert wanted_parts(goal) == POINTED_PARTS


@pytest.mark.parametrize(
    "goal",
    [
        "list my downloads",
        "what's up",
        "how are you",
        "what is going on in Ukraine?",
        "stop it from sleeping tonight",
        "download the report and email it",
        "is it true that cats sleep a lot?",
        "how is this pronounced",
    ],
)
def test_other_requests_need_no_picture(goal: str):
    assert not asks_about_now(goal) and wanted_parts(goal) == frozenset()


def test_a_shown_tool_brings_its_part():
    assert wanted_parts("add milk", ["todo.", "watch", "files"]) == {SituationPart.TODOS, SituationPart.WATCHES}


def test_such_a_request_is_planned_only_while_the_picture_is_on():
    router = FastRouter(llm=object())
    assert router.quick("how's it going?") == (TurnRoute.CHAT, "rule")
    router.looks_now = lambda: True
    assert router.quick("how's it going?") == (TurnRoute.ACT, "rule")
    assert router.quick("what did I miss") == (TurnRoute.ACT, "rule")
    assert router.quick("how are you") == (TurnRoute.CHAT, "rule")
