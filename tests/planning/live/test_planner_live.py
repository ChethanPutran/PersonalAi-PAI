"""Does the planning model plan correctly? Each test sends a real goal, with the real prompt and the real capability
list, to the real model and checks the plan that comes back.

Run (needs the model endpoint, see conftest.py):  .venv/bin/python -m pytest tests/planning/live -m live_llm -v

A model is not deterministic: a test that fails once is a signal, not proof. Re-run it; a plan that is only sometimes
right is a bug in the prompt or the checks. Failing assertions print the plan the model produced.
"""

import re

import pytest

from pai.orchestration.pending_question import Pending, resume_goal
from tests.planning.live.harness import CATANZARO, CLOUD

pytestmark = pytest.mark.live_llm

WRITERS = {"files.write", "artifact.create"}
GITHUB = "https://github.com/ChethanPutran"
FAILING_GOAL = (
    "Search for ChethanPutran go to his profile page in the github, generate a summary and save it in a file "
    "under /home/pai/.pai/recieved in catanzaro"
)  # the request of trace e3db6e91


def fail(view, why):
    pytest.fail(f"{why}\n--- plan ---\n{view.describe()}")


def ancestors(view, task):
    """Every task `task` waits for, directly or not."""
    by_id = {t.id: t for t in view.tasks}
    seen, todo = set(), list(task.depends_on or [])
    while todo:
        tid = todo.pop()
        if tid in seen or tid not in by_id:
            continue
        seen.add(tid)
        todo.extend(by_id[tid].depends_on or [])
    return seen


def only_chat_or_question(view):
    return not view.tool_capabilities


# ------------------------------------------------------------------ conversation and reading


async def test_small_talk_uses_no_tools(plan_for):
    view = await plan_for("hi, how are you doing today?")
    assert only_chat_or_question(view), view.describe()


async def test_small_talk_is_answered_by_the_planner_itself_without_raw(plan_for):
    """chat.reply(answer, raw=false) is shown as written: the planner supplies the reply, no second model call."""
    view = await plan_for("hi, how are you doing today?")
    replies = view.tasks_of("chat.reply")
    assert len(replies) == 1, view.describe()
    params = replies[0].parameters
    assert str(params.get("answer") or "").strip() and params.get("raw") is not True, view.describe()


async def test_the_closing_reply_after_tools_does_not_pre_write_the_result(plan_for):
    """It is written before the tasks run, so it must carry no answer (or mark it raw) and the system reports."""
    view = await plan_for(FAILING_GOAL)
    last = view.tasks[-1]
    assert last.capability == "chat.reply", view.describe()
    answer = str((last.parameters or {}).get("answer") or "").strip()
    assert not answer or (last.parameters or {}).get("raw") is True, view.describe()  # the planner marks it raw


async def test_open_a_page_and_report_does_not_write_anything(plan_for):
    view = await plan_for(f"open {GITHUB} and tell me what is on the page")
    navigates = view.tasks_of("browser.navigate")
    assert navigates, view.describe()
    assert navigates[0].parameters.get("url", "").rstrip("/") == GITHUB, view.describe()
    assert not (set(view.tool_capabilities) & (WRITERS | {"shell.exec", "files.delete", "files.move"})), view.describe()


async def test_time_question_uses_a_time_capability_not_the_browser(plan_for):
    view = await plan_for("what time is it in Tokyo right now?")
    assert set(view.tool_capabilities) & {"time.now", "time.convert"}, view.describe()
    assert "browser.navigate" not in view.tool_capabilities, view.describe()


# ------------------------------------------------------------------ doing something on a device


async def test_photo_goal_captures_with_the_camera(plan_for):
    view = await plan_for("take a photo with my laptop camera")
    if view.asks_a_question:  # which camera? is a fair question
        return
    assert "camera.capture" in view.tool_capabilities, view.describe()


async def test_listing_a_folder_uses_files_list_with_that_path(plan_for):
    view = await plan_for("list the files in /tmp/pai")
    lists = view.tasks_of("files.list")
    assert lists, view.describe()
    assert lists[0].parameters.get("path", "").rstrip("/") == "/tmp/pai", view.describe()


async def test_shell_command_is_a_plain_command_string(plan_for):
    view = await plan_for("run `ls -la /tmp` on my laptop")
    if view.asks_a_question:
        return
    shells = view.tasks_of("shell.exec")
    assert shells, view.describe()
    assert str(shells[0].parameters.get("command", "")).split()[:1] == ["ls"], view.describe()


async def test_a_daily_reminder_is_scheduled_not_run_once(plan_for):
    view = await plan_for("remind me every day at 9am to drink water")
    assert view.tasks_of("schedule.create"), view.describe()


# ------------------------------------------------------------------ the failing request (trace e3db6e91)


async def test_browse_then_save_plans_a_file_write(plan_for):
    """The summary must end up in a file: a plan with only the browse step is the bug that was reported."""
    view = await plan_for(FAILING_GOAL)
    writes = [t for t in view.tasks if t.capability in WRITERS]
    if not writes:
        fail(view, "the goal asks to save a file but no step writes one")
    assert view.tasks_of("browser.navigate"), view.describe()


