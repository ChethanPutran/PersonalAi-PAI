"""The orchestrator keeps a record of every plan it runs (start, end, parent stage) and never fails a request over it."""

import asyncio
from types import SimpleNamespace

import pytest

from pai.orchestration.orchestrator import TaskOrchestrator
from pai.orchestration.plan_records import interrupt_running
from pai.planning.models import Plan, TaskSpec


class Repo:
    def __init__(self, fail=False):
        self.created, self.ended, self.swept, self.fail = [], [], 0, fail

    async def create(self, values):
        if self.fail:
            raise RuntimeError("db down")
        self.created.append(values)

    async def set_status(self, plan_id, status, outcome=None):
        if self.fail:
            raise RuntimeError("db down")
        self.ended.append((plan_id, status, outcome))
        return True

    async def interrupt_live(self):
        if self.fail:
            raise RuntimeError("db down")
        self.swept += 1
        return ["p1", "p2"]


CTX = SimpleNamespace(request_id="req-1", user_id="u1", session_id="s1", origin="user_direct")


def make(repo, body):
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o.plan_repo, o.staged_planning, o.staged_max_stages = repo, False, 2
    o._execute_plan_body = body
    return o


def plan(**meta):
    return Plan(
        goal="g",
        tasks=[TaskSpec(id="t1", name="t1", input="", type="one_shot", capability="files.read")],
        metadata=meta,
    )


def run(o, p, stage=1):
    return asyncio.run(o._execute_plan(plan=p, task_specs=p.tasks, context=CTX, stage=stage))


def test_a_plan_is_recorded_when_it_starts_and_closed_with_its_outcome():
    async def body(**kw):
        return {"status": "completed", "completed": ["t1"], "failed": []}

    repo, p = Repo(), plan()
    assert run(make(repo, body), p)["status"] == "completed"
    assert (
        repo.created[0]["id"] == p.id
        and repo.created[0]["goal_id"] == "req-1"
        and repo.created[0]["status"] == "executing"
    )
    assert repo.ended == [(p.id, "completed", {"completed": ["t1"], "failed": []})]


def test_a_failed_result_closes_the_plan_as_failed_and_a_later_stage_keeps_its_parent():
    async def body(**kw):
        return {"status": "failed", "completed": [], "failed": ["t1"]}

    repo, p = Repo(), plan(parent_plan_id="plan_first")
    run(make(repo, body), p, stage=2)
    assert repo.ended[0][1] == "failed"
    assert (
        repo.created[0]["stage"] == 2
        and repo.created[0]["kind"] == "stage"
        and repo.created[0]["parent_plan_id"] == "plan_first"
    )


def test_an_exception_closes_the_plan_as_failed_and_is_re_raised():
    async def body(**kw):
        raise ValueError("boom")

    repo, p = Repo(), plan()
    with pytest.raises(ValueError):
        run(make(repo, body), p)
    assert repo.ended == [(p.id, "failed", None)]


def test_a_cancelled_run_closes_the_plan_as_interrupted_and_stays_cancelled():
    async def body(**kw):
        raise asyncio.CancelledError()

    repo, p = Repo(), plan()
    with pytest.raises(asyncio.CancelledError):
        run(make(repo, body), p)
    assert repo.ended == [(p.id, "interrupted", None)]


def test_a_broken_database_never_fails_the_request():
    async def body(**kw):
        return {"status": "completed", "completed": ["t1"], "failed": []}

    assert run(make(Repo(fail=True), body), plan())["status"] == "completed"


def test_without_a_repository_nothing_is_recorded_and_nothing_breaks():
    async def body(**kw):
        return {"status": "completed", "completed": [], "failed": []}

    assert run(make(None, body), plan())["status"] == "completed"


def test_startup_marks_plans_that_were_running_as_interrupted_and_survives_a_broken_database():
    repo = Repo()
    asyncio.run(interrupt_running(repo))
    assert repo.swept == 1
    asyncio.run(interrupt_running(Repo(fail=True)))  # must not raise
    asyncio.run(interrupt_running(None))
