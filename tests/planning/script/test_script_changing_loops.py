"""Scripts that change something in a loop (PAI-ORCH-045, 4.3): the same result as Python, or no such plan."""

from __future__ import annotations

import functools
import random
from pathlib import Path
from typing import Any

import pytest

from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.compile import ScriptNotSupported
from pai.planning.script.prepared import ScriptRunLimits
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_compile import compiled
from tests.planning.script.test_script_run_random import in_python
from tests.planning.script.world import LOGS, AskedWorld, Ran, ToolFailed, World, run

SCRIPTS = 150
BACKUP = "/data/pai/backup"
MOVE_LOGS = f"""
for f in server.ls("{LOGS}", pattern="*.log"):
    server.cp(f.path, "{BACKUP}/" + f.name)
    server.rm(f.path)
"""


@pytest.fixture
async def inputs(tmp_path: Path) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path)


async def ran_with(script: str, inputs: PlanningInputs, world: World | None = None, **settings: Any) -> Ran:
    """Run a script that may change something in a loop."""
    return await run(compiled(script, inputs, changing_loops=True), world, **settings)


async def test_every_round_is_done_in_the_order_of_the_script(inputs: PlanningInputs) -> None:
    class Busy(World):
        now = most = 0

        async def run(self, *args: Any, **kwargs: Any) -> Any:
            self.now += 1
            self.most = max(self.most, self.now)
            try:
                return await super().run(*args, **kwargs)
            finally:
                self.now -= 1

    rng = random.Random(1)
    world = Busy(slow=lambda: rng.randint(0, 9))
    script = "for word in ['a', 'b', 'c', 'd', 'e']:\n    phone.notify('New', word)"
    await ran_with(script, inputs, world)
    assert [text for _, text in world.notified] == ["a", "b", "c", "d", "e"]
    assert world.most == 1


async def test_only_the_file_that_was_looked_for_is_deleted_before_the_break(inputs: PlanningInputs) -> None:
    """ISS-0562: the call beside the break is made in that one round."""
    script = f'for f in server.ls("{LOGS}"):\n    if f.name == "web.log":\n        server.rm(f.path)\n        break'
    files = (await ran_with(script, inputs)).world.files[fleet.SERVER]
    assert f"{LOGS}/web.log" not in files and f"{LOGS}/app.log" in files


async def test_a_file_is_not_deleted_when_its_copy_failed(inputs: PlanningInputs) -> None:
    ran = await ran_with(MOVE_LOGS, inputs, World(fails={"c2#0"}))
    files = ran.world.files[fleet.SERVER]
    assert f"{LOGS}/app.log" in files, "its copy failed"
    assert f"{LOGS}/web.log" not in files and f"{BACKUP}/web.log" in files, "the other round goes on"
    deleted = ran.result.outcomes["c3"].rounds
    assert deleted is not None
    assert [(one.ok, one.error) for one in deleted.results] == [(False, "dependency failed: ['c2']"), (True, None)]


@pytest.mark.parametrize(
    "delete",
    [
        f'for f in server.ls("{LOGS}", pattern="*.log"):\n    server.rm(f.path)',
        f'server.rm("{LOGS}/app.log")',
    ],
)
async def test_nothing_is_deleted_after_a_loop_of_copies_with_a_gap(delete: str, inputs: PlanningInputs) -> None:
    script = f"""
for f in server.ls("{LOGS}", pattern="*.log"):
    server.cp(f.path, "{BACKUP}/" + f.name)
{delete}
"""
    ran = await ran_with(script, inputs, World(fails={"c2#1"}))
    assert {f"{LOGS}/app.log", f"{LOGS}/web.log"} <= set(ran.world.files[fleet.SERVER])
    assert ran.result.skipped
    worked = await ran_with(script, inputs)
    assert f"{LOGS}/app.log" not in worked.world.files[fleet.SERVER]


async def test_too_many_changes_fail_before_the_first(inputs: PlanningInputs) -> None:
    world = World()
    ran = await ran_with(MOVE_LOGS, inputs, world, script_limits=ScriptRunLimits(max_changing_rounds=1))
    assert list(world.specs) == ["c1"]
    assert "would change 2 things; at most 1" in str(next(r.error for r in ran.result.results if not r.success))


