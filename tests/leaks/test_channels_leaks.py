"""Live channels must not grow without bound: a hot loop of lines, subscribers coming and going, channels created and
closed, tickets issued. Same method as test_memory_growth (second batch after a warm-up) plus explicit caps."""
import gc
import sys
import tracemalloc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pai.channels.service import CLOSED_KEEP_S, ChannelService                  # noqa: E402
from pai.config.models.channels import ChannelsConfig                          # noqa: E402
from tests.channels.kit import USER, Audit, Clock, Fleet                       # noqa: E402

N = 300
TOL_KB = 250


async def growth_kb(step, n: int = N, warmup: int = 60) -> float:
    for _ in range(warmup):
        await step()
    gc.collect()
    tracemalloc.start()
    try:
        for _ in range(n):
            await step()
        gc.collect()
        mid = tracemalloc.get_traced_memory()[0]
        for _ in range(n):
            await step()
        gc.collect()
        end = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
    return (end - mid) / 1024


def make(**cfg):
    clock, fleet = Clock(), Fleet()
    svc = ChannelService(devices=fleet, config=ChannelsConfig(**cfg), clock=clock, wall=clock.wall)
    svc.note_device_kinds("srv", ["log.tail/1"])
    return svc, fleet, clock


async def open_channel(svc):
    ch = await svc.create(USER, device_id="srv", kind="log.tail", params={"path": "/home/u/t.log"}, source_device_id="srv")
    sub = await svc.attach(USER, ch["id"])
    return ch["id"], sub


def frame(cid, batch, n=5):
    return {"type": "channel.data", "channel_id": cid, "batch": batch,
            "items": [{"text": f"step {batch} loss=0.{i} " + "x" * 80, "ts": 1.0} for i in range(n)]}


async def test_a_hot_loop_of_lines_keeps_memory_flat_and_the_ring_at_its_cap():
    svc, fleet, _ = make(ring_items=200, ring_bytes=64 * 1024)
    cid, sub = await open_channel(svc)
    batch = [0]

    async def step():
        batch[0] += 1
        await svc.on_device_frame("srv", frame(cid, batch[0]))
        sub.drain()                                            # a viewer that keeps up
        fleet.sent.clear()                                     # the test double itself must not accumulate
    assert await growth_kb(step) < TOL_KB
    rt = svc._rt[cid]
    assert len(rt.ring) <= 200 and rt.ring.size_bytes <= 64 * 1024 and len(sub) == 0
    await svc.shutdown()


async def test_a_viewer_that_never_reads_is_bounded_by_its_queue():
    svc, fleet, _ = make(subscriber_queue=32, slow_overflows=10**9, ring_items=100)
    cid, sub = await open_channel(svc)
    batch = [0]

    async def step():
        batch[0] += 1
        await svc.on_device_frame("srv", frame(cid, batch[0]))
        fleet.sent.clear()
    assert await growth_kb(step) < TOL_KB
    assert len(sub) <= 32
    await svc.shutdown()


async def test_channels_created_and_closed_in_a_loop_are_forgotten():
    svc, fleet, clock = make()

    async def step():
        cid, sub = await open_channel(svc)
        await svc.on_device_frame("srv", frame(cid, 1))
        await svc.detach(cid, sub)
        await svc.delete(USER, cid)
        fleet.sent.clear()
        clock.advance(CLOSED_KEEP_S + 1)
        await svc.tick()
    assert await growth_kb(step, n=150, warmup=30) < TOL_KB
    assert svc._rt == {} and svc._store.all() == [] and len(svc.tickets) == 0


async def test_tickets_issued_in_a_loop_do_not_accumulate():
    svc, fleet, clock = make()
    ch = await svc.create(USER, device_id="srv", kind="log.tail", params={"path": "/home/u/t.log"}, source_device_id="srv")

    async def step():
        svc.ticket(USER, ch["id"])
        clock.advance(61)
    assert await growth_kb(step) < TOL_KB
    assert len(svc.tickets) <= 20
    await svc.shutdown()


async def test_shutdown_leaves_no_task_behind():
    import asyncio
    svc, fleet, _ = make()
    await svc.start()
    cid, sub = await open_channel(svc)
    await svc.shutdown()
    leftovers = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()
                 and "channels-timers" in (t.get_name() or "")]
    assert leftovers == []
