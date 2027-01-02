"""A goal for later, planned as a script: what is scheduled, what the user reads, and what goes back to the model."""

from __future__ import annotations

import pytest

from pai.planning.planner import Planner
from pai.planning.script.scheduled import SCHEDULED_SCRIPT_KEY, SCRIPT_RUN
from tests.orchestration.test_script_requests import Ask, ask, planner
from tests.planning.live import fleet
from tests.planning.script.world import World

__all__ = ["ask", "planner"]
pytestmark = pytest.mark.asyncio(loop_scope="module")

PILLS = "@every('day 09:00')\ndef pills():\n    phone.notify('Pills', 'Take them')\nprint('I will remind you every day at 9.')"


async def test_a_reminder_is_made_and_the_user_reads_what_the_script_says(ask: Ask) -> None:
    chat, plan, result = await ask("remind me every day at 9 to take my pills", PILLS, world=(world := World()))
    assert result["status"] == "completed"
    assert plan.metadata["planner"] == "script"
    [schedule] = world.schedules
    assert (schedule["title"], schedule["body"], schedule["cron"]) == ("Pills", "Take them", "0 9 * * *")
    assert schedule["target_device_id"] == fleet.PHONE
    assert world.notified == []  # nothing runs now
    assert chat.said == ["I will remind you every day at 9."]
    assert chat.composed == []


async def test_a_schedule_that_waits_for_approval_is_not_told_as_done(ask: Ask) -> None:
    """The script cannot know it: the model writes the reply and sees what the step returned."""
    script = "@every('day 09:00')\ndef copy():\n    server.cp('/data/pai/a', '/data/pai/b')\nprint('It is copied every day.')"
    chat, _, _ = await ask("copy /data/pai/a to /data/pai/b on the server every day at 9", script)
    assert chat.said == []
    [composed] = chat.composed
    assert composed["raw_answer"] == "It is copied every day."
    [step] = composed["prior_results"]
    assert step["capability"] == "schedule.create"


@pytest.mark.parametrize(
    ("goal", "first", "told"),
    [
        (
            "remind me at 15:00 to call Ann",
            "@every('day 15:00')\ndef f():\n    notify('Call', 'Ann')",
            "the goal names no repetition",
        ),
        (
            "remind me tomorrow at 15:00 to call Ann",
            "@at('2027-06-01 15:00')\ndef f():\n    notify('Call', 'Ann')",
            "does not run tomorrow",
        ),
        ("remind me at 15:00 to call Ann", "notify('Call', 'Ann')", "this notifies the user now"),
        ("ping me in 20 minutes", "notify('Ping', 'Now')", "this notifies the user now"),
        (
            "remind me tomorrow at 15:00 to call Ann",
            "n = server.df()\n@at('tomorrow 15:00')\ndef f():\n    notify('Call', str(n))",
            "`n` is gone",
        ),
    ],
)
async def test_what_does_not_fit_goes_back_to_the_model(
    goal: str, first: str, told: str, ask: Ask, planner: Planner
) -> None:
    right = "@at('tomorrow 15:00')\ndef f():\n    notify('Call', 'Ann')\nprint('Fine.')"
    _, plan, _ = await ask(goal, first, right, world=(world := World()))
    talk = planner.goal_decomposer.llm.asked[1]
    assert told in str(talk[-1].content)
    assert plan.metadata["planner"] == "script"
    assert [schedule["repeat"] for schedule in world.schedules] == ["one_shot"]


async def test_a_repetition_the_model_insists_on_is_kept(ask: Ask) -> None:
    """The check knows English words only, so it is a hint and is given once."""
    script = "@every('day 15:00')\ndef f():\n    notify('Call', 'Ann')\nprint('Fine.')"
    _, _, _ = await ask("remind me at 15:00 to call Ann", script, script, world=(world := World()))
    assert [schedule["repeat"] for schedule in world.schedules] == ["cron"]


@pytest.mark.parametrize(
    ("goal", "script"),
    [
        ("tell my phone that dinner is ready", "phone.notify('Dinner', 'It is ready')"),
        (
            "tell my phone that dinner is ready and remind me at 21:45 to lock the door",
            "phone.notify('Dinner', 'It is ready')\n@at('21:45')\ndef f():\n    notify('Door', 'Lock it')",
        ),
    ],
)
async def test_what_is_meant_for_now_is_done_now(goal: str, script: str, ask: Ask) -> None:
    await ask(goal, script, world=(world := World()))  # a second answer of the model would be missing
    assert world.notified == [("Dinner", "It is ready")]


async def test_nothing_is_scheduled_when_the_condition_does_not_hold(ask: Ask) -> None:
    script = (
        "errors = server.grep_count('ERROR', '/data/pai/logs/app.log')\n"
        "if errors > {}:\n"
        "    @at('tomorrow 09:00')\n    def f():\n        notify('Log', 'Look at it')\n"
        "print(errors, 'errors')"
    )
    goal = "count ERROR in /data/pai/logs/app.log on the server; if there are more than {}, remind me tomorrow at 9"
    for limit, made in ((1, 1), (5, 0)):
        chat, _, _ = await ask(goal.format(limit), script.format(limit), world=(world := World()))
        assert len(world.schedules) == made
        assert chat.said == ["2 errors"]


CHECK = (
    "@every('weekday 07:00')\ndef check_log():\n"
    "    errors = server.grep_count('ERROR', '/data/pai/logs/app.log')\n"
    "    if errors > 0:\n        phone.notify('Server', f'{errors} errors')\n"
    "print('I will look every weekday at 7.')"
)
LOOK = "every weekday at 7 count ERROR in /data/pai/logs/app.log on the server and tell my phone when there are any"


async def test_a_schedule_that_looks_first_is_a_script(ask: Ask, planner: Planner) -> None:
    planner.script_schedules = True
    try:
        chat, plan, _ = await ask(LOOK, CHECK, world=(world := World()))
    finally:
        planner.script_schedules = False
    [schedule] = world.schedules
    assert (schedule["title"], schedule["capability"], schedule["cron"]) == ("Check log", SCRIPT_RUN, "0 7 * * 1-5")
    assert [spec.capability for spec in world.specs.values()] == ["schedule.create"]  # nothing is counted now
    task = plan.tasks[0]
    assert [step["capability"] for step in task.metadata[SCHEDULED_SCRIPT_KEY]["tasks"]] == [
        "files.grep",
        "notifications.send",
    ]
    assert chat.said == []  # it waits for approval, which the script cannot know


async def test_what_a_scheduled_script_may_not_do_goes_back_to_the_model(ask: Ask, planner: Planner) -> None:
    script = (
        "@every('weekday 07:00')\ndef keep():\n"
        "    server.cp({}, '/data/pai/old/app.log')\n    phone.notify('Log', 'It is copied.')"
    )
    goal = "every weekday at 7 copy /data/pai/logs/app.log on the server to /data/pai/old and tell my phone"
    wrong, right = script.format("server.ls('/data/pai/logs')[0].path"), script.format("'/data/pai/logs/app.log'")
    planner.script_schedules = True
    try:
        await ask(goal, wrong, right, world=(world := World()))
    finally:
        planner.script_schedules = False
    told = str(planner.goal_decomposer.llm.asked[1][-1].content)
    assert "from a result: the user approves it before it runs" in told
    assert [schedule["title"] for schedule in world.schedules] == ["Keep"]
