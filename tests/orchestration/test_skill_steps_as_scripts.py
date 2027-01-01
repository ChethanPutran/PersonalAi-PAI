"""Worded steps of a skill written as scripts (PAI-ORCH-044, section 7): whole runs with the real planner, outline engine,
scheduler and orchestrator. Only the model and the devices are made up.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio

from pai.common.enums.planning import PlanLanguage
from pai.common.enums.skills import SkillSource
from pai.orchestration.hierarchical_flow import HierarchicalFlow
from pai.planning.models import Plan, TaskSpec
from pai.planning.planner import Planner
from pai.planning.script.record import SCRIPT_KEY
from pai.planning.strategies.hierarchical import HierarchicalLimits, StopReason, said_entries
from pai.planning.strategies.outline import Outline
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.skills.models import Skill
from pai.skills.run import PausedRun, SkillRun, SkillStrategy, build_launch, skill_limits
from pai.tasks.models import TaskResult
from pai.tasks.private_data import EXPLORED_KEY
from tests.orchestration.test_script_goes_on import Folders
from tests.orchestration.test_script_requests import CONTEXT, Chat
from tests.planning.live import fleet, harness
from tests.planning.script.test_script_author import Model
from tests.planning.script.world import LOGS

LIST = f'files = server.ls("{LOGS}", pattern="*.log")\nprint(len(files), "logs")'
IF_THERE = "if log is not None:\n    server.rm(log.path)"
SAY_LIST = f"List the logs in {LOGS} on my server"


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def planner(tmp_path_factory: pytest.TempPathFactory) -> AsyncIterator[Planner]:
    made = await fleet.build_fleet_planner(tmp_path_factory.mktemp("fleet"), "keywords")
    made.plan_language = PlanLanguage.SCRIPT
    yield made


pytestmark = pytest.mark.asyncio(loop_scope="module")


class Picks(Folders):
    """A fixed step names no device; the router picks one."""

    async def run(self, task_spec: TaskSpec, context: Any, wait: bool = True) -> TaskResult:
        chosen = dataclasses.replace(task_spec, preferred_device=task_spec.preferred_device or fleet.SERVER)
        return await super().run(chosen, context, wait)


@dataclass
class Ran:
    """What came of a run."""

    world: Folders
    chat: Chat
    run: SkillRun
    plans: list[Plan]
    result: dict[str, Any]
    model: Model = dataclasses.field(default_factory=Model)  # when it is a made-up one

    @property
    def steps(self) -> list[str]:
        assert self.run.outline is not None
        return [step.status.value for step in self.run.outline.steps]

    @property
    def said(self) -> list[str]:
        """What the steps told."""
        return [r["output"] for r in self.run.results if r["capability"] == "plan.said"]


async def go(
    planner: Planner,
    steps: list[dict[str, Any] | str],
    *scripts: str,
    world: Folders | None = None,
    name: str = "Clean my phone",
) -> Ran:
    """Run a skill with these steps (a text is a worded step); the model answers with ``scripts``, one after the other."""
    answers = (text if text.startswith("[") else f"```python\n{text}\n```" for text in scripts)
    model = planner.goal_decomposer.llm = Model(*answers)
    return dataclasses.replace(await run_skill(planner, steps, world, name), model=model)


async def run_skill(
    planner: Planner, steps: list[dict[str, Any] | str], world: Folders | None = None, name: str = "Clean my phone"
) -> Ran:
    """Run a skill with whatever model the planner has."""
    items = [{"id": f"s{n}", "say": s} if isinstance(s, str) else {"id": f"s{n}", **s} for n, s in enumerate(steps, 1)]
    skill = Skill.model_validate({"id": "k", "slug": "demo", "name": name, "source": SkillSource.USER, "steps": items})
    launch = build_launch(skill, {}, run_id="run", now=datetime(2027, 1, 2, tzinfo=UTC))
    strategy = SkillStrategy(launch, skill_limits(launch, HierarchicalLimits()))
    world = world or Folders()
    chat = Chat(planner, world)
    plans: list[Plan] = []
    execute = chat.orchestrator._execute_plan

    async def noted(*, plan: Plan, **options: Any) -> dict[str, Any]:
        plans.append(plan)
        return await execute(plan=plan, **options)

    chat.orchestrator._execute_plan = noted
    flow = HierarchicalFlow(chat.orchestrator)
    context = {"user_id": harness.USER_ID, "session_id": "s", "source_device_id": fleet.LAPTOP}
    started = await flow.start(strategy, launch.goal, context)
    assert isinstance(started.run, SkillRun)
    first: dict[str, Any] = {}
    if not started.nothing_ran:
        first = await noted(plan=started.plan, task_specs=started.plan.tasks, context=CONTEXT, allow_replan=False)
    _, _, result = await flow.drive(started.run, started.plan, first, context=CONTEXT)
    return Ran(world, chat, started.run, plans, result)


async def test_a_step_uses_what_the_step_before_returned(planner: Planner) -> None:
    last = "biggest = max(step1, key=lambda f: f.size)\nprint(server.cat(biggest.path, tail=2))"
    ran = await go(planner, [SAY_LIST, "Show the end of the biggest one"], LIST, last)
    assert ran.steps == ["done", "done"], ran.run.stop_detail
    assert ran.world.calls == ["files.list c1", "files.read c2"], "the listing is not made again"
    assert ran.said[0] == "2 logs"
    request = ran.model.asked[1][-1].content
    assert "step1 = server.ls(...)" in request and "app.log" in request
    assert ran.plans[1].metadata[SCRIPT_KEY]["text"].startswith("step1 = server.ls()\n")
    [read] = ran.plans[1].tasks
    assert read.id == "c2" and read.depends_on == [] and read.after == []


async def test_names_of_several_results_and_of_a_fixed_step(planner: Planner) -> None:
    """A fixed step has one result; a script with two calls gives two names. A call in a loop gives none: it is read."""
    two = f'a = server.ls("{LOGS}", pattern="*.log")\nfor f in a:\n    print(server.cat(f.path, tail=1))\nb = server.docker.ps()\nprint(len(b))'
    last = "print(len(step1), len(step2_1), step2_2[0].name)"
    ran = await go(
        planner,
        [{"do": "docker.ps", "with": {"all": True}}, f"{SAY_LIST}, read them and count the containers", "Count all"],
        two,
        last,
        world=Picks(),
    )
    assert ran.steps == ["done"] * 3, ran.run.stop_detail
    request = ran.model.asked[-1][-1].content
    names = request.partition("do not write them again:")[2].split("```")[1]
    assert [line.partition(" = ")[0] for line in names.splitlines() if " = " in line] == ["step1", "step2_1", "step2_2"]
    assert '- step 2 (files.read {"path": "' in request
    assert ran.said[-1] == "2 2 web"


async def test_a_step_that_only_tells_something_is_done(planner: Planner) -> None:
    """It needs no tool: the model read the results. A later step reads what it told."""
    steps = [f"Read {LOGS}/app.log on my server", "Say what is wrong in one sentence", "Notify my phone about it"]
    read = f'print(server.cat("{LOGS}/app.log"))'
    tell = 'phone.notify("Logs", "Two errors in app.log")'
    ran = await go(planner, steps, read, 'print("app.log has two errors.")', tell)
    assert ran.steps == ["done"] * 3, ran.run.stop_detail
    assert ran.said[1] == "app.log has two errors."
    assert "- step 2 (plan.said) returned: app.log has two errors." in ran.model.asked[2][-1].content
    assert ran.world.notified == [("Logs", "Two errors in app.log")]
    assert len(ran.plans) == 3, "two with steps and the reply"
    assert ran.result["status"] == "completed" and "said" not in str(ran.result["completed"])


async def test_what_is_planned_from_a_file_asks_again(planner: Planner) -> None:
    steps = [f"Read {LOGS}/app.log on my server", "Notify my phone how many lines it has"]
    script = 'phone.notify("Logs", f"{len(step1.splitlines())} lines")'
    ran = await go(planner, steps, f'text = server.cat("{LOGS}/app.log")', script)
    told = ran.world.specs["c2"]
    assert told.parameters["message"] == "3 lines"
    assert "message" in told.metadata[TAINTED_INPUTS_KEY]
    assert told.metadata[EXPLORED_KEY] is True


async def test_the_request_is_not_sent_in_place_of_the_text(planner: Planner) -> None:
    """ "Send that sentence" is not the sentence."""
    steps = [f"Read {LOGS}/app.log on my server", "Say what is wrong in one sentence", "Send that sentence to my phone"]
    read = f'print(server.cat("{LOGS}/app.log"))'
    wrong = 'phone.notify("Logs", "Send that sentence to my phone.")'
    ran = await go(planner, steps, read, 'print("Two errors.")', wrong, 'phone.notify("Logs", "Two errors.")')
    assert "`message` is the request itself and not the text it is about" in ran.model.asked[3][-1].content
    assert ran.world.notified == [("Logs", "Two errors.")]


async def test_only_the_words_of_the_step_name_a_device(planner: Planner) -> None:
    """The skill is called "Clean my phone" and nothing of this step is on the phone."""
    ran = await go(planner, [SAY_LIST], LIST)
    assert ran.steps == ["done"] and len(ran.model.asked) == 1


async def test_only_the_step_asks_for_a_device_that_is_not_there(
    planner: Planner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name of the skill names the phone, which is offline. This step does not need it, another one would."""
    online = planner.goal_decomposer._online_devices

    async def without_phone(user_id: str | None) -> list[dict[str, str]]:
        return [device for device in await online(user_id) if device["id"] != fleet.PHONE]

    monkeypatch.setattr(planner.goal_decomposer, "_online_devices", without_phone)
    ran = await go(planner, [SAY_LIST], LIST, name="Clean up on my phone")
    assert ran.steps == ["done"] and ran.run.stop is StopReason.COMPLETED
    asked = await go(planner, ["Show a notification on my phone"], 'laptop.notify("Logs", "fine")')
    assert asked.run.stop is StopReason.ASKED and asked.world.calls == []


