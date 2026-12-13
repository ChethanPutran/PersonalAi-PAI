"""The invoke frame tells the device the time limit, so it can stop the plugin instead of leaving it running unseen."""

import pytest

from pai.executors.device import DeviceExecutor
from pai.tasks.models import Task, TaskType


class _DM:
    def __init__(self):
        self.sent = []

    def note_activity(self, *_a):
        pass

    async def send(self, device_id, payload, **_k):
        self.sent.append(payload)


async def _sent_frame(task_type, **kw):
    dm = _DM()
    ex = DeviceExecutor(device_manager=dm)
    await ex.start()
    task = Task(name="t", type=task_type, capability="notification.send", device_id="d1", **kw)
    await ex.execute_task(task)
    return dm.sent[0]


@pytest.mark.asyncio
async def test_a_one_shot_call_carries_its_time_limit():
    frame = await _sent_frame(TaskType.ONE_SHOT, timeout=0.05)
    assert frame.timeout_seconds == 0.05
    assert frame.model_dump(mode="json")["timeout_seconds"] == 0.05


@pytest.mark.asyncio
async def test_a_long_running_call_has_no_limit():
    import asyncio

    dm = _DM()
    ex = DeviceExecutor(device_manager=dm)
    await ex.start()
    task = Task(name="t", type=TaskType.LONG_RUNNING, capability="x.y", device_id="d1")
    run = asyncio.create_task(ex.execute_task(task))
    await asyncio.sleep(0.05)
    run.cancel()
    assert dm.sent[0].timeout_seconds is None
