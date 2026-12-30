"""ISS-0493: a reply-only "I can't" is checked once when tools were chosen for the request."""

import json

import pytest

from pai.planning import goal_decomposer as gd
from pai.planning.false_refusal import chosen_for_request, refusal_feedback
from pai.planning.models import TaskSpec
from tests.planning.test_capability_select import _decomposer, _plan, _spans

REFUSAL = "I can't take photos or send messages directly with the tools I have available. Here is a summary: ..."


def _reply(text):
    return json.dumps(
        [{"id": "task_1", "name": "Replying", "capability": "chat.reply", "parameters": {"answer": text}}]
    )


def _tasks(text, capability="chat.reply"):
    return [TaskSpec(id="task_1", name="x", capability=capability, parameters={"answer": text})]


@pytest.mark.parametrize(
    "text",
    [
        REFUSAL,
        "I can\u2019t send files to your phone.",
        "Sorry, I'm not able to do that.",
        "I don't have a tool for this.",
        "Unfortunately I am unable to open it.",
    ],
)
def test_a_refusal_with_tools_at_hand_is_questioned(text):
    assert "notifications.send" in refusal_feedback(_tasks(text), ["notifications.send"])


@pytest.mark.parametrize(
    "tasks,chosen",
    [
        (_tasks(REFUSAL), []),  # nothing was chosen for it: the refusal is right
        (_tasks("The capital of France is Paris."), ["maps.geocode"]),
        (_tasks("Here is your summary. " + "word " * 60 + "I can't say more."), ["notifications.send"]),
        (_tasks(REFUSAL) + _tasks("x", "camera.capture"), ["notifications.send"]),  # it acts
        (_tasks(REFUSAL, "chat.ask"), ["notifications.send"]),  # a question is an honest answer
        ([], ["notifications.send"]),
    ],
)
def test_everything_else_is_left_alone(tasks, chosen):
    assert refusal_feedback(tasks, chosen) is None


def test_tools_always_offered_or_kept_from_the_last_request_are_not_chosen_for_this_one():
    selected = ["chat.reply", "shell.exec", "web.search_news", "notifications.send"]
    assert chosen_for_request(selected, sticky=["web.search_news"]) == ["notifications.send", "shell.exec"]


async def test_the_planner_is_asked_once_more_and_then_believed(monkeypatch):
    prompts: list = []
    d = _decomposer(monkeypatch, [_reply(REFUSAL), _reply(REFUSAL)], prompts)
    spans = _spans(monkeypatch)
    with pytest.raises(gd.PlanValidationError, match=r"camera\.capture") as doubt:
        await d.decompose("take my photo", {"user_id": "u"})
    assert REFUSAL not in str(doubt.value)
    assert next(sp for n, sp in spans if n == "decomposer.decompose").attrs["refusal_checked"]
    tasks = await d.decompose("take my photo", {"user_id": "u", "plan_feedback": [str(doubt.value)]})
    assert [t.capability for t in tasks] == ["chat.reply"] and len(prompts) == 2


async def test_the_second_look_can_use_the_tool(monkeypatch):
    d = _decomposer(monkeypatch, [_reply(REFUSAL), _plan("camera.capture")], [])
    with pytest.raises(gd.PlanValidationError) as doubt:
        await d.decompose("take my photo", {"user_id": "u"})
    tasks = await d.decompose("take my photo", {"user_id": "u", "plan_feedback": [str(doubt.value)]})
    assert [t.capability for t in tasks] == ["camera.capture"]


@pytest.mark.parametrize("extra", [{"stage_results": "x"}, {"recovery": True}])
async def test_a_later_stage_or_a_recovery_may_say_it_cannot(monkeypatch, extra):
    d = _decomposer(monkeypatch, [_reply(REFUSAL)], [])
    tasks = await d.decompose("take my photo", {"user_id": "u", **extra})
    assert [t.capability for t in tasks] == ["chat.reply"]