async def test_a_result_is_not_called_again(planner: Planner) -> None:
    again = f'step1 = server.ls("{LOGS}", pattern="*.log")\nprint(step1[0].name)'
    ran = await go(planner, [SAY_LIST, "Say the name of the first one"], LIST, again, "print(step1[0].name)")
    assert "line 1: `step1` is the result of an earlier step and there already" in ran.model.asked[2][-1].content
    assert ran.world.calls == ["files.list c1"]
    assert ran.said[-1] == "app.log"


async def test_lines_are_counted_as_the_model_sees_them(planner: Planner) -> None:
    wrong = "print(len(step1))\nprint(step1[0].nme)"
    ran = await go(planner, [SAY_LIST, "Say the name of the first one"], LIST, wrong, "print(step1[0].name)")
    assert "line 2: there is no field `nme`" in ran.model.asked[2][-1].content


async def test_a_path_of_a_text_is_still_refused(planner: Planner) -> None:
    """A result of an earlier step is no way around the rule: only a listing gives paths."""
    steps = [f"Read {LOGS}/app.log on my server", "Delete the file it names"]
    script = "server.rm(step1.splitlines()[0])"
    ran = await go(planner, steps, f'text = server.cat("{LOGS}/app.log")\nprint(text)', script, script, script, script)
    assert "files.delete" not in " ".join(ran.world.calls)
    assert ran.steps[1] == "failed"


