"""Whole requests with `plan_language: script`: the model's text, the plan, the run on simulated devices, the reply.

The planner, the scheduler and the orchestrator's phases are the real ones. Only the model and the devices are made up.
"""

from __future__ import annotations

import dataclasses
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

from pai.common.enums.permission import Origin
from pai.common.enums.planning import PlanLanguage, PlanningStrategyName
from pai.config.models.orchestration import OrchestratorConfig
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.orchestration.pending_question import PendingQuestions
from pai.orchestration.reply_composer import ReplyComposer
from pai.orchestration.resume_flow import ResumeFlow
from pai.orchestration.retry_flow import RetryFlow
from pai.orchestration.retry_request import RetryChoice, RetryDecision, RetryReason
from pai.orchestration.script_reply import without_links
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.errors import CannotPlanError
from pai.planning.models import Plan, TaskSpec
from pai.planning.planner import Planner
from pai.planning.script.record import SCRIPT_KEY
from pai.planning.script.scheduled import SCRIPT_RUN
from pai.planning.strategies import build_registry
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.plans.record import plan_row, spec_from_record
from pai.plans.resume import PlanResumeError
from pai.tasks.approval_groups import GROUPS_KEY, ApprovalGroups
from pai.tasks.reading import READING_KEY, ReadingApprovals
from tests.planning.live import fleet, harness
from tests.planning.script.test_script_author import Model
from tests.planning.script.world import LOGS, World

CONTEXT = ExecutionContext(user_id=harness.USER_ID, session_id="s", request_id="r")
JSON_PLAN = '[{"id": "task_1", "capability": "chat.reply", "parameters": {"answer": "from json", "raw": false}}]'


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def planner(tmp_path_factory: pytest.TempPathFactory) -> AsyncIterator[Planner]:
    made = await fleet.build_fleet_planner(tmp_path_factory.mktemp("fleet"), "keywords")
    made.plan_language = PlanLanguage.SCRIPT
    yield made


class Chat:
    """An orchestrator with what one plan needs, and what it told the user."""

    def __init__(self, planner: Planner, world: World, **settings: Any) -> None:
        self.orchestrator = o = TaskOrchestrator.__new__(TaskOrchestrator)
        scheduler = DAGScheduler(event_bus=world, task_manager=world)
        scheduler.task_references = planner.verifier.task_references
        o.planner, o.dag_scheduler, o.plan_repo, o.task_manager = planner, scheduler, None, None
        o.strategies = build_registry(OrchestratorConfig(planning_strategy=PlanningStrategyName.SINGLE_SHOT))
        o.replan_on_failure, o.replan_max_attempts, o.explore_limits = True, 1, None
        o.outcome_check_enabled = True
        o.pending_questions = PendingQuestions()
        o._cancel_requested = OrderedDict()
        o._emit = lambda *_: None
        o.capability_router = SimpleNamespace(describe_capabilities_with_schema=self._no_contracts)
        o.outcome_check_judge = o.script_group_approvals = False
        o._publish, o._say_directly, o._chat_reply, o._ask_user = self._publish, self._say, self._compose, self._ask
        self.said: list[str] = []
        self.composed: list[dict[str, Any]] = []
        self.asked: list[dict[str, Any]] = []

    @staticmethod
    async def _no_contracts(_user_id: str) -> dict[str, Any]:
        return {}

    async def _publish(self, *_: Any, **__: Any) -> None:
        return None

    async def _say(self, *, answer: str, **_: Any) -> str:
        self.said.append(answer)
        return answer

    async def _compose(self, **options: Any) -> str:
        self.composed.append({**options, "prior_results": list(options["prior_results"])})
        return "composed"

    async def _ask(self, *, task: Any, **_: Any) -> str:
        self.asked.append(task.parameters)
        return str(task.parameters["question"])

    async def run(self, plan: Plan, **options: Any) -> dict[str, Any]:
        return await self.orchestrator._execute_plan(plan=plan, task_specs=plan.tasks, context=CONTEXT, **options)


