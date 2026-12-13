"""A plugin turned off, or a permission taken back, while its task runs: that task is stopped (ISS-0273)."""

import asyncio
from types import SimpleNamespace

import pytest

import pai.plugins.manager as pm_module
from pai.devices.manager import DeviceManager
from pai.executors.device import DeviceExecutor
from pai.plugins.manager import PluginManager
from pai.tasks.models import Task, TaskType


class _DM:
    def __init__(self):
        self.sent, self.plugin_hooks = [], []

    def note_activity(self, *_a):
        pass

    async def send(self, device_id, payload, **_k):
        self.sent.append(payload)

    def on_plugin_access_revoked(self, hook):
        self.plugin_hooks.append(hook)


def _task(plugin="camera", capability="camera.capture", device="d1", user="u1"):
    return Task(
        name="t", type=TaskType.LONG_RUNNING, capability=capability, plugin=plugin, device_id=device, user_id=user
    )


async def _start(ex, task):
    run = asyncio.create_task(ex.execute_task(task))
    for _ in range(100):
        await asyncio.sleep(0.01)
        if len(ex._pending) >= 1 and task.id in ex._in_flight:
            break
    return run


async def _executor():
    dm = _DM()
    ex = DeviceExecutor(device_manager=dm)
    await ex.start()
    return dm, ex


@pytest.mark.asyncio
async def test_disabling_the_plugin_for_the_user_stops_their_running_task_only():
    dm, ex = await _executor()
    mine, theirs, other_plugin = _task(), _task(user="u2"), _task(plugin="files", capability="files.read")
    runs = [await _start(ex, t) for t in (mine, theirs, other_plugin)]
    dm.plugin_hooks[0](user_id="u1", plugin_id="camera", device_id=None, capabilities=None)
    res = await asyncio.wait_for(runs[0], 2)
    assert res.success is False and "turned off" in res.error and res.retryable is False
    await asyncio.sleep(0.05)
    assert not runs[1].done() and not runs[2].done()  # someone else's, and another plugin's
    assert any(getattr(m, "operation", None) and m.operation.value == "cancel" for m in dm.sent)
    for r in runs[1:]:
        r.cancel()


@pytest.mark.asyncio
async def test_disabling_on_one_device_leaves_the_same_plugin_on_other_devices_running():
    dm, ex = await _executor()
    here, there = _task(device="d1"), _task(device="d2")
    runs = [await _start(ex, here), await _start(ex, there)]
    dm.plugin_hooks[0](user_id=None, plugin_id="camera", device_id="d1", capabilities=None)
    await asyncio.wait_for(runs[0], 2)
    await asyncio.sleep(0.05)
    assert not runs[1].done()
    runs[1].cancel()


@pytest.mark.asyncio
async def test_a_revoked_permission_stops_only_the_capabilities_that_need_it():
    dm, ex = await _executor()
    needs_it, does_not = _task(capability="camera.capture"), _task(capability="camera.status")
    runs = [await _start(ex, needs_it), await _start(ex, does_not)]
    dm.plugin_hooks[0](user_id=None, plugin_id="camera", device_id="d1", capabilities=["camera.capture"])
    await asyncio.wait_for(runs[0], 2)
    await asyncio.sleep(0.05)
    assert not runs[1].done()
    runs[1].cancel()


# ---- the plugin manager decides when to tell the executor ------------------------------------------------------


class _Repo:
    store = {}

    def __init__(self, session):
        pass

    async def get(self, device_id, plugin_id):
        return self.store.get((device_id, plugin_id))

    async def set_permissions(self, device_id, plugin_id, perms):
        self.store[(device_id, plugin_id)].permissions = dict(perms)
        return True


def _manager(monkeypatch, before):
    cap = SimpleNamespace(id="camera.capture", permissions=["camera"])
    other = SimpleNamespace(id="camera.status", permissions=[])
    manifest = SimpleNamespace(permissions=["camera"], capabilities=[cap, other])
    _Repo.store = {("d1", "camera"): SimpleNamespace(is_installed=True, version="1", permissions=before)}
    monkeypatch.setattr(pm_module, "DevicePluginRepository", _Repo)
    m = PluginManager.__new__(PluginManager)
    m.registry = SimpleNamespace(get_manifest=lambda pid, version=None: manifest)
    m._invalidate, m._emit = lambda *a, **k: None, lambda *a, **k: None

    async def with_session(fn):
        return await fn(None)

    m._with_session = with_session
    dm = DeviceManager.__new__(DeviceManager)
    dm._plugin_revoked_hooks, calls = [], []
    dm.on_plugin_access_revoked(lambda **kw: calls.append(kw))
    m._device_manager = dm
    return m, calls


@pytest.mark.asyncio
async def test_a_permission_going_from_granted_to_denied_notifies_with_the_capabilities_that_need_it(monkeypatch):
    m, calls = _manager(monkeypatch, {"camera": "granted"})
    await m.report_device_permissions(device_id="d1", plugins={"camera": {"camera": "denied"}})
    assert calls == [{"user_id": None, "plugin_id": "camera", "device_id": "d1", "capabilities": ["camera.capture"]}]


@pytest.mark.asyncio
async def test_a_report_that_grants_or_changes_nothing_notifies_nobody(monkeypatch):
    m, calls = _manager(monkeypatch, {"camera": "pending"})
    await m.report_device_permissions(device_id="d1", plugins={"camera": {"camera": "granted"}})
    m2, calls2 = _manager(monkeypatch, {"camera": "granted"})
    await m2.report_device_permissions(device_id="d1", plugins={"camera": {"camera": "granted"}})
    assert calls == [] and calls2 == []


@pytest.mark.asyncio
async def test_disable_and_device_disable_notify_and_enable_does_not(monkeypatch):
    m, calls = _manager(monkeypatch, {})
    m.require_plugin = lambda pid: None

    class _UP:
        def __init__(self, s):
            pass

        async def set_enabled(self, *a):
            pass

    class _DP:
        def __init__(self, s):
            pass

        async def set_device_enabled(self, *a):
            pass

    monkeypatch.setattr(pm_module, "UserPluginRepository", _UP)
    monkeypatch.setattr(pm_module, "DevicePluginRepository", _DP)

    async def publish(*a, **k):
        pass

    m._publish = publish
    await m.disable("u1", "camera")
    await m.set_device_enabled("d1", "camera", False)
    await m.set_device_enabled("d1", "camera", True)
    assert [(c["user_id"], c["device_id"]) for c in calls] == [("u1", None), (None, "d1")]
