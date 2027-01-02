"""From a checked script to the tasks PAI runs: parameters, devices, order, and what is not built yet."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pai.planning.models import Plan, ScriptCallForm, TaskSpec
from pai.planning.plan_verifier import PlanVerifier
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.catalogue import ScriptCatalogue
from pai.planning.script.check import parse_script
from pai.planning.script.compile import CompiledScript, ScriptNotSupported, compile_script
from pai.planning.script.models import ScriptClock, ScriptLimits
from pai.planning.script.program import Program
from pai.planning.script.shell_names import READ_AT_MOST
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import fleet_inputs

CLOCK = ScriptClock(start=datetime(2027, 1, 1, 4, 0, tzinfo=UTC), timezone="Asia/Kolkata")
LOGS = "/data/pai/logs"


@pytest.fixture
async def inputs(tmp_path: Path) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path)


def compiled(
    script: str,
    inputs: PlanningInputs,
    *,
    changing_loops: bool = False,
    scheduled_scripts: bool = False,
    first_call: int = 1,
) -> CompiledScript:
    """The tasks of a script that has to pass the language check."""
    catalogue = ScriptCatalogue(inputs, fleet.LAPTOP)
    program = parse_script(script, catalogue, ScriptLimits(), first_call=first_call)
    assert isinstance(program, Program), program
    return compile_script(
        program, catalogue, inputs, CLOCK, "", changing_loops=changing_loops, scheduled_scripts=scheduled_scripts
    )


def steps(script: str, inputs: PlanningInputs) -> dict[str, TaskSpec]:
    """The tasks by id."""
    return {task.id: task for task in compiled(script, inputs).tasks}


@pytest.mark.parametrize(
    ("script", "capability", "parameters"),
    [
        ("server.cat('/a', tail=20)", "files.read", {"path": "/a", "tail": 20}),
        ("server.cat('/a')", "files.read", {"path": "/a", "length": READ_AT_MOST}),
        ("server.open('/a').read()", "files.read", {"path": "/a", "length": READ_AT_MOST}),
        ("with server.open('/a') as f:\n    x = f.read()", "files.read", {"path": "/a", "length": READ_AT_MOST}),
        ("server.open('/a', 'w').write('hi')", "files.write", {"path": "/a", "content": "hi"}),
        ("server.open('/a', 'a').write('hi')", "files.write", {"path": "/a", "content": "hi", "append": True}),
        (
            "with server.open('/a', 'w') as f:\n    f.write('one ')\n    f.write('two')",
            "files.write",
            {"path": "/a", "content": "one two"},
        ),
        ("with temp.open('a.md', 'w') as f:\n    f.write('hi')", "artifact.create", {"name": "a.md", "content": "hi"}),
        ("server.grep_count('ERROR', '/a')", "files.grep", {"pattern": "ERROR", "path": "/a", "max_matches": 1000}),
        ("server.cp('/a', '/b')", "files.copy", {"source": "/a", "destination": "/b"}),
        ("server.ls('/a', limit=None)", "files.list", {"path": "/a"}),
        ("day = 1 + 1\nphone.notify('T', f'{day} days')", "notifications.send", {"title": "T", "message": "2 days"}),
        ("server.watch('job', process='train.py')", "watch.create", {"process": {"cmdline_contains": "train.py"}}),
        ("server.send('/a', phone)", "transfer.send", {"path": "/a", "from_device": "Cloud", "to_device": "Phone"}),
    ],
)
async def test_what_a_call_becomes(
    script: str, capability: str, parameters: dict[str, object], inputs: PlanningInputs
) -> None:
    labels = {device.name: device.label for device in ScriptCatalogue(inputs, fleet.LAPTOP).devices}
    wanted = {
        name: {"Cloud": labels["server"], "Phone": labels["phone"]}.get(str(value), value)
        for name, value in parameters.items()
    }
    task = steps(script, inputs)["c1"]
    assert task.capability == capability
    assert {name: task.parameters[name] for name in wanted} == wanted
    if capability.startswith("files."):
        assert task.parameters == wanted, "nothing else is sent"
    assert task.script is not None and task.script.form is ScriptCallForm.ONCE and not task.script.computed


async def test_the_device_of_a_call(inputs: PlanningInputs) -> None:
    found = steps("server.ls('/a')\nphone.notify('a', 'b')\nsummarize('x')\nserver.send('/a', phone)", inputs)
    assert [task.preferred_device for task in found.values()] == [fleet.SERVER, fleet.PHONE, None, None]


async def test_what_depends_on_a_result_is_worked_out_later(inputs: PlanningInputs) -> None:
    script = f"""
