"""A goal that says where the work runs ("On my server") pins tasks to that device when the model forgot."""

import pytest

from pai.planning.device_hint import device_named_in
from pai.planning.goal_decomposer import ClarificationNeeded, GoalDecomposer, PlanValidationError

LAPTOP = {"id": "dev-laptop", "name": "Laptop", "type": "desktop"}
CAT = {"id": "dev-cat", "name": "catanzaro", "type": "server"}
PHONE = {"id": "dev-phone", "name": "Pixel", "type": "mobile"}
DEVICES = [LAPTOP, CAT]


@pytest.mark.parametrize(
    "goal,expected",
    [
        ("On my server, find the 3 largest log files", "dev-cat"),
        ("list the logs on the cloud server", "dev-cat"),
        ("check disk space in my laptop", "dev-laptop"),
        ("send the report to my phone", None),  # a destination, not where the work runs
        ("On my server, then on my laptop, do x", None),  # two kinds: no guess
        ("find the big logs", None),
        ("", None),
    ],
)
def test_the_kind_the_goal_says_the_work_runs_on(goal, expected):
    assert device_named_in(goal, DEVICES) == expected


def test_it_needs_exactly_one_online_device_of_that_kind():
    two = [CAT, {"id": "dev-cat2", "name": "other", "type": "server"}]
    assert device_named_in("On my server, x", two) is None
    assert device_named_in("On my server, x", [LAPTOP]) is None
    assert device_named_in("on my phone, x", [LAPTOP, PHONE]) == "dev-phone"


def caps():
    obj = {"type": "object", "properties": {"path": {"type": "string"}}, "required": []}

    def t(*ids):
        return [{"device_id": i, "plugin_id": "p", "executor_id": "device_executor", "device_type": "x"} for i in ids]

    return {
        "files.list": {"description": "l", "parameters": obj, "targets": t("dev-laptop", "dev-cat")},
        "browser.navigate": {"description": "b", "parameters": obj, "targets": t("dev-laptop")},
        "time.now": {
            "description": "t",
            "parameters": {"type": "object", "properties": {}},
            "targets": [{"device_id": "self", "plugin_id": "builtin", "executor_id": "builtin_executor"}],
        },
        "chat.reply": {"description": "reply", "parameters": {"type": "object", "properties": {}}},
    }


def run(raw, default_device="dev-cat"):
    return {
        t.capability: t
        for t in GoalDecomposer._normalize_tasks(raw, caps(), devices=DEVICES, default_device=default_device)
    }


def test_tasks_without_a_device_go_to_the_named_one_when_it_can_run_them():
    out = run(
        [
            {"id": "a", "capability": "files.list", "parameters": {"path": "/x"}},
            {"id": "b", "capability": "browser.navigate", "parameters": {}},  # the server cannot: left to the router
            {"id": "c", "capability": "time.now", "parameters": {}},
        ]
    )  # built-in: runs on the backend
    assert out["files.list"].preferred_device == "dev-cat"
    assert out["browser.navigate"].preferred_device is None
    assert out["time.now"].preferred_device is None


def test_the_models_own_device_wins_and_no_hint_changes_nothing():
    out = run([{"id": "a", "capability": "files.list", "parameters": {"path": "/x"}, "device": "Laptop"}])
    assert out["files.list"].preferred_device == "dev-laptop"
    # nothing named and a files step on two devices: the ladder asks (PAI-PLG-015, 5.9.2); a step that is not about
    # files, or that only one device offers, keeps "no preference"
    with pytest.raises(ClarificationNeeded):
        run([{"id": "a", "capability": "files.list", "parameters": {"path": "/x"}}], default_device=None)
    assert run([{"id": "a", "capability": "time.now", "parameters": {}}], default_device=None)["time.now"].preferred_device is None


def test_a_chat_step_ignores_a_device_the_model_pinned_on_it():
    """ISS-0248: the model pinned `chat.reply` to a device, which fails the whole plan ('does not offer chat.reply')."""
    entry = {"targets": [{"device_id": "dev-laptop"}]}  # chat.reply is not offered by the server device
    assert GoalDecomposer._resolve_device("t1", "chat.reply", "catanzaro", entry, DEVICES) is None
    # a real device capability still validates the hint
    with pytest.raises(PlanValidationError):
        GoalDecomposer._resolve_device("t1", "files.list", "catanzaro", entry, DEVICES)


def test_devices_of_kind_named_lists_every_match_only_when_there_is_more_than_one():
    from pai.planning.device_hint import devices_of_kind_named

    twin = {"id": "dev-laptop2", "name": "Work laptop", "type": "desktop"}
    assert devices_of_kind_named("list the files on my laptop", [LAPTOP, twin, CAT]) == ["dev-laptop", "dev-laptop2"]
    assert devices_of_kind_named("list the files on my laptop", [LAPTOP, CAT]) == []  # one match: device_named_in decides
    assert devices_of_kind_named("list the files", [LAPTOP, twin]) == []  # no kind named


@pytest.mark.parametrize(
    "goal,expected",
    [
        ("List the files in the Downloads folder of Laptop", "dev-laptop"),
        ("what is on catanzaro?", "dev-cat"),
        ("check disk space from the catanzaro", "dev-cat"),
        ("send the report to catanzaro", None),  # a destination, not where the work runs
        ("list the downloads", None),
        ("on Laptop and on catanzaro, do x", None),  # two devices: no guess
    ],
)
def test_a_device_name_the_goal_says_the_work_runs_on(goal, expected):
    from pai.planning.device_hint import device_named_by_name

    assert device_named_by_name(goal, DEVICES) == expected


def test_a_device_name_must_stand_alone_and_be_long_enough():
    from pai.planning.device_hint import device_named_by_name

    assert device_named_by_name("on Laptops", [LAPTOP]) is None
    assert device_named_by_name("on pc", [{"id": "d", "name": "pc", "type": "desktop"}]) is None


@pytest.mark.parametrize(
    ("params", "default_device", "source"),
    [
        ({}, "dev-cat", "catanzaro"),  # "send it from my server to my phone", from_device left out (ISS-0481)
        ({"from_device": "Laptop"}, "dev-cat", "Laptop"),  # the plan's own source wins
        ({"to_device": "catanzaro"}, "dev-cat", None),  # never from a device to itself
        ({}, None, None),  # the goal names no single device: nothing is guessed
    ],
)
def test_a_transfer_without_a_source_takes_the_device_the_goal_says_the_file_is_on(params, default_device, source):
    text = {"type": "string"}
    props = {"path": text, "to_device": text, "from_device": text}
    entry = {
        "description": "send",
        "parameters": {"type": "object", "properties": props, "required": ["path", "to_device"]},
        "targets": [{"device_id": "self", "plugin_id": "builtin", "executor_id": "builtin_executor"}],
    }
    raw = [{"id": "a", "capability": "transfer.send", "parameters": {"path": "/x/r.txt", "to_device": "Phone", **params}}]
    (task,) = GoalDecomposer._normalize_tasks(
        raw, {**caps(), "transfer.send": entry}, devices=DEVICES, default_device=default_device
    )
    assert task.parameters.get("from_device") == source
