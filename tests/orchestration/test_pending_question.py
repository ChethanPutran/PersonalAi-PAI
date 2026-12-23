"""chat.ask remembers the request, so the answer on the next turn resumes ALL of it."""

import time

from pai.orchestration.orchestrator import TaskOrchestrator
from pai.orchestration.pending_question import MAX_GOAL, Pending, PendingQuestions, resume_goal
from pai.planning.models import TaskSpec
from pai.planning.planner import Planner


def test_the_question_is_remembered_per_user_and_session_and_taken_once():
    q = PendingQuestions()
    q.remember("u1", "s1", "delete the old report and list /tmp", "Which file? Options: a, b.")
    assert q.take("u2", "s1") is None and q.take("u1", "s2") is None  # someone else's / another session
    got = q.take("u1", "s1")
    assert got.goal == "delete the old report and list /tmp" and got.question.startswith("Which file?")
    assert q.take("u1", "s1") is None  # consumed: the next message is not an answer


def test_an_old_question_expires_and_the_store_is_bounded():
    q = PendingQuestions(ttl_seconds=0.01, max_entries=2)
    q.remember("u", "s", "goal", "question?")
    time.sleep(0.03)
    assert q.take("u", "s") is None
    q = PendingQuestions(max_entries=2)
    for i in range(3):
        q.remember("u", f"s{i}", f"goal {i}", "q?")
    assert q.take("u", "s0") is None and q.take("u", "s2") is not None


def test_nothing_is_remembered_without_a_user_session_or_goal():
    q = PendingQuestions()
    q.remember("", "s", "g", "q"), q.remember("u", None, "g", "q"), q.remember("u", "s", "  ", "q")
    assert not q._items


def test_the_resume_goal_carries_the_whole_original_request_the_question_and_the_answer():
    text = resume_goal(
        Pending("open github and delete the old report", "Which file should I delete?", 0.0), "/tmp/pai/old-report.md"
    )
    assert text.startswith("open github and delete the old report")
    assert '"Which file should I delete?"' in text and '"/tmp/pai/old-report.md"' in text
    assert "COMPLETE original request" in text and "treat it as a new request" in text


def test_a_huge_original_goal_or_answer_is_clipped():
    q = PendingQuestions()
    q.remember("u", "s", "x" * 10_000, "q?")
    assert len(q.take("u", "s").goal) == MAX_GOAL
    assert len(resume_goal(Pending("g", "q", 0.0), "y" * 5000)) < 1800


def test_an_orchestrator_built_without_init_still_has_a_store():
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    assert o._pending() is o._pending()


def test_a_plan_with_a_question_and_steps_keeps_only_the_question():
    tasks = [
        TaskSpec(id="a", capability="files.list"),
        TaskSpec(id="q", capability="chat.ask", parameters={"question": "which?"}, depends_on=["a"]),
        TaskSpec(id="r", capability="chat.reply", depends_on=["a"]),
    ]
    Planner._collapse_to_question(tasks)
    assert [(t.id, t.capability, t.depends_on) for t in tasks] == [("q", "chat.ask", [])]
    plain = [TaskSpec(id="a", capability="files.list"), TaskSpec(id="b", capability="chat.reply")]
    Planner._collapse_to_question(plain)
    assert [t.id for t in plain] == ["a", "b"]


# ---------------------------------------------------------------- a run that failed, then a short correction


def test_a_short_message_after_a_failed_run_continues_that_request():
    q = PendingQuestions()
    q.remember_failure(
        "u",
        "s",
        "summarize the profile and save it in catanzaro",
        "browser.navigate completed; text.summarize completed; files.write failed (denied)",
    )
    got = q.take("u", "s")
    text = resume_goal(got, "folder name is received")
    assert text.startswith("summarize the profile and save it in catanzaro")
    assert "files.write failed (denied)" in text and "folder name is received" in text and "COMPLETE original" in text
    assert q.take("u", "s") is None  # consumed


def test_a_long_message_after_a_failed_run_is_a_new_request():
    q = PendingQuestions()
    q.remember_failure("u", "s", "old goal", "files.write failed")
    long = " ".join(["word"] * 40)
    assert resume_goal(q.take("u", "s"), long) == long


def test_a_question_and_a_failure_replace_each_other_and_need_a_session():
    q = PendingQuestions()
    q.remember("u", "s", "goal", "which?")
    q.remember_failure("u", "s", "goal", "files.write failed")
    assert q.take("u", "s").failed == "files.write failed"
    q.remember_failure(None, "s", "goal", "x")
    q.remember_failure("u", None, "goal", "x")
    assert q.take("u", "s") is None


def _orch():
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    return o


def test_a_failed_run_is_remembered_with_capability_and_status_only():
    o = _orch()
    result = {
        "failed": ["t3"],
        "results": [
            {"capability": "browser.navigate", "status": "completed", "output": {"text": "SECRET PAGE"}},
            {"capability": "files.write", "status": "failed", "error_kind": "denied", "error": "boom"},
            {"capability": "chat.reply", "status": "completed", "reply": "it failed"},
        ],
    }
    o._pending().remember_failed_run(result, "u", "s", "save the page")
    got = o._pending().take("u", "s")
    assert got.failed == "browser.navigate completed; files.write failed (denied)" and "SECRET" not in got.failed


def test_nothing_is_remembered_for_a_clean_run_a_question_or_a_broken_result():
    o = _orch()
    o._pending().remember_failed_run(
        {"failed": [], "results": [{"capability": "files.write", "status": "completed"}]}, "u", "s", "g"
    )
    o._pending().remember_failed_run(
        {"failed": ["a"], "results": [{"capability": "chat.ask", "awaiting_user": True}]}, "u", "s", "g"
    )
    o._pending().remember_failed_run({"failed": ["a"], "results": None}, "u", "s", "g")
    o._pending().remember_failed_run(None, "u", "s", "g")  # bookkeeping never raises
    assert o._pending().take("u", "s") is None
