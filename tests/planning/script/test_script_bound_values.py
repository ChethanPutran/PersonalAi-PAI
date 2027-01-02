"""Files and containers from a result in actions that ask every time (PAI-ORCH-045, 4.5)."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from pai.planning.artifacts import FILE_REFS_KEY
from pai.planning.models import Plan, TaskSpec
from pai.planning.plan_verifier import PlanVerifier
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.references import NO_REF_FAMILIES
from pai.planning.script.bound import bound_value, refused_in_script
from pai.planning.script.compile import ScriptNotSupported, ValueNotGiven
from pai.planning.script.prepared import Ready, ScriptStepError, StepOutcome
from pai.planning.script.runner import ScriptRunner
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.security.consent.binding import BOUND_PARAMETERS
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_compile import compiled
from tests.planning.script.world import LOGS, World, run

SERVER, LAPTOP, PHONE = "catanzaro", "Amy Laptop", "MobilePhone"  # what the user calls them
SEND_NEWEST = f"""
files = server.ls("{LOGS}", pattern="*.log")
server.send(files[0].path, to=phone)
"""
RESTART_ONE = """
found = [c for c in server.docker.ps(all=True) if c.state == "exited"]
server.docker.restart(found[0].name)
"""


@pytest.fixture
async def inputs(tmp_path: Path) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path)


def listing(*names: str, folder: str = LOGS, device: str = fleet.SERVER) -> StepOutcome:
    """A listing with these names."""
    items = [{"name": name, "kind": "file", "size": 1, "modified": "2026-12-30T08:00:00Z"} for name in names]
    output = {"path": folder, "entries": list(names), "items": items, "truncated": False}
    return StepOutcome(capability="files.list", output=output, device_id=device)


def containers(*names: str, device: str = fleet.SERVER) -> StepOutcome:
    """An answer of ``docker.ps``."""
    rows = [{"name": name, "state": "exited"} for name in names]
    return StepOutcome(capability="docker.ps", output={"containers": rows}, device_id=device)


async def prepared(script: str, inputs: PlanningInputs, **outcomes: StepOutcome) -> Ready:
    """The values of the last step of ``script`` after these results."""
    plan = compiled(script, inputs)
    ready = await ScriptRunner.from_record(plan.record).prepare(plan.tasks[-1], outcomes)
    assert isinstance(ready, Ready)
    return ready


# ------------------------------------------------------------------ which parameters


async def test_only_these_parameters_may_come_from_a_result() -> None:
    allowed = {
        (capability, name)
        for capability, names in BOUND_PARAMETERS.items()
        for name in (*names, "dest_path", "from_device", "anything")
        if refused_in_script(capability, name) is None
    }
    assert allowed == {
        ("transfer.send", "path"),
        ("docker.start", "container"),
        ("docker.stop", "container"),
        ("docker.restart", "container"),
    }
    for family in NO_REF_FAMILIES:
        assert refused_in_script(f"{family}anything", "path"), family
    assert bound_value("process.kill", "pid") is None


@pytest.mark.parametrize(
    "script",
    [
        "p = server.ps()[0]\nserver.kill(p.pid)",
        "f = server.ls('/a')[0]\nserver.send(f.path, to=phone, dest='/x/' + f.name)",
        "t = server.cat('/a')\nserver.send(t, to=phone)",
        "server.docker.restart(server.cat('/a'))",
        "c = laptop.ls('/a')[0]\nserver.docker.restart(c.name)",
    ],
)
async def test_everything_else_is_planned_the_other_way(script: str, inputs: PlanningInputs) -> None:
    with pytest.raises(ScriptNotSupported):
        compiled(script, inputs)


async def test_a_name_from_the_statistics_is_looked_up_in_the_list(inputs: PlanningInputs) -> None:
    """The name has to come from docker.ps. What it is chosen by is free, and the model is told how (ISS-0538)."""
    with pytest.raises(ValueNotGiven, match=r"not from `server\.docker\.stats`.*one in server\.docker\.ps"):
        compiled("c = server.docker.stats()[0]\nserver.docker.restart(c.name)", inputs)
    script = (
        "busy = {one.name for one in server.docker.stats() if one.cpu_percent > 10}\n"
        "for one in server.docker.ps(all=True):\n    if one.name in busy:\n        server.docker.restart(one.name)"
    )
    compiled(script, inputs, changing_loops=True)


# ------------------------------------------------------------------ a whole run


async def test_a_listed_file_is_sent_from_where_it_is(inputs: PlanningInputs) -> None:
    ran = await run(compiled(SEND_NEWEST, inputs))
    assert ran.result.status == "completed", ran.result
    assert ran.world.sent == [(SERVER, f"{LOGS}/app.log", PHONE)]
    step = ran.world.specs["c2"]
    assert step.metadata[TAINTED_INPUTS_KEY] == ["path"]
    assert FILE_REFS_KEY not in step.metadata, "the file must not be copied to PAI before it is sent"


async def test_a_container_docker_ps_named_is_restarted(inputs: PlanningInputs) -> None:
    ran = await run(compiled(RESTART_ONE, inputs))
    assert ran.result.status == "completed", ran.result
    assert ran.world.restarted == ["db"]
    assert ran.world.specs["c2"].metadata[TAINTED_INPUTS_KEY] == ["container"]


async def test_each_round_of_a_loop_is_its_own_step(inputs: PlanningInputs) -> None:
    script = f"""
