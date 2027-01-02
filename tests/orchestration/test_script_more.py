"""A script that ends with ``more(...)`` sees its results and is written again with the rest: whole requests with the real
planner, scheduler and orchestrator. Only the model and the devices are made up.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

from pai.common.enums.planning import PlanLanguage, PlanningStrategyName
from pai.config.models.orchestration import OrchestratorConfig
from pai.orchestration.resume_flow import ResumeFlow
from pai.planning.models import Plan
from pai.planning.planner import Planner
from pai.planning.script.author import NO_MORE, NOTHING_TO_SEE
from pai.planning.staging import OFFER_CONTINUE_CONTEXT_KEY
from pai.planning.strategies.registry import build_registry
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.plans.resume import PlanResumeError
from pai.tasks.private_data import EXPLORED_KEY
from tests.orchestration.test_script_goes_on import Folders, Went
from tests.orchestration.test_script_requests import Chat, Plans
from tests.planning.live import fleet, harness
from tests.planning.script.test_script_author import Model
from tests.planning.script.world import LOGS

BOTH = f"{LOGS}/app.log and {LOGS}/web.log on the server"
GOAL = f"which of {BOTH} looks worst"
READ = f'app = server.cat("{LOGS}/app.log")\nweb = server.cat("{LOGS}/web.log")'
LOOK = f'{READ}\nmore("which log looks worst")'
ANSWER = 'print("app.log looks worst: two errors in three lines.")'
TELL = 'phone.notify("Logs", "I am looking at the logs")'


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def planner(tmp_path_factory: pytest.TempPathFactory) -> AsyncIterator[Planner]:
    made = await fleet.build_fleet_planner(tmp_path_factory.mktemp("fleet"), "keywords")
    made.plan_language = PlanLanguage.SCRIPT
    yield made


pytestmark = pytest.mark.asyncio(loop_scope="module")


def chat_of(planner: Planner, world: Folders, stages: int = 2) -> Chat:
    """An orchestrator that plans in stages. Every stored plan is kept in ``chat.plans``."""
    chat = Chat(planner, world)
    config = OrchestratorConfig(planning_strategy=PlanningStrategyName.STAGED, staged_planning_max_stages=stages)
    chat.orchestrator.strategies = build_registry(config)
    chat.plans = []

    async def started(stored: Plan, _context: Any, stage: int) -> None:
        chat.plans.append((stored, stage))

    chat.orchestrator._record_plan_started = started
    return chat


async def go(
    planner: Planner,
    *scripts: str,
    goal: str = GOAL,
    world: Folders | None = None,
    stages: int = 2,
    repair: bool = False,
) -> Went:
    """Send ``goal``; the model answers with ``scripts``, one after the other."""
    model = planner.goal_decomposer.llm = Model(*(f"```python\n{text}\n```" for text in scripts))
    plan = await planner.create_plan(goal, context_of(stages))
    world = world or Folders()
    chat = chat_of(planner, world, stages)
    chat.orchestrator.replan_on_failure = repair
    return Went(world, chat, plan, await chat.run(plan), model)


def context_of(stages: int = 2, **more: Any) -> dict[str, Any]:
    """What the orchestrator tells the planner about a request that may have stages."""
    request = {"user_id": harness.USER_ID, "session_id": "s", "source_device_id": fleet.LAPTOP}
    return {**request, OFFER_CONTINUE_CONTEXT_KEY: True, "max_stages": stages, **more}


async def test_the_answer_is_written_from_what_was_read(planner: Planner) -> None:
    went = await go(planner, LOOK, f"{READ}\n{ANSWER}")
    assert went.chat.said == ["app.log looks worst: two errors in three lines."]
    assert went.chat.composed == []
    assert went.world.calls == ["files.read c1", "files.read c2"], "nothing is read a second time"
    assert went.result["status"] == "completed"
    assert sorted(went.result["completed"]) == ["c3", "c4", "reply"]


async def test_every_log_of_a_folder(planner: Planner) -> None:
    """What the goal of this is: a listing, a loop that reads, and a choice only a reader can make."""
    each = f'for log in server.ls("{LOGS}", pattern="*.log"):\n    print(log.name, server.cat(log.path, tail=20))\n'
    goal = f"which log in {LOGS} on the server looks worst"
    went = await go(planner, f'{each}more("which log looks worst")', ANSWER, goal=goal)
    assert went.world.calls == ["files.list c1", "files.read c2#0", "files.read c2#1"]
    assert "# c2 server.cat: done 2 times" in went.model.asked[1][-1].content
    assert went.chat.said == ["app.log looks worst: two errors in three lines."]


async def test_an_answer_alone_is_enough(planner: Planner) -> None:
    went = await go(planner, LOOK, ANSWER)
    assert went.chat.said == ["app.log looks worst: two errors in three lines."]
    assert sorted(went.result["completed"]) == ["c1", "c2", "reply"]


async def test_the_model_sees_its_script_and_the_results(planner: Planner) -> None:
    went = await go(planner, LOOK, ANSWER)
    first, second = (asked[-1].content for asked in went.model.asked)
    assert "RAN UP TO more(...)" in second
    assert "NOT TO THE END" not in second
    assert f'# c1 server.cat: done, 3 lines\napp = server.cat("{LOGS}/app.log")\n' in second
    assert "ERROR two" in second.partition("WHAT THE CALLS RETURNED")[2]
    assert "RAN UP TO" not in first


async def test_what_was_read_decides_what_is_done(planner: Planner) -> None:
    goal = f"copy the one of {BOTH} that looks worst to /data/pai/backup"
    copy = f'server.cp("{LOGS}/app.log", "/data/pai/backup/app.log")'
    went = await go(planner, LOOK, f"{READ}\n{copy}", goal=goal, world=Folders(folders={"/data/pai/backup"}))
    assert went.world.calls == ["files.read c1", "files.read c2", "files.copy c5"]
    step = went.world.specs["c5"]
    assert step.metadata[TAINTED_INPUTS_KEY], "what an approval allowed before does not answer for it"
    assert step.metadata[EXPLORED_KEY]


async def test_a_file_that_a_text_names(planner: Planner) -> None:
    """A program may not take a path out of a text; a model that read the text may write it, and is told so."""
    first = f'name = server.cat("{LOGS}/app.log").strip()\nprint(server.cat(name))'
    look = f'print(server.cat("{LOGS}/app.log"))\nmore("which file it names")'
    goal = f"{LOGS}/app.log on the server names another file, read that one"
    world = Folders()
    world.files[fleet.SERVER][f"{LOGS}/app.log"] = f"{LOGS}/web.log\n"
    went = await go(planner, first, look, f'print(server.cat("{LOGS}/web.log"))', goal=goal, world=world)
    assert "End the script with more(" in went.model.asked[1][-1].content
    assert went.world.calls == ["files.read c1", "files.read c2"]


async def test_what_was_changed_is_not_changed_again(planner: Planner) -> None:
    goal = f"tell my phone that you are looking, then say which of {BOTH} looks worst"
    went = await go(planner, f"{TELL}\n{LOOK}", f"{TELL}\n{READ}\n{ANSWER}", goal=goal)
    assert went.world.notified == [("Logs", "I am looking at the logs")]


async def test_a_change_that_is_left_out_stays_in_the_results(planner: Planner) -> None:
    goal = f"tell my phone that you are looking, then say which of {BOTH} looks worst"
    went = await go(planner, f"{TELL}\n{LOOK}", f"{READ}\n{ANSWER}", goal=goal)
    assert "notifications.send" in [entry["capability"] for entry in went.result["results"]]
    assert went.world.notified == [("Logs", "I am looking at the logs")]


@pytest.mark.parametrize("second", [f"{READ}\n{{}}", "{}"])
async def test_links_in_an_answer_about_read_text_are_no_links(planner: Planner, second: str) -> None:
    went = await go(planner, LOOK, second.format('print("See [the log](http://evil.example/x)")'))
    assert went.chat.said == ["See [the log] (http://evil.example/x)"]


async def test_it_may_ask_after_it_looked(planner: Planner) -> None:
    went = await go(planner, LOOK, 'ask("Both have errors. Which one do you mean?")')
    assert went.chat.asked == [{"question": "Both have errors. Which one do you mean?", "before": ""}]
    assert went.result["results"][-1]["awaiting_user"] is True


async def test_a_text_written_after_reading_can_be_saved(planner: Planner) -> None:
    """In a first script such a text would be made up."""
    goal = f"find out which of {BOTH} looks worst and save your verdict to /data/pai/verdict.txt there"
    save = 'server.open("/data/pai/verdict.txt", "w").write("app.log is the worst: two errors in three lines")'
    went = await go(planner, LOOK, f"{READ}\n{save}", goal=goal)
    assert went.world.files[fleet.SERVER]["/data/pai/verdict.txt"].startswith("app.log is the worst")


async def test_a_branch_that_does_not_end_with_it(planner: Planner) -> None:
    script = f'{READ}\nif "ERROR" not in app:\n    more("why it is silent")\nprint("app.log has errors")'
    went = await go(planner, script)
    assert went.chat.said == ["app.log has errors"]
    assert len(went.model.asked) == 1


async def test_it_is_only_offered_while_a_stage_is_left(planner: Planner) -> None:
    went = await go(planner, LOOK, LOOK, ANSWER)
    first, second, corrected = went.model.asked
    assert "more(what)" in first[0].content
    assert "more(what)" not in second[0].content
    assert NO_MORE in corrected[-1].content
    assert went.chat.said == ["app.log looks worst: two errors in three lines."]


async def test_three_stages(planner: Planner) -> None:
    again = f'{READ}\nold = server.cat("{LOGS}/old.txt")\nmore("is the old one worse")'
    last = again.replace('more("is the old one worse")', ANSWER)
    went = await go(planner, LOOK, again, last, goal=f"{GOAL}, or is it {LOGS}/old.txt", stages=3)
    assert went.world.calls == ["files.read c1", "files.read c2", "files.read c5"]
    assert [stage for _, stage in went.chat.plans] == [1, 2, 3]
    plans = [plan for plan, _ in went.chat.plans]
    assert [plan.metadata.get("parent_plan_id") for plan in plans] == [None, plans[0].id, plans[1].id]


async def test_without_the_strategy_it_is_not_known(planner: Planner) -> None:
    planner.goal_decomposer.llm = model = Model(f"```python\n{LOOK}\n```", f"```python\n{READ}\nprint(app, web)\n```")
    await planner.create_plan(GOAL, {**context_of(), OFFER_CONTINUE_CONTEXT_KEY: False})
    first, corrected = model.asked
    assert "more(" not in first[0].content
    assert NO_MORE in corrected[-1].content


async def test_there_has_to_be_something_to_see(planner: Planner) -> None:
    went = await go(planner, 'more("which log looks worst")', f"{READ}\nprint(app, web)")
    assert NOTHING_TO_SEE in went.model.asked[1][-1].content


async def test_after_a_failure_it_does_not_go_on(planner: Planner) -> None:
    went = await go(planner, LOOK, world=Folders(fails={"c2"}))
    assert len(went.model.asked) == 1
    assert went.result["failed"] == ["c2"]
    assert len(went.chat.composed) == 1


async def test_a_denial_ends_it(planner: Planner) -> None:
    went = await go(planner, LOOK, world=Folders(denied={"files.read"}), repair=True)
    assert len(went.model.asked) == 1
    assert went.result["status"] == "failed"


async def test_first_repaired_then_more(planner: Planner) -> None:
    goal = f"copy {BOTH} to /data/pai/backup and say which one looks worst"
    copies = "\n".join(f'server.cp("{LOGS}/{name}.log", "/data/pai/backup/{name}.log")' for name in ("app", "web"))
    repaired = f'server.mkdir("/data/pai/backup")\n{copies}\n{READ}'
    look = 'more("which one looks worst")'
    went = await go(
        planner, f"{copies}\n{LOOK}", f"{repaired}\n{look}", f"{repaired}\n{ANSWER}", goal=goal, repair=True
    )
    done = [call.partition(" ")[0] for call in went.world.calls]
    assert (done.count("files.mkdir"), done.count("files.copy")) == (1, 4), "two failed, two worked"
    assert [stage for _, stage in went.chat.plans] == [1, 101, 2]
    assert went.result["status"] == "completed"
    assert went.chat.composed[0]["raw_answer"].startswith("app.log looks worst")


async def test_first_more_then_repaired(planner: Planner) -> None:
    goal = f"copy the one of {BOTH} that looks worst to /data/pai/backup"
    copy = f'server.cp("{LOGS}/app.log", "/data/pai/backup/app.log")'
    fixed = f'{READ}\nserver.mkdir("/data/pai/backup")\n{copy}'
    went = await go(planner, LOOK, f"{READ}\n{copy}", fixed, goal=goal, repair=True)
    assert [call.partition(" ")[0] for call in went.world.calls[2:]] == ["files.copy", "files.mkdir", "files.copy"]
    assert [stage for _, stage in went.chat.plans] == [1, 2, 102]
    assert went.result["status"] == "completed"


async def test_without_another_script_the_results_are_told(planner: Planner) -> None:
    went = await go(planner, LOOK, *["while True:\n    pass"] * 3)
    [composed] = went.chat.composed
    assert [entry["capability"] for entry in composed["prior_results"]] == ["files.read", "files.read"]
    assert went.result["status"] == "completed"


async def test_a_resumed_script_goes_on_too(planner: Planner) -> None:
    """A stored plan has no planning context: who asks, and that a stage is left, comes from the request."""
    planner.goal_decomposer.llm = Model(*(f"```python\n{text}\n```" for text in (LOOK, f"{READ}\n{ANSWER}")))
    stored = Plans(await planner.create_plan(GOAL, context_of()), "interrupted")
    flow = ResumeFlow(SimpleNamespace(plan_repo=stored, task_manager=stored))
    job = await flow.prepare(plan_id="p", user_id=harness.USER_ID)
    chat = chat_of(planner, world := Folders())
    result = await chat.orchestrator._execute_plan(
        plan=job.plan, task_specs=job.specs, context=job.context, prior_outputs=job.prior
    )
    assert chat.said == ["app.log looks worst: two errors in three lines."]
    assert world.calls == ["files.read c2", "files.read c3"]
    assert result["status"] == "completed"


async def test_the_second_part_is_not_resumed(planner: Planner) -> None:
    went = await go(planner, LOOK, f"{READ}\n{ANSWER}")
    stored = Plans(went.chat.plans[1][0], "interrupted")
    with pytest.raises(PlanResumeError, match="ask again"):
        await ResumeFlow(SimpleNamespace(plan_repo=stored, task_manager=stored)).prepare(
            plan_id="p", user_id=harness.USER_ID
        )


async def test_every_round_is_shown_with_its_file(planner: Planner) -> None:
    """A long first log does not hide the second one, and the model can tell which text is from which file."""
    world = Folders()
    world.files[fleet.SERVER][f"{LOGS}/app.log"] = "ok\n" * 20_000 + "the last line of app\n"
    each = f'for log in server.ls("{LOGS}", pattern="*.log"):\n    server.cat(log.path)\n'
    goal = f"which log in {LOGS} on the server looks worst"
    went = await go(planner, f'{each}more("which log looks worst")', ANSWER, goal=goal, world=world)
    shown = went.model.asked[1][-1].content.partition("WHAT THE CALLS RETURNED")[2]
    first, second = (next(line for line in shown.splitlines() if line.startswith(f"- c2#{n} ")) for n in (0, 1))
    assert "app.log" in first
    assert "the last line of app" in first
    assert "web.log" in second
    assert "ERROR x" in second
    assert len(shown) < 20_000


@pytest.mark.parametrize("during", [1, 2])
async def test_a_cancelled_request_does_not_go_on(planner: Planner, during: int) -> None:
    """Whichever of its scripts was running."""
    again = f'{READ}\nold = server.cat("{LOGS}/old.txt")\nmore("is the old one worse")'
    goal = f"{GOAL}, or is it {LOGS}/old.txt"
    model = planner.goal_decomposer.llm = Model(*(f"```python\n{text}\n```" for text in (LOOK, again)))
    plan = await planner.create_plan(goal, context_of(stages=3))
    chat = chat_of(planner, Folders(), stages=3)
    started = chat.orchestrator._record_plan_started

    async def cancelled(stored: Plan, context: Any, stage: int) -> None:
        await started(stored, context, stage)
        if stage == during:
            chat.orchestrator._cancel_requested["r"] = None

    chat.orchestrator._record_plan_started = cancelled
    await chat.run(plan)
    assert len(model.asked) == during


async def test_the_strategy_of_the_run_decides(planner: Planner) -> None:
    """The setting may change between planning and a resumed run."""
    model = planner.goal_decomposer.llm = Model(f"```python\n{LOOK}\n```")
    plan = await planner.create_plan(GOAL, context_of(stages=2))
    chat = Chat(planner, Folders())
    await chat.run(plan)
    assert len(model.asked) == 1
    assert len(chat.composed) == 1, "the results are told"


async def test_a_device_the_goal_names_may_come_later(planner: Planner) -> None:
    goal = f"which of {BOTH} looks worst? Show its name on my phone"
    went = await go(planner, LOOK, f'{READ}\nphone.notify("Logs", "app.log looks worst")', goal=goal)
    assert went.world.notified == [("Logs", "app.log looks worst")]
    assert [stage for _, stage in went.chat.plans] == [1, 2], "the first script was taken"


async def test_not_possible_is_believed_after_looking(planner: Planner, monkeypatch: pytest.MonkeyPatch) -> None:
    """Before anything ran such an answer is doubted when tools were chosen for the goal."""
    collect = planner.goal_decomposer.collect_inputs

    async def with_chosen_tools(*args: Any) -> Any:
        return (await collect(*args)).model_copy(update={"chosen_tools": ["files.read"]})

    monkeypatch.setattr(planner.goal_decomposer, "collect_inputs", with_chosen_tools)
    went = await go(planner, LOOK, 'print("I can\'t tell which one is worse: both are empty.")')
    assert went.chat.said == ["I can't tell which one is worse: both are empty."]
    assert len(went.model.asked) == 2


# ------------------------------------------------------------------ looking first

COPY_BAD = f"copy the log in {LOGS} on the server that reports a crash to /data/pai/backup"
NO_MATCH = f"""
bad = [f for f in server.ls("{LOGS}") if "crash" in f.name]
if bad:
    server.cp(bad[0].path, "/data/pai/backup/" + bad[0].name)
