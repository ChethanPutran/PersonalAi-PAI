"""Cancelling a whole request: the orchestrator marks it, kills the run, and the plan ends as ``cancelled``."""

import collections
from types import SimpleNamespace

import pytest

from pai.orchestration.orchestrator import TaskOrchestrator
from pai.planning.dag_models import KillRunResult


class _Dag:
    def __init__(self, owner="u1", result=None):
        self.owner, self.killed = owner, []
        self.result = result or KillRunResult(request_id="r1", cancelled_running=1, cancelled_pending=2)

    def owner_of(self, request_id):
        return self.owner if request_id == "r1" else None

    async def kill_run(self, request_id):
        self.killed.append(request_id)
        return self.result


def _orch(dag):
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o.dag_scheduler = dag
    o._cancel_requested = collections.OrderedDict()
    return o


@pytest.mark.asyncio
async def test_cancel_kills_the_run_and_remembers_the_request():
    dag = _Dag()
    o = _orch(dag)
    res = await o.cancel_request("r1", user_id="u1")
    assert (res.cancelled_running, res.cancelled_pending) == (1, 2) and dag.killed == ["r1"]
    assert o.is_cancel_requested("r1") and not o.is_cancel_requested("r2")


@pytest.mark.asyncio
async def test_someone_elses_or_unknown_run_is_not_touched():
    dag = _Dag(owner="u2")
    o = _orch(dag)
    with pytest.raises(PermissionError):
        await o.cancel_request("r1", user_id="u1")
    assert await o.cancel_request("nope", user_id="u1") is None
    assert dag.killed == [] and not o.is_cancel_requested("r1")


@pytest.mark.asyncio
async def test_the_remembered_set_is_bounded():
    o = _orch(_Dag())
    for i in range(1100):
        o._cancel_requested[f"x{i}"] = None
    await o.cancel_request("r1", user_id="u1")
    assert len(o._cancel_requested) == 1000 and o.is_cancel_requested("r1")


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled,expected", [(True, "cancelled"), (False, "failed")])
async def test_the_plan_record_ends_as_cancelled_only_when_the_user_cancelled(cancelled, expected):
    o = _orch(_Dag())
    ended = []

    async def started(*a, **k):
        return None

    async def body(**k):
        return {"status": "failed", "results": [], "completed": [], "failed": ["a"]}

    async def ended_(plan, status, result):
        ended.append((status, result))

    o._record_plan_started, o._execute_plan_body, o._record_plan_ended = started, body, ended_
    if cancelled:
        o._cancel_requested["r1"] = None
    out = await o._execute_plan(plan=SimpleNamespace(id="p"), task_specs=[], context=SimpleNamespace(request_id="r1"))
    assert ended[0][0] == expected and bool(out.get("cancelled")) is cancelled
