"""Scripts that call a tool in a loop: one step per place in the script, one call per round (PAI-ORCH-044, P4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pai.planning.models import ScriptCallForm
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.calls import CallLog
from pai.planning.script.compile import ScriptNotSupported
from pai.planning.script.models import Printed
from pai.planning.script.prepared import SCRIPT_ROUND_KEY, ScriptRunLimits
from pai.planning.taint import TAINTED_INPUTS_KEY
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_compile import compiled, steps
from tests.planning.script.test_script_run import said
from tests.planning.script.world import LOGS, World, run

COUNT = f"""
for file in server.ls("{LOGS}", pattern="*.log"):
    errors = server.grep_count("ERROR", file.path)
    if errors > 1:
        print(file.name, errors, server.cat(file.path, tail=1))
"""


@pytest.fixture
async def inputs(tmp_path: Path) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path)


async def test_a_call_in_a_loop_is_one_step(inputs: PlanningInputs) -> None:
    found = steps(COUNT, inputs)
    assert list(found) == ["c1", "c2", "c3"]
    count, tail = found["c2"], found["c3"]
    assert count.script is not None and tail.script is not None
    assert count.script.form is tail.script.form is ScriptCallForm.EACH
    assert count.parameters == {"pattern": "ERROR", "max_matches": 1000, "path": {"$computed": "file.path"}}
    assert (count.after, tail.after) == (["c1"], ["c1", "c2"])
    assert tail.script.decided_by == ("c1", "c2")


async def test_each_round_is_a_call_of_its_own(inputs: PlanningInputs) -> None:
    ran = await run(compiled(COUNT, inputs))
    assert ran.result.status == "completed"
    assert said(ran) == "app.log 2 ERROR two\n"
    called = {name: spec.parameters["path"] for name, spec in ran.world.specs.items()}
    assert called == {"c1": LOGS, "c2#0": f"{LOGS}/app.log", "c2#1": f"{LOGS}/web.log", "c3#0": f"{LOGS}/app.log"}
    assert ran.world.specs["c2#1"].metadata[SCRIPT_ROUND_KEY] == {"parent": "c2", "index": 1, "of": 2}
    assert sorted(ran.result.completed) == ["c1", "c2", "c3"]


_VALUES = [
    (f'sizes = [len(server.cat(f.path)) for f in server.ls("{LOGS}")]\nprint(sizes)', "[23, 0, 128]\n"),
    (
        f"""
found = {{}}
for f in server.ls("{LOGS}"):
    for word in ["ERROR", "ok"]:
        found[f.name, word] = server.grep_count(word, f.path)
print(found["app.log", "ok"], found["web.log", "ok"], sum(found.values()))
""",
        "1 40 44\n",
    ),
    (
        """
for path in ["/data/pai/notes.txt", "/data/pai/logs/app.log"]:
    print(server.cat(path)[:8])
""",
        "remember\nok\nERROR\n",
    ),
    (
        f"""
def first(path):
    return server.cat(path).splitlines()[0]
for f in server.ls("{LOGS}", pattern="*.log"):
    if f.size < 50:
        continue
    print(f.name, first(f.path))
""",
        "web.log ERROR x\n",
    ),
    (
        f"""
rows, sizes, bad = [], {{}}, []
for f in sorted(server.ls("{LOGS}"), key=lambda f: f.name):
    count = server.grep_count("ERROR", f.path)
    sizes[f.name] = count
    rows += [(f.name, count)]
    if count:
        bad.append(f)
print(sizes["app.log"], rows[-1], [f.name for f in bad])
""",
        "2 ('web.log', 1) ['app.log', 'web.log']\n",
    ),
    (f'for f in server.ls("{LOGS}", pattern="*.zip"):\n    print(server.cat(f.path))\nprint("end")', "end\n"),
    ("total = 0\nfor _ in range(3):\n    total += len(server.cat('/data/pai/notes.txt'))\nprint(total)", "51\n"),
    (
        f"""
for f in server.ls("{LOGS}", pattern="*.log"):
    try:
        text = server.cat(f.path)
        print(len(text), server.grep_count("ERROR", f.path))
    except ToolError:
        print("no", f.name)
""",
        "23 2\n128 1\n",
    ),
]


@pytest.mark.parametrize(("script", "text"), _VALUES)
async def test_the_values_are_right(script: str, text: str, inputs: PlanningInputs) -> None:
    ran = await run(compiled(script, inputs))
    assert ran.result.status == "completed"
    assert said(ran) == text


_TRIED = f"""
for f in server.ls("{LOGS}", pattern="*.log"):
    try:
        print(f.name, len(server.cat(f.path)))
    except ToolError as error:
        print(f.name, error)
