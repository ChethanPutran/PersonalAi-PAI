"""The device's live shell: it refuses until the owner's switch is on, runs a real shell on a real pty, and no shell
outlives the switch, the viewer or the connection."""

import asyncio
import base64
import os

import pytest

from pai_device.terminal import MAX_SESSIONS, TERMINAL_OFF, TerminalRunner

SID = "trm_0123456789abcdef"


class Kit:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.frames = []
        self.runner = TerminalRunner(self._send, allowed=lambda: self.allowed, shell="/bin/sh")

    async def _send(self, frame):
        self.frames.append(frame)

    def text(self):
        return b"".join(base64.b64decode(f["data"]) for f in self.frames if f["type"] == "terminal.output").decode(
            errors="replace"
        )

    async def until(self, cond, timeout=5.0):
        end = asyncio.get_running_loop().time() + timeout
        while not cond():
            assert asyncio.get_running_loop().time() < end, f"timed out; saw {self.text()!r} {self.frames[-3:]}"
            await asyncio.sleep(0.02)

    async def open(self, sid=SID):
        await self.runner.handle({"type": "terminal.open", "session_id": sid, "cols": 80, "rows": 24})


@pytest.fixture()
async def kit():
    k = Kit()
    yield k
    await k.runner.stop_all("test over")


async def test_refuses_until_the_owner_switch_is_on():
    k = Kit(allowed=False)
    await k.open()
    assert k.frames == [{"type": "terminal.exit", "session_id": SID, "code": None, "reason": TERMINAL_OFF}]
    assert k.runner.active() == 0


async def test_runs_a_command_and_streams_its_output(kit):
    await kit.open()
    assert kit.frames[0]["type"] == "terminal.ready"
    await kit.runner.handle({"type": "terminal.input", "session_id": SID, "data": "echo pai-$((40+2))\n"})
    await kit.until(lambda: "pai-42" in kit.text())


async def test_the_shell_exiting_is_reported_with_its_code(kit):
    await kit.open()
    await kit.runner.handle({"type": "terminal.input", "session_id": SID, "data": "exit 3\n"})
    await kit.until(lambda: any(f["type"] == "terminal.exit" for f in kit.frames))
    assert next(f for f in kit.frames if f["type"] == "terminal.exit")["code"] == 3
    assert kit.runner.active() == 0


async def test_resize_reaches_the_pty(kit):
    await kit.open()
    await kit.runner.handle({"type": "terminal.resize", "session_id": SID, "cols": 132, "rows": 43})
    await kit.runner.handle({"type": "terminal.input", "session_id": SID, "data": "stty size\n"})
    await kit.until(lambda: "43 132" in kit.text())


async def test_switching_off_kills_the_shell_and_the_next_keystroke_does_nothing(kit):
    await kit.open()
    pid = kit.runner._shells[SID].pid
    kit.allowed = False
    await kit.runner.handle({"type": "terminal.input", "session_id": SID, "data": "echo should-not-run\n"})
    assert kit.runner.active() == 0
    assert "should-not-run" not in kit.text()
    await asyncio.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_stop_all_leaves_no_process_behind(kit):
    await kit.open()
    pid = kit.runner._shells[SID].pid
    await kit.runner.stop_all("the connection to the backend ended")
    await asyncio.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_close_from_the_backend_stops_it_quietly(kit):
    await kit.open()
    await kit.runner.handle({"type": "terminal.close", "session_id": SID})
    assert kit.runner.active() == 0
    assert not any(f["type"] == "terminal.exit" for f in kit.frames)  # the backend already knows


async def test_limits_and_bad_frames(kit):
    for i in range(MAX_SESSIONS):
        await kit.open(f"trm_{i:016x}")
    await kit.open("trm_ffffffffffffffff")
    assert kit.frames[-1]["type"] == "terminal.exit" and "already has" in kit.frames[-1]["reason"]
    before = len(kit.frames)
    for bad in ("../x", "trm_xyz", None, 5):
        await kit.runner.handle({"type": "terminal.open", "session_id": bad})
    await kit.runner.handle(
        {"type": "terminal.input", "session_id": "trm_aaaaaaaaaaaaaaaa", "data": "x"}
    )  # unknown session
    assert len(kit.frames) == before


# ---- through the agent: the owner's switch is what the runner obeys
@pytest.fixture
def agent(tmp_path):
    from pai_device.agent.agent import DeviceAgent
    from pai_device.config import DeviceConfig

    cfg = DeviceConfig(
        backend_url="http://x",
        email="e",
        password="p",
        device_name="d",
        state_dir=tmp_path / "s",
        plugin_dir=tmp_path / "p",
    )
    a = DeviceAgent(cfg)
    a.device_id = "B"
    a.sent = []

    async def ws_send(frame):
        a.sent.append(frame)

    a.ws.send = ws_send
    a.terminal._shell = "/bin/sh"
    return a


async def test_the_agent_refuses_a_terminal_until_the_backend_reports_the_switch(agent):
    await agent._handle_ws_message({"type": "terminal.open", "session_id": SID, "cols": 80, "rows": 24})
    assert agent.sent[-1]["type"] == "terminal.exit" and agent.sent[-1]["reason"] == TERMINAL_OFF
    await agent._handle_ws_message({"type": "device.switches", "device_switches": {"allow_log_streaming": True}})
    assert agent.device_switches["allow_terminal"] is False  # another switch does not turn this one on


async def test_turning_the_switch_off_through_the_agent_kills_the_shell(agent):
    await agent._handle_ws_message({"type": "device.switches", "device_switches": {"allow_terminal": True}})
    await agent._handle_ws_message({"type": "terminal.open", "session_id": SID, "cols": 80, "rows": 24})
    assert agent.terminal.active() == 1
    await agent._handle_ws_message({"type": "device.switches", "device_switches": {"allow_terminal": False}})
    assert agent.terminal.active() == 0
    await agent._handle_ws_message({"type": "device.switches", "device_switches": {"allow_terminal": "yes"}})
    assert agent.device_switches["allow_terminal"] is False  # only a real true counts