for c in server.docker.ps(all=True):
    server.docker.restart(c.name)
for f in server.ls("{LOGS}", pattern="*.log"):
    server.send(f.path, to=laptop)
for name in ["web", "cache"]:
    server.docker.restart(name)
"""
    ran = await run(compiled(script, inputs, changing_loops=True))
    assert ran.result.status == "completed", ran.result
    assert ran.world.restarted == ["web", "db", "web", "cache"]
    assert [path for _, path, _ in ran.world.sent] == [f"{LOGS}/app.log", f"{LOGS}/web.log"]


async def test_a_photo_goes_straight_to_another_device(inputs: PlanningInputs) -> None:
    """The example of the prompt."""
    ran = await run(compiled("photo = phone.camera.capture(lens='back')\nphone.send(photo, to=laptop)", inputs))
    assert ran.result.status == "completed", ran.result
    assert ran.world.sent == [(PHONE, "/home/amy/Pictures/1.jpg", LAPTOP)]


async def test_a_file_the_script_made_itself_is_sent(inputs: PlanningInputs) -> None:
    script = f"""
f = server.ls("{LOGS}", pattern="*.log")[0]
copy = "/data/pai/backup/" + f.name
server.cp(f.path, copy)
server.send(copy, to=phone)
"""
    ran = await run(compiled(script, inputs))
    assert ran.result.status == "completed", ran.result
    assert ran.world.sent == [(SERVER, "/data/pai/backup/app.log", PHONE)]


async def test_it_asks_again_also_when_taint_tracking_is_off(inputs: PlanningInputs) -> None:
    ran = await run(compiled(SEND_NEWEST, inputs), taint_tracking=False)
    assert ran.world.specs["c2"].metadata[TAINTED_INPUTS_KEY] == ["path"]


# ------------------------------------------------------------------ values that must not get through


async def test_a_listing_of_another_device_does_not_count(inputs: PlanningInputs) -> None:
    assert (await prepared(SEND_NEWEST, inputs, c1=listing("a.log"))).parameters == {"path": f"{LOGS}/a.log"}
    with pytest.raises(ScriptStepError, match="value_not_from_result"):
        await prepared(SEND_NEWEST, inputs, c1=listing("a.log", device=fleet.LAPTOP))


async def test_containers_of_another_device_do_not_count(inputs: PlanningInputs) -> None:
    assert (await prepared(RESTART_ONE, inputs, c1=containers("db"))).parameters == {"container": "db"}
    with pytest.raises(ScriptStepError, match="value_not_from_result"):
        await prepared(RESTART_ONE, inputs, c1=containers("db", device=fleet.LAPTOP))


@pytest.mark.parametrize(
    "path",
    [
        'f.path + ".gz"',  # not the file that was listed
        '"/data/pai/other/" + f.name',
        'f.path.replace("logs", "secret")',
        'server.cat("/data/pai/notes.txt")[:0] + "/etc/" + f.name',
    ],
)
async def test_a_path_that_is_put_together_is_not_enough(path: str, inputs: PlanningInputs) -> None:
    script = f'f = server.ls("{LOGS}")[0]\nserver.send({path}, to=phone)'
    ran = await run(compiled(script, inputs))
    assert ran.world.sent == []
    assert "value_not_from_result" in str(ran.result), ran.result


async def test_the_folder_and_the_name_of_a_listed_file_are_the_file(inputs: PlanningInputs) -> None:
    script = f'f = server.ls("{LOGS}")[0]\nserver.send("{LOGS}/" + f.name, to=phone)'
    assert (await run(compiled(script, inputs))).world.sent == [(SERVER, f"{LOGS}/app.log", PHONE)]


async def test_part_of_a_container_name_is_not_enough(inputs: PlanningInputs) -> None:
    script = "c = server.docker.ps()[0]\nserver.docker.restart(c.name[:2])"
    ran = await run(compiled(script, inputs))
    assert ran.world.restarted == []
    assert "value_not_from_result" in str(ran.result)


async def test_a_file_made_on_another_device_does_not_count(inputs: PlanningInputs) -> None:
    script = f"""
