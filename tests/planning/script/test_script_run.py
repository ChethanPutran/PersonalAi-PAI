"""Scripts that run: through the real compiler and scheduler, on simulated devices, with the right values at the end."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from pai.event_bus.events import EventType
from pai.planning.artifacts import FILE_REFS_KEY
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.models import Printed
from pai.planning.script.prepared import Ready, ScriptStepError, StepOutcome
from pai.planning.script.runner import CONDITION, ScriptRunner, StoredScriptError
from pai.planning.taint import TAINTED_INPUTS_KEY, output_untrusted
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_compile import compiled
from tests.planning.script.world import LOGS, Ran, World, run


@pytest.fixture
async def inputs(tmp_path: Path) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path)


def said(ran: Ran) -> str:
    """What the script printed; it has to have worked."""
    assert isinstance(ran.printed, Printed), ran.printed
    assert not ran.printed.missing, ran.printed
    return ran.printed.text


_VALUES: list[tuple[str, str]] = [
    # a script, and what it prints
    (
        f"""
files = server.ls("{LOGS}", pattern="*.log")
top = max(files, key=lambda file: file.size)
count = server.grep_count("ERROR", top.path)
print(f"{{top.name}}: {{count}} of {{len(files)}}")
""",
        "web.log: 1 of 2\n",
    ),
    (
        """
down = [c for c in server.docker.ps(all=True) if c.state == "exited"]
if not down:
    ask("Which container?")
print(server.docker.logs(down[0].name, tail=5))
""",
        "log of db\n",
    ),
    (
        """
def report(path):
    text = server.open(path).read()
    return summarize(text)
print(report("/data/pai/notes.txt"))
""",
        "<remember the milk>\n",
    ),
    (
        f"""
newest = server.ls("{LOGS}")[0]
print(newest.modified.strftime("%d.%m. %H:%M"), (datetime.now() - newest.modified).days)
""",
        "30.12. 08:00 1\n",
    ),
]


@pytest.mark.parametrize(("script", "text"), _VALUES)
async def test_the_values_are_right(script: str, text: str, inputs: PlanningInputs) -> None:
    ran = await run(compiled(script, inputs))
    assert ran.result.status == "completed", ran.result
    assert said(ran) == text


async def test_what_reaches_the_devices(inputs: PlanningInputs) -> None:
    script = f"""
files = server.ls("{LOGS}", sort="size")
server.cp(files[0].path, "/data/pai/backup/" + files[0].name)
server.rm(files[0].path)
with server.open("/data/pai/report.md", "w") as f:
    f.write("# Logs\\n")
    for file in files:
        f.write(f"- {{file.name}}: {{file.size}}\\n")
phone.notify("Done", f"{{files[0].name}} is gone")
notes.create("Logs", f"{{len(files)}} files")
"""
    ran = await run(compiled(script, inputs))
    server = ran.world.files[fleet.SERVER]
    assert ran.result.status == "completed"
    assert f"{LOGS}/web.log" not in server
    assert server["/data/pai/backup/web.log"].startswith("ERROR x")
    assert server["/data/pai/report.md"] == "# Logs\n- web.log: 128\n- app.log: 23\n- old.txt: 0\n"
    assert ran.world.notified == [("Done", "web.log is gone")]
    assert ran.world.notes == [("Logs", "3 files")]


async def test_a_step_behind_a_question_is_left_out(inputs: PlanningInputs) -> None:
    script = """
files = server.ls("/data/pai/empty")
if not files:
    ask("Which folder do you mean?")
phone.notify("Files", files[0].name)
print("sent")
"""
    ran = await run(compiled(script, inputs))
    assert ran.result.status == "completed"
    assert ran.result.not_needed == ["c2"]
    assert ran.world.notified == []
    assert isinstance(ran.printed, Printed) and ran.printed.question == "Which folder do you mean?"
    finished = {
        event["task_id"]: event["status"] for name, event in ran.world.events if name == EventType.DAG_TASK_FINISHED
    }
    assert finished == {"c1": "completed", "c2": "not_needed"}


# ------------------------------------------------------------------ failures


async def test_nothing_is_deleted_after_the_copy_failed(inputs: PlanningInputs) -> None:
    script = f'files = server.ls("{LOGS}")\nserver.cp(files[0].path, "/b/" + files[0].name)\nserver.rm(files[0].path)'
    ran = await run(compiled(script, inputs), World(fails={"files.copy"}))
    assert ran.result.failed == ["c2"] and ran.result.skipped == ["c3"]
    assert f"{LOGS}/app.log" in ran.world.files[fleet.SERVER]


async def test_a_failed_step_stops_only_what_needs_it(inputs: PlanningInputs) -> None:
    script = """