async def test_a_listed_file_is_deleted_by_the_next_step(planner: Planner) -> None:
    script = (
        "for f in step1:\n    if f.size < 20:\n        print(f.name)\nserver.rm(min(step1, key=lambda f: f.size).path)"
    )
    ran = await go(planner, [SAY_LIST, "Delete the smallest log"], LIST, script)
    assert ran.steps == ["done", "done"], ran.run.stop_detail
    assert f"{LOGS}/app.log" not in ran.world.files[fleet.SERVER]


async def test_a_script_that_asks_stops_the_run_with_its_question(planner: Planner) -> None:
    script = 'if len(step1) != 1:\n    ask("Which log do you mean?")\nserver.rm(step1[0].path)'
    ran = await go(planner, [SAY_LIST, "Delete the log", "Notify my phone"], LIST, script)
    assert ran.run.stop is StopReason.ASKED
    assert [asked["question"] for asked in ran.chat.asked] == ["Which log do you mean?"]
    assert ran.world.calls == ["files.list c1"], "nothing was deleted and nothing went on"


async def test_a_condition_that_fits_nothing_read_is_told_before_anything_runs(planner: Planner) -> None:
    wrong = f"log = next((f for f in step1 if f.name == 'application.log'), None)\n{IF_THERE}"
    right = 'server.rm(next(f for f in step1 if f.name == "app.log").path)'
    ran = await go(planner, [SAY_LIST, "Delete the log of the app"], LIST, wrong, right)
    assert ran.steps == ["done", "done"], ran.run.stop_detail
    assert "no condition of this script fits" in ran.model.asked[2][-1].content
    assert f"{LOGS}/app.log" not in ran.world.files[fleet.SERVER]
    assert len(ran.plans) == 3, "one for each step and the reply"