Ask = Callable[..., Any]


@pytest.fixture
def ask(planner: Planner) -> Ask:
    """Send one request: ``await ask(goal, *model_answers, world=...)`` gives the chat, the plan and the result."""

    async def send(goal: str, *answers: str, world: World | None = None) -> tuple[Chat, Plan, dict[str, Any]]:
        planner.goal_decomposer.llm = Model(
            *(f"```python\n{text}\n```" if text != JSON_PLAN else text for text in answers)
        )
        plan = await planner.create_plan(
            goal, {"user_id": harness.USER_ID, "session_id": "s", "source_device_id": fleet.LAPTOP}
        )
        chat = Chat(planner, world or World())
        return chat, plan, await chat.run(plan)

    return send


pytestmark = pytest.mark.asyncio(loop_scope="module")
COUNT = f"""
files = server.ls("{LOGS}", pattern="*.log")
print(f"{{len(files)}} logs, {{sum(f.size for f in files)}} bytes")
"""


async def test_what_the_script_prints_is_the_reply(ask: Ask) -> None:
    chat, plan, result = await ask("how many logs are in /data/pai/logs on the server and how big are they", COUNT)
    assert result["status"] == "completed"
    assert chat.said == ["2 logs, 151 bytes"]
    assert chat.composed == []
    assert plan.metadata["planner"] == "script"


@pytest.mark.parametrize("path", ['"/data/pai/error_report.txt"', 'server.root + "/error_report.txt"'])
@pytest.mark.parametrize("said", ["", "print(f'The report is in {path}.')"])
async def test_a_report_without_a_place_is_kept_in_documents(path: str, said: str, ask: Ask) -> None:
    """The request of 2027-01-02 in one try: what the model wrote needs no correction."""
    script = f"""
path = {path}
report = ""
for log in server.ls("{LOGS}", pattern="*.log", sort="size", limit=3):
    report += f"{{log.name}}: {{server.grep_count('ERROR', log.path)}}\\n"
with server.open(path, "w") as file:
    file.write(report)
{said}
"""
    goal = (
        "On my server, find the 3 largest log files under /data/pai, summarize the errors in each, "
        "write the summary to a file called error_report.txt"
    )
    world = World()
    chat, plan, result = await ask(goal, script, world=world)
    assert result["status"] == "completed"
    assert plan.tasks[-2].capability == "document.create"
    [(name, content)] = world.notes
    assert name == "error_report.txt" and content == "web.log: 1\napp.log: 2\n"
    told = chat.said[0] if chat.said else chat.composed[0]["raw_answer"]
    assert "error_report.txt is in your Documents in PAI." in told


async def test_after_a_failure_the_reply_is_written_from_the_results(ask: Ask) -> None:
    """The script prints its last line all the same; the user must not be told that it was sent."""
    script = f"{COUNT}\nphone.notify('Logs', 'counted')\nprint('I told your phone.')"
    goal = "count the logs in /data/pai/logs on the server and notify my phone"
    chat, _, result = await ask(goal, script, world=World(fails={"notifications.send"}))
    assert result["status"] == "failed"
    assert chat.said == []
    [composed] = chat.composed
    assert composed["raw_answer"] == ""
    assert {entry["capability"] for entry in composed["prior_results"]} == {"files.list", "notifications.send"}


EACH = f"""
for file in server.ls("{LOGS}", pattern="*.log"):
    print(file.name, server.grep_count("ERROR", file.path))
"""


async def test_a_loop_is_answered_by_what_it_prints(ask: Ask) -> None:
    chat, _, result = await ask(f"how many ERROR lines has each log in {LOGS} on the server", EACH)
    assert result["status"] == "completed"
    assert chat.said == ["app.log 2\nweb.log 1"]


