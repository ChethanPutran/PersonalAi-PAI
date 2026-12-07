"""One test per rule of design section 9 that the service enforces, each asserting the plain-words message, plus the
concurrency and abuse cases. (Device-side rules are in device/tests/test_channels.py; the round trip proves they agree.)"""
import asyncio

import pytest
from loguru import logger

from pai.channels.models import MAX_ITEMS_PER_FRAME
from pai.channels.service import ChannelError
from tests.channels.kit import OTHER, USER

PATH = {"path": "/home/u/train.log"}


async def open_(svc, **kw):
    return await svc.create(USER, device_id="srv", kind="log.tail", params=kw.pop("params", PATH), source_device_id="srv", **kw)


def data(cid, batch, *texts, **extra):
    return {"type": "channel.data", "channel_id": cid, "batch": batch, "items": [{"text": t, "ts": 1.0} for t in texts], **extra}


def frames(sub):
    return [f.model_dump(mode="json") for f in sub.drain()]


# ------------------------------------------------------------ rule 3: the switch is a hard gate, whoever asks
@pytest.mark.parametrize("source", [None, "srv"])
async def test_streaming_off_refuses_from_the_web_and_from_the_device_itself(svc, fleet, source):
    fleet.table["srv"].allow_log_streaming = False
    with pytest.raises(ChannelError) as e:
        await svc.create(USER, device_id="srv", kind="log.tail", params=PATH, source_device_id=source)
    assert e.value.status == 409 and str(e.value) == "log streaming is turned off on GPU server; turn it on in that device's settings"


async def test_streaming_off_after_creating_but_before_attaching_still_never_reads(svc, fleet):
    ch = await open_(svc)
    fleet.table["srv"].allow_log_streaming = False
    await svc.streaming_disabled("srv")                       # what turning the switch off does
    sub = await svc.attach(USER, ch["id"])
    out = frames(sub)
    assert out[-1]["reason"] == "streaming_disabled" and fleet.of("srv", "channel.open") == []


# ------------------------------------------------------------ rule 7: ownership, ids are not paths
async def test_every_channel_operation_is_not_found_for_another_user_even_with_a_valid_id(svc):
    ch = await open_(svc)
    for op in (lambda: svc.get(OTHER, ch["id"]), lambda: svc.ticket(OTHER, ch["id"])):
        with pytest.raises(ChannelError) as e:
            op()
        assert e.value.status == 404 and str(e.value) == "channel not found"
    for coro in (svc.delete(OTHER, ch["id"]), svc.attach(OTHER, ch["id"])):
        with pytest.raises(ChannelError) as e:
            await coro
        assert e.value.status == 404
    assert svc.get(USER, ch["id"])["state"] == "requested"        # nothing changed


async def test_another_users_ticket_cannot_open_my_channel(svc):
    mine = await open_(svc)
    theirs = svc.tickets.issue(OTHER, mine["id"])                  # a ticket minted for someone else's identity
    assert svc.redeem(theirs, mine["id"]) == OTHER                 # the ticket names ITS owner...
    with pytest.raises(ChannelError) as e:
        await svc.attach(OTHER, mine["id"])                        # ...and attach re-checks ownership, so it still fails
    assert e.value.status == 404


# ------------------------------------------------------------ rule 6: content only in the ring
async def test_a_marker_line_never_appears_in_audit_logs_or_error_text_on_any_failure_path(svc, audit, fleet):
    marker = "MARKER-UNIQUE-91be"
    seen = []
    sink = logger.add(lambda m: seen.append(str(m)), level="DEBUG")
    errors = []
    try:
        ch = await open_(svc, params={**PATH})
        cid = ch["id"]
        slow = await svc.attach(USER, cid)
        await svc.on_device_frame("srv", data(cid, 1, f"{marker} first"))
        # bad frames of every kind, all carrying the marker
        for bad in ({"type": "channel.data", "channel_id": cid, "batch": 2, "items": [{"text": 5, "ts": 1.0, "x": marker}]},
                    {"type": "channel.data", "channel_id": cid, "batch": 3, "items": [{"text": marker}], "bogus": marker},
                    {"type": "channel.data", "channel_id": cid, "batch": 0, "items": [{"text": marker, "ts": 1.0}]},
                    {"type": "channel.event", "channel_id": cid, "kind": marker, "detail": marker},
                    {"type": "channel.data", "channel_id": "chn_ffffffffffffffff", "batch": 1, "items": [{"text": marker, "ts": 1.0}]}):
            await svc.on_device_frame("srv", bad)
        await svc.on_device_frame("phone", data(cid, 9, marker))                           # the wrong device
        for b in range(10, 400):                                                         # overflow a viewer's queue
            await svc.on_device_frame("srv", data(cid, b, f"{marker} {b}"))
        try:
            await svc.attach(USER, cid, from_seq=10 ** 9)
        except ChannelError as exc:
            errors.append(str(exc))
        try:
            await svc.attach(OTHER, cid)
        except ChannelError as exc:
            errors.append(str(exc))
        fleet.online.discard("srv")
        await svc.device_disconnected("srv")
        await svc.delete(USER, cid)
        await svc.shutdown()
    finally:
        logger.remove(sink)
    assert marker not in "".join(seen) and marker not in repr(audit.events) and marker not in " ".join(errors)
    assert marker not in repr(svc.get(USER, cid)) and marker not in repr(svc.list(USER))
    assert marker not in repr([f for _, f in fleet.sent])                                  # nothing sent to any device carries it either


