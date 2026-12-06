"""The real ``pai-device`` ChannelRunner talking to the real ChannelService (no sockets in between): create -> attach ->
file lines -> subscriber, rotation, reconnect and gaps, the device going away and back, Gate B, lease, redaction, snapshots."""
import asyncio
import os
import time

import pytest

pytest.importorskip("pai_device")
from pai_device.channels import ChannelRunner                                  # noqa: E402

from pai.channels.service import ChannelError, ChannelService                  # noqa: E402
from pai.config.models.channels import ChannelsConfig                          # noqa: E402
from tests.channels.kit import USER, Audit, Clock, Fleet                  # noqa: E402


class DeviceClock:
    """Real time plus an offset: batching still works, and a test can jump the lease forward."""
    def __init__(self):
        self.offset = 0.0

    def __call__(self):
        return time.monotonic() + self.offset

    def advance(self, s):
        self.offset += s


class World:
    """A fleet whose ``send`` hands frames to the device's runner, and a runner whose ``send`` hands frames to the service."""

    def __init__(self, tmp_path, **cfg):
        self.dir = tmp_path
        self.clock = Clock()
        self.dclock = DeviceClock()                                   # the device's own clock (a crashed backend means it stops hearing)
        self.fleet = Fleet()
        self.audit = Audit()
        self.state = {"values": {"allowedPaths": [str(tmp_path)], "deniedPaths": [], "readOnly": False, "redactPatterns": []},
                      "streaming": True}
        self.runner = ChannelRunner(
            send=self._to_service, files_values=lambda: self.state["values"], files_installed=lambda: True,
            streaming_allowed=lambda: self.state["streaming"], remote_invoke_allowed=lambda by: True,
            clock=self.dclock, poll_s=0.01)
        self.fleet_send = self.fleet.send
        self.fleet.send = self._to_device
        self.svc = ChannelService(devices=self.fleet, config=ChannelsConfig(**cfg), clock=self.clock, wall=self.clock.wall, audit=self.audit)
        self.svc.note_device_kinds("srv", self.runner.kinds())
        self.pump = True

    async def _to_service(self, frame):
        if self.pump and "srv" in self.fleet.online:
            await self.svc.on_device_frame("srv", frame)

    async def _to_device(self, did, frame):
        await self.fleet_send(did, frame)
        if did == "srv" and frame["type"].startswith("channel.") and frame["type"] != "channel.state":
            await self.runner.handle(frame)

    async def start(self, **params):
        ch = await self.svc.create(USER, device_id="srv", kind="log.tail", params={"path": str(self.dir / "t.log"), **params},
                                   source_device_id="srv")
        sub = await self.svc.attach(USER, ch["id"])
        return ch["id"], sub


def write(p, text, mode="a"):
    with open(p, mode) as f:
        f.write(text)


async def until(pred, timeout=4.0):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if pred():
            return True
        await asyncio.sleep(0.01)
    return pred()


def lines(sub, sink):
    for f in sub.drain():
        f = f.model_dump(mode="json")
        sink.append(f)
    return [i["text"] for f in sink if f["type"] == "data" for i in f["items"]]


@pytest.fixture
async def world(tmp_path):
    w = World(tmp_path)
    yield w
    await w.runner.stop_all()
    await w.svc.shutdown()


async def test_a_line_written_on_the_device_reaches_the_subscriber_with_a_backlog_first(world):
    write(world.dir / "t.log", "old 1\nold 2\n", "w")
    cid, sub = await world.start()
    got = []
    assert await until(lambda: lines(sub, got) == ["old 1", "old 2"])
    assert world.svc.get(USER, cid)["state"] == "live"
    write(world.dir / "t.log", "step 1 loss=2.0\nstep 2 loss=1.9\n")
    assert await until(lambda: lines(sub, got)[-2:] == ["step 1 loss=2.0", "step 2 loss=1.9"])
    seqs = [(f["first_seq"], len(f["items"])) for f in got if f["type"] == "data"]
    assert seqs[0][0] == 1 and all(b[0] == a[0] + a[1] for a, b in zip(seqs, seqs[1:]))        # contiguous server-assigned numbers