"""


async def test_a_failed_round_is_a_gap(inputs: PlanningInputs) -> None:
    script = f'for f in server.ls("{LOGS}", pattern="*.log"):\n    print(f.name, summarize(server.cat(f.path))[:3])'
    ran = await run(compiled(script, inputs), World(fails={"c2#0"}))
    assert ran.result.status == "completed"
    assert "c3#0" not in ran.world.specs, "what needs the failed round does not run"
    assert "c3#1" in ran.world.specs
    assert isinstance(ran.printed, Printed)
    assert ran.printed.missing, "a print without its value is left out, and that is known"
    assert ran.result.outcomes["c2"].has_gaps and ran.result.outcomes["c3"].has_gaps
    assert ran.result.handled == []


@pytest.mark.parametrize(
    ("fails", "text"),
    [
        ({"c2#1"}, "app.log 23\nweb.log it did not work\n"),
        ({"files.read"}, "app.log it did not work\nweb.log it did not work\n"),
    ],
)
async def test_a_failed_round_the_script_handles(fails: set[str], text: str, inputs: PlanningInputs) -> None:
    ran = await run(compiled(_TRIED, inputs), World(fails=fails))
    assert ran.result.status == "completed"
    assert said(ran) == text
    assert ran.result.handled == ["c2"]


async def test_a_check_that_failed_in_one_round_does_not_stop_the_others(inputs: PlanningInputs) -> None:
    script = COUNT.replace("> 1", "> 0")
    ran = await run(compiled(script, inputs), World(fails={"c2#0"}))
    assert [name for name in ran.world.specs if name.startswith("c3")] == ["c3#1"]
    last = ran.result.outcomes["c3"]
    assert last.rounds is not None
    assert [(one.ok, one.error) for one in last.rounds.results] == [(False, "dependency failed: ['c2']"), (True, None)]


async def test_too_many_calls_fail_before_the_first(inputs: PlanningInputs) -> None:
    world = World()
    ran = await run(compiled(COUNT, inputs), world, script_limits=ScriptRunLimits(max_calls=1))
    assert list(world.specs) == ["c1"]
    assert "foreach_too_many" in str(next(r.error for r in ran.result.results if not r.success))


async def test_only_so_many_rounds_run_at_once(inputs: PlanningInputs) -> None:
    class Busy(World):
        now = most = 0

        async def run(self, *args: Any, **kwargs: Any) -> Any:
            self.now += 1
            self.most = max(self.most, self.now)
            try:
                return await super().run(*args, **kwargs)
            finally:
                self.now -= 1

    world = Busy(slow=lambda: 5)
    script = "for word in ['a', 'b', 'c', 'd', 'e', 'f']:\n    print(server.grep_count(word, '/data/pai/notes.txt'))"
    ran = await run(compiled(script, inputs), world, script_limits=ScriptRunLimits(max_concurrency=2))
    assert ran.result.status == "completed"
    assert world.most == 2


async def test_every_round_of_untrusted_data_asks_again(inputs: PlanningInputs) -> None:
    script = """
texts = [server.cat(path) for path in ["/data/pai/notes.txt", "/data/pai/logs/app.log"]]
notes.create("All", "".join(texts))
for text in texts:
    print(summarize(text))
"""
    ran = await run(compiled(script, inputs))
    assert ran.world.specs["c2"].metadata[TAINTED_INPUTS_KEY] == ["body"]
    assert "text" in ran.world.specs["c3#1"].metadata[TAINTED_INPUTS_KEY]


async def test_a_path_in_a_loop_is_checked_in_every_round(inputs: PlanningInputs) -> None:
    script = f"""
files = server.ls("{LOGS}", pattern="*.log")
for path in [files[0].path, files[0].path + "/../../secret"]:
    print(server.cat(path))
