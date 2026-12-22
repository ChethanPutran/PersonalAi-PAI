"""Remote install operations: forward-only status, push to the owner's devices, failure text, watchdog."""

import asyncio
from types import SimpleNamespace

import pytest

from pai.plugins.operations import PluginOperations, describe_failure
from pai.session.manager import SessionManager


class FakeDevices:
    def __init__(self, user_devices, connected):
        self._devs = [SimpleNamespace(id=d) for d in user_devices]
        self.connected = set(connected)
        self.sent = []

    async def list_devices(self, user_id):
        return self._devs if user_id == "u1" else []

    async def is_connected(self, device_id):
        return device_id in self.connected

    async def send(self, device_id, frame):
        self.sent.append((device_id, frame))


@pytest.fixture
def make(session_factory):
    made = []

    def _make(devices):
        ops = PluginOperations(sessions=SessionManager(session_factory), device_manager=devices)
        ops.TICK_SECONDS = 0.02
        made.append(ops)
        return ops

    yield _make


@pytest.mark.asyncio
async def test_progress_moves_forward_is_pushed_to_every_connected_device_and_finishes_once(make):
    devices = FakeDevices(["A", "B"], connected=["A", "B"])
    ops = make(devices)
    op = await ops.create(
        user_id="u1", device_id="B", plugin_id="camera", version="1.0.0", kind="install", requested_by_device="A"
    )
    assert op["status"] == "requested" and not op["terminal"]
    assert {d for d, _ in devices.sent} == {"A", "B"}  # owner's devices are told, no polling
    assert devices.sent[0][1]["type"] == "plugin.operation"

    for status in ("delivered", "downloading", "verifying", "installing"):
        assert (await ops.progress(op["id"], device_id="B", status=status))["status"] == status
    assert await ops.progress(op["id"], device_id="B", status="delivered") is None  # never backwards

    done = await ops.progress(op["id"], device_id="B", status="succeeded", version="1.0.0")
    assert done["terminal"] and done["status"] == "succeeded" and done["error"] is None
    assert await ops.progress(op["id"], device_id="B", status="failed", error="boom") is None  # final
    await ops.stop()


@pytest.mark.asyncio
async def test_only_the_target_device_can_report_and_only_the_owner_can_read(make):
    ops = make(FakeDevices(["B"], connected=["B"]))
    op = await ops.create(user_id="u1", device_id="B", plugin_id="camera", version="1", kind="install")
    assert await ops.progress(op["id"], device_id="OTHER", status="succeeded") is None
    assert (await ops.get(op["id"], user_id="u1"))["status"] == "requested"
    assert await ops.get(op["id"], user_id="someone-else") is None
    assert await ops.list(user_id="someone-else") == []
    await ops.stop()


@pytest.mark.asyncio
async def test_failure_shows_plain_words_a_code_and_a_hint_never_the_raw_text(make):
    ops = make(FakeDevices(["B"], connected=["B"]))
    op = await ops.create(user_id="u1", device_id="B", plugin_id="camera", version="1", kind="install")
    failed = await ops.progress(
        op["id"], device_id="B", status="failed", error="SHA256 mismatch: expected sha256:aa, got bb"
    )
    err = failed["error"]
    assert err["code"] == "sha_mismatch" and "checksum" in err["message"] and err["hint"]
    assert "expected" not in str(failed)  # raw device text stays server-side
    await ops.stop()


@pytest.mark.asyncio
async def test_newer_request_supersedes_an_open_one_for_the_same_target(make):
    ops = make(FakeDevices(["B"], connected=["B"]))
    first = await ops.create(user_id="u1", device_id="B", plugin_id="camera", version="1", kind="install")
    await ops.create(user_id="u1", device_id="B", plugin_id="camera", version="2", kind="install")
    old = await ops.get(first["id"], user_id="u1")
    assert old["status"] == "failed" and old["error"]["code"] == "superseded"
    await ops.stop()


@pytest.mark.asyncio
async def test_superseding_an_operation_pushes_its_end_to_the_owners_devices(make):
    devices = FakeDevices(["B"], connected=["B"])
    ops = make(devices)
    first = await ops.create(user_id="u1", device_id="B", plugin_id="camera", version="1", kind="install")
    devices.sent.clear()
    await ops.create(user_id="u1", device_id="B", plugin_id="camera", version="2", kind="install")
    pushed = [frame["operation"] for _, frame in devices.sent]
    ended = [op for op in pushed if op["id"] == first["id"]]
    assert ended and ended[0]["terminal"] and ended[0]["error"]["code"] == "superseded"
    await ops.stop()


@pytest.mark.asyncio
async def test_watchdog_fails_an_operation_whose_device_went_offline(make):
    devices = FakeDevices(["B"], connected=[])  # never connected
    ops = make(devices)
    ops.OFFLINE_GRACE_SECONDS = 0.05
    op = await ops.create(user_id="u1", device_id="B", plugin_id="camera", version="1", kind="install")
    for _ in range(100):
        cur = await ops.get(op["id"], user_id="u1")
        if cur["terminal"]:
            break
        await asyncio.sleep(0.02)
    assert cur["status"] == "failed" and cur["error"]["code"] == "device_offline"
    await ops.stop()


@pytest.mark.asyncio
async def test_watchdog_fails_a_silent_device_and_leaves_no_task_behind(make):
    devices = FakeDevices(["B"], connected=["B"])
    ops = make(devices)
    ops.STALL_SECONDS = 0.1
    op = await ops.create(user_id="u1", device_id="B", plugin_id="camera", version="1", kind="install")
    for _ in range(150):
        cur = await ops.get(op["id"], user_id="u1")
        if cur["terminal"]:
            break
        await asyncio.sleep(0.02)
    assert cur["error"]["code"] == "device_unresponsive"
    await asyncio.sleep(0.05)
    assert not ops._watchers  # no leaked background task
    await ops.stop()


