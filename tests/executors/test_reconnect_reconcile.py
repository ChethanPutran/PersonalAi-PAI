"""A device that reconnects says what it still has; the backend stops waiting for what it lost (module 03/06)."""
import asyncio

import pytest

from pai.executors.device import DeviceExecutor
from pai.tasks.models import Task, TaskType


class _DM:
    def __init__(self): self.sent = []
    def note_activity(self, *_a): pass
    async def send(self, device_id, payload, **_k): self.sent.append(payload)


def _task(device="d1", **kw):
    return Task(name="t", type=TaskType.LONG_RUNNING, capability="x.y", device_id=device, **kw)


async def _start(ex, task):
    run = asyncio.create_task(ex.execute_task(task))
    for _ in range(50):
        await asyncio.sleep(0.01)
        if ex._pending:
            break
    return run


def _request_id(ex):
    (rid,) = ex._pending
    return rid


@pytest.mark.asyncio
async def test_a_request_the_device_no_longer_has_fails_at_once_not_at_its_timeout():
    ex = DeviceExecutor(device_manager=_DM())
    await ex.start()
    run = await _start(ex, _task())
    ex.note_connected("d1")                       # the device reconnected after the invoke went out
    assert ex.reconcile_device("d1", running=[], unsent=[]) == 1
    res = await asyncio.wait_for(run, 1)
    assert res.success is False and "does not know this request" in res.error


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["running", "unsent"])
async def test_a_request_the_device_lists_keeps_waiting(where):
    ex = DeviceExecutor(device_manager=_DM())
    await ex.start()
    run = await _start(ex, _task())
    rid = _request_id(ex)
    ex.note_connected("d1")
    lists = {"running": [], "unsent": []}
    lists[where] = [rid]
    assert ex.reconcile_device("d1", **lists) == 0
    assert not run.done()
    run.cancel()


@pytest.mark.asyncio
async def test_a_request_sent_after_the_connection_began_is_never_failed():
    """The device built its report before it saw this invoke: it must not look lost."""
    ex = DeviceExecutor(device_manager=_DM())
    await ex.start()
    ex.note_connected("d1")
    await asyncio.sleep(0.01)
    run = await _start(ex, _task())
    assert ex.reconcile_device("d1", running=[], unsent=[]) == 0
    assert not run.done()
    run.cancel()


@pytest.mark.asyncio
async def test_other_devices_and_unknown_connections_are_left_alone():
    ex = DeviceExecutor(device_manager=_DM())
    await ex.start()
    run = await _start(ex, _task("d2"))
    ex.note_connected("d1")
    assert ex.reconcile_device("d1", [], []) == 0           # the request is on d2
    assert ex.reconcile_device("d3", [], []) == 0           # a device whose connection we never noted
    assert not run.done()
    run.cancel()