"""
    ran = await run(compiled(script, inputs))
    assert [name for name in ran.world.specs if name.startswith("c2")] == ["c2#0"]
    assert ran.result.outcomes["c2"].has_gaps


async def test_finished_rounds_are_used_again(inputs: PlanningInputs) -> None:
    first = await run(compiled(COUNT, inputs))
    prior = {
        str(r.spec_id): {"output": r.output, "device_id": r.device_id, "task_id": r.task_id}
        for r in first.result.results
    }
    again = await run(compiled(COUNT, inputs), prior=prior)
    assert again.world.specs == {}
    assert said(again) == said(first)


_NOT_SUPPORTED = [
    ("for f in server.ls('/a'):\n    phone.notify('New', f.name)", "changed in a loop"),
    ("for f in server.ls('/a'):\n    if server.cat(f.path):\n        break", "round before"),
    ("for f in server.ls('/a'):\n    if server.cat(f.path):\n        ask('This one?')", "round before"),
    ("text = ''\nfor f in server.ls('/a'):\n    text = summarize(text + server.cat(f.path))", "round before"),
    (
        "try:\n    for f in server.ls('/a'):\n        print(server.cat(f.path))\nexcept ToolError:\n    print('no')",
        "round before",
    ),
    (
        "try:\n    texts = [server.cat(f.path) for f in server.ls('/a')]\nexcept ToolError:\n    texts = []",
        "round before",
    ),
]


@pytest.mark.parametrize(("script", "why"), _NOT_SUPPORTED)
async def test_what_is_planned_the_other_way(script: str, why: str, inputs: PlanningInputs) -> None:
    with pytest.raises(ScriptNotSupported, match=why):
        compiled(script, inputs)


async def test_a_break_that_no_call_of_the_loop_decides(inputs: PlanningInputs) -> None:
    """ISS-0557: how many files there are is known before the loop starts."""
    script = f"""
logs = server.ls("{LOGS}", pattern="*.log")
for log in logs:
    if len(logs) > 9:
        break
    print(log.name, summarize(server.cat(log.path)))
"""
    both = said(await run(compiled(script, inputs)))
    assert "app.log <" in both and "web.log <" in both
    first = said(await run(compiled(script.replace("len(logs) > 9", "log.name == 'web.log'"), inputs)))
    assert "app.log <" in first and "web.log <" not in first


@pytest.mark.parametrize(("name", "told"), [("web.log", "app.log <ERROR"), ("no.log", "not found\n")])
async def test_a_call_made_beside_the_break_does_not_decide_it(inputs: PlanningInputs, name: str, told: str) -> None:
    """ISS-0562: "find the file, open it, stop" was refused, as if reading the file decided where the loop ends."""
    script = f"""
for log in server.ls("{LOGS}", pattern="*.log"):
    if log.name == "{name}":
        print(log.name, summarize(server.cat(log.path)))
        break
else:
    print("not found")
"""
    got = said(await run(compiled(script, inputs)))
    assert got.startswith("web.log <" if name == "web.log" else told)
    assert "app.log" not in got


async def test_a_call_in_front_of_the_break_that_its_condition_reads_still_decides(inputs: PlanningInputs) -> None:
    script = f"""
for log in server.ls("{LOGS}"):
    if log.size > 0:
        text = server.cat(log.path)
        if "ERROR" in text:
            break
"""
    with pytest.raises(ScriptNotSupported, match="round before"):
        compiled(script, inputs)


async def test_a_continue_in_front_of_the_break_decides_too(inputs: PlanningInputs) -> None:
    script = f"""
for log in server.ls("{LOGS}"):
    if not server.cat(log.path):
        continue
    if log.size > 5:
        break
"""
    with pytest.raises(ScriptNotSupported, match="round before"):
        compiled(script, inputs)


async def test_continue_and_a_loop_inside_do_not_decide_about_the_next_round(inputs: PlanningInputs) -> None:
    script = f"""
for f in server.ls("{LOGS}"):
    text = server.cat(f.path)
    if not text:
        continue
    for line in text.splitlines():
        if "ERROR" in line:
            break
    print(f.name, summarize(line))
"""
    assert said(await run(compiled(script, inputs))) == "app.log <ERROR one>\nweb.log <ERROR x>\n"


async def test_what_a_script_before_did_is_not_started_again(inputs: PlanningInputs) -> None:
    """ISS-0559: every new script of a request listed the files it had read already as running."""
    script = f'for log in server.ls("{LOGS}", pattern="*.log"):\n    print(server.cat(log.path))'
    calls, world = CallLog(), World()
    await run(compiled(script, inputs), world, calls=calls)
    assert {"c1", "c2#0", "c2#1"} == {data["task_id"] for name, data in world.events if name == "dag.task_started"}
    calls.go_on(2)
    world.events.clear()
    more = script + '\nprint(server.cat("/data/pai/notes.txt"))'
    await run(compiled(more, inputs, first_call=3), world, calls=calls)
    assert [data["task_id"] for name, data in world.events if name == "dag.task_started"] == ["c5"]
    assert next(data for name, data in world.events if name == "dag.started")["goes_on"]
    ended = {data["task_id"]: data["reused"] for name, data in world.events if name == "dag.task_finished"}
    assert ended == {"c3": True, "c4#0": True, "c4#1": True, "c4": True, "c5": False}