async def test_rotation_and_truncation_reach_the_subscriber_as_events(world):
    p = world.dir / "t.log"
    write(p, "a\n", "w")
    cid, sub = await world.start()
    got = []
    assert await until(lambda: "a" in lines(sub, got))
    os.rename(p, world.dir / "t.log.1")
    write(p, "b\n", "w")
    assert await until(lambda: "b" in lines(sub, got))
    assert [f for f in got if f["type"] == "event" and f["kind"] == "rotated"]
    write(p, "", "w")
    assert await until(lambda: lines(sub, got) is not None and [f for f in got if f["type"] == "event" and f["kind"] == "truncated"])


async def test_closing_stops_the_device_reader(world):
    p = world.dir / "t.log"
    write(p, "a\n", "w")
    cid, sub = await world.start()
    got = []
    assert await until(lambda: lines(sub, got) == ["a"])
    await world.svc.delete(USER, cid)
    assert world.runner.active() == []
    write(p, "after close\n")
    await asyncio.sleep(0.15)
    assert "after close" not in lines(sub, got) and world.svc.get(USER, cid)["latest_seq"] == 0       # ring cleared with the close


async def test_a_viewer_that_comes_back_resumes_from_seq_and_a_gap_is_exact_when_the_ring_moved_on(tmp_path):
    w = World(tmp_path, ring_items=20, max_subscribers_per_channel=5)
    try:
        p = w.dir / "t.log"
        write(p, "", "w")
        cid, first = await w.start(backlog_lines=0)
        got = []
        assert await until(lambda: w.svc.get(USER, cid)["state"] == "live")     # the device has read its (empty) backlog
        write(p, "".join(f"line {i}\n" for i in range(1, 41)))
        assert await until(lambda: len(lines(first, got)) + sum(f["dropped"] for f in got if f["type"] == "data") >= 40)
        total = w.svc.get(USER, cid)["latest_seq"]
        late = await w.svc.attach(USER, cid, from_seq=2)
        out = [f.model_dump(mode="json") for f in late.drain()]
        gap = [f for f in out if f["type"] == "gap"]
        hello = out[0]
        assert gap and gap[0]["from_seq"] == 2 and gap[0]["to_seq"] == hello["oldest_seq"] - 1
        first_data = [f for f in out if f["type"] == "data"][0]
        assert first_data["first_seq"] == hello["oldest_seq"] and hello["latest_seq"] == total
    finally:
        await w.runner.stop_all()
        await w.svc.shutdown()


async def test_the_device_going_away_and_back_continues_the_same_channel(world):
    p = world.dir / "t.log"
    write(p, "a\n", "w")
    cid, sub = await world.start()
    got = []
    assert await until(lambda: lines(sub, got) == ["a"])
    await world.runner.stop_all("the connection ended")                      # the device's socket dropped: its readers stop
    world.fleet.online.discard("srv")
    await world.svc.device_disconnected("srv")
    assert world.svc.get(USER, cid)["state"] == "source_lost"
    write(p, "while away\n")
    world.clock.advance(10)
    world.fleet.online.add("srv")
    await world.svc.device_connected("srv")                                   # re-open from the latest line
    write(p, "after return\n")
    assert await until(lambda: "after return" in lines(sub, got))
    assert world.svc.get(USER, cid)["state"] == "live"


async def test_a_backend_that_dies_leaves_no_device_reading(world):
    p = world.dir / "t.log"
    write(p, "a\n", "w")
    cid, sub = await world.start()
    got = []
    assert await until(lambda: lines(sub, got) == ["a"])
    world.pump = False                                                        # the backend is gone: no keepalives, no frames
    world.dclock.advance(46)                                                  # the device's lease (45 s) runs out
    assert await until(lambda: world.runner.active() == [])