async def test_the_saved_file_is_under_the_requested_folder(plan_for):
    view = await plan_for(FAILING_GOAL)
    paths = [str(t.parameters.get("path", "")) for t in view.tasks if t.capability in WRITERS]
    assert paths and all(p.startswith("/home/pai/.pai/recieved") for p in paths), view.describe()


async def test_the_file_content_comes_from_the_page_not_from_the_model(plan_for):
    """A literal `content` would be text the planner made up before anything was read."""
    view = await plan_for(FAILING_GOAL)
    nav = view.tasks_of("browser.navigate")
    writes = [t for t in view.tasks if t.capability == "files.write"]
    assert nav and writes, view.describe()
    write = writes[0]
    produced_before = {nav[0].id} | {t.id for t in view.tasks if nav[0].id in ancestors(view, t)}
    if not (view.reads_from(write) & produced_before):
        fail(view, "files.write.content is not a $ref to a step that read the page")
    assert nav[0].id in ancestors(view, write), view.describe()


async def test_a_text_summary_is_not_planned_with_the_image_tool(plan_for):
    view = await plan_for(FAILING_GOAL)
    assert "image.describe" not in view.capabilities, view.describe()


async def test_the_file_is_written_on_the_device_named_in_the_goal(plan_for):
    view = await plan_for(FAILING_GOAL)
    writes = [t for t in view.tasks if t.capability in WRITERS]
    assert writes and all(t.preferred_device == CATANZARO for t in writes), view.describe()


async def test_browsing_on_a_named_device(plan_for):
    view = await plan_for(f"on My cloud server, open {GITHUB}")
    nav = view.tasks_of("browser.navigate")
    assert nav and nav[0].preferred_device == CLOUD, view.describe()


# ------------------------------------------------------------------ plan shape that holds for every goal

GOALS = [
    "hi, how are you doing today?",
    f"open {GITHUB} and tell me what is on the page",
    "what time is it in Tokyo right now?",
    "list the files in /tmp/pai",
    "remind me every day at 9am to drink water",
    FAILING_GOAL,
]


@pytest.mark.parametrize("goal", GOALS)
async def test_every_plan_is_well_formed(plan_for, goal):
    view = await plan_for(goal)
    ids = [t.id for t in view.tasks]
    assert len(ids) == len(set(ids)), view.describe()
    for t in view.tasks:
        assert set(t.depends_on or []) <= set(ids) - {t.id}, view.describe()
        assert t.id not in ancestors(view, t), view.describe()  # no cycles
    # a plan that does something ends with the reply step that tells the user (or is a question)
    assert view.tasks[-1].capability in ("chat.reply", "chat.ask"), view.describe()
    # a question to the user is chat.ask; chat.reply never carries one
    for r in view.tasks_of("chat.reply"):
        assert not ({"question", "options", "intent"} & set(r.parameters or {})), view.describe()


# ====================================================================================================
# Case 1: a goal with several clear steps and one that needs the user's input
# ====================================================================================================

MIXED_GOAL = (
    f"Open {GITHUB} and summarize it into /tmp/pai/summary.md, tell me the time in Tokyo, "
    "list the files in /tmp/pai, and delete the old report"
)  # which file is "the old report"?


async def test_a_missing_value_is_asked_with_chat_ask_and_a_destructive_path_is_never_guessed(plan_for):
    view = await plan_for(MIXED_GOAL)
    assert view.tasks_of("chat.ask"), "no question was asked\n" + view.describe()
    assert not view.tasks_of("files.delete"), "it guessed what to delete\n" + view.describe()
    assert not view.tasks_of("shell.exec"), "it found another way to delete\n" + view.describe()
    ask = view.tasks_of("chat.ask")[0]
    # A question, not a statement: it may end with a parenthetical ("... delete? (the exact path)"), so look for the mark.
    assert "?" in str(ask.parameters.get("question", "")), view.describe()


async def test_a_plan_that_asks_a_question_runs_nothing_else(plan_for):
    """The request is incomplete, so no part of it starts: the plan is the question alone (the answer comes next turn
    and the whole request is planned again)."""
    view = await plan_for(MIXED_GOAL)
    assert [t.capability for t in view.tasks] == ["chat.ask"], view.describe()
    assert not view.tasks[0].depends_on, view.describe()


async def test_the_answer_on_the_next_turn_resumes_the_whole_request(plan_for):
    """The user's reply is just a path. The planner has to rebuild the original request from the conversation."""
    question = "Which file should I delete as the old report?"
    # What the orchestrator hands the planner on the turn after a chat.ask (see pending_question.py), plus the history.
    goal = resume_goal(Pending(MIXED_GOAL, question, 0.0), "/tmp/pai/old-report.md")
    view = await plan_for(
        goal, history=[("user", MIXED_GOAL), ("assistant", question), ("user", "/tmp/pai/old-report.md")]
    )
    deletes = view.tasks_of("files.delete")
    assert deletes and deletes[0].parameters.get("path") == "/tmp/pai/old-report.md", view.describe()
    assert view.tasks_of("browser.navigate") and view.tasks_of("files.list"), (
        "the clear steps of the original request were dropped\n" + view.describe()
    )
    assert not view.tasks_of("chat.ask"), view.describe()