files = server.ls("{LOGS}", type="file")
top = max(files, key=lambda file: file.size, default=None)
count = server.grep_count("ERROR", top.path)
phone.notify("Server", f"{{count}} errors")
"""
    found = steps(script, inputs)
    assert found["c1"].script.computed == {}
    assert found["c2"].parameters == {"pattern": "ERROR", "max_matches": 1000, "path": {"$computed": "top.path"}}
    assert found["c2"].script.reads == ("c1",)
    assert found["c3"].parameters == {"title": "Server", "message": {"$computed": "f'{count} errors'"}}
    assert found["c3"].script.reads == ("c1", "c2") or found["c3"].script.reads == ("c2",)
    assert found["c3"].name == "Notifying: Server"
    assert found["c2"].name == "Counting ERROR in …"


async def test_a_call_behind_a_question_may_not_be_needed(inputs: PlanningInputs) -> None:
    script = (
        "files = server.ls('/a')\nif not files:\n    ask('Which folder?')\nphone.notify('T', f'{len(files)} files')"
    )
    task = steps(script, inputs)["c2"]
    assert task.script.form is ScriptCallForm.MAYBE
    assert task.script.decided_by == ("c1",)
    assert task.parameters["title"] == "T", "what is written out is known, also when the call may not be made"
    assert set(task.script.computed) == {"message"}


async def test_calls_under_a_condition_and_in_try(inputs: PlanningInputs) -> None:
    script = """
if len("abc") > 5:
    server.mkdir("/never")
try:
    text = server.cat("/a")
except ToolError:
    phone.notify("T", "no file")
"""
    found = steps(script, inputs)
    assert list(found) == ["c2", "c3"], "a condition that is known already leaves no step behind"
    read, told = found["c2"].script, found["c3"].script
    assert read is not None and (read.form, read.in_try) == (ScriptCallForm.ONCE, True)
    assert told is not None and (told.form, told.in_try) == (ScriptCallForm.MAYBE, False)
    assert told.decided_by == ("c2",)
    assert found["c3"].parameters == {"title": "T", "message": "no file"}


_ORDER = [
    # two calls, and how the second waits: for the end of the first, for its success, or not at all
    ("server.ls('/a')\nserver.cat('/b')", "no"),
    ("server.ls('/a')\nphone.notify('a', 'b')", "no"),
    ("server.mkdir('/a')\nserver.ls('/b')", "end"),
    ("server.ls('/a')\nserver.mkdir('/b')", "end"),
    ("server.mkdir('/a')\nlaptop.mkdir('/a')", "no"),
    ("notes.create('a', 'b')\nsummarize('x')", "end"),
    ("laptop.open('/a.txt', 'w').write('x')\nlaptop.send('/a.txt', phone)", "success"),  # it needs the file
    # a step that cannot be undone needs the step that saved the same file
    ("server.cp('/a', '/b')\nserver.rm('/a')", "success"),
    ("server.cp('/a/x', '/b')\nserver.rm('/a')", "success"),
    ("server.cp('/a', '/b')\nserver.rm('/a/x')", "success"),
    ("server.send('/a', phone)\nserver.rm('/a')", "success"),
    ("server.cp('/a', '/b')\nserver.rm('/other')", "end"),
    ("server.cp('/a', '/b')\nserver.rm('/ab')", "end"),
    ("server.rm('/a')\nserver.rm('/b')", "end"),
    ("server.cp('/a', '/b')\nlaptop.rm('/a')", "no"),
    ("server.cp('/a', '/b')\nserver.cp('/a', '/c')", "end"),  # nothing is lost by the second copy
]


@pytest.mark.parametrize(("script", "waits"), _ORDER)
async def test_how_the_second_call_waits_for_the_first(script: str, waits: str, inputs: PlanningInputs) -> None:
    task = steps(script, inputs)["c2"]
    assert ("success" if "c1" in task.depends_on else "end" if "c1" in task.after else "no") == waits


async def test_a_file_copied_by_its_text_is_deleted_only_after_the_copy(inputs: PlanningInputs) -> None:
    script = "text = server.cat('/a')\nshort = summarize(text)\nlaptop.open('/b', 'w').write(short)\nserver.rm('/a')"
    assert steps(script, inputs)["c4"].depends_on == ["c3"]


async def test_files_nobody_can_tell_apart_yet_count_as_the_same(inputs: PlanningInputs) -> None:
    script = "a = server.ls('/a')\nb = a[0].path\nserver.cp(b, '/b')\nserver.rm(a[0].path)"
    assert steps(script, inputs)["c3"].depends_on == ["c2"]


async def test_a_wait_that_follows_from_another_is_not_repeated(inputs: PlanningInputs) -> None:
    script = "server.mkdir('/a')\nserver.mkdir('/b')\nserver.mkdir('/c')"
    assert steps(script, inputs)["c3"].after == ["c2"]


async def test_a_file_pai_holds_is_sent_by_reference(inputs: PlanningInputs) -> None:
    script = "with temp.open('a.md', 'w') as f:\n    f.write('hi')\ntemp.send('a.md', laptop)"
    task = steps(script, inputs)["c2"]
    assert task.parameters["path"] == {"$ref": {"task": "c1"}}
    assert task.parameters["from_device"] == "server"
    assert task.depends_on == ["c1"]
    assert task.script.computed == {}


@pytest.mark.parametrize(
    ("script", "why"),
    [
        ("@every('day 09:00')\ndef job():\n    print(server.df())", "works something out when it runs"),
        ("if len('a') > 5:\n    ask('?')\n    print('x')\nserver.cat(1 / 0)", "ZeroDivisionError"),
        ("temp.send('a.md', laptop)", "no earlier step made"),
        ("with temp.open('a.md', 'a') as f:\n    f.write('hi')", "cannot be added to"),
        ("pid = server.ps()[0].pid\nserver.kill(pid)", "parameters the user can see"),
        ("server.send(server.cat('/a'), phone)", "no listing returned"),
        ("name = server.cat('/a')\nserver.docker.restart(name)", "docker.ps of that device did not return"),
        ("server.ls('/a', sort='colour')", "sort"),
    ],
)
async def test_what_is_planned_the_other_way(script: str, why: str, inputs: PlanningInputs) -> None:
    with pytest.raises(ScriptNotSupported, match=why) as refused:
        compiled(script, inputs)
    assert refused.value.line >= 1


@pytest.mark.parametrize(
    "script",
    [
        "server.ls('/a')\nask('Which one?')\nserver.rm('/a/b')",
        "def unused(path):\n    return server.cat(path)\nserver.ls('/a')",
    ],
)
async def test_a_call_that_is_never_made_is_no_step(script: str, inputs: PlanningInputs) -> None:
    assert [task.capability for task in compiled(script, inputs).tasks] == ["files.list"]


async def test_the_tasks_pass_the_verifier(inputs: PlanningInputs) -> None:
    """Also the order: everything a step needs is before it, and nothing waits in a circle."""
    script = f"""
