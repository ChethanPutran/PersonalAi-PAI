"""Waits the plan leaves out (planning/plan_links.py): a file is made before it is used, the reply comes last."""

import pytest

from pai.planning.models import TaskSpec
from pai.planning.plan_links import link_final_reply, link_made_files


def step(name: str, capability: str, after: tuple[str, ...] = (), **parameters: object) -> TaskSpec:
    return TaskSpec(id=name, name=name, capability=capability, parameters=parameters, depends_on=list(after))


@pytest.mark.parametrize(
    ("maker", "path"),
    [
        (step("a", "camera.capture", output_path="/storage/emulated/0/Download/photo.jpg"), "downloads/photo.jpg"),
        (step("a", "screen.capture", outputPath="pictures/shot.png"), "pictures/shot.png"),
        (step("a", "files.write", path="documents/r.md", content="x"), "documents/r.md"),
    ],
)
def test_sending_a_file_waits_for_the_step_that_makes_it(maker, path):
    send = step("b", "transfer.send", path=path, to_device="laptop")
    assert link_made_files([maker, send]) == [("b", "a")]
    assert send.depends_on == ["a"]


def test_other_steps_keep_running_together():
    write = step("a", "files.write", path="documents/r.md", content="x")
    others = [
        step("b", "files.read", path="documents/other.md"),  # another file
        step("c", "files.list", path="documents"),  # a folder
        step("d", "notes.create", title="r.md", body="r.md"),  # the name in a text is not a file
        step("e", "transfer.send", ("a",), path="documents/r.md", to_device="laptop"),  # says so itself
    ]
    assert link_made_files([write, *others]) == []


def test_two_steps_never_wait_for_each_other():
    write = step("a", "files.write", ("b",), path="r.md", content="x")
    read = step("b", "files.read", path="r.md")
    assert link_made_files([write, read]) == []


def test_the_reply_waits_for_every_step_nothing_else_waits_for():
    plan = [
        step("a", "files.du", path="/data"),
        step("b", "text.format", ("a",), template="{x}"),
        step("c", "system.disk"),
        step("d", "chat.reply"),
    ]
    assert link_final_reply(plan) == [("d", "b"), ("d", "c")]
    assert link_final_reply(plan) == []  # said once


def test_a_plan_without_a_reply_is_left_alone():
    assert link_final_reply([step("a", "files.du", path="/data"), step("b", "plan.continue", ("a",))]) == []
