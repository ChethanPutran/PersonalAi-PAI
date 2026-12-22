"""A new message while an earlier goal of the same session is running: amend (planning) or wait (acting)."""

import asyncio

import pytest

from pai.orchestration.orchestrator import TaskOrchestrator
from pai.orchestration.session_runs import Phase, SessionRuns, merge_goals


def test_first_run_is_registered_untouched():
    reg = SessionRuns()
    run, goal = reg.enter("u", "s", "book a table")
    assert goal == "book a table" and run.behind is None and run.phase is Phase.PLANNING


def test_message_while_planning_supersedes_and_merges():
    reg = SessionRuns()
    first, _ = reg.enter("u", "s", "book a table")
    second, goal = reg.enter("u", "s", "for 4 people")
    assert first.superseded.is_set() and not second.superseded.is_set()
    assert goal == merge_goals("book a table", "for 4 people") and "for 4 people" in goal and "book a table" in goal
    _third, goal3 = reg.enter("u", "s", "at 8pm")
    assert second.superseded.is_set() and "book a table" in goal3 and "at 8pm" in goal3


def test_message_while_acting_queues_behind_it_and_a_third_replaces_the_waiting_one():
    reg = SessionRuns()
    first, _ = reg.enter("u", "s", "a")
    first.phase = Phase.ACTING
    second, goal = reg.enter("u", "s", "b")
    assert second.behind is first and second.phase is Phase.WAITING and goal == "b" and not first.superseded.is_set()
    third, goal3 = reg.enter("u", "s", "c")
    assert second.superseded.is_set() and third.behind is first and "b" in goal3 and "c" in goal3


def test_sessions_and_users_are_independent_and_leave_clears():
    reg = SessionRuns()
    a, _ = reg.enter("u", "s1", "x")
    b, _ = reg.enter("u", "s2", "y")
    c, _ = reg.enter("v", "s1", "z")
    assert not a.superseded.is_set() and not b.superseded.is_set() and c.behind is None
    reg.leave(a)
    assert reg.active_count() == 2 and a.finished.is_set()
    d, g = reg.enter("u", "s1", "again")
    assert g == "again" and d.behind is None


def _orch(policy="amend", wait=5.0):
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o.session_runs = SessionRuns()
    o.busy_session_policy = policy
    o.busy_session_wait_seconds = wait
    return o


@pytest.mark.asyncio
async def test_planner_call_is_cancelled_when_superseded():
    o = _orch()
    run, _ = o.session_runs.enter("u", "s", "a")
    cancelled = asyncio.Event()

    async def slow_planner():
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    task = asyncio.ensure_future(o._until_superseded(run, slow_planner()))
    await asyncio.sleep(0.01)
    o.session_runs.enter("u", "s", "b")
    assert await asyncio.wait_for(task, 2) is None
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_planner_result_is_returned_when_nothing_replaces_it():
    o = _orch()
    run, _ = o.session_runs.enter("u", "s", "a")

    async def planner():
        return "plan"

    assert await o._until_superseded(run, planner()) == "plan"
    assert await o._until_superseded(None, planner()) == "plan"


@pytest.mark.asyncio
async def test_waiting_run_proceeds_when_the_acting_run_finishes_and_stops_when_replaced():
    o = _orch()
    first, _ = o.session_runs.enter("u", "s", "a")
    first.phase = Phase.ACTING
    second, _ = o.session_runs.enter("u", "s", "b")
    waiter = asyncio.ensure_future(o._wait_behind(second))
    await asyncio.sleep(0.01)
    assert not waiter.done()
    o.session_runs.leave(first)
    assert await asyncio.wait_for(waiter, 2) is True

    x, _ = o.session_runs.enter("u", "t", "a")
    x.phase = Phase.ACTING
    y, _ = o.session_runs.enter("u", "t", "b")
    waiter = asyncio.ensure_future(o._wait_behind(y))
    await asyncio.sleep(0.01)
    o.session_runs.enter("u", "t", "c")  # replaces the waiting one
    assert await asyncio.wait_for(waiter, 2) is False


@pytest.mark.asyncio
async def test_wait_is_bounded():
    o = _orch(wait=0.05)
    first, _ = o.session_runs.enter("u", "s", "a")
    first.phase = Phase.ACTING
    second, _ = o.session_runs.enter("u", "s", "b")
    assert await asyncio.wait_for(o._wait_behind(second), 2) is True  # goes ahead after the limit


class _Cmds:
    def is_command(self, text):
        return text.startswith("/")


def _wired(policy):
    o = _orch(policy)
    o.command_registry = _Cmds()
    o._emit = lambda *a, **k: None
    seen = []
    o.acting, o.release = asyncio.Event(), asyncio.Event()  # set when acting starts / lets acting finish
    o.release.set()

    async def fake_run(*, user_id, goal, session_id=None, request_id=None, **kw):
        from pai.orchestration.orchestrator import _RUN_HANDLE

        seen.append(goal)
        plan = await o._until_superseded(_RUN_HANDLE.get(None), asyncio.sleep(0.3, result="plan"))
        if plan is None:
            return o._superseded_result(request_id)
        if _RUN_HANDLE.get(None) is not None:
            _RUN_HANDLE.get().phase = Phase.ACTING
        o.acting.set()
        await o.release.wait()
        await asyncio.sleep(0.05)
        return {"status": "completed", "request_id": request_id}

    o._run = fake_run
    return o, seen


@pytest.mark.asyncio
async def test_run_amends_a_goal_that_is_still_being_planned():
    o, seen = _wired("amend")
    first = asyncio.ensure_future(o.run(user_id="u", goal="book a table", session_id="s", request_id="r1"))
    await asyncio.sleep(0.05)
    second = await o.run(user_id="u", goal="for 4 people", session_id="s", request_id="r2")
    assert (await first)["status"] == "superseded"
    assert second["status"] == "completed"
    assert "book a table" in seen[1] and "for 4 people" in seen[1]
    assert o.session_runs.active_count() == 0


@pytest.mark.asyncio
async def test_run_queues_a_message_behind_an_acting_goal():
    o, seen = _wired("amend")
    o.release.clear()  # ISS-0396: hold the act open on an event, not on a wall-clock window
    first = asyncio.ensure_future(o.run(user_id="u", goal="a", session_id="s", request_id="r1"))
    await asyncio.wait_for(o.acting.wait(), 10)  # planning done, acting
    second = asyncio.ensure_future(o.run(user_id="u", goal="b", session_id="s", request_id="r2"))
    await asyncio.sleep(0.05)
    assert not second.done() and seen == ["a"]  # held, not run concurrently
    o.release.set()
    assert (await first)["status"] == "completed"
    assert (await second)["status"] == "completed" and seen == ["a", "b"]


@pytest.mark.asyncio
async def test_policy_allow_changes_nothing_and_commands_bypass():
    o, seen = _wired("allow")
    a = asyncio.ensure_future(o.run(user_id="u", goal="a", session_id="s", request_id="r1"))
    await asyncio.sleep(0.05)
    b = await o.run(user_id="u", goal="b", session_id="s", request_id="r2")
    assert (await a)["status"] == "completed" and b["status"] == "completed" and seen == ["a", "b"]
    o, seen = _wired("amend")
    a = asyncio.ensure_future(o.run(user_id="u", goal="a", session_id="s", request_id="r1"))
    await asyncio.sleep(0.05)
    await o.run(user_id="u", goal="/usage", session_id="s", request_id="r2")
    assert (await a)["status"] == "completed"