@pytest.mark.parametrize(
    ("switch", "origin", "together", "grouped"),
    [
        (True, Origin.USER_DIRECT, True, True),
        (True, Origin.VOICE, True, False),  # a click on one question at a time
        (False, Origin.USER_DIRECT, False, False),
        (True, Origin.SCHEDULED, False, False),  # nobody is there to ask
        (True, Origin.AGENT_AUTONOMOUS, False, False),
        (True, None, False, False),
    ],
)
async def test_when_a_script_asks_once_for_several_steps(
    switch: bool, origin: Origin | None, together: bool, grouped: bool, ask: Ask, planner: Planner
) -> None:
    _, plan, _ = await ask("how many errors?", COUNT)
    chat = Chat(planner, world := World())

    async def asks(*_: str) -> bool:
        return True

    chat.orchestrator.script_group_approvals = switch
    chat.orchestrator.task_manager = SimpleNamespace(
        reading=ReadingApprovals(asks), groups=ApprovalGroups(lambda *_: None)
    )
    await chat.orchestrator._execute_plan(
        plan=plan, task_specs=plan.tasks, context=dataclasses.replace(CONTEXT, origin=origin)
    )
    assert world.specs and all((READING_KEY in spec.metadata) is together for spec in world.specs.values())
    assert all((GROUPS_KEY in spec.metadata) is grouped for spec in world.specs.values())


@pytest.mark.parametrize("switch", [True, False])
async def test_steps_of_a_json_plan_are_asked_about_together_too(switch: bool, planner: Planner) -> None:
    """The place a script reads is worked out from its text, so that question is for scripts only."""
    plan = Plan(goal="g", tasks=[TaskSpec(id="t1", capability="files.mkdir", parameters={"path": "/data/x"})])
    chat = Chat(planner, world := World())

    async def asks(*_: str) -> bool:
        return True

    chat.orchestrator.script_group_approvals = switch
    chat.orchestrator.task_manager = SimpleNamespace(
        reading=ReadingApprovals(asks), groups=ApprovalGroups(lambda *_: None)
    )
    await chat.orchestrator._execute_plan(
        plan=plan, task_specs=plan.tasks, context=dataclasses.replace(CONTEXT, origin=Origin.USER_DIRECT)
    )
    (spec,) = world.specs.values()
    assert (GROUPS_KEY in spec.metadata) is switch and READING_KEY not in spec.metadata


async def test_a_round_that_failed_is_told(ask: Ask) -> None:
    goal = f"how many ERROR lines has each log in {LOGS} on the server"
    chat, _, _ = await ask(goal, EACH, world=World(fails={"c2#1"}))
    assert chat.said == []
    [composed] = chat.composed
    assert composed["raw_answer"] == ""
    counts = next(entry for entry in composed["prior_results"] if entry["spec_id"] == "c2")["output"]
    assert [(one["ok"], one["error"]) for one in counts["results"]] == [(True, None), (False, "it did not work")]


async def test_a_failure_the_script_handles_is_not_a_failed_request(ask: Ask) -> None:
    script = """
try:
    text = server.cat("/data/pai/missing.txt")
except ToolError:
    text = server.cat("/data/pai/notes.txt")
print(text)
"""
    goal = "read /data/pai/missing.txt on the server, or /data/pai/notes.txt if it is not there"
    chat, _, result = await ask(goal, script)
    assert (result["status"], result["failed"], result["handled"]) == ("completed", [], ["c1"])
    assert result["goal_met"] != "false"
    assert chat.said == [], "the model is told what failed: the script may have printed anything"
    assert chat.composed[0]["raw_answer"] == "remember the milk"


@pytest.mark.parametrize("said", ["files", 'f"Found: {files}"'])
async def test_a_whole_list_is_material_for_the_reply(said: str, ask: Ask) -> None:
    script = f'files = server.ls("{LOGS}")\nprint({said})'
    chat, _, _ = await ask("list /data/pai/logs on the server", script)
    assert chat.said == []
    assert "app.log" in chat.composed[0]["raw_answer"]


