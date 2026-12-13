import pytest

from pai.orchestration.late_result_notice import build_notice, dependents_not_run, notice_text
from pai.tasks.manager import TaskManager
from pai.tasks.models import Task, TaskResult, TaskStatus, TaskType
from pai.tasks.store import TaskStore

STEPS = [
    {"id": "t1", "name": "Copy report", "capability": "files.copy", "depends_on": []},
    {"id": "t2", "name": "Email it", "capability": "email.send", "depends_on": ["t1"]},
    {"id": "t3", "name": "Archive", "capability": "files.move", "depends_on": ["t2"]},
    {"id": "t4", "name": "Unrelated", "capability": "files.list", "depends_on": []},
    {"id": "t5", "name": "Reply", "capability": "chat.reply", "depends_on": ["t1", "t3"]},
]


def test_only_steps_that_depend_on_it_and_did_not_complete_are_listed_in_plan_order():
    got = dependents_not_run(STEPS, "t1", completed=["t4"])
    assert [s["id"] for s in got] == ["t2", "t3"]  # transitive; no unrelated step, no chat.reply
    assert [s["id"] for s in dependents_not_run(STEPS, "t1", completed=["t2"])] == ["t3"]
    assert dependents_not_run(STEPS, "t4", completed=[]) == []


def test_the_text_names_the_step_and_what_did_not_run_and_promises_no_restart():
    text = notice_text("Copy report", [STEPS[1], STEPS[2]])
    assert "Copy report" in text and "Email it" in text and "Archive" in text and "did not restart" in text
    assert "did not run" not in notice_text("Copy report", []) and "Copy report" in notice_text("Copy report", [])


class Repo:
    def __init__(self, rows):
        self.rows = rows

    async def list_for_goal(self, goal_id, *, user_id=None):
        return self.rows if goal_id == "req1" else []


def _task(key="req1:t1", session="s1"):
    return Task(
        name="Copy report",
        type=TaskType.ONE_SHOT,
        capability="files.copy",
        user_id="u",
        session_id=session,
        idempotency_key=key,
    )


@pytest.mark.asyncio
async def test_notice_finds_the_plan_stage_and_skipped_steps():
    rows = [{"id": "p1", "stage": 1, "tasks": STEPS, "outcome": {"completed": ["t4"], "failed": ["t1"]}}]
    sid, pid, msg = await build_notice(_task(), Repo(rows))
    assert (sid, pid) == ("s1", "p1") and "Email it" in msg and "Archive" in msg
    # a later stage is looked up by its own stage number
    rows2 = [
        {"id": "p1", "stage": 1, "tasks": STEPS, "outcome": {}},
        {"id": "p2", "stage": 2, "tasks": [{"id": "t1", "name": "x", "depends_on": []}], "outcome": {}},
    ]
    assert (await build_notice(_task("req1:s2:t1"), Repo(rows2)))[1] == "p2"


@pytest.mark.asyncio
async def test_notice_without_session_or_plan_is_safe():
    assert await build_notice(_task(session=None), Repo([])) is None
    _sid, pid, msg = await build_notice(_task(), None)
    assert pid is None and "Copy report" in msg and "depended" not in msg


@pytest.mark.asyncio
async def test_reconcile_calls_the_hook_and_a_failing_hook_does_not_undo_it():
    store = TaskStore()
    task = _task()
    task.status = TaskStatus.FAILED
    task.metadata["may_have_run"] = True
    await store.create(task)
    m = TaskManager.__new__(TaskManager)
    m.store, m.attempt_repo = store, None
    seen = []

    async def pub(*a, **k):
        return None

    async def hook(t):
        seen.append(t.id)
        raise RuntimeError("chat db down")

    m._publish, m.on_reconciled = pub, hook
    out = await m.accept_late_result(task.id, TaskResult(task_id=task.id, success=True))
    assert out.status == TaskStatus.COMPLETED and seen == [task.id]
