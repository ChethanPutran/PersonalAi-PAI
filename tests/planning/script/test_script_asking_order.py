"""Steps of a script that ask together still act in the order of the script, whatever is declined (PAI-ORCH-045, 4.2)."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from pai.planning.planning_inputs import PlanningInputs
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_compile import compiled
from tests.planning.script.world import LOGS, AskedWorld, run

SCRIPTS = 100


@pytest.fixture
async def inputs(tmp_path: Path) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path)


def _script(rng: random.Random) -> str:
    """Changes that need nothing of each other, alone and in loops, each to a file with its own number."""
    lines: list[str] = []
    number = 0
    for _ in range(rng.randint(2, 5)):
        if rng.random() < 0.4:
            names = [f"/data/pai/{number + n:03}" for n in range(rng.randint(2, 5))]
            lines += [f"for path in {names}:", "    server.open(path, 'w').write('x')"]
            number += len(names)
        elif rng.random() < 0.3:
            lines.append(f"text{number} = server.cat('{LOGS}/app.log')")
        else:
            lines.append(f"server.open('/data/pai/{number:03}', 'w').write('x')")
            number += 1
    return "\n".join(lines)


@pytest.mark.parametrize("declines", [0.0, 0.3])
async def test_what_is_allowed_happens_in_order(declines: float, inputs: PlanningInputs) -> None:
    together = 0
    for seed in range(SCRIPTS):
        rng = random.Random(seed)
        script = _script(rng)
        world = AskedWorld(rng=rng, declines=declines, slow=lambda rng=rng: rng.randint(0, 6))
        await run(compiled(script, inputs, changing_loops=True), world)
        written = [str(spec.parameters["path"]) for spec in world.specs.values() if spec.capability == "files.write"]
        assert written == sorted(written), f"seed {seed}\n{script}"
        assert not world.declined & set(world.specs), "what was declined did not run"
        for group in world.shown:
            paths = [str(item.task_id) for item in group.items]
            assert len(paths) == len(set(paths)) >= 2
        together += bool(world.shown)
    assert together > SCRIPTS / 2, together
