"""Plans the short prompt got wrong, checked by code for every prompt (PAI-ORCH-034 7.10, ISS-0517)."""

from __future__ import annotations

from typing import Any

import pytest

from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.models import TaskSpec
from pai.planning.nested_fields import unknown_field_problem
from pai.planning.schedule_checks import SCHEDULE_CAPABILITY, with_repeat
from pai.planning.tool_text import compact_tools
from pai.watch.handlers import _process_target, build_watch_capabilities


@pytest.fixture(scope="module")
def watch_create() -> dict[str, Any]:
    capability = next(c for c in build_watch_capabilities(None) if c.id == "watch.create")  # type: ignore[arg-type]
    return {"description": capability.description, "parameters": capability.parameters, "output": capability.output}


def _send(path: Any, *before: TaskSpec) -> list[TaskSpec]:
    send = TaskSpec(id="send", capability="transfer.send", parameters={"path": path, "to_device": "laptop"})
    return [*before, send]


def _asks(tasks: list[TaskSpec], said: str, found: str = "") -> bool:
    return bool(GoalDecomposer._ungrounded_destructive(tasks, said, found=found))


class TestAFileNobodyNamedIsNotSent:
    @pytest.mark.parametrize("path", ["file.txt", "file_path", "~/Documents/document.pdf", "cv.pdf"])
    def test_a_made_up_path_becomes_a_question(self, path: str) -> None:
        assert _asks(_send(path), "Copy the file to my laptop.")

    @pytest.mark.parametrize(
        ("path", "said"),
        [
            ("Documents/report.pdf", "send my report to the laptop"),
            ("/data/x/file.txt", "send /data/x/file.txt to my laptop"),
            ("DCIM/photo.jpg", "send the photos to my laptop"),
        ],
    )
    def test_a_file_the_user_named_is_sent(self, path: str, said: str) -> None:
        assert not _asks(_send(path), said)

    def test_an_earlier_result_or_memory_may_name_it(self) -> None:
        assert not _asks(_send("/data/q3.xlsx"), "send it to my laptop", found="s1_task_1 returned: /data/q3.xlsx")

    def test_the_file_another_step_writes_is_sent(self) -> None:
        write = TaskSpec(id="w", capability="files.write", parameters={"path": "/tmp/pai/out.md", "content": "x"})
        assert not _asks(_send("/tmp/pai/out.md", write), "save the news and send it to my laptop")

    def test_a_reference_is_left_to_its_own_checks(self) -> None:
        assert not _asks(_send({"$ref": {"task": "a", "path": "/path"}}), "send it to my laptop")


class TestFieldsInsideAParameter:
    def test_made_up_fields_are_refused_with_the_real_names(self, watch_create: dict[str, Any]) -> None:
        problem = unknown_field_problem({"process": {"command": "train.py"}}, watch_create["parameters"])
        assert problem and "'command'" in problem and "cmdline_contains" in problem
        problem = unknown_field_problem({"log": {"path": "/a", "done": ["x"]}}, watch_create["parameters"])
        assert problem and "done_patterns" in problem

    def test_real_fields_and_open_objects_pass(self, watch_create: dict[str, Any]) -> None:
        assert unknown_field_problem({"process": {"cmdline_contains": "train.py"}}, watch_create["parameters"]) is None
        open_object = {"properties": {"o": {"type": "object", "properties": {"a": {}}}}}
        assert unknown_field_problem({"o": {"b": 1}}, open_object) is None

    def test_both_tool_lists_show_them(self, watch_create: dict[str, Any]) -> None:
        tools = {"watch.create": watch_create}
        for text in (compact_tools(tools), GoalDecomposer._render_capabilities(tools)):
            assert "cmdline_contains" in text and "done_patterns" in text


class TestAScriptIsFoundByItsCommandLine:
    def test_a_script_given_as_the_program(self) -> None:
        target = _process_target({"name": "train.py"})
        assert (target.name, target.cmdline_contains) == (None, "train.py")

    def test_a_program_stays_a_program(self) -> None:
        assert _process_target({"name": "python3"}).name == "python3"
        assert _process_target({"name": "train.py", "cmdline_contains": "x"}).name == "train.py"


class TestRepeatWord:
    def test_a_word_beside_a_cron_expression_is_cron(self) -> None:
        plan = {"repeat": "daily", "cron": "0 9 * * *", "when": "2027-01-01T03:30:00Z"}
        assert with_repeat(SCHEDULE_CAPABILITY, plan)["repeat"] == "cron"

    @pytest.mark.parametrize(
        "plan",
        [{"repeat": "daily"}, {"repeat": "one_shot", "cron": "0 9 * * *"}, {"repeat": "banana", "cron": "0 9 * * *"}],
    )
    def test_anything_else_stays_as_written(self, plan: dict[str, Any]) -> None:
        assert with_repeat(SCHEDULE_CAPABILITY, plan) == plan