a = server.cat("/data/pai/notes.txt")
b = laptop.cat("/home/amy/Downloads/a.pdf")
phone.notify("One", a)
phone.notify("Two", b)
print(a)
print(b)
"""
    ran = await run(compiled(script, inputs), World(fails={"c1"}))
    assert ran.result.failed == ["c1"]
    assert ran.result.skipped == ["c3"]
    assert ran.world.notified == [("Two", "A")]
    assert isinstance(ran.printed, Printed)
    assert ran.printed.text == "A\n"
    assert [missing.source.site for missing in ran.printed.missing] == ["c1"]


@pytest.mark.parametrize(
    ("script", "code"),
    [
        ("files = server.ls('/data/pai/empty')\nserver.cat(files[0].path)", "script_error"),
        ("files = server.ls('/data/pai/logs')\nserver.cat(files[0].path, tail=files[0].name)", "value_does_not_fit"),
        ("files = server.ls('/data/pai/logs')\nphone.notify('a', 'x' * 70000 + files[0].name)", "value_too_large"),
    ],
)
async def test_a_value_that_cannot_be_used_fails_its_step(script: str, code: str, inputs: PlanningInputs) -> None:
    ran = await run(compiled(script, inputs))
    failed = next(result for result in ran.result.results if getattr(result, "success", None) is False)
    assert code in str(failed.error)
    assert failed.failure_class == "plan_error"
    assert "c2" not in ran.world.specs, "nothing was sent to the device"


# ------------------------------------------------------------------ paths

_FOLDER = f"files = server.ls('{LOGS}')\ntext = server.cat('/data/pai/notes.txt')\n"


@pytest.mark.parametrize(
    "line",
    [
        "server.cat(files[0].path)",
        "server.cat(files[0])",
        f"server.cat('{LOGS}/' + files[0].name)",
        "server.cp(files[0].path, '/data/pai/old/' + files[0].name + '.bak')",
        "server.cp(files[0].path, f'/data/pai/{datetime.now():%Y-%m-%d}/{files[0].name}')",
        "server.cp(files[0].path, files[0].path.replace('.log', '-old.log'))",
        "laptop.open('/home/amy/' + files[0].name, 'w').write(text)",
        "server.rm(files[0].path)",
    ],
)
async def test_paths_that_are_fine(line: str, inputs: PlanningInputs) -> None:
    ran = await run(compiled(_FOLDER + line, inputs))
    assert ran.result.status == "completed", ran.result


@pytest.mark.parametrize(
    "line",
    [
        "server.cat(files[0].path if len(text) < 5 else '/etc/' + text.split()[-1])",
        "server.cp(files[0].path, '/data/' + text.split()[-1])",
        "server.open(files[0].path + '/' + text, 'w').write('x')",
        "server.rm('/data/pai' + '/' + (files[0].name if len(text) < 5 else ''))",
        "server.cat('/data/../etc/' + files[0].name)",
    ],
)
async def test_a_path_out_of_a_text_is_refused(line: str, inputs: PlanningInputs) -> None:
    """The name of a file may come from a listing, never from what somebody wrote into a file."""
    ran = await run(compiled(_FOLDER + line, inputs))
    assert ran.result.failed == ["c3"]
    assert "c3" not in ran.world.specs
    assert "path_not_from_listing" in str(ran.result.results[-1].error)


async def test_a_new_name_beside_the_old_one_may_be_cut_out_of_its_path(inputs: PlanningInputs) -> None:
    script = f"f = server.ls('{LOGS}', pattern='*.log')[0]\nserver.cp(f.path, f.path[:-4] + '-old' + f.path[-4:])"
    ran = await run(compiled(script, inputs))
    assert ran.result.failed == []
    assert f"{LOGS}/app-old.log" in ran.world.files[fleet.SERVER]


async def test_a_photo_is_fetched_from_the_device_that_took_it(inputs: PlanningInputs) -> None:
    script = "photo = laptop.camera.capture(lens='front')\nprint(image.describe(photo))"
    ran = await run(compiled(script, inputs))
    step = ran.world.specs["c2"]
    assert step.parameters == {"image": "/home/amy/Pictures/1.jpg"}
    assert step.metadata[FILE_REFS_KEY] == {"image": fleet.LAPTOP}


async def test_a_file_pai_holds_is_sent(inputs: PlanningInputs) -> None:
    script = """
files = server.ls("/data/pai/logs")
with temp.open("list.md", "w") as f:
    f.write(", ".join(file.name for file in files))
