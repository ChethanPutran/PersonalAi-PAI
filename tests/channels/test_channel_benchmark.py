"""Benchmark before tuning (design phase 4): a realistic producer against the default limits (200 lines/s, 256 KiB/s,
200 ms batch, 256-frame queue), through the real device runner and the real service. Asserts the invariants that must
hold at any speed (every line is delivered or counted as dropped, long lines are cut, latency stays bounded) and prints
the numbers (run with ``-s``) so the defaults can be recorded and adjusted."""
import asyncio
import statistics
import time

import pytest

pytest.importorskip("pai_device")
from tests.channels.test_channel_roundtrip import World, until                 # noqa: E402
from tests.channels.kit import USER                                            # noqa: E402


class Sink:
    """A subscriber that keeps up, timing each line against the moment it was written."""

    def __init__(self, sub):
        self.sub, self.latencies, self.delivered, self.dropped, self.frames, self.max_len = sub, [], 0, 0, 0, 0
        self.task = asyncio.create_task(self._run())

    async def _run(self):
        while True:
            f = await self.sub.next()
            now = time.time()
            if f.type == "data":
                self.frames += 1
                self.dropped += f.dropped
                for it in f.items:
                    self.delivered += 1
                    self.max_len = max(self.max_len, len(it["text"].encode()))
                    if it["text"].startswith("t="):
                        self.latencies.append(now - float(it["text"].split()[0][2:]))

    def stop(self):
        self.task.cancel()


def q(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * p))] if xs else float("nan")


async def produce(path, per_s, seconds, width=60):
    """A training-style producer: ``per_s`` lines a second for ``seconds``, written in small groups every 50 ms."""
    n, end = 0, time.time() + seconds
    with open(path, "a", buffering=1) as f:
        while time.time() < end:
            group = max(1, per_s // 20)
            f.write("".join(f"t={time.time():.6f} step {n + i} loss=0.{(n + i) % 997:03d} " + "x" * width + "\n" for i in range(group)))
            f.flush()
            n += group
            await asyncio.sleep(0.05)
    return n


@pytest.fixture
async def rig(tmp_path):
    w = World(tmp_path, ring_items=1000)
    (tmp_path / "t.log").write_text("")
    cid, sub = await w.start(backlog_lines=0)
    assert await until(lambda: w.svc.get(USER, cid)["state"] == "live")
    sink = Sink(sub)
    yield w, cid, sink, tmp_path / "t.log"
    sink.stop()
    await w.runner.stop_all()
    await w.svc.shutdown()


async def settle(sink, produced, timeout=8.0):
    return await until(lambda: sink.delivered + sink.dropped >= produced, timeout)


async def test_steady_training_output_arrives_complete_and_fast(rig):
    w, cid, sink, path = rig
    produced = await produce(path, per_s=60, seconds=5)
    assert await settle(sink, produced)
    p50, p95, worst = q(sink.latencies, .5), q(sink.latencies, .95), max(sink.latencies)
    print(f"\nsteady 60 lines/s x 5 s: produced={produced} delivered={sink.delivered} dropped={sink.dropped} "
          f"frames={sink.frames} latency p50={p50 * 1000:.0f} ms p95={p95 * 1000:.0f} ms max={worst * 1000:.0f} ms")
    assert sink.dropped == 0 and sink.delivered == produced
    assert p95 < 1.0                                           # batch window 200 ms + poll + scheduling


async def test_a_burst_is_accounted_for_exactly_and_the_newest_lines_survive(rig):
    w, cid, sink, path = rig
    n = 5000
    t0 = time.time()
    with open(path, "a") as f:
        f.write("".join(f"t={time.time():.6f} burst {i} " + "y" * 50 + "\n" for i in range(n)))
    assert await settle(sink, n)
    took = time.time() - t0
    print(f"\nburst {n} lines at once: delivered={sink.delivered} dropped={sink.dropped} frames={sink.frames} "
          f"drained in {took:.2f} s ({sink.delivered / took:.0f} lines/s delivered)")
    assert sink.delivered + sink.dropped == n                  # nothing unaccounted for
    assert sink.delivered >= 1 and sink.dropped > 0            # the 200 lines/s budget did bite
    assert w.svc.get(USER, cid)["latest_seq"] == sink.delivered


async def test_at_the_limit_the_loss_is_small_and_reported(rig):
    w, cid, sink, path = rig
    produced = await produce(path, per_s=240, seconds=4)       # a little above the 200 lines/s budget
    assert await settle(sink, produced)
    print(f"\nat limit 240 lines/s x 4 s: produced={produced} delivered={sink.delivered} dropped={sink.dropped} "
          f"loss={100 * sink.dropped / produced:.1f}% p95={q(sink.latencies, .95) * 1000:.0f} ms")
    assert sink.delivered + sink.dropped == produced
    assert sink.dropped / produced < 0.35


async def test_long_lines_are_cut_and_never_break_the_stream(rig):
    w, cid, sink, path = rig
    with open(path, "a") as f:
        for i in range(60):
            f.write(f"t={time.time():.6f} long {i} " + "z" * 20000 + "\n")
    assert await settle(sink, 60)
    print(f"\n60 lines of 20 KB: delivered={sink.delivered} dropped={sink.dropped} longest delivered={sink.max_len} bytes")
    assert sink.delivered + sink.dropped == 60 and sink.max_len <= 4096


async def test_the_byte_budget_bounds_what_a_wide_producer_can_send(rig):
    w, cid, sink, path = rig
    produced = await produce(path, per_s=100, seconds=3, width=3000)       # ~300 KB/s offered against 256 KiB/s
    assert await settle(sink, produced)
    rate = sink.delivered * 3050 / 3
    print(f"\nwide lines ~300 KB/s offered: delivered={sink.delivered}/{produced} dropped={sink.dropped} "
          f"(~{rate / 1024:.0f} KiB/s delivered)")
    assert sink.delivered + sink.dropped == produced
    assert rate <= 256 * 1024 * 1.3
