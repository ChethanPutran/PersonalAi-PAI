"""A whole script under ``@at`` or ``@every``: what may run with nobody there, and what is stored (PAI-ORCH-045, 5.2)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pai.planning.models import TaskSpec
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.compile import ScheduleMistake, ScriptNotSupported
from pai.planning.script.runner import ScriptRunner
from pai.planning.script.scheduled import (
    SCHEDULED_SCRIPT_KEY,
    SCRIPT_RUN,
    STORED_KEY,
    ScheduledScript,
    readable,
)
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_compile import CLOCK, compiled
from tests.planning.script.test_script_schedules import LOGS, daily

COUNT = f"n = server.grep_count('ERROR', '{LOGS}/app.log')"


@pytest.fixture
async def inputs(tmp_path: Path) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path)


def scheduled(script: str, inputs: PlanningInputs) -> tuple[TaskSpec, ScheduledScript]:
    """The step that makes the schedule, and the script it is to run."""
    [task] = [
        one for one in compiled(script, inputs, scheduled_scripts=True).tasks if one.capability == "schedule.create"
    ]
    assert task.parameters["capability"] == SCRIPT_RUN
    return task, ScheduledScript.model_validate(task.metadata[SCHEDULED_SCRIPT_KEY])


@pytest.mark.parametrize(
    ("script", "what"),
    [
        (daily(COUNT, "if n > 3:\n        notify('Errors', f'{n}')"), ["files.grep", "notifications.send"]),
        (daily("notify('Day', f'{datetime.now():%A}')"), ["notifications.send"]),
        (daily("phone.notify('a', 'b')", f"server.ls('{LOGS}')"), ["notifications.send", "files.list"]),
        (
            daily(f"texts = [server.cat(f.path) for f in server.ls('{LOGS}')]", "notify('Logs', summarize(texts[0]))"),
            ["files.list", "files.read", "text.summarize", "notifications.send"],
        ),
        (
            daily(
                f"day = f'{{datetime.now():%Y-%m-%d}}'\n    text = server.cat('{LOGS}/app.log')",
                "server.open(f'/data/pai/{day}.md', 'w').write(text)",
            ),
            ["files.read", "files.write"],
        ),
        (daily(f"text = server.cat('{LOGS}/app.log')", "notes.create('Log', text)"), ["files.read", "notes.create"]),
        (
            daily(f"text = server.cat('{LOGS}/app.log')", "phone.notify('Log', text)"),
            ["files.read", "notifications.send"],
        ),
        (
            daily("for name in ['a', 'b']:\n        text = server.cat(f'/data/pai/{name}')\n        print(len(text))"),
            ["files.read"],
        ),
        (
            daily("try:\n        server.cat('/data/pai/a')\n    except ToolError:\n        notify('a', 'is gone')"),
            ["files.read", "notifications.send"],
        ),
    ],
)
async def test_what_may_run_with_nobody_there(script: str, what: list[str], inputs: PlanningInputs) -> None:
    _, stored = scheduled(script, inputs)
    assert [step.capability for step in stored.steps()] == what
    with pytest.raises(ScriptNotSupported, match="works something out"):
        compiled(script, inputs)  # not while it is turned off


@pytest.mark.parametrize(
    ("script", "why"),
    [
        (daily("server.rm(server.ls('/data/pai')[0].path)"), "cannot take `path` from a result"),
        (daily("f = server.ls('/data/pai')[0]", "server.open(f'/data/pai/{f.name}', 'w').write('x')"), "`path` from a"),
        (daily("f = server.ls('/data/pai')[0]", "server.cp(f.path, '/data/pai/b')"), "from a result"),
        (daily(f"note = server.cat('{LOGS}/app.log')", "notes.create(note, 'x')"), "cannot take `title` from a result"),
        (daily(f"who = server.cat('{LOGS}/app.log')", "maps.geocode(who)"), "from a result"),
        (daily("server.shell.exec('df -h')", "notify('a', 'b')"), "needs the user's approval every time"),
        (
            daily(f"text = server.cat('{LOGS}/app.log')", "laptop.open('/home/me/a', 'w').write(text)"),
            "another device",
        ),
        (
            daily(f"text = summarize(server.cat('{LOGS}/app.log'))", "laptop.open('/home/me/a', 'w').write(text)"),
            "another device",
        ),
        (
            daily(
                f"text = server.cat('{LOGS}/app.log')",
                "notes.create('Log', text)",
                "found = notes.search('Log')",
                "laptop.open('/home/me/a', 'w').write(f'{found}')",
            ),
            "another device",
        ),
        (daily("print('x')"), "calls nothing"),
        (daily(*[f"server.cat('/data/pai/{n}')" for n in range(21)]), "at most 20 calls"),
        (daily("if ask('Go?') == 'yes':\n        notify('a', 'b')"), "nobody is there to answer"),
        (daily(COUNT, "schedule.delete('Pills')"), "cannot make, change or delete schedules"),
    ],
)
async def test_what_is_refused(script: str, why: str, inputs: PlanningInputs) -> None:
    with pytest.raises(ScheduleMistake, match=why):
        scheduled(script, inputs)


async def test_a_path_out_of_a_text_is_refused_because_nobody_reads_it(inputs: PlanningInputs) -> None:
    script = daily("path = server.cat('/data/pai/where')", "server.cat(path)", "notify('a', 'b')")
    with pytest.raises(ScheduleMistake, match="nobody is there to read it"):
        scheduled(script, inputs)
    with pytest.raises(ScriptNotSupported, match="in `job`"):
        compiled(script, inputs)


async def test_a_loop_may_change_something_when_any_loop_may(inputs: PlanningInputs) -> None:
    script = daily("for name in ['a', 'b']:\n        server.mkdir(f'/data/pai/{name}')")
    [task] = compiled(script, inputs, scheduled_scripts=True, changing_loops=True).tasks
    assert task.parameters["capability"] == SCRIPT_RUN
    with pytest.raises(ScriptNotSupported, match="changed in a loop"):
        compiled(script, inputs, scheduled_scripts=True)


async def test_twenty_calls_are_fine(inputs: PlanningInputs) -> None:
    _, stored = scheduled(daily(*[f"server.cat('/data/pai/{n}')" for n in range(20)]), inputs)
    assert len(stored.steps()) == 20


@pytest.mark.parametrize(
    ("function", "title"),
    [
        ("def check_logs():\n    ", "Check logs"),
        ("def job():\n    '''look at the logs.\n\n    Every day.'''\n    ", "Look at the logs"),
        ("def _():\n    ", "_"),
    ],
)
async def test_what_it_is_called(function: str, title: str, inputs: PlanningInputs) -> None:
    script = f"@every('day 09:00')\n{function}{COUNT}\n    notify('Errors', f'{{n}}')\n"
    task, _ = scheduled(script, inputs)
    assert task.parameters["title"] == title


async def test_what_is_stored(inputs: PlanningInputs) -> None:
    script = daily(COUNT, "phone.notify('Errors', f'{n}')", "notify('Errors', f'{n}')", above="server.ls('/data/pai')")
    task, stored = scheduled(script, inputs)
    assert task.parameters["parameters"] == {"script": stored.record.sha256}  # the script is no parameter
    assert stored.record.text.startswith("def job():")  # alone, without what the rest of the plan does
    assert [step.preferred_device for step in stored.steps()] == [fleet.SERVER, fleet.PHONE, None]
    kept = stored.parameters()
    assert ScheduledScript.stored_in(kept) == stored
    assert list(kept) == [STORED_KEY]
    assert readable({}) == readable({STORED_KEY: {"record": 1}}) == {}


async def test_what_the_user_reads_before_approving(inputs: PlanningInputs) -> None:
    script = daily(
        f"texts = [server.cat(f.path) for f in server.ls('{LOGS}')]",
        "short = summarize(texts[0])",
        "server.open(f'/data/pai/{datetime.now():%Y}.md', 'w').write(short)",
        "phone.notify('Logs', short)",
        "notify('Logs', 'Done')",
    )
    _, stored = scheduled(script, inputs)
    shown = readable(stored.parameters())
    assert list(shown) == ["steps", "script"] and shown["script"] == stored.record.text
    steps = shown["steps"]
    assert [step["title"] for step in steps] == [step.title for step in stored.steps()]
    assert [step["device"] for step in steps] == [fleet.SERVER, fleet.SERVER, "self", fleet.SERVER, fleet.PHONE, None]
    assert [step["uses"] for step in steps] == [[], [1], [1, 2], [3], [3], []]
    assert steps[0]["open"] == steps[5]["open"] == {}
    assert steps[3]["open"]["path"] == "f'/data/pai/{datetime.now():%Y}.md'"  # the title only says "Writing …"
    assert steps[4]["open"] == {"message": "short"}


async def test_the_clock_is_the_one_of_each_run(inputs: PlanningInputs) -> None:
    script = daily("server.open(f'/data/pai/{datetime.now():%Y-%m-%d}.md', 'w').write('on')")
    _, stored = scheduled(script, inputs)
    [step] = stored.steps()
    assert step.parameters["path"] == {"$computed": "f'/data/pai/{datetime.now():%Y-%m-%d}.md'"}
    for days in (1, 2):
        now = CLOCK.start.astimezone(UTC) + timedelta(days=days)
        runner = ScriptRunner.from_record(stored.record.model_copy(update={"clock": stored.record.clock.at(now)}))
        [call], complete = runner.foreseen(step)
        assert complete
        assert call["path"] == f"/data/pai/{datetime.astimezone(now, CLOCK.zone):%Y-%m-%d}.md"


async def test_a_reminder_stays_a_reminder(inputs: PlanningInputs) -> None:
    [task] = compiled(daily("notify('Pills', 'Take them')"), inputs, scheduled_scripts=True).tasks
    assert task.parameters["body"] == "Take them"
    assert SCHEDULED_SCRIPT_KEY not in task.metadata