@pytest.mark.asyncio
async def test_operations_left_by_a_previous_run_are_closed_on_start(make):
    ops = make(FakeDevices(["B"], connected=["B"]))
    op = await ops.create(user_id="u1", device_id="B", plugin_id="camera", version="1", kind="install")
    await ops.stop()  # "the process died"
    fresh = make(FakeDevices(["B"], connected=["B"]))
    await fresh.start()
    cur = await fresh.get(op["id"], user_id="u1")
    assert cur["status"] == "failed" and cur["error"]["code"] == "server_restarted"


def test_describe_failure_has_a_generic_fallback():
    code, message, hint = describe_failure("something odd")
    assert code == "install_failed" and message and hint


async def _sender(log, name, fail=False):
    async def send():
        if fail:
            raise RuntimeError("device gone")
        log.append(name)

    return send


@pytest.mark.asyncio
async def test_a_second_install_on_the_same_device_is_queued_and_sent_when_the_first_finishes(make):
    ops = make(FakeDevices(["B"], connected=["B"]))
    sent = []
    first = await ops.create(user_id="u1", device_id="B", plugin_id="camera", version="1", kind="install")
    second = await ops.create(user_id="u1", device_id="B", plugin_id="files", version="1", kind="install")
    third = await ops.create(user_id="u1", device_id="B", plugin_id="shell", version="1", kind="install")
    assert (first["status"], second["status"], third["status"]) == ("requested", "queued", "queued")
    ops.hold(second["id"], await _sender(sent, "files"))
    ops.hold(third["id"], await _sender(sent, "shell"))
    assert sent == []  # nothing sent yet

    # a device cannot move a queued operation, and a queued one is not "the open operation" of its plugin
    assert await ops.progress(second["id"], device_id="B", status="downloading") is None
    assert await ops.active_for("B", "files") is None

    await ops.progress(first["id"], device_id="B", status="succeeded")
    assert sent == ["files"]  # the oldest queued one, in order
    assert (await ops.get(second["id"], user_id="u1"))["status"] == "delivered"
    assert (await ops.get(third["id"], user_id="u1"))["status"] == "queued"
    await ops.progress(second["id"], device_id="B", status="failed", error="boom")  # a failure also frees the device
    assert sent == ["files", "shell"] and (await ops.get(third["id"], user_id="u1"))["status"] == "delivered"
    await ops.stop()


@pytest.mark.asyncio
async def test_other_devices_are_not_held_up_and_a_dead_queued_send_moves_on(make):
    ops = make(FakeDevices(["A", "B"], connected=["A", "B"]))
    a = await ops.create(user_id="u1", device_id="A", plugin_id="camera", version="1", kind="install")
    b = await ops.create(user_id="u1", device_id="B", plugin_id="camera", version="1", kind="install")
    assert a["status"] == b["status"] == "requested"  # different devices: both run

    sent = []
    q1 = await ops.create(user_id="u1", device_id="A", plugin_id="files", version="1", kind="install")
    q2 = await ops.create(user_id="u1", device_id="A", plugin_id="shell", version="1", kind="install")
    ops.hold(q1["id"], await _sender(sent, "files", fail=True))
    ops.hold(q2["id"], await _sender(sent, "shell"))
    await ops.progress(a["id"], device_id="A", status="succeeded")
    first = await ops.get(q1["id"], user_id="u1")
    assert first["status"] == "failed" and first["error"]["code"] == "device_offline"
    assert sent == ["shell"] and (await ops.get(q2["id"], user_id="u1"))["status"] == "delivered"
    await ops.stop()


@pytest.mark.asyncio
async def test_a_queued_operation_does_not_time_out_while_it_waits(make):
    ops = make(FakeDevices(["B"], connected=["B"]))
    ops.STALL_SECONDS = 0.1
    first = await ops.create(user_id="u1", device_id="B", plugin_id="camera", version="1", kind="install")
    queued = await ops.create(user_id="u1", device_id="B", plugin_id="files", version="1", kind="install")
    ops.hold(queued["id"], await _sender([], "files"))
    ops._watchers[first["id"]].cancel()  # only the queued one is watched: the running one stays "running"
    await asyncio.sleep(0.4)  # four times the stall limit, silent the whole time
    assert (await ops.get(queued["id"], user_id="u1"))["status"] == "queued"
    await ops.stop()


@pytest.mark.asyncio
async def test_reloading_the_plugin_registry_does_not_fail_in_flight_installs(make):
    """ISS-0030: POST /plugins/system/reload used to run the whole initialize, closing every open install as server_restarted."""
    from pai.plugins.manager import PluginManager

    devices = FakeDevices(["A"], connected=["A"])
    ops = make(devices)
    op = await ops.create(user_id="u1", device_id="A", plugin_id="camera", version="1.0.0", kind="install")

    manager = object.__new__(PluginManager)

    class Registry:
        def __init__(self):
            self.calls = 0

        async def initialize(self):
            self.calls += 1

        def get_catalog(self):
            return [SimpleNamespace(id="a", version="1"), SimpleNamespace(id="b", version="1")]

        def get_manifest(self, *_a):
            return None

    manager.registry = Registry()
    manager.operations = ops
    assert await manager.reload_registry() == 2 and manager.registry.calls == 1
    still = await ops.get(op["id"], user_id="u1")
    assert still["status"] == "requested" and not still["terminal"]
    await ops.stop()