f = server.ls("{LOGS}", pattern="*.log")[0]
copy = laptop.home + "/" + f.name
laptop.open(copy, "w").write("x")
server.send(copy, to=phone)
"""
    ran = await run(compiled(script, inputs))
    assert ran.world.sent == []
    assert "value_not_from_result" in str(ran.result), ran.result


async def test_a_copy_that_failed_is_no_file(inputs: PlanningInputs) -> None:
    """Two copies, one gap: the file of the gap is not sent, the other one is."""
    script = f"""
for f in server.ls("{LOGS}", pattern="*.log"):
    copy = "/data/pai/backup/" + f.name
    server.cp(f.path, copy)
    server.send(copy, to=phone)
"""
    ran = await run(compiled(script, inputs, changing_loops=True), World(fails={"c2#0"}))
    assert [path for _, path, _ in ran.world.sent] == ["/data/pai/backup/web.log"]


async def test_a_stored_plan_with_another_action_is_stopped(inputs: PlanningInputs) -> None:
    plan = compiled(RESTART_ONE, inputs)
    runner = ScriptRunner.from_record(plan.record)
    step = dataclasses.replace(plan.tasks[1], capability="process.kill")
    with pytest.raises(ScriptStepError, match="value_not_allowed"):
        await runner.prepare(step, {"c1": containers("db")})


async def test_the_verifier_lets_these_plans_through_and_no_others(inputs: PlanningInputs) -> None:
    verifier = PlanVerifier(None)
    for script in (SEND_NEWEST, RESTART_ONE):
        plan = Plan(id="p", goal="", tasks=compiled(script, inputs).tasks)
        assert verifier._validate_computed(plan) == []
    first, second = compiled(RESTART_ONE, inputs).tasks
    other: list[TaskSpec] = [first, dataclasses.replace(second, capability="shell.exec")]
    assert any(
        "cannot take values" in issue for issue in verifier._validate_computed(Plan(id="p", goal="", tasks=other))
    )


async def test_a_value_that_is_no_text_is_refused(inputs: PlanningInputs) -> None:
    odd: Any = [["db"], {"name": "db"}, 5]
    for name in odd:
        outcome = StepOutcome(
            capability="docker.ps",
            output={"containers": [{"name": name, "state": "exited"}]},
            device_id=fleet.SERVER,
        )
        with pytest.raises(ScriptStepError):
            await prepared(RESTART_ONE, inputs, c1=outcome)
