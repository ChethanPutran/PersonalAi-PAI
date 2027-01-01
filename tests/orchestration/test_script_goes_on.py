"""A script that failed is written again and goes on: whole requests with the real planner, scheduler and orchestrator.

Only the model and the devices are made up. What matters most: nothing that is done is done a second time.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

from pai.common.enums.planning import PlanLanguage
from pai.orchestration import script_continuation
from pai.orchestration.resume_flow import ResumeFlow
from pai.planning.models import Plan, TaskSpec
from pai.planning.planner import Planner
from pai.planning.recovery import REPLAN_KIND, REPLAN_NOTE_CAPABILITY
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.plans.resume import PlanResumeError
from pai.tasks.models import TaskResult
from tests.orchestration.test_script_requests import CONTEXT, Chat, Plans
from tests.planning.live import fleet, harness
from tests.planning.script.test_script_author import Model
from tests.planning.script.world import LOGS, ToolFailed, World

GOAL = f"copy {LOGS}/app.log on the server to /data/pai/backup and tell my phone when it is done"
COPY = f'server.cp("{LOGS}/app.log", "/data/pai/backup/app.log")'
TELL = 'phone.notify("Backup", "app.log is copied")'
FIRST = f"{TELL}\n{COPY}"
SECOND = f'{TELL}\nserver.mkdir("/data/pai/backup")\n{COPY}\nprint("Copied.")'


@dataclass
class Folders(World):
    """A server where a copy fails as long as its folder is missing."""

    calls: list[str] = field(default_factory=list)
    folders: set[str] = field(default_factory=set)
    denied: set[str] = field(default_factory=set)

    async def run(self, task_spec: TaskSpec, context: Any, wait: bool = True) -> TaskResult:
        self.calls.append(f"{task_spec.capability} {task_spec.id}")
        if task_spec.capability in self.denied:
            raise PermissionError("Authorization denied: the user said no")
        return await super().run(task_spec, context, wait)

    def files_mkdir(self, _device: str, path: str) -> dict[str, Any]:
        self.folders.add(path)
        return {"path": path}

    def files_copy(self, device: str, source: str, destination: str) -> dict[str, Any]:
        if destination.rpartition("/")[0] not in self.folders:
            raise ToolFailed("no such file or directory")
        return super().files_copy(device, source, destination)


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def planner(tmp_path_factory: pytest.TempPathFactory) -> AsyncIterator[Planner]:
    made = await fleet.build_fleet_planner(tmp_path_factory.mktemp("fleet"), "keywords")
    made.plan_language = PlanLanguage.SCRIPT
    yield made


pytestmark = pytest.mark.asyncio(loop_scope="module")


@dataclass
class Went:
    """What came of a request."""

    world: Folders
    chat: Chat
    plan: Plan
    result: dict[str, Any]
    model: Model

    def capabilities(self) -> list[str]:
        """What reached the devices, in order."""
        return [call.partition(" ")[0] for call in self.world.calls]


async def go(
    planner: Planner, *scripts: str, goal: str = GOAL, world: Folders | None = None, attempts: int = 1
) -> Went:
    """Send ``goal``; the model answers with ``scripts``, one after the other."""
    model = planner.goal_decomposer.llm = Model(*(f"```python\n{text}\n```" for text in scripts))
    context = {"user_id": harness.USER_ID, "session_id": "s", "source_device_id": fleet.LAPTOP}
    plan = await planner.create_plan(goal, context)
    world = world or Folders()
    chat = Chat(planner, world)
    chat.orchestrator.replan_max_attempts = attempts
    return Went(world, chat, plan, await chat.run(plan), model)


async def test_only_what_is_missing_is_done(planner: Planner) -> None:
    went = await go(planner, FIRST, SECOND)
    assert went.capabilities() == ["notifications.send", "files.copy", "files.mkdir", "files.copy"]
    assert went.world.notified == [("Backup", "app.log is copied")]
    assert went.result["status"] == "completed"
    assert went.result["failed"] == []


async def test_it_is_only_done_when_it_is_switched_on(planner: Planner) -> None:
    model = planner.goal_decomposer.llm = Model(f"```python\n{FIRST}\n```")
    context = {"user_id": harness.USER_ID, "session_id": "s", "source_device_id": fleet.LAPTOP}
    plan = await planner.create_plan(GOAL, context)
    chat = Chat(planner, Folders())
    chat.orchestrator.replan_on_failure = False
    result = await chat.run(plan)
    assert result["failed"] == ["c2"]
    assert len(model.asked) == 1


async def test_its_steps_ask_again_whatever_was_read(planner: Planner, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody saw the new steps when the old ones were approved."""
    monkeypatch.setattr(script_continuation, "stage_untrusted", lambda _results: False)
    went = await go(planner, FIRST, SECOND)
    assert all(went.world.specs[step].metadata[TAINTED_INPUTS_KEY] for step in ("c4", "c5"))