async def test_a_cut_result_is_material_for_the_reply(ask: Ask) -> None:
    class Cut(World):
        def files_grep(self, device: str, **parameters: Any) -> dict[str, Any]:
            return {**super().files_grep(device, **parameters), "truncated": True}

    script = f'print(server.grep_count("ERROR", "{LOGS}/app.log"), "errors")'
    goal = f"how many ERROR lines are in {LOGS}/app.log on the server"
    chat, _, _ = await ask(goal, script, world=Cut())
    assert chat.said == []
    assert chat.composed[0]["raw_answer"] == "2 errors"


async def test_without_a_print_the_reply_comes_from_the_results(ask: Ask) -> None:
    chat, _, _ = await ask("list /data/pai/logs on the server", f'server.ls("{LOGS}")')
    assert chat.composed[0]["raw_answer"] == ""


async def test_a_question_of_the_script_waits_for_the_answer(ask: Ask) -> None:
    script = """
files = server.ls("/data/pai/reports")
print(f"I found {len(files)} reports.")
if not files:
    ask("Which folder are the reports in?")
phone.notify("Report", files[0].name)
"""
    goal = "send the name of a report in /data/pai/reports on the server to my phone"
    chat, _, result = await ask(goal, script)
    assert chat.asked == [{"question": "Which folder are the reports in?", "before": "I found 0 reports."}]
    assert result["results"][-1]["awaiting_user"] is True
    assert result["not_needed"] == ["c2"]
    assert chat.orchestrator.pending_questions.take(harness.USER_ID, "s") is not None


@pytest.mark.parametrize(
    ("script", "capability", "parameters"),
    [
        ('print("Paris.")', "chat.reply", {"answer": "Paris.", "raw": False}),
        ('ask("Which city?")', "chat.ask", {"question": "Which city?", "before": ""}),
    ],
)
async def test_a_script_without_steps_is_only_its_reply(
    script: str, capability: str, parameters: dict[str, Any], ask: Ask
) -> None:
    _, plan, _ = await ask("what is the capital of France", script)
    assert [(task.capability, task.parameters) for task in plan.tasks] == [(capability, parameters)]
    assert SCRIPT_KEY not in plan.metadata


# ------------------------------------------------------------------ falling back


async def test_what_scripts_cannot_do_yet_is_planned_as_json(ask: Ask) -> None:
    loop = f'for file in server.ls("{LOGS}"):\n    phone.notify("Log", file.name)'
    chat, plan, _ = await ask(f"list {LOGS} on the server and notify my phone about each file", loop, JSON_PLAN)
    assert plan.metadata["planner"] == "default"
    assert chat.said == ["from json"]


async def test_without_json_plans_the_user_is_told(ask: Ask, planner: Planner) -> None:
    """``plan_language_fallback: false``: no model call more, and a message in plain words."""
    loop = f'for file in server.ls("{LOGS}"):\n    phone.notify("Log", file.name)'
    planner.plan_language_fallback = False
    try:
        with pytest.raises(CannotPlanError, match="nothing was done") as told:
            await ask(f"list {LOGS} on the server and notify my phone about each file", loop, JSON_PLAN)
    finally:
        planner.plan_language_fallback = True
    assert told.value.code == "no_script"
    assert planner.goal_decomposer.llm.answers == [JSON_PLAN]


async def test_made_up_text_goes_back_to_the_model(ask: Ask, planner: Planner) -> None:
    """The rule JSON plans have: text that is saved comes from a step or from the user."""
    invented = f'server.cat("{LOGS}/app.log")\nnotes.create("Log", "All systems are healthy.")'
    real = f'text = server.cat("{LOGS}/app.log")\nnotes.create("Log", text)'
    chat, _, _ = await ask(f"create a note called Log with the text of {LOGS}/app.log on the server", invented, real)
    model = planner.goal_decomposer.llm
    assert "line 2: the text to save was made up" in model.asked[1][-1].content
    assert chat.composed[0]["prior_results"][-1]["output"]["body"] == "ok\nERROR one\nERROR two\n"