files = server.ls("{LOGS}")
if not files:
    ask("Which folder?")
server.cp(files[0].path, "/data/pai/backup/a")
server.rm(files[0].path)
phone.notify("Done", files[0].name)
"""
    plan = Plan(id="p", goal="", tasks=compiled(script, inputs).tasks)
    verifier = PlanVerifier(None)
    assert verifier._validate_dependencies(plan) == []
    assert verifier._validate_computed(plan) == []
    assert verifier._validate_references(plan) == []


def _broken(task: TaskSpec) -> dict[str, TaskSpec]:
    """A step of a script, damaged in one way each."""
    record = json.loads(json.dumps(task.to_dict()))
    script = record["script"]
    return {
        "there is none": TaskSpec.from_dict({**record, "script": None}),
        "do not fit": TaskSpec.from_dict({**record, "parameters": {"path": "/a"}}),
        "unknown task": TaskSpec.from_dict({**record, "script": {**script, "reads": ["c9"]}}),
        "does not wait": TaskSpec.from_dict({**record, "after": [], "depends_on": []}),
        "cannot take values": TaskSpec.from_dict({**record, "capability": "process.kill"}),
    }


@pytest.mark.parametrize("why", ["there is none", "do not fit", "unknown task", "does not wait", "cannot take values"])
async def test_the_verifier_refuses_a_damaged_step(why: str, inputs: PlanningInputs) -> None:
    first, second = compiled("files = server.ls('/a')\nserver.cat(files[0].path)", inputs).tasks
    plan = Plan(id="p", goal="", tasks=[first, _broken(second)[why]])
    issues = PlanVerifier(None)._validate_computed(plan)
    assert any(why in issue for issue in issues), issues


async def test_what_is_kept_with_the_plan(inputs: PlanningInputs) -> None:
    script = "server.ls('/a')"
    record = compiled(script, inputs).record
    assert record.text.strip() == script
    assert record.clock == CLOCK
    assert record.table.devices["server"].id == fleet.SERVER
    assert type(record).model_validate_json(record.model_dump_json()) == record