async def test_a_failing_audit_sink_never_breaks_a_channel(make_service, fleet, clock):
    from pai.channels.service import ChannelService
    from pai.config.models.channels import ChannelsConfig

    def broken(*a, **k):
        raise RuntimeError("audit store down")

    svc = ChannelService(devices=fleet, config=ChannelsConfig(), clock=clock, wall=clock.wall, audit=broken)
    svc.note_device_kinds("srv", ["log.tail/1"])
    ch = await open_(svc)
    sub = await svc.attach(USER, ch["id"])
    await svc.on_device_frame("srv", data(ch["id"], 1, "ok"))
    assert (await svc.delete(USER, ch["id"]))["state"] == "closed" and frames(sub)


# ------------------------------------------------------------ concurrency
async def test_attach_while_the_source_is_lost_joins_without_starting_a_second_reader(svc, fleet):
    ch = await open_(svc, params=PATH)
    first = await svc.attach(USER, ch["id"])
    await svc.on_device_frame("srv", data(ch["id"], 1, "a"))
    fleet.online.discard("srv")
    await svc.device_disconnected("srv")
    before = len(fleet.of("srv", "channel.open"))
    second = await svc.attach(USER, ch["id"])
    out = frames(second)
    assert [f["type"] for f in out][:2] == ["hello", "data"] and out[-1] == {"type": "state", "state": "source_lost", "detail": ""}
    assert len(fleet.of("srv", "channel.open")) == before


async def test_attach_racing_a_delete_ends_cleanly_in_a_closed_channel(svc, fleet):
    for _ in range(25):
        ch = await open_(svc)
        res = await asyncio.gather(svc.attach(USER, ch["id"]), svc.delete(USER, ch["id"]), return_exceptions=True)
        assert not [r for r in res if isinstance(r, Exception) and not isinstance(r, ChannelError)]
        assert svc.get(USER, ch["id"])["state"] == "closed"
        opens = [f for f in fleet.of("srv", "channel.open") if f["channel_id"] == ch["id"]]
        closes = [f for f in fleet.of("srv", "channel.close") if f["channel_id"] == ch["id"]]
        assert len(opens) <= 1 and len(closes) == len(opens)             # a reader that was started is always told to stop


async def test_device_frames_racing_with_delete_never_resurrect_or_crash_a_channel(svc):
    ch = await open_(svc)
    sub = await svc.attach(USER, ch["id"])
    tasks = [svc.on_device_frame("srv", data(ch["id"], b, f"l{b}")) for b in range(1, 60)]
    tasks.insert(30, svc.delete(USER, ch["id"]))
    await asyncio.gather(*tasks)
    assert svc.get(USER, ch["id"])["state"] == "closed"
    last = frames(sub)[-1]
    assert last["type"] == "closed"                                    # nothing follows the closed frame


async def test_concurrent_ticket_redeems_attach_exactly_once(svc):
    ch = await open_(svc)
    ticket = svc.ticket(USER, ch["id"])["ticket"]
    results = await asyncio.gather(*[asyncio.to_thread(svc.redeem, ticket, ch["id"]) for _ in range(8)])
    assert results.count(USER) == 1


# ------------------------------------------------------------ abuse
async def test_oversized_and_hostile_device_frames_are_ignored_and_the_service_carries_on(svc):
    ch = await open_(svc)
    sub = await svc.attach(USER, ch["id"])
    cid = ch["id"]
    huge = [{"text": "x", "ts": 1.0}] * (MAX_ITEMS_PER_FRAME + 1)
    for bad in ({"type": "channel.data", "channel_id": cid, "batch": 1, "items": huge},
                {"type": "channel.event", "channel_id": cid, "kind": "rotated", "detail": "d" * 100000},
                {"type": "channel.data", "channel_id": cid, "batch": 10 ** 30, "items": []},
                {"type": "channel.data", "channel_id": cid, "batch": -1, "items": []},
                {"type": "channel.data", "channel_id": cid, "batch": 1, "items": "not a list"},
                {"channel_id": cid}, {}, {"type": None}):
        await svc.on_device_frame("srv", bad)
    await svc.on_device_frame("srv", data(cid, 1, "still works"))
    assert [i["text"] for f in frames(sub) if f["type"] == "data" for i in f["items"]] == ["still works"]


async def test_a_frame_flood_cannot_grow_the_ring_or_a_viewers_queue_past_their_caps(make_service):
    svc = make_service(ring_items=50, ring_bytes=16 * 1024, subscriber_queue=16, slow_overflows=10 ** 9)
    ch = await open_(svc)
    sub = await svc.attach(USER, ch["id"])
    for b in range(1, 3000):
        await svc.on_device_frame("srv", data(ch["id"], b, *[f"line {b}-{i} " + "x" * 200 for i in range(20)]))
    rt = svc._rt[ch["id"]]
    assert len(rt.ring) <= 50 and rt.ring.size_bytes <= 16 * 1024 and len(sub) <= 16


async def test_the_per_channel_viewer_limit_is_enforced_and_a_leaving_viewer_frees_a_slot(svc):
    ch = await open_(svc)
    subs = [await svc.attach(USER, ch["id"]) for _ in range(3)]
    with pytest.raises(ChannelError) as e:
        await svc.attach(USER, ch["id"])
    assert e.value.status == 409
    await svc.detach(ch["id"], subs[0])
    assert await svc.attach(USER, ch["id"])
