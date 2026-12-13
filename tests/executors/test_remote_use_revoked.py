"""The owner turns remote use off on a device while a task from elsewhere runs on it: that task is stopped (ISS-0266)."""

import asyncio
from types import SimpleNamespace

import pytest

from pai.devices.manager import DeviceManager
from pai.executors.device import DeviceExecutor
from pai.tasks.models import Task, TaskType


class _DM:
    def __init__(self):
        self.sent, self.hooks = [], []

    def note_activity(self, *_a):
        pass

    async def send(self, device_id, payload, **_k):
        self.sent.append(payload)

    def on_remote_invoke_revoked(self, hook):
        self.hooks.append(hook)


def _task(source=None, device="d1"):
    return Task(
        name="t",
        type=TaskType.LONG_RUNNING,
        capability="x.y",
        device_id=device,
        metadata={"source_device_id": source} if source else {},
    )


async def _run(ex, task):
    run = asyncio.create_task(ex.execute_task(task))
    for _ in range(50):
        await asyncio.sleep(0.01)
        if ex._pending:
            break
    return run


@pytest.mark.asyncio
async def test_a_task_from_elsewhere_fails_with_a_plain_reason_and_the_device_is_told_to_stop():
    dm = _DM()
    ex = DeviceExecutor(device_manager=dm)
    await ex.start()
    run = await _run(ex, _task(source="phone"))
    dm.hooks[0]("d1")
    res = await asyncio.wait_for(run, 2)
    assert res.success is False and "turned off" in res.error and res.retryable is False
    await asyncio.sleep(0.05)
    assert any(getattr(m, "operation", None) and m.operation.value == "cancel" for m in dm.sent)


@pytest.mark.asyncio
async def test_a_task_the_device_started_itself_and_other_devices_tasks_keep_running():
    dm = _DM()
    ex = DeviceExecutor(device_manager=dm)
    await ex.start()
    mine = await _run(ex, _task(source="d1"))
    dm.hooks[0]("d1")
    dm.hooks[0]("other-device")
    await asyncio.sleep(0.05)
    assert not mine.done()
    mine.cancel()


@pytest.mark.asyncio
async def test_turning_the_switch_off_runs_the_hooks_and_turning_it_on_does_not():
    called = []
    dm = DeviceManager.__new__(DeviceManager)
    dm._invoke_revoked_hooks = []
    dm.on_remote_invoke_revoked(called.append)
    record = SimpleNamespace(user_id="u", allow_remote_install=False, allow_remote_invoke=False)

    async def _with_session(_fn):
        return record

    async def _get(_id):
        return None

    async def _noop(*_a, **_k):
        return None

    async def _false(_id):
        return False

    dm._with_session, dm.registry = _with_session, SimpleNamespace(get=_get)
    dm._publish, dm._invalidate_router, dm.is_connected = _noop, lambda *_: None, _false
    await dm.set_remote_access("d1", invoke=False)
    await dm.set_remote_access("d1", invoke=True)
    assert called == ["d1"]