async def test_it_may_ask_whether_the_one_it_found_is_meant(planner: Planner) -> None:
    """After a name was wrong, "did you mean app.log?" is a fair question, though it names what a listing returned."""
    listed = f'print([file.name for file in server.ls("{LOGS}")])'
    wrong = f'{listed}\nprint(server.cat("{LOGS}/application.log"))'
    question = f'{listed}\nask("Did you mean app.log?")'
    went = await go(planner, wrong, question, goal=f"show me {LOGS}/application.log on the server")
    assert went.chat.asked[0]["question"] == "Did you mean app.log?"
    assert len(went.model.asked) == 2


async def test_no_two_steps_of_a_request_have_the_same_id(planner: Planner) -> None:
    went = await go(planner, FIRST, SECOND)
    assert went.world.calls == ["notifications.send c1", "files.copy c2", "files.mkdir c4", "files.copy c5"]
    assert sorted(went.result["completed"]) == ["c3", "c4", "c5", "reply"]


async def test_the_reply_knows_what_was_replaced(planner: Planner) -> None:
    went = await go(planner, FIRST, SECOND)
    [composed] = went.chat.composed
    assert composed["raw_answer"] == "Copied."
    [note] = [entry for entry in composed["prior_results"] if entry["capability"] == REPLAN_NOTE_CAPABILITY]
    assert note["output"]["replaced_steps"] == ["c2"]
    assert all(entry.get("success", True) for entry in composed["prior_results"])


async def test_the_model_sees_its_script_with_what_happened(planner: Planner) -> None:
    went = await go(planner, FIRST, SECOND)
    request = went.model.asked[1][-1].content
    assert f"# c1 phone.notify: done, sent\n{TELL}\n# c2 server.cp: FAILED (missing_dependency)\n{COPY}\n" in request
    assert "no such file or directory" in request.partition("WHAT THE CALLS RETURNED")[2]
    assert "no such file" not in request.partition("WHAT THE CALLS RETURNED")[0]
    assert "YOUR SCRIPT" not in went.model.asked[0][-1].content
    assert went.model.asked[0][0] == went.model.asked[1][0], "the rules can be cached"


async def test_the_model_sees_the_values_a_failed_call_was_made_with(planner: Planner) -> None:
    """The script only says `file.path`; to change the right thing the model needs to know what that was."""
    goal = f"copy the biggest log of {LOGS} on the server to /data/pai/backup"
    biggest = f'files = server.ls("{LOGS}", pattern="*.log", sort="size", limit=1)\nif files:\n'
    copy = '    server.cp(files[0].path, "/data/pai/backup/" + files[0].name)'
    went = await go(planner, biggest + copy, f'{biggest}    server.mkdir("/data/pai/backup")\n{copy}', goal=goal)
    assert f'"source": "{LOGS}/web.log"' in went.model.asked[1][-1].content
    assert went.result["status"] == "completed"


async def test_every_new_step_asks_again(planner: Planner) -> None:
    """Its values came through the model, which was shown results: no approval from before answers for it."""
    went = await go(planner, FIRST, SECOND)
    assert TAINTED_INPUTS_KEY not in (went.world.specs["c2"].metadata or {})
    assert all((went.world.specs[step].metadata or {})[TAINTED_INPUTS_KEY] for step in ("c4", "c5"))


async def test_the_same_failing_call_goes_back_to_the_model(planner: Planner) -> None:
    went = await go(planner, FIRST, FIRST, SECOND)
    assert "failed already with the same values" in went.model.asked[2][-1].content
    assert went.capabilities().count("files.copy") == 2


async def test_without_a_better_script_the_failure_stands(planner: Planner) -> None:
    went = await go(planner, FIRST, FIRST, FIRST, FIRST)
    assert went.capabilities() == ["notifications.send", "files.copy"]
    assert went.result["status"] == "failed"
    assert went.result["failed"] == ["c2"]
    assert "goal" in went.chat.composed[0]


async def test_what_the_new_script_leaves_out_has_happened_all_the_same(planner: Planner) -> None:
    went = await go(planner, f'server.open("/data/pai/todo.txt", "w").write("app.log")\n{FIRST}', SECOND)
    told = [(entry["capability"], entry.get("spec_id")) for entry in went.chat.composed[0]["prior_results"]]
    assert told[:2] == [("files.write", "c1"), (REPLAN_NOTE_CAPABILITY, None)]
    assert sorted(went.result["completed"]) == ["c1", "c4", "c5", "c6", "reply"]


async def test_a_change_with_other_values_is_a_new_one(planner: Planner) -> None:
    other = TELL.replace("is copied", "was copied")
    went = await go(planner, FIRST, f'{other}\nserver.mkdir("/data/pai/backup")\n{COPY}')
    assert [text for _, text in went.world.notified] == ["app.log is copied", "app.log was copied"]


async def test_a_denial_is_never_worked_around(planner: Planner) -> None:
    went = await go(planner, FIRST, SECOND, world=Folders(denied={"files.copy"}))
    assert went.capabilities() == ["notifications.send", "files.copy"]
    assert len(went.model.asked) == 1


