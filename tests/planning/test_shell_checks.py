"""A shell step in a folder the user never named is planned again before anyone is asked to approve it (ISS-0483)."""

from typing import Any

import pytest

from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.models import TaskSpec
from pai.planning.shell_checks import invented_folder_problem

GOAL = "Run df -h on my server, find any disk over 80% full, and list the 10 biggest folders in it."
TEXT = {"type": "string"}
CAPABILITIES = {
    "shell.exec": {
        "description": "Run one command",
        "parameters": {"type": "object", "properties": {"command": TEXT, "cwd": TEXT}, "required": ["command"]},
        "targets": [{"device_id": "srv", "plugin_id": "shell_server", "executor_id": "device_executor"}],
    }
}


def plan(params: dict[str, Any], goal: str = GOAL) -> list[TaskSpec]:
    raw = [{"id": "task_1", "capability": "shell.exec", "parameters": {"command": "df -h", **params}}]
    tasks: list[TaskSpec] = GoalDecomposer._normalize_tasks(raw, CAPABILITIES, goal=goal)
    return tasks


def test_a_made_up_folder_name_is_sent_back_to_the_planner() -> None:
    with pytest.raises(ValueError, match="Leave cwd out"):
        plan({"cwd": "root"})


@pytest.mark.parametrize(
    ("params", "goal"),
    [
        ({}, GOAL),
        ({"cwd": "/home/pai/work"}, GOAL),  # a full path may come from the conversation; the device decides
        ({"cwd": "~/work"}, GOAL),
        ({"cwd": "projects"}, "run git status in my Projects folder on my server"),  # the user named it
    ],
)
def test_no_folder_a_full_path_and_a_named_folder_are_kept(params: dict[str, Any], goal: str) -> None:
    (task,) = plan(params, goal)
    assert task.parameters.get("cwd") == params.get("cwd")


def test_other_capabilities_and_an_unknown_goal_are_left_alone() -> None:
    assert invented_folder_problem("files.list", {"cwd": "root"}, GOAL) is None
    assert invented_folder_problem("shell.exec", {"cwd": "root"}, None) is None