async def test_keepalives_from_the_service_keep_the_device_reading(world):
    p = world.dir / "t.log"
    write(p, "a\n", "w")
    cid, sub = await world.start()
    got = []
    assert await until(lambda: lines(sub, got) == ["a"])
    for _ in range(6):                                                        # 6 x 20 s = 120 s of device time, a keepalive every 15 s
        world.clock.advance(16)
        world.dclock.advance(16)
        await world.svc.tick()
        await asyncio.sleep(0.03)
    assert world.runner.active()


async def test_gate_b_turned_off_on_the_device_ends_the_channel_in_its_own_words(world):
    p = world.dir / "t.log"
    write(p, "a\n", "w")
    cid, sub = await world.start()
    got = []
    assert await until(lambda: lines(sub, got) == ["a"])
    world.state["streaming"] = False
    assert await until(lambda: world.svc.get(USER, cid)["state"] == "closed")
    lines(sub, got)
    closed = [f for f in got if f["type"] == "closed"][-1]
    assert closed["reason"] == "source_error" and "turned off" in closed["message"]


async def test_a_path_the_files_plugin_does_not_allow_fails_the_channel_with_its_plain_reason(world, tmp_path):
    world.state["values"]["allowedPaths"] = [str(tmp_path / "elsewhere")]
    write(world.dir / "t.log", "secret\n", "w")
    cid, sub = await world.start()
    got = []
    assert await until(lambda: world.svc.get(USER, cid)["state"] == "closed")
    lines(sub, got)
    closed = [f for f in got if f["type"] == "closed"][-1]
    assert closed["reason"] == "source_error" and closed["message"]
    assert not [f for f in got if f["type"] == "data"]


async def test_secrets_never_reach_the_subscriber_or_the_ring_and_extras_only_add(world):
    p = world.dir / "t.log"
    write(p, "", "w")
    cid, sub = await world.start(redact_extra=[r"customer=\w+"])
    got = []
    write(p, "token Bearer abcdefghijklmnop1234 ok\npassword=hunter2hunter2\ncustomer=acme paid\nstep 3 loss=0.5\n")
    assert await until(lambda: len(lines(sub, got)) >= 4)
    text = " ".join(lines(sub, got))
    assert "abcdefghijklmnop1234" not in text and "hunter2" not in text and "acme" not in text and "step 3 loss=0.5" in text
    replay = [f.model_dump(mode="json") for f in (await world.svc.attach(USER, cid)).drain()]
    assert "hunter2" not in repr(replay) and "abcdefghijklmnop1234" not in repr(replay)


async def test_a_snapshot_runs_end_to_end_and_stays_readable(world):
    p = world.dir / "t.log"
    write(p, "".join(f"line {i}\n" for i in range(450)), "w")
    ch = await world.svc.create(USER, device_id="srv", kind="log.tail", params={"path": str(p), "follow": False, "backlog_lines": 450},
                                source_device_id="srv")
    sub = await world.svc.attach(USER, ch["id"])
    got = []
    assert await until(lambda: world.svc.get(USER, ch["id"])["state"] == "closed")
    assert len(lines(sub, got)) == 450 and [f for f in got if f["type"] == "closed"][-1]["reason"] == "snapshot_done"
    assert world.runner.active() == []
    late = await world.svc.attach(USER, ch["id"])
    assert len(lines(late, [])) == 450


async def test_the_files_plugin_is_required_by_the_device_even_if_the_service_did_not_check(tmp_path):
    w = World(tmp_path)
    w.runner._installed = lambda: False
    try:
        write(w.dir / "t.log", "x\n", "w")
        cid, sub = await w.start()
        assert await until(lambda: w.svc.get(USER, cid)["state"] == "closed")
        got = []
        lines(sub, got)
        assert "Files plugin" in [f for f in got if f["type"] == "closed"][-1]["message"]
    finally:
        await w.runner.stop_all()
        await w.svc.shutdown()
