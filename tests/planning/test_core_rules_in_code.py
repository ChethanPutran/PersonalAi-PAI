"""Planner rules the prompt no longer spells out because the code enforces them (PAI-ORCH-034 7.5): each check either
fixes the plan the way the old rule asked or refuses it with a message that says what to change."""

import pytest

from pai.planning.goal_decomposer import GoalDecomposer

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


def test_a_notification_ignores_the_device_the_plan_wrote():
    # Old prompt rule: "A notification is for the user: it carries no `device`." The laptop offers no notifications, so
    # honouring the field would have turned into a "that device cannot do it" question.
    tasks = GoalDecomposer._normalize_tasks([_task(1, "notifications.send", device="laptop")], CAPS, devices=DEVICES)
    assert tasks[0].preferred_device is None


def test_other_steps_still_honour_and_check_the_device():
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