async def test_a_round_that_needs_a_file_another_round_changed_stops_the_step(inputs: PlanningInputs) -> None:
    script = """
for name in ["a", "b"]:
    server.open("/data/pai/" + name, "w").write(name)
    server.rm("/data/pai/" + {"a": "b", "b": "a"}[name])
"""
    world = World()
    ran = await ran_with(script, inputs, world)
    assert sorted(world.specs) == ["c1#0", "c1#1"]
    assert "order_matters" in str(next(r.error for r in ran.result.results if not r.success))


_TAKE_TURNS = [
    # delete until there is enough space: looking ten times first would delete everything
    f'for f in server.ls("{LOGS}"):\n    if server.df()[0].free_gb < 10:\n        server.rm(f.path)',
    f'for f in server.ls("{LOGS}"):\n    if len(server.ls("{LOGS}")) > 2:\n        server.rm(f.path)',
    # one file that every round writes and uses
    f'for f in server.ls("{LOGS}"):\n    server.cp(f.path, "/data/pai/x")\n    print(server.cat("/data/pai/x"))',
    f'for f in server.ls("{LOGS}"):\n    server.rm(f.path)\n    print(len(server.ls("{LOGS}")))',
    # the function may be used anywhere
    f"""
def move(path):
    server.cp(path, "{BACKUP}/x")
    server.rm(path)
for f in server.ls("{LOGS}"):
    move(f.path)
""",
]


@pytest.mark.parametrize("script", _TAKE_TURNS)
async def test_calls_that_have_to_take_turns_are_planned_the_other_way(script: str, inputs: PlanningInputs) -> None:
    with pytest.raises(ScriptNotSupported, match="take turns"):
        compiled(script, inputs, changing_loops=True)


async def test_it_is_off_unless_it_is_switched_on(inputs: PlanningInputs) -> None:
    with pytest.raises(ScriptNotSupported, match="changed in a loop"):
        compiled(MOVE_LOGS, inputs)


_STEPS = (
    "server.cp(f.path, '/data/pai/b-' + f.name)",
    "server.cp(f.path, '/data/pai/last')",
    "server.open('/data/pai/c-' + f.name, 'w').write(str(found))",
    "server.open('/data/pai/all', 'a').write(f.name + str(found))",
    f"server.open('{LOGS}/old.txt', 'w').write(f.name)",
    "server.rm(f.path)",
    "server.rm('/data/pai/b-' + f.name)",
    "found = server.grep_count('o', f.path)",
    "found = server.cat('/data/pai/last')",
    "found = server.cat('/data/pai/b-' + f.name)",
    "found = len(server.ls('/data/pai'))",
    "phone.notify('t', f'{f.name} {found}')",
)


def _script(rng: random.Random) -> str:
    lines = [f'server.cp("{LOGS}/app.log", "/data/pai/last")', f'files = server.ls("{LOGS}")', "for f in files:"]
    lines += [f"    found = {rng.randint(0, 3)}"]
    for step in rng.sample(_STEPS, rng.randint(1, 4)):
        ahead = f"if f.size > {rng.randint(0, 30)}: " if rng.random() < 0.3 else ""
        lines.append(f"    {ahead}{step}")
    return "\n".join([*lines, "print(len(files))"])


@pytest.mark.parametrize("asked", [False, True])
@pytest.mark.parametrize("first", range(0, 4 * SCRIPTS, SCRIPTS))
async def test_pai_does_what_python_does_or_does_not_start(first: int, asked: bool, inputs: PlanningInputs) -> None:
    """``asked``: the user is asked for every step, and answers in any order (PAI-ORCH-045, 4.2)."""
    same = refused = stopped = 0
    for seed in range(first, first + SCRIPTS):
        rng = random.Random(seed)
        script = _script(rng)
        plain = World()
        try:
            in_python(script, plain)
        except ToolFailed:  # a file that is gone: Python stops there, PAI goes on with the other rounds
            continue
        try:
            plan = compiled(script, inputs, changing_loops=True)
        except ScriptNotSupported as why:
            assert "take turns" in str(why) or "round before" in str(why), script
            refused += 1
            continue
        kind = functools.partial(AskedWorld, rng=rng) if asked else World
        ran = await run(plan, kind(slow=lambda rng=rng: rng.randint(0, 6)))
        where = f"seed {seed}\n{script}\n{ran.result}"
        if ran.result.status != "completed":
            assert "order_matters" in str([r.error for r in ran.result.results]), where
            stopped += 1
            continue
        assert ran.world.files == plain.files, where
        assert ran.world.notified == plain.notified, where
        same += 1
    assert same > SCRIPTS / 5 and refused > 10, (same, refused, stopped)