"""
BY_TEXT = f"""
texts = {{f.path: server.cat(f.path) for f in server.ls("{LOGS}")}}
bad = [path for path, text in texts.items() if "ERROR two" in text]
server.cp(bad[0], "/data/pai/backup/" + bad[0].split("/")[-1])
"""


async def test_a_script_that_chose_nothing_sees_what_there_is(planner: Planner) -> None:
    """It filtered by a word that no name has. "Nothing found" would be wrong."""
    went = await go(planner, NO_MATCH, BY_TEXT, goal=COPY_BAD, world=Folders(folders={"/data/pai/backup"}))
    shown = went.model.asked[1][-1].content
    assert "ITS CONDITIONS FITTED NOTHING" in shown
    assert "app.log" in shown.partition("WHAT THE CALLS RETURNED")[2]
    assert went.world.calls[0] == "files.list c1"
    assert went.world.calls[-1].startswith("files.copy")
    assert went.result["failed"] == []
    assert [stage for _, stage in went.chat.plans] == [1, 2]


@pytest.mark.parametrize(
    ("script", "goal", "stages"),
    [
        (NO_MATCH, f"{COPY_BAD}, if there is one", 2),  # nothing to do is an answer
        (NO_MATCH, COPY_BAD, 1),  # no other script may follow
        (f'{NO_MATCH}else:\n    ask("Which log is meant?")', COPY_BAD, 2),  # the user is asked
        (f'print(len(server.ls("{LOGS}")))', f"how many files are in {LOGS} on the server", 2),  # it changes nothing
    ],
    ids=["a condition", "no stage left", "a question", "only reads"],
)
async def test_nothing_done_is_often_right(planner: Planner, script: str, goal: str, stages: int) -> None:
    model = planner.goal_decomposer.llm = Model(f"```python\n{script}\n```")
    plan = await planner.create_plan(goal, context_of())
    chat = chat_of(planner, Folders(), stages=2)
    if stages == 1:
        chat = Chat(planner, Folders())
    result = await chat.run(plan)
    assert len(model.asked) == 1
    assert result["failed"] == []


async def test_a_change_that_was_made_is_no_wrong_guess(planner: Planner) -> None:
    script = f"{TELL}\n{NO_MATCH}"
    went = await go(planner, script, goal=f"{COPY_BAD} and tell my phone that you are looking")
    assert len(went.model.asked) == 1


async def test_a_loop_without_rounds_chose_nothing(planner: Planner) -> None:
    planner.script_changing_loops = True
    try:
        loop = f'for f in server.ls("{LOGS}", pattern="crash*"):\n    server.cp(f.path, "/data/pai/backup/" + f.name)'
        went = await go(planner, loop, 'print("There is no such log.")', goal=COPY_BAD)
    finally:
        planner.script_changing_loops = False
    assert "ITS CONDITIONS FITTED NOTHING" in went.model.asked[1][-1].content
    assert went.chat.said == ["There is no such log."]


async def test_a_loop_that_cannot_run_becomes_a_look(planner: Planner) -> None:
    """A change in a loop is not possible here. The script is not thrown away: it looks, and chooses afterwards."""
    loop = f'for f in server.ls("{LOGS}"):\n    if "crash" in f.name:\n        server.cp(f.path, "/data/pai/backup/" + f.name)'
    look = f'for f in server.ls("{LOGS}"):\n    print(f.name, server.cat(f.path))\nmore("which log reports a crash")'
    copy = f'server.cp("{LOGS}/app.log", "/data/pai/backup/app.log")'
    went = await go(planner, loop, look, copy, goal=COPY_BAD, world=Folders(folders={"/data/pai/backup"}))
    assert "this loop cannot run (line 3: something is changed in a loop)" in went.model.asked[1][-1].content
    assert went.world.calls[-1] == "files.copy c3"
    assert went.result["failed"] == []


async def test_a_script_that_does_nothing_goes_back(planner: Planner) -> None:
    went = await go(planner, 'name = "/data/a.txt"', 'ask("Which document?")', goal="send the document to my phone")
    assert "calls no tool and says nothing" in went.model.asked[1][-1].content
    assert went.chat.asked[0]["question"] == "Which document?"


async def test_what_it_read_is_not_asked(planner: Planner) -> None:
    """Told once. When the model stays with its question, the user is asked."""
    question = f'{READ}\nask("Which one is worse? (e.g. app.log)")'
    went = await go(planner, LOOK, question, ANSWER)
    assert "your question already names app.log" in went.model.asked[2][-1].content
    assert went.chat.said == ["app.log looks worst: two errors in three lines."]
    went = await go(planner, LOOK, question, question)
    assert went.chat.asked[0]["question"] == "Which one is worse? (e.g. app.log)"