async def test_what_was_denied_in_a_try_is_not_asked_again(planner: Planner) -> None:
    """Another step failed, so the script goes on. What the user said no to stays so, also after something changed."""
    goal = f"restart web on the server if you can, and copy {LOGS}/app.log on the server to /data/pai/backup"
    careful = 'try:\n    server.docker.restart("web")\nexcept ToolError:\n    print("web was not restarted")\n'
    world = Folders(denied={"docker.restart"})
    went = await go(
        planner, careful + COPY, f'server.mkdir("/data/pai/backup")\n{careful}{COPY}', goal=goal, world=world
    )
    assert went.capabilities() == ["docker.restart", "files.copy", "files.mkdir", "files.copy"]
    assert went.result["status"] == "completed"
    assert went.result["handled"] == ["c4"]


async def test_what_was_read_is_read_again_after_a_change(planner: Planner) -> None:
    goal = f"copy {LOGS}/app.log on the server to /data/pai/backup, and count the files in /data/pai/backup"
    look = 'print(len(server.ls("/data/pai/backup")))'
    went = await go(planner, f"{look}\n{COPY}", f'server.mkdir("/data/pai/backup")\n{COPY}\n{look}', goal=goal)
    assert went.capabilities() == ["files.list", "files.copy", "files.mkdir", "files.copy", "files.list"]
    assert went.chat.composed[0]["raw_answer"] == "1"


async def test_rounds_that_are_done_are_not_made_again(planner: Planner) -> None:
    goal = f"read /data/pai/notes.txt and {LOGS}/app.log on the server and copy {LOGS}/app.log to /data/pai/backup"
    each = f'for name in ["/data/pai/notes.txt", "{LOGS}/app.log"{{}}]:\n    print(server.cat(name))\n'
    second = each.format(f', "{LOGS}/web.log"') + f'server.mkdir("/data/pai/backup")\n{COPY}'
    went = await go(planner, each.format("") + COPY, second, goal=goal)
    assert went.world.calls[3:] == ["files.read c3#2", "files.mkdir c4", "files.copy c5"]
    assert went.chat.composed[0]["raw_answer"].startswith("remember the milk\nok\nERROR one")


async def test_a_question_instead_of_a_new_script(planner: Planner) -> None:
    went = await go(planner, FIRST, 'ask("Which folder should the copy go to?")')
    assert went.chat.asked == [{"question": "Which folder should the copy go to?", "before": ""}]
    assert went.result["results"][-1]["awaiting_user"] is True


async def test_two_attempts_share_what_is_done(planner: Planner) -> None:
    wrong = f'{TELL}\nserver.cp("{LOGS}/app.log", "/data/pai/other/app.log")'
    went = await go(planner, FIRST, wrong, SECOND, attempts=2)
    assert went.capabilities().count("notifications.send") == 1
    assert went.result["status"] == "completed"
    assert went.world.calls[-1] == "files.copy c7"


async def test_it_is_off_with_the_switch_for_all_plans(planner: Planner) -> None:
    planner.goal_decomposer.llm = Model(f"```python\n{FIRST}\n```")
    plan = await planner.create_plan(GOAL, {"user_id": harness.USER_ID, "session_id": "s"})
    chat = Chat(planner, Folders())
    chat.orchestrator.replan_on_failure = False
    assert (await chat.run(plan))["failed"] == ["c2"]


async def test_a_second_try_is_not_resumed(planner: Planner) -> None:
    """The results it used again belong to the first try: after a restart they would be missing."""
    planner.goal_decomposer.llm = Model(*(f"```python\n{text}\n```" for text in (FIRST, SECOND)))
    plan = await planner.create_plan(GOAL, {"user_id": harness.USER_ID, "session_id": "s"})
    chat = Chat(planner, Folders())
    plans: list[Plan] = []

    async def started(stored: Plan, _context: Any, _stage: int) -> None:
        plans.append(stored)

    chat.orchestrator._record_plan_started = started
    await chat.run(plan)
    first, second = (Plans(one, "interrupted") for one in plans)
    job = await ResumeFlow(SimpleNamespace(plan_repo=first, task_manager=first)).prepare(
        plan_id=plan.id, user_id=harness.USER_ID
    )
    assert job.plan.goal == GOAL
    with pytest.raises(PlanResumeError, match="ask again"):
        await ResumeFlow(SimpleNamespace(plan_repo=second, task_manager=second)).prepare(
            plan_id=plans[1].id, user_id=harness.USER_ID
        )


async def test_the_new_script_is_stored_as_a_plan_of_its_own(planner: Planner) -> None:
    rows: list[tuple[str, int, dict[str, Any]]] = []
    planner.goal_decomposer.llm = Model(*(f"```python\n{text}\n```" for text in (FIRST, SECOND)))
    plan = await planner.create_plan(GOAL, {"user_id": harness.USER_ID, "session_id": "s"})
    chat = Chat(planner, Folders())

    async def started(stored: Plan, context: Any, stage: int) -> None:
        rows.append((stored.id, stage, dict(stored.metadata)))
        assert context == dataclasses.replace(CONTEXT, stage=context.stage)

    chat.orchestrator._record_plan_started = started
    await chat.run(plan)
    [first, second] = rows
    assert (first[0], first[1], second[1]) == (plan.id, 1, 101)
    assert second[2]["kind"] == REPLAN_KIND
    assert second[2]["parent_plan_id"] == plan.id