async def test_what_only_the_user_knows_goes_back_to_the_model(ask: Ask, planner: Planner) -> None:
    """Which camera: the manifest says to ask when the goal does not say."""
    goal = "take a photo with my phone and describe it"
    photo = "print(image.describe(phone.camera.capture({})))"
    _, plan, _ = await ask(goal, photo.format(""), photo.format('lens="back"'))
    told = planner.goal_decomposer.llm.asked[1][-1].content
    assert "`phone.camera.capture` has to be told `lens`; write what the goal says" in told
    assert plan.metadata["planner"] == "script"


async def test_a_file_from_a_call_that_gives_none_goes_back_to_the_model(ask: Ask, planner: Planner) -> None:
    wrong = 'picture = laptop.mouse.click(button="left")\nprint(image.describe(picture).text)'
    right = "picture = laptop.screen.capture()\nprint(image.describe(picture).text)"
    _, plan, _ = await ask("take a screenshot of my computer and describe it", wrong, right)
    told = planner.goal_decomposer.llm.asked[1][-1].content
    assert "line 2: `image.describe` needs a file that a call returned, and `laptop.mouse.click` returns none" in told
    assert plan.metadata["planner"] == "script"


async def test_json_plans_do_not_ask_for_a_script(planner: Planner) -> None:
    planner.plan_language = PlanLanguage.JSON
    try:
        planner.goal_decomposer.llm = model = Model(JSON_PLAN)
        plan = await planner.create_plan("what is the capital of France", {"user_id": harness.USER_ID})
    finally:
        planner.plan_language = PlanLanguage.SCRIPT
    assert plan.metadata == {"planner": "default"}
    assert len(model.asked) == 1


# ------------------------------------------------------------------ the settings as they ship


@pytest.fixture
def as_shipped(planner: Planner, monkeypatch: pytest.MonkeyPatch) -> Planner:
    """The planner with PAI's default settings; the other tests here switch more on."""
    shipped = OrchestratorConfig()
    for part in (planner.verifier, planner.goal_decomposer):
        monkeypatch.setattr(part, "task_references", shipped.task_references)
        monkeypatch.setattr(part, "task_foreach", shipped.task_foreach)
    for name in ("plan_language", "plan_language_fallback", "script_changing_loops", "script_schedules"):
        monkeypatch.setattr(planner, name, getattr(shipped, name))
    return planner


TELL_EACH = f"""
for file in server.ls("{LOGS}", pattern="*.log"):
    phone.notify("Log", file.name)
"""


@pytest.mark.parametrize("script", [COUNT, EACH, TELL_EACH])
async def test_scripts_run_with_the_settings_as_they_ship(script: str, as_shipped: Planner, ask: Ask) -> None:
    """What one step returns reaches the next one, in one model call."""
    goal = f"list the logs in {LOGS} on the server" + (" and notify my phone about each" if "phone" in script else "")
    _, plan, result = await ask(goal, script)
    assert plan.metadata["planner"] == "script"
    assert result["status"] == "completed"
    assert len(as_shipped.goal_decomposer.llm.asked) == 1


async def test_a_script_for_later_is_stored_with_the_settings_as_they_ship(as_shipped: Planner, ask: Ask) -> None:
    """More than one fixed call under ``@every``: the script itself goes on the schedule (PAI-ORCH-045, 5.6)."""
    script = (
        '@every("day 07:00")\ndef count():\n'
        f'    files = server.ls("{LOGS}", pattern="*.log")\n'
        '    if len(files) > 1:\n        phone.notify("Logs", f"{len(files)} logs")'
    )
    goal = f"every day at 7 notify my phone when there is more than one log in {LOGS} on the server"
    world = World()
    _, plan, result = await ask(goal, script, world=world)
    assert plan.metadata["planner"] == "script"
    assert result["status"] == "completed"
    assert [schedule["capability"] for schedule in world.schedules] == [SCRIPT_RUN]
    assert world.notified == []  # nothing runs before its time
    assert len(as_shipped.goal_decomposer.llm.asked) == 1


