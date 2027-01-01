"""A function under ``@at`` or ``@every`` with one call whose values are known: an ordinary schedule (PAI-ORCH-045, 5.1)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pai.planning.models import ScriptCallForm, TaskSpec
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.compile import NotInALoop, ScheduleMistake, ScriptNotSupported, ValueNotGiven
from pai.planning.script.runner import ScriptRunner
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import check, fleet_inputs
from tests.planning.script.test_script_compile import compiled, steps

LOGS = "/data/pai/logs"
DAILY = {"repeat": "cron", "cron": "0 9 * * *", "timezone": "Asia/Kolkata"}


@pytest.fixture
async def inputs(tmp_path: Path) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path)


def daily(*lines: str, above: str = "", below: str = "") -> str:
    """A script with one function that runs every day."""
    body = "".join(f"\n    {line}" for line in lines)
    return f"{above}\n@every('day 09:00')\ndef job():{body}\n{below}"


def only(script: str, inputs: PlanningInputs) -> TaskSpec:
    """The one step of a script."""
    [task] = steps(script, inputs).values()
    assert task.capability == "schedule.create"
    return task


@pytest.mark.parametrize(
    ("call", "what"),
    [
        (
            "phone.notify('Pills', 'Take them')",
            {"title": "Pills", "body": "Take them", "target_device_id": fleet.PHONE},
        ),
        ("notify('Pills', 'Take them')", {"title": "Pills", "body": "Take them"}),  # wherever the user is then
        (
            f"server.ls('{LOGS}', limit=5)",
            {
                "title": f"Listing {LOGS}",
                "capability": "files.list",
                "parameters": {"path": LOGS, "limit": 5},
                "target_device_id": fleet.SERVER,
            },
        ),
        (
            "server.open('/data/pai/a', 'w').write('hi')",
            {
                "title": "Writing /data/pai/a",
                "capability": "files.write",
                "parameters": {"path": "/data/pai/a", "content": "hi"},
                "target_device_id": fleet.SERVER,
            },
        ),
        (
            "notes.create('Day', 'begins')",
            {
                "title": "Saving the note Day",
                "capability": "notes.create",
                "parameters": {"title": "Day", "body": "begins"},
            },
        ),
    ],
)
async def test_what_is_scheduled(call: str, what: dict[str, Any], inputs: PlanningInputs) -> None:
    task = only(daily(call), inputs)
    assert task.parameters == what | DAILY
    assert task.script is not None
    assert task.script.form is ScriptCallForm.ONCE
    assert not task.script.is_open


@pytest.mark.parametrize(
    "script",
    [
        daily("phone.notify(title, text)", above="title = 'Pills'\nwho = 'Ann'\ntext = f'Ask {who}'"),
        daily("say('Ask Ann')", above="def say(text):\n    phone.notify('Pills', text)"),
        daily(
            "say()",
            above="who = 'Ann'\ndef text():\n    return f'Ask {who}'\ndef say():\n    phone.notify('Pills', text())",
        ),
        daily("phone.notify(words[0], words[1])", above="words = ['Pills', 'Ask Ann']"),
        daily("who = 'Ann'\n    phone.notify('Pills', f'Ask {who}')", above="who = server.cat('/a')"),
        daily("phone.notify('Pills', 'Ask Ann')\n    print('told')", below="print('Set.')"),
        "import re as words\n" + daily("phone.notify('Pills', words.sub('Bob', 'Ann', 'Ask Bob'))"),
    ],
)
async def test_it_takes_along_what_it_needs(script: str, inputs: PlanningInputs) -> None:
    [task] = [task for task in compiled(script, inputs).tasks if task.capability == "schedule.create"]
    assert (task.parameters["title"], task.parameters["body"]) == ("Pills", "Ask Ann")


@pytest.mark.parametrize(
    ("script", "why"),
    [
        (daily("phone.notify('Disk', str(used))", above="used = server.df()"), "`used` is gone: it comes from a call"),
        (
            daily("phone.notify('Log', short)", above="text = server.cat('/a')\nshort = text.strip()"),
            "`text` is gone",
        ),
        (daily("say()", above="t = server.cat('/a')\ndef say():\n    phone.notify('Log', t)"), "`t` is gone"),
        (daily("phone.notify('Day', f'{now}')", above="now = datetime.now()"), "comes from the clock"),
        (daily("phone.notify('N', str(n))", above="n = 1\nn = 2"), "`n` is gone: it can change"),
        (daily("phone.notify('N', str(n))", above="n = 1", below="n += 1"), "can change"),
        (daily("phone.notify('N', n)", above="if len('a') == 1:\n    n = 'a'"), "can change"),
        (daily("phone.notify('N', n)", above="for n in ['a', 'b']:\n    print(n)"), "can change"),
        (daily("phone.notify('N', n[0])", above="n = ['a']", below="n.append('b')"), "can change"),
        (daily("n.append('b')\n    phone.notify('N', n[0])", above="n = ['a']"), "starts anew each time"),
        (daily("n['a'] = 'b'\n    phone.notify('N', n['a'])", above="n = {}"), "starts anew each time"),
        (daily("ask('Shall I?')"), "nobody is there to answer"),
        (daily("phone.notify('a', 'b')\n    more('?')"), "nobody is there to answer"),
        (daily("schedule.delete('Pills')"), "cannot make, change or delete schedules"),
        ("@at('today 09:00')\ndef job():\n    notify('a', 'b')", "already over"),
        ("@at('15:00', tz=ZoneInfo('Asia/Tokyo'))\ndef job():\n    notify('a', 'b')", "written as text"),
    ],
)
async def test_what_the_model_is_told(script: str, why: str, inputs: PlanningInputs) -> None:
    with pytest.raises(ScheduleMistake, match=why):
        compiled(script, inputs)


@pytest.mark.parametrize(
    ("script", "why"),
    [
        (daily("phone.notify('a', 'b')", "server.ls('/a')"), "works something out"),
        (daily("phone.notify('Disk', str(server.df()[0].used_percent))"), "works something out"),
        (daily("print(server.df()[0].used_percent)"), "works something out"),
        (daily("notify('Day', f'{datetime.now():%A}')"), "works something out"),
        (daily("for name in ['a', 'b']:\n        notify('Name', name)"), "changed in a loop"),
        (daily("for name in ['a', 'b']:\n        server.ls(name)"), "works something out"),
        (
            daily("try:\n        phone.notify('Pills', 'Ask Ann')\n    except ToolError:\n        print('no')"),
            "works something out",
        ),
        (daily("if len('a') > 1:\n        notify('a', 'b')"), "works something out"),
        (
            daily("last = '/a'\n    for name in server.ls(last):\n        last = server.cat(last)"),
            "depends on the round before",
        ),
        ("for day in ['a', 'b']:\n    @at('15:00')\n    def job():\n        notify('a', 'b')", "in a loop"),
        (
            "def outer():\n    @at('15:00')\n    def job():\n        notify(x, 'b')\n    x = 'a'\nouter()",
            "does not stand alone",
        ),
    ],
)
async def test_what_is_planned_the_other_way(script: str, why: str, inputs: PlanningInputs) -> None:
    with pytest.raises(ScriptNotSupported, match=why) as refused:
        compiled(script, inputs, changing_loops="for day" in script)
    assert not isinstance(refused.value, ScheduleMistake | NotInALoop)  # the model is told nothing: it wrote no mistake


async def test_a_value_the_goal_leaves_open_is_asked_for(inputs: PlanningInputs) -> None:
    with pytest.raises(ValueNotGiven, match=r"`server\.ls` has to be told `path`"):
        compiled(daily("server.ls()"), inputs)


async def test_without_schedules_nothing_is_scheduled(inputs: PlanningInputs) -> None:
    left = {name: entry for name, entry in inputs.capabilities.items() if name != "schedule.create"}
    with pytest.raises(ScriptNotSupported, match="nothing can be scheduled"):
        compiled(daily("notify('a', 'b')"), inputs.model_copy(update={"capabilities": left}))


async def test_the_order_around_a_schedule(inputs: PlanningInputs) -> None:
    """An old reminder of the same name goes first, and a list of them comes after."""
    script = f"schedule.delete('Pills')\n{daily('notify("Pills", "x")')}\nschedule.list()"
    found = steps(script, inputs)
    assert [task.capability for task in found.values()] == ["schedule.delete", "schedule.create", "schedule.list"]
    assert [task.after for task in found.values()] == [[], ["c1"], ["c2"]]


async def test_a_schedule_only_when_a_result_says_so(inputs: PlanningInputs) -> None:
    script = (
        "if server.df()[0].used_percent > 80:\n"
        "    @at('tomorrow 09:00')\n    def job():\n        notify('Disk', 'Make room')"
    )
    task = compiled(script, inputs).tasks[-1]
    assert task.script is not None
    assert task.script.form is ScriptCallForm.MAYBE
    assert task.script.decided_by == ("c1",)
    assert task.after == ["c1"]
    assert str(task.name).startswith("Only if server.df()")


async def test_the_title_says_when_and_what(inputs: PlanningInputs) -> None:
    assert only(daily("notify('Pills', 'x')"), inputs).name == 'Scheduling for "day 09:00": Notifying: Pills'
    assert len(str(only(daily(f"notify('{'P' * 90}', 'x')"), inputs).name)) <= 80


async def test_a_stored_plan_with_a_schedule_can_be_read_again(inputs: PlanningInputs) -> None:
    script = compiled(daily("notify('Pills', 'x')", below="print('Set.')"), inputs)
    runner = ScriptRunner.from_record(type(script.record).model_validate_json(script.record.model_dump_json()))
    assert (await runner.printed({})).text == "Set.\n"  # type: ignore[union-attr]


async def test_the_checks_know_a_weekday_as_one_time(inputs: PlanningInputs) -> None:
    assert check("@at('monday 09:00')\ndef job():\n    notify('a', 'b')", inputs) == []