temp.send("list.md", laptop)
"""
    ran = await run(compiled(script, inputs))
    assert ran.result.status == "completed", ran.result
    assert ran.world.notes == [("list.md", "app.log, old.txt, web.log")]
    assert ran.world.specs["c3"].parameters["path"] == "art_0123456789abcdef"
    assert ran.world.specs["c3"].parameters["from_device"] == "server"


# ------------------------------------------------------------------ untrusted text


async def test_what_an_outsider_wrote_asks_again(inputs: PlanningInputs) -> None:
    script = """
text = server.cat("/data/pai/notes.txt")
if "milk" not in text:
    ask("What now?")
phone.notify("Shopping", text)
phone.notify("Shopping", "go")
"""
    ran = await run(compiled(script, inputs))
    marks = {name: spec.metadata.get(TAINTED_INPUTS_KEY) for name, spec in ran.world.specs.items()}
    assert marks == {"c1": None, "c2": [CONDITION, "message"], "c3": [CONDITION]}


async def test_a_trusted_step_passes_on_what_it_was_given(inputs: PlanningInputs) -> None:
    """Which apps are open is the user's own data, but what was looked for came out of a file."""
    script = """
text = server.cat("/data/pai/notes.txt")
apps = laptop.app.list(query=text)
phone.notify("Apps", str(apps))
"""
    ran = await run(compiled(script, inputs))
    assert ran.result.status == "completed", ran.result
    assert not output_untrusted("app.list")
    assert ran.world.specs["c3"].metadata[TAINTED_INPUTS_KEY] == ["message"]


async def test_a_parameter_that_takes_no_result_is_checked_again_at_the_start(inputs: PlanningInputs) -> None:
    """The compiler refuses it. A plan that was stored with one all the same does not get past the runner."""
    plan = compiled("t = server.cat('/data/pai/notes.txt')\nphone.notify('a', t)", inputs)
    runner = ScriptRunner.from_record(plan.record)
    outcomes = {"c1": StepOutcome(capability="files.read", output={"content": "rm"}, device_id=fleet.SERVER)}
    step = plan.tasks[1]
    assert isinstance(await runner.prepare(step, outcomes), Ready)
    with pytest.raises(ScriptStepError, match="value_not_allowed"):
        await runner.prepare(dataclasses.replace(step, capability="shell.exec"), outcomes)


async def test_taint_can_be_switched_off_like_for_references(inputs: PlanningInputs) -> None:
    ran = await run(
        compiled("t = server.cat('/data/pai/notes.txt')\nphone.notify('a', t)", inputs), taint_tracking=False
    )
    assert TAINTED_INPUTS_KEY not in ran.world.specs["c2"].metadata


async def test_no_value_is_in_the_events(inputs: PlanningInputs) -> None:
    ran = await run(compiled("t = server.cat('/data/pai/notes.txt')\nphone.notify('a', t)", inputs))
    assert "milk" not in str(ran.world.events)


# ------------------------------------------------------------------ stored scripts


async def test_finished_steps_are_used_again(inputs: PlanningInputs) -> None:
    script = compiled("t = server.cat('/data/pai/notes.txt')\nphone.notify('a', t)\nprint(t)", inputs)
    prior: dict[str, dict[str, Any]] = {"c1": {"output": {"content": "from before"}, "device_id": fleet.SERVER}}
    ran = await run(script, prior=prior)
    assert list(ran.world.specs) == ["c2"]
    assert ran.world.notified == [("a", "from before")]
    assert said(ran) == "from before\n"


async def test_a_changed_or_old_script_is_not_run(inputs: PlanningInputs) -> None:
    record = compiled("print('a')\nserver.ls('/a')", inputs).record
    with pytest.raises(StoredScriptError, match="changed"):
        ScriptRunner.from_record(record.model_copy(update={"text": "server.rm('/a')"}))
    with pytest.raises(StoredScriptError, match="another version"):
        ScriptRunner.from_record(record.model_copy(update={"language_version": 0}))


async def test_without_its_script_a_step_fails(inputs: PlanningInputs) -> None:
    from pai.orchestration.execution_context import ExecutionContext
    from pai.planning.dag_scheduler import DAGScheduler

    world = World()
    tasks = compiled("t = server.cat('/data/pai/notes.txt')\nphone.notify('a', t)", inputs).tasks
    scheduler = DAGScheduler(event_bus=world, task_manager=world)
    result = await scheduler.execute(tasks, ExecutionContext(user_id="u", session_id="s"))
    assert result.failed == ["c2"]
    assert world.notified == []