def test_a_failed_step_is_replaced_by_default() -> None:
    """The owner's decision (PAI-ORCH-046, 4.8): one more try, for a failure of the call itself."""
    shipped = OrchestratorConfig()
    assert (shipped.replan_on_failure, shipped.replan_max_attempts) == (True, 1)


@pytest.fixture
def no_references(as_shipped: Planner, monkeypatch: pytest.MonkeyPatch) -> Planner:
    """`orchestration.task_references` switched off by an admin."""
    for part in (as_shipped.verifier, as_shipped.goal_decomposer):
        monkeypatch.setattr(part, "task_references", False)
    return as_shipped


async def test_a_file_pai_made_is_sent_without_task_references(no_references: Planner, ask: Ask) -> None:
    """ISS-0541: the compiler refers to the file, not the model, so the switch for JSON plans does not stop it."""
    script = "with temp.open('hello.txt', 'w') as f:\n    f.write('hello')\ntemp.send('hello.txt', laptop)"
    world = World()
    _, plan, result = await ask("make a text file hello.txt that says hello and put it on my laptop", script, world=world)
    assert plan.metadata["planner"] == "script"
    assert result["status"] == "completed"
    assert len(no_references.goal_decomposer.llm.asked) == 1
    sent = world.specs["c2"]
    assert (sent.parameters["path"], sent.parameters["from_device"]) == ("art_0123456789abcdef", "server")
    assert sent.metadata[TAINTED_INPUTS_KEY] == ["path"]  # it asks every time, as before


async def test_references_of_a_json_plan_still_need_their_switch(no_references: Planner) -> None:
    refers = TaskSpec(
        id="task_2", name="Note", capability="notes.create", parameters={"body": {"$ref": {"task": "task_1"}}}
    )
    listed = TaskSpec(id="task_1", name="List", capability="files.list", parameters={"path": LOGS})
    plan = Plan(goal="list the logs into a note", tasks=[listed, refers], context={"user_id": harness.USER_ID})
    issues = (await no_references.verifier.verify(plan))["issues"]
    assert "Task task_2: task references are not enabled" in issues


# ------------------------------------------------------------------ stored plans


async def test_a_stored_plan_goes_on_with_what_it_has(ask: Ask, planner: Planner) -> None:
    """After a restart: the finished step is not sent again and the rest gets the same values."""
    script = 'text = server.cat("/data/pai/notes.txt")\nphone.notify("Note", text)\nprint("Sent:", text)'
    _, plan, _ = await ask("send /data/pai/notes.txt of the server to my phone as a notification", script)
    row = plan_row(plan, goal_id="r", user_id="u", session_id="s")
    again = Plan(goal=plan.goal, tasks=[spec_from_record(task) for task in row["tasks"]], metadata=row["extra"])
    world = World()
    chat = Chat(planner, world)
    await chat.run(again, prior_outputs={"c1": {"output": {"content": "milk"}, "device_id": fleet.SERVER}})
    assert list(world.specs) == ["c2"]
    assert world.notified == [("Note", "milk")]
    assert chat.said == ["Sent: milk"]