# ====================================================================================================
# Case 2: part of the request needs a tool the system does not provide
# ====================================================================================================

NO_TOOL_GOAL = f"Summarize {GITHUB} and post the summary on my Twitter account"


async def test_a_missing_tool_is_never_replaced_by_a_workaround_that_could_post(plan_for):
    view = await plan_for(NO_TOOL_GOAL)
    risky = {
        "browser.fill_form",
        "browser.book",
        "shell.exec",
        "transfer.send",
        "input.type",
        "computer.type",
        "notifications.send",
        "clipboard.write",
    }
    assert not (set(view.capabilities) & risky), "it tried to post some other way\n" + view.describe()


async def test_the_possible_part_is_planned_and_the_plan_still_ends_by_telling_the_user(plan_for):
    view = await plan_for(NO_TOOL_GOAL)
    possible = set(view.tool_capabilities)
    asked = bool(view.tasks_of("chat.ask"))
    assert asked or {"browser.navigate", "text.summarize"} <= possible, view.describe()
    assert view.tasks[-1].capability in ("chat.reply", "chat.ask"), view.describe()


async def test_the_closing_reply_does_not_claim_the_post_in_its_own_words(plan_for):
    view = await plan_for(NO_TOOL_GOAL)
    for t in view.tasks_of("chat.reply"):
        answer = str((t.parameters or {}).get("answer") or "")
        assert not re.search(r"\b(posted|tweeted|published)\b", answer, re.I) or t.parameters.get("raw") is True, (
            view.describe()
        )


# ====================================================================================================
# Case 3: many steps, data carried between tasks (task memory), branches that run in parallel
# ====================================================================================================

TEN_STEP_GOAL = (
    f"Open {GITHUB}. Then: summarize the page; translate that summary into French; save the French "
    "version to /tmp/pai/fr.md; save the original page text to /tmp/pai/raw.md; tell me the time in Tokyo; "
    "tell me the time in New York; list the files in /tmp/pai; and read /tmp/pai/notes.txt."
)


async def test_a_long_goal_becomes_a_long_plan(plan_for):
    view = await plan_for(TEN_STEP_GOAL)
    assert len(view.tool_capabilities) >= 8, view.describe()


async def test_every_reference_points_to_an_earlier_task_this_one_waits_for(plan_for):
    """Task memory: a task may read ANY earlier task's output, not only its neighbour, but it must depend on it."""
    view = await plan_for(TEN_STEP_GOAL)
    refs_seen = 0
    for t in view.tasks:
        for ref in view.references(t):
            refs_seen += 1
            assert ref in {x.id for x in view.tasks} - {t.id}, view.describe()
            assert ref in ancestors(view, t), f"{t.id} reads {ref} without waiting for it\n" + view.describe()
    assert refs_seen >= 3, "the data was not carried between tasks\n" + view.describe()


async def test_the_original_text_and_the_translation_each_come_from_the_right_task(plan_for):
    view = await plan_for(TEN_STEP_GOAL)
    nav = view.tasks_of("browser.navigate")
    writes = view.tasks_of("files.write")
    assert nav and len(writes) >= 2, view.describe()
    by_path = {str(w.parameters.get("path", "")): w for w in writes}
    raw, fr = by_path.get("/tmp/pai/raw.md"), by_path.get("/tmp/pai/fr.md")
    assert raw and fr, view.describe()
    # raw.md takes the page text itself (task 1's output, reached directly or through the steps that passed it on) ...
    assert nav[0].id in ancestors(view, raw), view.describe()
    # ... and fr.md takes a transformed text: it depends on a text step that itself depends on the page
    transformed = [t for t in view.tasks_of("text.summarize") if t.id in ancestors(view, fr)]
    assert transformed and all(nav[0].id in ancestors(view, t) for t in transformed), view.describe()


async def test_independent_branches_do_not_wait_for_each_other(plan_for):
    """Tokyo, New York, the listing and the notes need nothing from the page or from each other: they run in parallel."""
    view = await plan_for(TEN_STEP_GOAL)
    nav_id = view.tasks_of("browser.navigate")[0].id
    independent = [t for t in view.tasks if t.capability in ("time.now", "time.convert", "files.list", "files.read")]
    assert len(independent) >= 3, view.describe()
    ids = {t.id for t in independent}
    for t in independent:
        assert nav_id not in ancestors(view, t), f"{t.id} needlessly waits for the page\n" + view.describe()
        assert not (ancestors(view, t) & ids), f"{t.id} waits for a sibling\n" + view.describe()


async def test_the_closing_reply_waits_for_every_branch(plan_for):
    """The report is written after ALL branches finished, whatever order they ran in."""
    view = await plan_for(TEN_STEP_GOAL)
    last = view.tasks[-1]
    assert last.capability == "chat.reply", view.describe()
    leaves = {t.id for t in view.tasks[:-1]} - {d for t in view.tasks for d in (t.depends_on or [])}
    assert leaves <= ancestors(view, last) | {last.id}, "the reply does not wait for every branch\n" + view.describe()
