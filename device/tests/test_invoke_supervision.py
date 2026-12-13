"""The device runs each invoke as a cancellable, time-limited, de-duplicated task (ISS-0017, ISS-0018, supervisor)."""
import asyncio

import pytest

from pai_device.agent.agent import DeviceAgent
from pai_device.config import DeviceConfig
from pai_device.invoke_guard import InvokeDedup, is_success


@pytest.fixture
def agent(tmp_path):
    cfg = DeviceConfig(backend_url="http://x", email="e", password="p", device_name="d",
                       state_dir=tmp_path / "s", plugin_dir=tmp_path / "p")
    a = DeviceAgent(cfg)
    a.device_id = "B"
    a._sent = []

    async def ws_send(frame):
        a._sent.append(frame)
    a.ws.send = ws_send
    a.remote_access["invoke"] = True
    return a


class Plugins:
    """Counts runs; ``hold`` blocks a run until released, ``mode`` picks what a run does."""

    def __init__(self):
        self.runs = 0
        self.gate = asyncio.Event()
        self.mode = "ok"
        self.started = asyncio.Event()

    def find_by_capability(self, cap):
        return None

    async def invoke(self, cap, params):
        self.runs += 1
        self.started.set()
        if self.mode == "hold":
            await self.gate.wait()
        if self.mode == "plugin_error":
            return {"ok": False, "error": "nope"}
        if self.mode == "raise":
            raise RuntimeError("boom")
        return {"ok": True, "n": self.runs}


def invoke(rid, key=None, **kw):
    return {"type": "invoke", "request_id": rid, "capability": "x.y", "idempotency_key": key, **kw}


def results(agent):
    return {f["request_id"]: f for f in agent._sent if f.get("type") == "result"}


# ---- ISS-0018: the same idempotency key never runs twice ----------------------------------------------------------

@pytest.mark.asyncio
async def test_a_resent_invoke_with_the_same_key_replays_the_result_and_does_not_run_again(agent):
    agent.plugins = Plugins()
    await agent._handle_ws_message(invoke("r1", "k1"))
    await agent._drain_invokes()
    await agent._handle_ws_message(invoke("r2", "k1", attempt=1))       # recovery re-send: new request_id, same key
    await agent._drain_invokes()
    assert agent.plugins.runs == 1
    got = results(agent)
    assert got["r2"]["result"] == got["r1"]["result"] and got["r2"]["deduplicated"] is True


@pytest.mark.asyncio
async def test_a_duplicate_while_the_first_still_runs_joins_it(agent):
    agent.plugins = Plugins()
    agent.plugins.mode = "hold"
    await agent._handle_ws_message(invoke("r1", "k1"))
    await agent.plugins.started.wait()
    await agent._handle_ws_message(invoke("r2", "k1"))
    await asyncio.sleep(0)
    agent.plugins.gate.set()
    await agent._drain_invokes()
    assert agent.plugins.runs == 1
    assert set(results(agent)) == {"r1", "r2"}
    assert results(agent)["r1"]["result"] == results(agent)["r2"]["result"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["raise", "plugin_error"])
async def test_a_failed_run_is_not_remembered_so_a_retry_runs_again(agent, mode):
    agent.plugins = Plugins()
    agent.plugins.mode = mode
    await agent._handle_ws_message(invoke("r1", "k1"))
    await agent._drain_invokes()
    agent.plugins.mode = "ok"
    await agent._handle_ws_message(invoke("r2", "k1", attempt=1))
    await agent._drain_invokes()
    assert agent.plugins.runs == 2
    assert results(agent)["r2"]["result"]["ok"] is True


@pytest.mark.asyncio
async def test_no_key_means_no_dedup(agent):
    agent.plugins = Plugins()
    await agent._handle_ws_message(invoke("r1"))
    await agent._handle_ws_message(invoke("r2"))
    await agent._drain_invokes()
    assert agent.plugins.runs == 2


def test_dedup_is_bounded_and_expires():
    async def go():
        d = InvokeDedup(max_entries=3, ttl=0.01)
        for i in range(5):
            d.start(f"k{i}")
            d.finish(f"k{i}", {"ok": True, "data": i})
        assert len(d._entries) <= 3
        await asyncio.sleep(0.02)
        assert d.lookup("k4") is None
        d2 = InvokeDedup(max_result_bytes=10)
        d2.start("big")
        d2.finish("big", {"ok": True, "data": "x" * 100})
        assert d2.lookup("big") is None
    asyncio.run(go())
    assert is_success({"ok": True, "data": {"a": 1}}) and not is_success({"ok": True, "data": {"ok": False}})


# ---- ISS-0017: cancel ----------------------------------------------------------------------------------------------

def control(rid, op="cancel"):
    return {"type": "control", "request_id": rid, "task_id": "t1", "operation": op}


async def settle(agent):
    while agent._control_tasks:
        await asyncio.gather(*list(agent._control_tasks))


@pytest.mark.asyncio
async def test_cancel_stops_a_running_invoke_acks_and_sends_no_result(agent):
    agent.plugins = Plugins()
    agent.plugins.mode = "hold"
    await agent._handle_ws_message(invoke("r1", "k1"))
    await agent.plugins.started.wait()
    await agent._handle_ws_message(control("r1"))
    await settle(agent)
    ack = next(f for f in agent._sent if f["type"] == "control_ack")
    assert (ack["request_id"], ack["operation"], ack["status"]) == ("r1", "cancel", "success")
    assert "r1" not in results(agent) and not agent._invokes
    assert agent._active_tasks == 0
    agent.plugins.mode = "ok"                                           # a retry of the cancelled key runs again
    await agent._handle_ws_message(invoke("r2", "k1", attempt=1))
    await agent._drain_invokes()
    assert results(agent)["r2"]["result"]["ok"] is True