async def test_a_line_that_fails_with_what_was_read_is_told_before_anything_runs(planner: Planner) -> None:
    wrong = "log = next(f for f in step1 if 'harmless' in f.name)\nserver.rm(log.path)"
    right = 'server.rm(next(f for f in step1 if f.name == "app.log").path)'
    ran = await go(planner, [SAY_LIST, "Delete the harmless log"], LIST, wrong, right)
    told = ran.model.asked[2][-1].content
    assert "line 1: with the results you have read this line stops the script (ValueError: nothing fits" in told
    assert ran.world.calls == ["files.list c1", "files.delete c2"]


async def test_a_reply_that_fails_with_what_was_read_is_told_too(planner: Planner) -> None:
    wrong = "print(next(f.name for f in step1 if 'harmless' in f.name))"
    ran = await go(planner, [SAY_LIST, "Name the harmless log"], LIST, wrong, 'print("app.log")')
    assert "this line stops the script" in ran.model.asked[2][-1].content
    assert ran.said[-1] == "app.log"


async def test_a_question_when_nothing_fits_is_asked(planner: Planner) -> None:
    script = f'log = next((f for f in step1 if f.name == "x.log"), None)\n{IF_THERE}\nelse:\n    ask("Which log?")'
    ran = await go(planner, [SAY_LIST, "Delete the log of the app"], LIST, script)
    assert len(ran.model.asked) == 2 and ran.run.stop is StopReason.ASKED


async def test_a_step_that_came_to_nothing_is_written_once_more(planner: Planner) -> None:
    """Only the step's own call shows that there is no such container."""
    wrong = (
        'box = next((c for c in server.docker.ps() if c.name == "website"), None)\n'
        "if box is not None:\n    server.docker.restart(box.name)"
    )
    ran = await go(planner, [SAY_LIST, "Restart the website"], LIST, wrong, 'server.docker.restart("web")')
    assert ran.steps == ["done", "done"], ran.run.stop_detail
    assert "nothing was done" in ran.model.asked[2][-1].content
    assert ran.world.restarted == ["web"]


async def test_a_step_that_came_to_nothing_twice_is_not_called_done(planner: Planner) -> None:
    wrong = f"log = next((f for f in step1 if f.name == 'application.log'), None)\n{IF_THERE}"
    ran = await go(planner, [SAY_LIST, "Delete the log of the app", "Notify my phone"], LIST, *[wrong] * 4)
    assert ran.steps == ["done", "failed", "skipped"]
    assert ran.result["status"] == "failed"


