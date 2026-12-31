"""Planner rules the prompt no longer spells out because the code enforces them (PAI-ORCH-034 7.5): each check either
fixes the plan the way the old rule asked or refuses it with a message that says what to change."""

import pytest

from pai.planning.goal_decomposer import ClarificationNeeded, GoalDecomposer

P = {"type": "object", "properties": {"title": {"type": "string"}, "message": {"type": "string"}}}
CAPS = {
    "notifications.send": {"parameters": P, "targets": [{"device_id": "d2"}]},
    "notes.create": {"parameters": P, "targets": [{"device_id": "self"}]},
    "files.stat": {"parameters": P, "targets": [{"device_id": "d1"}]},
    "chat.reply": {"parameters": {"type": "object", "properties": {"answer": {"type": "string"}}}},
    "chat.ask": {"parameters": {"type": "object", "properties": {"question": {"type": "string"}}}},
}
DEVICES = [{"id": "d1", "name": "laptop", "type": "desktop"}, {"id": "d2", "name": "phone", "type": "android"}]


def _task(i, cap, deps=(), **extra):
    return {
        "id": f"task_{i}",
        "name": "x",
        "capability": cap,
        "parameters": {"title": "t"},
        "depends_on": list(deps),
        **extra,
    }


def test_a_named_device_is_honoured_and_checked():
    tasks = GoalDecomposer._normalize_tasks([_task(1, "files.stat", device="laptop")], CAPS, devices=DEVICES)
    assert tasks[0].preferred_device == "d1"
    with pytest.raises(ValueError, match="no online device named 'tablet'"):
        GoalDecomposer._normalize_tasks([_task(1, "files.stat", device="tablet")], CAPS, devices=DEVICES)


def test_a_tool_step_that_waits_for_the_reply_is_refused_with_the_fix():
    plan = [_task(1, "chat.reply"), _task(2, "notes.create", ["task_1"])]
    with pytest.raises(ValueError, match=r"the reply is always the LAST task.*end with ONE chat.reply"):
        GoalDecomposer._normalize_tasks(plan, CAPS)


def test_a_reply_that_waits_for_the_tools_is_fine():
    plan = [_task(1, "notes.create"), _task(2, "chat.reply", ["task_1"])]
    assert [t.id for t in GoalDecomposer._normalize_tasks(plan, CAPS)] == ["task_1", "task_2"]


def test_a_path_left_as_a_fill_in_is_asked_for_never_run():
    # Live tier t0_which_file_to_copy ("Copy the file to my laptop"): the plan sent "<file_path>" instead of asking.
    caps = {
        "transfer.send": {
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "to_device": {"type": "string"}},
                "required": ["path", "to_device"],
            }
        },
        "files.copy": {
            "parameters": {
                "type": "object",
                "properties": {"source": {"type": "string"}, "destination": {"type": "string"}},
                "required": ["source"],
            }
        },
        "maps.get_directions": {
            "parameters": {"type": "object", "properties": {"destination": {"type": "string"}}, "required": []}
        },
    }
    plan = [
        {"id": "task_1", "capability": "transfer.send", "parameters": {"path": "<file_path>", "to_device": "laptop"}}
    ]
    with pytest.raises(ClarificationNeeded) as asked:
        GoalDecomposer._normalize_tasks(plan, caps)
    assert [i.parameter for i in asked.value.issues] == ["path"]
    optional = [{"id": "t", "capability": "files.copy", "parameters": {"source": "/a.txt", "destination": "<folder>"}}]
    with pytest.raises(ClarificationNeeded) as asked:
        GoalDecomposer._normalize_tasks(optional, caps)
    assert [i.parameter for i in asked.value.issues] == ["destination"]
    # a real path, and a maps "destination" (a place, not a path), are left alone
    ok = [{"id": "t", "capability": "files.copy", "parameters": {"source": "/a.txt", "destination": "/tmp/<b>/x"}}]
    assert GoalDecomposer._normalize_tasks(ok, caps)[0].parameters["destination"] == "/tmp/<b>/x"
    place = [{"id": "t", "capability": "maps.get_directions", "parameters": {"destination": "<home>"}}]
    assert GoalDecomposer._normalize_tasks(place, caps)[0].parameters["destination"] == "<home>"


def test_a_dependency_written_twice_is_kept_once():
    plan = [_task(1, "notes.create"), _task(2, "files.stat"), _task(3, "chat.reply", ["task_2", "task_1", "task_2"])]
    assert GoalDecomposer._normalize_tasks(plan, CAPS)[-1].depends_on == ["task_2", "task_1"]
