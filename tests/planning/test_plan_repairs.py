"""What code settles about a plan so that the user or another model call does not have to (PAI-ORCH-034 7.9)."""

import pytest

from pai.planning.coverage import cross_device_copy_issues
from pai.planning.goal_decomposer import GoalDecomposer, PlanValidationError
from pai.planning.models import TaskSpec
from pai.planning.references import with_whole_position
from pai.planning.schedule_checks import with_repeat

DEVICES = [{"id": "L", "name": "Amy Laptop", "type": "desktop"}, {"id": "P", "name": "Pixel", "type": "android"}]
COPY = "Copy a.pdf from my laptop's Documents folder to my phone's Documents folder."


@pytest.mark.parametrize(
    ("times", "repeat"),
    [
        ({"after_seconds": 600}, "one_shot"),
        ({"when": "2026-12-31T09:00:00+05:30"}, "one_shot"),
        ({"cron": "0 9 * * 1"}, "cron"),
        ({"interval_seconds": 60}, "interval"),
        ({"after_seconds": 600, "repeat": "interval"}, "interval"),  # what the plan says stays
        ({"after_seconds": 600, "cron": "0 9 * * 1"}, None),  # two kinds: still a question
        ({}, None),
    ],
)
def test_the_time_of_a_schedule_says_how_it_repeats(times: dict[str, object], repeat: str | None) -> None:
    assert with_repeat("schedule.create", {"title": "Stretch", **times}).get("repeat") == repeat


@pytest.mark.parametrize("path", ["/latitude, /longitude", "/latitude,lng:/longitude", "/lat,/lng"])
def test_both_coordinates_are_the_whole_position(path: str) -> None:
    here = {"$ref": {"task": "task_1", "path": path}}
    assert with_whole_position("maps.search_nearby", {"location": here})["location"] == {"$ref": {"task": "task_1"}}
    assert with_whole_position("notes.create", {"body": here})["body"] == here
    one = {"$ref": {"task": "task_1", "path": "/latitude"}}
    assert with_whole_position("maps.search_nearby", {"location": one})["location"] == one


def test_another_tools_parameters_are_left_alone() -> None:
    assert with_repeat("watch.create", {"after_seconds": 1}) == {"after_seconds": 1}


def _read_then_write(writes_on: str) -> list[TaskSpec]:
    content = {"$ref": {"task": "r", "path": "/content"}}
    return [
        TaskSpec(id="r", name="r", capability="files.read", parameters={"path": "a.pdf"}, preferred_device="L"),
        TaskSpec(
            id="w",
            name="w",
            capability="files.write",
            parameters={"path": "a.pdf", "content": content},
            depends_on=["r"],
            preferred_device=writes_on,
        ),
    ]


def test_a_file_retyped_on_another_device_is_a_transfer() -> None:
    (issue,) = cross_device_copy_issues(COPY, _read_then_write("P"), DEVICES)
    assert issue.startswith("Steps w:") and "transfer.send" in issue
    assert cross_device_copy_issues(COPY, _read_then_write("L"), DEVICES) == []
    assert cross_device_copy_issues("Save my laptop's a.pdf text", _read_then_write("P"), DEVICES) == []


def test_a_broken_one_line_plan_is_quoted_where_it_broke() -> None:
    step = '{"id": "task_1", "name": "Listing", "capability": "files.list", "parameters": {"path": "downloads"}}'
    with pytest.raises(PlanValidationError) as err:
        GoalDecomposer._parse_response(f'[{step}, {step}], {{"id": "THE_REST"}}]')
    assert "THE_REST" in str(err.value)


@pytest.mark.parametrize("tail", ["", "]", "]}", " ]\n"])
def test_brackets_closed_twice_after_a_whole_plan_are_ignored(tail: str) -> None:
    assert GoalDecomposer._parse_response(f'[{{"id": "task_1"}}]{tail}') == [{"id": "task_1"}]