async def test_a_step_with_a_condition_may_come_to_nothing(planner: Planner) -> None:
    script = f"log = next((f for f in step1 if f.size > 1000000), None)\n{IF_THERE}"
    ran = await go(planner, [SAY_LIST, "Delete a log if it is bigger than 1 MB"], LIST, script)
    assert ran.steps == ["done", "done"] and len(ran.model.asked) == 2


async def test_a_failed_step_is_written_once_more_and_does_nothing_twice(planner: Planner) -> None:
    """The second script sees what the first did, and its calls count on."""
    step = f"Notify my phone that the backup starts and copy {LOGS}/app.log on my server to /data/pai/backup"
    copy = f'server.cp("{LOGS}/app.log", "/data/pai/backup/app.log")'
    first = f'phone.notify("Backup", "It starts")\n{copy}'
    second = f'server.mkdir("/data/pai/backup")\n{copy}'
    ran = await go(planner, [step], first, second)
    request = ran.model.asked[1][-1].content
    assert "AN EARLIER TRY OF THIS STEP FAILED" in request and "(notifications.send) returned" in request
    assert ran.steps == ["done"], ran.run.stop_detail
    assert ran.world.notified == [("Backup", "It starts")]
    assert ran.world.calls == ["notifications.send c1", "files.copy c2", "files.mkdir c3", "files.copy c4"]


async def test_a_denied_step_is_not_written_again(planner: Planner) -> None:
    world = Folders(denied={"files.delete"})
    script = "server.rm(step1[0].path)"
    ran = await go(planner, [SAY_LIST, "Delete the first log"], LIST, script, world=world)
    assert ran.steps == ["done", "failed"] and len(ran.model.asked) == 2


async def test_a_failure_the_script_has_an_answer_to_is_no_failed_step(planner: Planner) -> None:
    script = f'try:\n    print(server.cat("{LOGS}/none.log"))\nexcept ToolError:\n    print("There is no such log.")'
    ran = await go(planner, [f"Show {LOGS}/none.log of my server if it is there"], script)
    assert ran.steps == ["done"] and ran.said == ["There is no such log."]
    assert ran.result["status"] == "completed"


async def test_a_step_that_cannot_be_written_is_planned_as_json(planner: Planner) -> None:
    """Nothing of a script is left in the plan then."""
    plan = '[{"id": "task_1", "capability": "docker.ps", "device": "catanzaro", "parameters": {}}]'
    ran = await go(planner, ["List the containers on my server"], "import os", "import os", "import os", plan)
    assert ran.steps == ["done"], ran.run.stop_detail
    assert ran.world.calls == ["docker.ps h1_task_1"]
    assert SCRIPT_KEY not in ran.plans[0].metadata


async def test_a_step_cannot_ask_for_more(planner: Planner) -> None:
    ran = await go(planner, [SAY_LIST], f'{LIST}\nmore("which one")', LIST)
    assert "more(...) is not available now" in ran.model.asked[1][-1].content
    assert ran.steps == ["done"]


QUESTION = "Does this look right?"


async def test_a_step_that_only_tells_something_waits_at_its_checkpoint(planner: Planner) -> None:
    """Also when it is the first step, so that no plan ran at all. What it told is in the stored record."""
    ran = await go(
        planner,
        [{"say": "Write a haiku about logs", "checkpoint": QUESTION}, "Save it as a note"],
        'print("Old logs rest")',
    )
    assert (ran.run.stop, ran.run.question) == (StopReason.CHECKPOINT, QUESTION)
    assert ran.steps == ["done", "pending"] and ran.world.calls == []
    [reply] = ran.plans
    assert reply.goal.startswith('My skill "Clean my phone" paused after step 1')
    assert [entry["output"] for entry in said_entries(reply.metadata)] == ["Old logs rest"]
    assert "Old logs rest" in str(ran.chat.composed[-1]["prior_results"])