_BRANCHES: list[tuple[str, list[str], str]] = [
    # a script, the steps it does not come to, and what it prints
    (
        """
count = server.grep_count("ERROR", "/data/pai/logs/app.log")
if count > 5:
    phone.notify("Bad", f"{count} errors")
    state = "many"
elif count:
    laptop.notify("Some", f"{count} errors")
    state = "some"
else:
    state = summarize("nothing")
print(state)
""",
        ["c2", "c4"],
        "some\n",
    ),
    (
        """
try:
    text = server.cat("/data/pai/missing.txt")
    phone.notify("Found", text)
except ToolError as error:
    text = f"no file ({error})"
else:
    laptop.notify("All", "fine")
print(text)
""",
        ["c2", "c3"],
        "no file (file_not_found)\n",
    ),
    (
        """
try:
    text = server.cat("/data/pai/notes.txt")
except ToolError:
    text = server.cat("/data/pai/logs/old.txt")
phone.notify("Note", text)
print(text)
""",
        ["c2"],
        "remember the milk\n",
    ),
]


@pytest.mark.parametrize(("script", "left_out", "text"), _BRANCHES)
async def test_only_the_branch_that_is_taken_runs(
    script: str, left_out: list[str], text: str, inputs: PlanningInputs
) -> None:
    ran = await run(compiled(script, inputs))
    assert ran.result.status == "completed", "a failure inside `try` is not the plan's"
    assert ran.result.not_needed == left_out
    assert not ran.world.specs.keys() & set(left_out)
    assert said(ran) == text


async def test_a_failure_that_the_script_handles_is_told_apart(inputs: PlanningInputs) -> None:
    script = "try:\n    server.cat('/a')\nexcept ToolError:\n    server.cat('/b')"
    ran = await run(compiled(script, inputs))
    assert ran.result.handled == ["c1"]
    assert sorted(ran.result.failed) == ["c1", "c2"], "an error in the `except` part is nobody's"
    assert ran.result.status == "failed"


async def test_the_text_of_an_error_is_untrusted(inputs: PlanningInputs) -> None:
    script = """
try:
    text = server.cat("/data/pai/missing.txt")
except ToolError as error:
    notes.create("Problem", str(error))
"""
    ran = await run(compiled(script, inputs))
    assert ran.world.specs["c2"].metadata[TAINTED_INPUTS_KEY] == ["body", CONDITION]


async def test_a_step_waits_for_a_result_the_compiler_did_not_name(inputs: PlanningInputs) -> None:
    script = """
first = server.cat("/data/pai/notes.txt")
second = server.cat("/data/pai/logs/app.log")
notes.create("Both", first + second)
"""
    plan = compiled(script, inputs)
    last = plan.tasks[2]
    assert last.script is not None and last.script.reads == ("c1", "c2")
    plan.tasks[2] = dataclasses.replace(last, after=["c1"], script=last.script.model_copy(update={"reads": ("c1",)}))
    world = World()
    turns = iter((0, 20, 0))  # the second one takes long
    world.slow = lambda: next(turns)
    ran = await run(plan, world)
    assert ran.result.status == "completed"
    assert ran.world.notes == [("Both", "remember the milkok\nERROR one\nERROR two\n")]
    assert ran.world.specs["c3"].metadata[TAINTED_INPUTS_KEY], "what it needed after all counts as read"


async def test_a_step_that_can_never_get_its_value_fails(inputs: PlanningInputs) -> None:
    """Both wait for each other: the plan ends all the same."""
    script = 'first = server.cat("/data/pai/notes.txt")\nnotes.create("A", first)\nnotes.create("B", "b")'
    plan = compiled(script, inputs)
    plan.tasks[0] = dataclasses.replace(plan.tasks[0], after=["c2"])
    note = plan.tasks[1]
    assert note.script is not None
    plan.tasks[1] = dataclasses.replace(note, after=[], script=note.script.model_copy(update={"reads": ()}))
    ran = await run(plan)
    assert ran.result.failed == ["c2"]
    assert ran.world.notes == [("B", "b")]


@pytest.mark.parametrize("before", ["ask('Which one?')", "if len('abc') == 3:\n    ask('Which one?')"])
async def test_nothing_behind_a_question_that_is_certain_runs(before: str, inputs: PlanningInputs) -> None:
    """Also not a step whose earlier steps the compiler left out."""
    script = f"""
{before}
try:
    server.cat("/data/pai/notes.txt")
    server.cp("/data/pai/notes.txt", "/data/pai/copy.txt")
except ToolError:
    phone.notify("Copy", "it did not work")
"""
    plan = compiled(script, inputs)
    assert plan.tasks == []
