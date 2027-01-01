"""Whatever fails, a script that goes on never makes a change a second time (PAI-ORCH-044, section 7)."""

from __future__ import annotations

import collections
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.calls import CallLog
from pai.security.risk.effects import CapabilityEffect, effect_of
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_asking_order import _script
from tests.planning.script.test_script_compile import compiled
from tests.planning.script.world import LOGS, AskedWorld, ToolFailed, World, run

SCRIPTS = 80


@pytest.fixture
async def inputs(tmp_path: Path) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path)


def _changes(world: World) -> collections.Counter[str]:
    """Every change that reached the devices."""
    return collections.Counter(
        f"{spec.capability} {spec.parameters}"
        for spec in world.specs.values()
        if effect_of(spec.capability or "", spec.parameters) is not CapabilityEffect.READS
    )


@pytest.mark.parametrize("asks", [False, True])
async def test_nothing_is_changed_twice(asks: bool, inputs: PlanningInputs) -> None:
    for seed in range(SCRIPTS):
        rng = random.Random(seed)
        log = CallLog()
        world: World = AskedWorld(rng=rng, slow=lambda rng=rng: rng.randint(0, 4)) if asks else World()
        lines = _script(rng).split("\n")
        place = rng.choice([number for number, line in enumerate(lines) if not line.startswith(" ")])
        first = [*lines[:place], f"server.cat('{LOGS}/missing.log')", *lines[place:]]
        steps = compiled("\n".join(first), inputs, changing_loops=True)
        assert len((await run(steps, world, calls=log)).result.failed) == 1
        made = _changes(world)
        world.specs.clear()

        again = "\n".join([*lines[:place], "server.open('/data/pai/new', 'w').write('y')", *lines[place:]])
        log.go_on(101)
        second = compiled(again, inputs, changing_loops=True, first_call=len(steps.tasks) + 1)
        assert not (await run(second, world, calls=log)).result.failed, f"seed {seed}\n{again}"
        made += _changes(world)
        assert set(made.values()) == {1}, f"seed {seed}\n{again}\n{made}"
        assert list(log.left_over()) == []


@dataclass
class NoFolder(AskedWorld):
    """A copy fails until somebody made a folder."""

    missing: bool = True

    def files_copy(self, device: str, source: str, destination: str) -> dict[str, Any]:
        if self.missing:
            raise ToolFailed("file_not_found")
        return super().files_copy(device, source, destination)

    def files_mkdir(self, _device: str, path: str) -> dict[str, Any]:
        self.missing = False
        return {"path": path}


async def test_a_copy_waits_for_its_folder_also_when_steps_ask_together(inputs: PlanningInputs) -> None:
    """Steps that may ask early would look up what is done before the folder is there, and find the old failure."""
    copy = f"server.cp('{LOGS}/app.log', '/data/pai/backup/app.log')"
    world = NoFolder(rng=random.Random(1), slow=lambda: 3)
    log = CallLog()
    assert (await run(compiled(copy, inputs), world, calls=log)).result.failed == ["c1"]
    log.go_on(101)
    again = compiled(f"server.mkdir('/data/pai/backup')\n{copy}", inputs, first_call=2)
    assert (await run(again, world, calls=log)).result.failed == []