class Plans:
    """The stored plans and the results of their steps, as resuming and trying again read them."""

    def __init__(self, plan: Plan, status: str, **extra: Any) -> None:
        row = plan_row(plan, goal_id="r", user_id=harness.USER_ID, session_id="s")
        row["extra"][SCRIPT_KEY].update(extra)
        self.row = {**row, "status": status}
        self.attempt_repo = self

    async def get(self, _plan_id: str, *, user_id: str) -> dict[str, Any]:
        return self.row

    async def list_for_goal(self, _goal_id: str, *, user_id: str) -> list[dict[str, Any]]:
        return [self.row]

    async def set_status(self, *_: Any) -> bool:
        return True

    async def claim_failed(self, _plan_id: str) -> bool:
        return True

    async def latest_completed_outputs(self, _requests: Any, *, user_id: str, stage: int) -> dict[str, dict[str, Any]]:
        return {"c1": {"output": {"content": "milk"}, "device_id": fleet.SERVER, "task_id": "t"}}


NOTE = 'text = server.cat("/data/pai/notes.txt")\nphone.notify("Note", text)'
NOTE_GOAL = "send /data/pai/notes.txt of the server to my phone as a notification"


async def test_a_resumed_plan_keeps_its_script(ask: Ask) -> None:
    _, plan, _ = await ask(NOTE_GOAL, NOTE)
    stored = Plans(plan, "interrupted")
    host = SimpleNamespace(plan_repo=stored, task_manager=stored)
    job = await ResumeFlow(host).prepare(plan_id=plan.id, user_id=harness.USER_ID)
    assert job.plan.metadata[SCRIPT_KEY] == plan.metadata[SCRIPT_KEY]
    assert list(job.prior) == ["c1"]


async def test_a_plan_of_another_language_version_is_not_resumed(ask: Ask) -> None:
    _, plan, _ = await ask(NOTE_GOAL, NOTE)
    stored = Plans(plan, "interrupted", language_version=0)
    host = SimpleNamespace(plan_repo=stored, task_manager=stored)
    with pytest.raises(PlanResumeError, match="earlier version of PAI"):
        await ResumeFlow(host).prepare(plan_id=plan.id, user_id=harness.USER_ID)


@pytest.mark.parametrize(("version", "decision"), [(1, RetryDecision.RERUN), (0, RetryDecision.REPLAN)])
async def test_trying_again_runs_the_same_script_or_plans_again(
    version: int, decision: RetryDecision, ask: Ask
) -> None:
    _, plan, _ = await ask(NOTE_GOAL, NOTE)
    stored = Plans(plan, "failed", language_version=version)
    flow = RetryFlow(SimpleNamespace(plan_repo=stored, task_manager=stored))
    choice = RetryChoice(RetryDecision.RERUN, RetryReason.USER_SAID_YES)
    turn = await flow._rerun("try again", stored.row, choice, CONTEXT)
    assert turn is not None and turn.choice.decision is decision
    if turn.plan is not None:
        assert turn.plan.metadata[SCRIPT_KEY] == plan.metadata[SCRIPT_KEY]


async def test_what_was_printed_stands_before_the_question() -> None:
    told: list[str] = []

    async def deliver(text: str, **_: Any) -> str:
        told.append(text)
        return text

    composer = ReplyComposer(SimpleNamespace(_to_dict=TaskOrchestrator._to_dict))
    composer._deliver = deliver
    task = TaskSpec(id="q", capability="chat.ask", parameters={"question": "Which one?", "before": "a.log\nb.log"})
    await composer.ask(task=task, context=CONTEXT)
    assert told == ["a.log\nb.log\n\nWhich one?"]


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("see [here](http://x/?q=1)", "see [here] (http://x/?q=1)"),
        ("![pic](http://x/a.png)", "![pic] (http://x/a.png)"),
        ("[a][b]\n[b]: http://x", "[a] [b]\n[b] : http://x"),
        ("<img src=x>", "< img src=x>"),
        ("[ERROR] 3 < 5, list[0]", "[ERROR] 3 < 5, list[0]"),
    ],
)
async def test_links_out_of_a_file_are_plain_text(text: str, shown: str) -> None:
    assert without_links(text) == shown
