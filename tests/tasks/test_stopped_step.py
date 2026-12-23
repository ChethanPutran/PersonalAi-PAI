"""A step the user stops is shown as cancelled in the plan, whatever the step was doing at that moment (ISS-0440)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_models import NodeStatus
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.tasks.manager import TaskManager
from pai.tasks.models import Task, TaskResult, TaskStatus, TaskType

SPEC = TaskSpec(id="slow", name="slow", input="x", type=TaskType.ONE_SHOT, capability="test.echo", retry_count=3)
#: more turns of the event loop than a step needs from being created to waiting for its call
MOST_TURNS = 200


def _like_a_database(manager: TaskManager, monkeypatch: pytest.MonkeyPatch, *, interrupted_is_an_error: bool) -> None:
    """Give the in-memory store the pauses of a real one, and a driver's way to answer an interrupted query."""
    for name in ("get", "save"):
        inner = getattr(manager.store, name)

        async def slow(value: Any, inner: Any = inner) -> Any:
            try:
                await asyncio.sleep(0)
                return await inner(value)
            except asyncio.CancelledError as err:
                if interrupted_is_an_error:
                    raise RuntimeError("connection is closed") from err
                raise

        monkeypatch.setattr(manager.store, name, slow)


async def _stop_after(
    turns: int, manager: TaskManager, context: ExecutionContext, bus: Any, *, by_plan: bool
) -> tuple[bool, list[str]]:
    """Stop the step this many turns after its task exists. Returns whether it was waiting for its call by then, and
    what is wrong with how it ended."""
    calling = asyncio.Event()

    async def call(*, task: Task, executor_id: str) -> TaskResult:
        calling.set()
        await asyncio.sleep(30)
        raise AssertionError("it was never stopped")

    manager.scheduler.schedule_task = call  # type: ignore[method-assign, union-attr, assignment]
    plan = DAGScheduler(event_bus=bus, task_manager=manager)
    context = replace(context, request_id=f"request-{turns}")
    run = asyncio.create_task(plan.execute([SPEC], context))
    key = context.task_key(SPEC.id)
    while not (mine := [t for t in await manager.list() if t.idempotency_key == key]):
        await asyncio.sleep(0)
    for _ in range(turns):
        await asyncio.sleep(0)
    was_calling = calling.is_set()
    if by_plan:
        await plan.cancel(context.request_id, SPEC.id)
    else:
        await manager.cancel(mine[0].id)
    await asyncio.wait_for(run, timeout=5)
    snapshot = await plan.snapshot(context.request_id)
    stored = await manager.get(mine[0].id)
    assert snapshot is not None and stored is not None
    wrong = [
        f"after {turns}: task {stored.status.value}, step {n.status.value} ({n.error})"
        for n in snapshot.nodes
        if (stored.status, n.status) != (TaskStatus.CANCELLED, NodeStatus.CANCELLED)
    ]
    return was_calling, wrong


@pytest.mark.parametrize("by_plan", [False, True], ids=["task stopped", "plan step stopped"])
@pytest.mark.parametrize("interrupted_is_an_error", [False, True], ids=["clean", "driver error"])
async def test_a_stopped_step_is_cancelled_at_every_point_of_its_start(
    task_manager: TaskManager,
    app_context: ExecutionContext,
    event_bus: Any,
    monkeypatch: pytest.MonkeyPatch,
    interrupted_is_an_error: bool,
    by_plan: bool,
) -> None:
    _like_a_database(task_manager, monkeypatch, interrupted_is_an_error=interrupted_is_an_error)
    wrong: list[str] = []
    for turns in range(MOST_TURNS):
        was_calling, found = await _stop_after(turns, task_manager, app_context, event_bus, by_plan=by_plan)
        wrong += found
        if was_calling:
            break
    else:
        raise AssertionError("the step never reached its call")
    assert wrong == []
