"""A device that answers after the backend gave up: the real outcome is recorded (no rollback, no re-run)."""

import asyncio

import pytest

from pai.devices.models import DeviceFrame
from pai.executors.device import DeviceExecutor
from pai.tasks.manager import TaskManager
from pai.tasks.models import Task, TaskResult, TaskStatus, TaskType
from pai.tasks.store import TaskStore


class _DM:
    def __init__(self):
        self.sent = []

    def note_activity(self, *_a):
        pass

    async def send(self, device_id, payload, **_k):
        self.sent.append(payload)


def _task(**kw):
    return Task(name="t", type=TaskType.ONE_SHOT, capability="notification.send", device_id="d1", timeout=0.05, **kw)


@pytest.mark.asyncio
async def test_timed_out_request_is_remembered_and_a_late_frame_reaches_the_handler():
    ex = DeviceExecutor(device_manager=_DM())
    await ex.start()
    got = []

    async def handler(task_id, result):
        got.append((task_id, result))

    ex.late_result_handler = handler
    task = _task()
    res = await ex.execute_task(task)
    assert res.success is False
    ((request_id, (task_id, dev)),) = ex._abandoned.items()
    assert (task_id, dev) == (task.id, "d1")
    frame = DeviceFrame(type="result", request_id=request_id, result={"ok": True, "data": 1})
    assert ex.deliver_result(request_id, frame, device_id="d1") is True
    await asyncio.sleep(0.01)
    assert got and got[0][0] == task.id and got[0][1].success is True
    assert ex.deliver_result(request_id, frame, device_id="d1") is False  # only once


@pytest.mark.asyncio
async def test_late_frame_from_another_device_is_ignored():
    ex = DeviceExecutor(device_manager=_DM())
    await ex.start()
    ex.late_result_handler = lambda *a: asyncio.sleep(0)
    await ex.execute_task(_task())
    request_id = next(iter(ex._abandoned))
    frame = DeviceFrame(type="result", request_id=request_id, result={"ok": True})
    assert ex.deliver_result(request_id, frame, device_id="intruder") is False
    assert request_id in ex._abandoned


def _manager(store):
    m = TaskManager.__new__(TaskManager)
    m.store = store
    m.attempt_repo = None
    m._publish = lambda *a, **k: _noop()
    return m


async def _noop():
    return None


@pytest.mark.asyncio
async def test_failed_may_have_run_task_becomes_completed_by_a_late_success():
    store = TaskStore()
    task = _task()
    task.status = TaskStatus.FAILED
    task.metadata["may_have_run"] = True
    await store.create(task)
    m = _manager(store)
    out = await m.accept_late_result(task.id, TaskResult(task_id=task.id, success=True, output={"x": 1}))
    assert out.status == TaskStatus.COMPLETED
    assert out.metadata["reconciled_late_result"] is True and "may_have_run" not in out.metadata
    assert out.result.output == {"x": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,flag",
    [
        (TaskStatus.CANCELLED, True),
        (TaskStatus.RETRYING, True),
        (TaskStatus.COMPLETED, True),
        (TaskStatus.FAILED, False),
    ],
)
async def test_late_success_never_overrides_other_states(status, flag):
    store = TaskStore()
    task = _task()
    task.status = status
    if flag:
        task.metadata["may_have_run"] = True
    await store.create(task)
    out = await _manager(store).accept_late_result(task.id, TaskResult(task_id=task.id, success=True))
    assert out.status == status


@pytest.mark.asyncio
async def test_late_failure_leaves_the_task_failed():
    store = TaskStore()
    task = _task()
    task.status = TaskStatus.FAILED
    task.metadata["may_have_run"] = True
    await store.create(task)
    out = await _manager(store).accept_late_result(task.id, TaskResult(task_id=task.id, success=False, error="no"))
    assert out.status == TaskStatus.FAILED


@pytest.mark.asyncio
async def test_every_result_frame_is_acknowledged_to_the_device_even_when_nobody_waits_for_it():
    from types import SimpleNamespace

    from pai.api.routes.devices import dispatch_device_frame

    ex = DeviceExecutor(device_manager=_DM())
    sent = []

    class WS:
        async def send_json(self, data):
            sent.append(data)

    ctx = SimpleNamespace(
        orchestrator=SimpleNamespace(
            device_manager=SimpleNamespace(),
            executor_manager=SimpleNamespace(get=lambda name: ex),
            task_manager=SimpleNamespace(accept_late_result=None),
        )
    )
    frame = DeviceFrame(type="result", request_id="req-unknown", result={"ok": True})
    await dispatch_device_frame(frame, device_id="d1", context=ctx, websocket=WS())
    assert sent == [{"type": "result_ack", "request_id": "req-unknown"}]