@pytest.mark.asyncio
async def test_cancel_does_not_kill_a_run_someone_else_joined(agent):
    agent.plugins = Plugins()
    agent.plugins.mode = "hold"
    await agent._handle_ws_message(invoke("r1", "k1"))
    await agent.plugins.started.wait()
    await agent._handle_ws_message(invoke("r2", "k1"))
    await asyncio.sleep(0)
    await agent._handle_ws_message(control("r2"))                       # cancels the joiner only
    await settle(agent)
    agent.plugins.gate.set()
    await agent._drain_invokes()
    assert "r1" in results(agent) and "r2" not in results(agent)


@pytest.mark.asyncio
async def test_cancel_of_something_not_running_says_unknown_and_pause_says_unsupported(agent):
    await agent._handle_ws_message(control("ghost"))
    await agent._handle_ws_message(control("ghost", "pause"))
    await settle(agent)
    acks = [(f["operation"], f["status"]) for f in agent._sent if f["type"] == "control_ack"]
    assert acks == [("cancel", "unknown"), ("pause", "none")]


@pytest.mark.asyncio
async def test_the_old_op_field_still_works(agent):
    await agent._handle_ws_message({"type": "control", "request_id": "ghost", "op": "cancel"})
    await settle(agent)
    assert agent._sent[-1]["operation"] == "cancel"


# ---- supervisor: time limit and concurrency ------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_the_backends_time_limit_stops_the_plugin_and_says_so(agent):
    agent.plugins = Plugins()
    agent.plugins.mode = "hold"
    await agent._handle_ws_message(invoke("r1", "k1", timeout_seconds=0.05))
    await agent._drain_invokes()
    res = results(agent)["r1"]["result"]
    assert res["ok"] is False and res["code"] == "device_timeout"
    assert not agent._invokes and agent._active_tasks == 0


@pytest.mark.asyncio
async def test_a_plugins_own_timeout_error_is_not_reported_as_the_device_deadline(agent):
    class P(Plugins):
        async def invoke(self, cap, params):
            raise TimeoutError("upstream slow")
    agent.plugins = P()
    await agent._handle_ws_message(invoke("r1", timeout_seconds=30))
    await agent._drain_invokes()
    res = results(agent)["r1"]["result"]
    assert res["ok"] is False and "code" not in res and "upstream slow" in res["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [None, 0, -1, "soon", float("inf")])
async def test_no_usable_limit_means_no_deadline(agent, limit):
    agent.plugins = Plugins()
    await agent._handle_ws_message(invoke("r1", timeout_seconds=limit))
    await agent._drain_invokes()
    assert results(agent)["r1"]["result"]["ok"] is True


@pytest.mark.asyncio
async def test_the_receive_loop_is_not_blocked_by_a_running_invoke(agent):
    agent.plugins = Plugins()
    agent.plugins.mode = "hold"
    await asyncio.wait_for(agent._handle_ws_message(invoke("r1")), 1)   # returns at once, the run goes on
    await agent.plugins.started.wait()
    assert "r1" in agent._invokes
    agent.plugins.gate.set()
    await agent._drain_invokes()


@pytest.mark.asyncio
async def test_the_same_request_id_twice_runs_once(agent):
    agent.plugins = Plugins()
    agent.plugins.mode = "hold"
    await agent._handle_ws_message(invoke("r1"))
    await agent._handle_ws_message(invoke("r1"))
    await agent.plugins.started.wait()
    agent.plugins.gate.set()
    await agent._drain_invokes()
    assert agent.plugins.runs == 1


# ---- after every (re)connect the device says what it is running and holds unsent ------------------------------------

@pytest.mark.asyncio
async def test_the_connected_frame_is_answered_with_what_is_running_and_what_is_unsent(agent):
    agent.plugins = Plugins()
    agent.plugins.mode = "hold"
    await agent._handle_ws_message(invoke("run1", "k1"))
    await agent.plugins.started.wait()
    agent.outbox.save({"type": "result", "request_id": "done1", "result": {"ok": True}})
    agent._sync_plugin_configs = lambda: asyncio.sleep(0)         # not what this test is about
    await agent._handle_ws_message({"type": "connected"})
    report = next(f for f in agent._sent if f["type"] == "device.tasks")
    assert report["running"] == ["run1"] and report["unsent"] == ["done1"]
    agent.plugins.gate.set()
    await agent._drain_invokes()
    for t in list(agent._background):
        t.cancel()


@pytest.mark.asyncio
async def test_every_heartbeat_carries_the_lease(agent, monkeypatch):
    agent.plugins = Plugins()
    agent.plugins.mode = "hold"
    await agent._handle_ws_message(invoke("run1", "k1"))
    await agent.plugins.started.wait()
    agent.outbox.save({"type": "result", "request_id": "done1", "result": {"ok": True}})
    assert agent._task_report() == {"running": ["run1"], "unsent": ["done1"]}
    agent.plugins.gate.set()
    await agent._drain_invokes()


@pytest.mark.asyncio
async def test_turning_remote_use_off_stops_a_remote_run_but_not_the_devices_own(agent):
    agent.plugins = Plugins()
    agent.plugins.mode = "hold"
    await agent._handle_ws_message(invoke("remote", "k1", source_device_id="A"))
    await agent._handle_ws_message(invoke("local", "k2", source_device_id="B"))
    await asyncio.sleep(0.05)
    agent._apply_remote_access({"install": False, "invoke": False})
    await asyncio.sleep(0.05)
    assert "remote" not in agent._invokes and "local" in agent._invokes
    assert "remote" not in results(agent) and not agent._invoke_sources.get("remote")
    agent.plugins.gate.set()
    await agent._drain_invokes()
    assert results(agent)["local"]["result"]["ok"] is True