@pytest.mark.parametrize("note", ["", "make it about dust"])
async def test_it_goes_on_after_the_checkpoint(planner: Planner, note: str) -> None:
    steps: list[dict[str, Any] | str] = [
        {"say": "Write a haiku about logs", "checkpoint": QUESTION},
        "Save it as a note",
    ]
    first = await go(planner, steps, 'print("Old logs rest")')
    assert first.run.outline is not None
    paused = PausedRun(first.run.launch, first.run.outline, 1, first.run.wave, first.run.results, note)
    planner.goal_decomposer.llm = model = Model(
        'print("Dust on the disk")' if note else 'notes.create("Haiku", "Old logs rest")'
    )
    context = {"user_id": harness.USER_ID, "session_id": "s", "source_device_id": fleet.LAPTOP}
    limits = skill_limits(first.run.launch, HierarchicalLimits())
    run = SkillStrategy(first.run.launch, limits, paused=paused).new_run(planner, "", context)
    plan = await run.start()
    shown = model.asked[0][-1].content
    if note:
        assert plan is None and run.question == QUESTION, "it asks again about the new text"
        assert "BEFORE THE USER ASKED FOR A CHANGE" in shown and "want it changed: make it about dust" in shown
        assert [entry["output"] for entry in run.results] == ["Dust on the disk"]
    else:
        assert plan is not None and plan.tasks[0].parameters["body"] == "Old logs rest"


async def test_a_step_goes_on_after_a_restart(planner: Planner) -> None:
    """The stored script finds the results of the steps before it again."""
    script = (
        "biggest = max(step1, key=lambda f: f.size)\ntext = server.cat(biggest.path, tail=1)\nprint(len(step1), text)"
    )
    ran = await go(planner, [SAY_LIST, "Show the end of the biggest one"], LIST, script)
    stored = Plan.from_dict(ran.plans[1].to_dict())
    record = stored.metadata
    outline = Outline.model_validate(record["outline"])
    listing = {k: v for k, v in ran.run.results[0].items() if k != "duration_ms"}
    strategy = SkillStrategy(ran.run.launch, HierarchicalLimits())
    context = {"user_id": harness.USER_ID, "session_id": "s", "source_device_id": fleet.LAPTOP}
    again = strategy.restore_run(
        planner, ran.run.goal, context, record, outline=outline, wave_specs=stored.tasks, results=[listing]
    )
    chat = Chat(planner, Folders())
    result = await chat.run(stored, stage=2, context_outputs=again.context_outputs(), allow_replan=False)
    assert await again.advance(result) is None
    assert again.stop is StopReason.COMPLETED
    told = [entry["output"] for entry in again.results if entry["capability"] == "plan.said"]
    assert told == ["2 logs", "2 ok"]


async def test_without_the_earlier_result_nothing_is_guessed(planner: Planner) -> None:
    ran = await go(planner, [SAY_LIST, "Delete the first log"], LIST, "server.rm(step1[0].path)")
    chat = Chat(planner, world := Folders())
    result = await chat.run(ran.plans[1], stage=2, context_outputs={}, allow_replan=False)
    assert result["status"] == "failed" and world.calls == []


async def test_a_worded_step_runs_alone_after_the_fixed_ones(planner: Planner) -> None:
    beside: list[dict[str, Any] | str] = [
        {"say": SAY_LIST, "after": []},
        {"do": "docker.ps", "after": []},
        {"say": "List the containers on my server", "after": []},
    ]
    ran = await go(planner, beside, LIST, "print(len(server.docker.ps()))", world=Picks())
    assert ran.steps == ["done"] * 3, ran.run.stop_detail
    assert ran.world.calls == ["docker.ps h2_task_1", "files.list c1", "docker.ps c1"]
