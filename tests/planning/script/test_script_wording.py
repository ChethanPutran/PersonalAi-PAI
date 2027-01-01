"""The words before the title of a step: for each what, and only if what."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from pai.planning.models import STEP_TITLE_MAX_CHARS
from pai.planning.script.wording import when_it_runs
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_compile import steps


def words(script: str, *, in_loop: bool = True, decided: bool = True, room: int = 80) -> str:
    """The words for the call of ``x`` in ``script``."""
    tree = ast.parse(script)
    call = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "x"
    )
    return when_it_runs(tree, call, in_loop=in_loop, decided=decided, room=room)


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ("for f in files:\n    x(f)", "For each f: "),
        ("for name, size in files:\n    x(name)", "For each name and size: "),
        ("for d in dirs:\n    for f in d:\n        x(f)", "For each f: "),
        ("for f in files:\n    if f.size > 9:\n        x(f)", "For each f, only if f.size > 9: "),
        (
            "for f in files:\n    if f.size > 9:\n        pass\n    else:\n        x(f)",
            "For each f, unless f.size > 9: ",
        ),
        ("for f in files:\n    if not f.size:\n        x(f)", "For each f, unless f.size: "),
        ("for f in files:\n    if a:\n        pass\n    elif b:\n        x(f)", "For each f, only if b: "),
        ("for f in files:\n    if a:\n        if b:\n            x(f)", "For each f, only if b: "),
        ("for f in files:\n    if x(f):\n        pass", "For each f: "),
        ("for f in files:\n    y = x(f) if f.ok else 0", "For each f, only if f.ok: "),
        ("for f in files:\n    y = 0 if f.ok else x(f)", "For each f, unless f.ok: "),
        ("y = [x(f) for f in files]", "For each f: "),
        ("y = {f: x(f) for f in files if f.ok}", "For each f, only if f.ok: "),
        ("y = [f for f in files if x(f)]", "For each f: "),
        ("y = [f for f in files if f.ok if x(f)]", "For each f, only if f.ok: "),
        ("y = [f for d in dirs if d.ok for f in x(d)]", "For each d, only if d.ok: "),
        ("for d in dirs:\n    y = [f for f in x(d)]", "For each d: "),
        ("def g(p):\n    x(p)\nfor f in files:\n    g(f)", "For each: "),
    ],
)
def test_a_step_says_for_each_what_and_when(script: str, expected: str) -> None:
    assert words(script) == expected


def test_only_what_is_open_is_said() -> None:
    """The compiler knows which condition is already decided, and whether there is more than one round."""
    script = "if total > 0:\n    x()"
    assert words(script, in_loop=False) == "Only if total > 0: "
    assert words(script, in_loop=False, decided=False) == ""
    assert words("x()", in_loop=False) == "", "behind `if not files: ask(...)` nothing is around it"


def test_a_long_condition_leaves_room_for_the_title() -> None:
    script = f"for f in files:\n    if {' + '.join(['f.size'] * 20)} > 10:\n        x(f)"
    for room in (80, 60, 50):
        found = words(script, room=room)
        assert len(found) <= room
        assert found.endswith("…: ")
    assert words(script, room=0) == "For each f, only if f.size + f.…: ", "some of it is always said"


async def test_the_titles_of_a_plan(tmp_path: Path) -> None:
    script = """
total = 0
for file in server.ls("/data/pai/logs", type="file"):
    total += server.grep_count("ERROR", file.path)
if total > 0:
    phone.notify("Server", f"{total} errors")
if 1 > 0:
    laptop.notify("Done", "Looked at the logs")
"""
    titles = {name: task.name for name, task in steps(script, await fleet_inputs(tmp_path)).items()}
    assert titles["c2"] == "For each file: Counting ERROR in …"
    assert titles["c3"] == "Only if total > 0: Notifying: Server"
    assert titles["c4"] == "Notifying: Done", "a condition that is known already is not said"
    assert all(len(title) <= STEP_TITLE_MAX_CHARS for title in titles.values())
