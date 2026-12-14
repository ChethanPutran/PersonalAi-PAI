"""ChannelService: create checks, the single-start attach, device frames, replay and gaps, timers, closing."""

import asyncio

import pytest

from pai.channels.service import CLOSED_KEEP_S, ChannelError
from tests.channels.kit import OTHER, USER

PATH = {"path": "/home/u/train.log"}


async def make(svc, **kw):
    kw.setdefault("device_id", "srv")
    kw.setdefault("kind", "log.tail")
    kw.setdefault("params", PATH)
    kw.setdefault("source_device_id", "srv")
    return await svc.create(USER, **kw)


def frames(sub):
    return [f.model_dump(mode="json") for f in sub.drain()]


def types(sub):
    return [f["type"] for f in frames(sub)]


def data(cid, batch, *texts, dropped=0, final=False):
    f = {
        "type": "channel.data",
        "channel_id": cid,
        "batch": batch,
        "items": [{"text": t, "ts": 1.0} for t in texts],
        "dropped": dropped,
    }
    if final:
        f["final"] = True
    return f


async def live(svc, **kw):
    """A channel with one subscriber and a device that has answered: returns (id, subscriber)."""
    ch = await make(svc, **kw)
    sub = await svc.attach(USER, ch["id"])
    await svc.on_device_frame("srv", data(ch["id"], 1, "first"))
    return ch["id"], sub


# ============================================================ create
async def test_create_returns_a_requested_channel_and_sends_nothing_to_the_device(svc, fleet):
    ch = await make(svc)
    assert ch["state"] == "requested" and ch["id"].startswith("chn_") and ch["device_id"] == "srv"
    assert "user_id" not in ch and fleet.of("srv", "channel.open") == []


async def test_another_users_or_an_unknown_device_is_not_found(svc):
    for dev in ("evil", "nope", ""):
        with pytest.raises(ChannelError) as e:
            await make(svc, device_id=dev)
        assert e.value.status == 404 and "not found" in str(e.value)


async def test_unknown_kind_and_bad_params_are_400(svc):
    with pytest.raises(ChannelError) as e:
        await make(svc, kind="screen.share")
    assert e.value.status == 400
    for bad in ({}, {"path": "relative.log"}, {"path": "/a/../b"}, {"path": "/a.log", "backlog_lines": 5000}):
        with pytest.raises(ChannelError) as e:
            await make(svc, params=bad)
        assert e.value.status == 400


async def test_a_device_that_never_listed_the_kind_is_refused_with_a_plain_message(make_service):
    svc = make_service()
    svc._device_kinds.clear()
    with pytest.raises(ChannelError) as e:
        await make(svc)
    assert e.value.status == 409 and "GPU server" in str(e.value) and "update" in str(e.value)


async def test_sink_supports_must_include_a_kind_the_device_can_produce(svc):
    ok = await make(svc, sink_supports=["log.tail/1"])
    assert ok["version"] == 1
    with pytest.raises(ChannelError) as e:
        await make(svc, sink_supports=["table.view/1"])
    assert e.value.status == 409 and "update the app" in str(e.value)


async def test_remote_use_switch_is_needed_from_outside_the_device_but_not_from_itself(svc, audit):
    with pytest.raises(ChannelError) as e:
        await svc.create(
            USER, device_id="phone", kind="log.tail", params=PATH, source_device_id="srv"
        )  # phone has remote use off
    assert e.value.status == 403
    assert any(ev.name == "CHANNEL_DENIED" for ev, _ in audit.events)
    own = await svc.create(USER, device_id="phone", kind="log.tail", params=PATH, source_device_id="phone")
    assert own["state"] == "requested"
    web = await svc.create(
        USER, device_id="srv", kind="log.tail", params=PATH, source_device_id=None
    )  # srv allows remote use
    assert web["state"] == "requested"


async def test_an_offline_device_is_refused(svc, fleet):
    fleet.online.discard("srv")
    with pytest.raises(ChannelError) as e:
        await make(svc)
    assert e.value.status == 409 and "offline" in str(e.value)


async def test_streaming_switch_off_is_refused_naming_the_device_even_from_the_device_itself(svc, fleet, audit):
    fleet.table["srv"].allow_log_streaming = False
    with pytest.raises(ChannelError) as e:
        await make(svc, source_device_id="srv")
    assert e.value.status == 409 and "log streaming is turned off on GPU server" in str(e.value)
    assert any(ev.name == "CHANNEL_DENIED" for ev, _ in audit.events)


async def test_no_files_plugin_is_refused_naming_the_device(make_service):
    svc = make_service(files=False)
    with pytest.raises(ChannelError) as e:
        await make(svc)
    assert e.value.status == 409 and "GPU server" in str(e.value) and "Files plugin" in str(e.value)


async def test_per_user_limit_holds_under_simultaneous_creates(make_service):
    svc = make_service(max_active_per_user=3)
    results = await asyncio.gather(*[make(svc) for _ in range(8)], return_exceptions=True)
    assert sum(1 for r in results if isinstance(r, dict)) == 3
    assert all(isinstance(r, ChannelError) and r.status == 409 for r in results if not isinstance(r, dict))
    # a closed channel frees its slot
    first = next(r for r in results if isinstance(r, dict))
    await svc.delete(USER, first["id"])
    assert (await make(svc))["state"] == "requested"


async def test_ownership_everything_is_not_found_for_another_user(svc):
    ch = await make(svc)
    for call in (lambda: svc.get(OTHER, ch["id"]), lambda: svc.ticket(OTHER, ch["id"])):
        with pytest.raises(ChannelError) as e:
            call()
        assert e.value.status == 404
    with pytest.raises(ChannelError):
        await svc.delete(OTHER, ch["id"])
    with pytest.raises(ChannelError):
        await svc.attach(OTHER, ch["id"])
    assert svc.list(OTHER) == [] and len(svc.list(USER)) == 1
    for bad in ("../etc/passwd", "chn_xyz", "", None):
        with pytest.raises(ChannelError):
            svc.get(USER, bad)


# ============================================================ attach and the source
async def test_the_first_attach_starts_the_source_with_the_open_frame(svc, fleet):
    ch = await make(svc, source_device_id="phone2")
    sub = await svc.attach(USER, ch["id"])
    (opened,) = fleet.of("srv", "channel.open")
    assert opened["channel_id"] == ch["id"] and opened["kind"] == "log.tail" and opened["version"] == 1
    assert opened["params"]["path"] == PATH["path"] and opened["lease_s"] == 45
    assert opened["requested_by_device"] == "phone2" and opened["limits"]["max_lines_per_s"] == 200
    assert svc.get(USER, ch["id"])["state"] == "opening"
    assert types(sub)[0] == "hello"


async def test_simultaneous_attaches_start_exactly_one_reader(svc, fleet):
    ch = await make(svc)
    subs = await asyncio.gather(*[svc.attach(USER, ch["id"]) for _ in range(3)])
    assert len(fleet.of("srv", "channel.open")) == 1 and len(subs) == 3
    with pytest.raises(ChannelError) as e:
        await svc.attach(USER, ch["id"])
    assert e.value.status == 409 and "viewers" in str(e.value)


async def test_an_unreachable_device_fails_the_attach_with_plain_words(svc, fleet):
    ch = await make(svc)
    fleet.online.discard("srv")  # drops between create and attach
    sub = await svc.attach(USER, ch["id"])
    got = frames(sub)
    assert (
        got[-1]["type"] == "closed"
        and got[-1]["reason"] == "source_error"
        and "could not reach the device" in got[-1]["message"]
    )
    assert svc.get(USER, ch["id"])["state"] == "closed"


async def test_the_devices_first_frame_makes_it_live_and_sequence_numbers_are_ours(svc):
    cid, sub = await live(svc)
    assert svc.get(USER, cid)["state"] == "live"
    await svc.on_device_frame("srv", data(cid, 2, "a", "b", dropped=3))
    await svc.on_device_frame("srv", data(cid, 3, "c"))
    out = frames(sub)
    d = [f for f in out if f["type"] == "data"]
    assert [(f["first_seq"], [i["text"] for i in f["items"]], f["dropped"]) for f in d] == [
        (1, ["first"], 0),
        (2, ["a", "b"], 3),
        (4, ["c"], 0),
    ]


async def test_a_batch_that_repeats_or_goes_backwards_is_never_appended_twice(svc):
    cid, sub = await live(svc)
    frames(sub)
    await svc.on_device_frame("srv", data(cid, 1, "dup"))
    await svc.on_device_frame("srv", data(cid, 5, "ok"))
    await svc.on_device_frame("srv", data(cid, 4, "old"))
    texts = [i["text"] for f in frames(sub) if f["type"] == "data" for i in f["items"]]
    assert texts == ["ok"] and svc.get(USER, cid)["latest_seq"] == 2


async def test_frames_from_the_wrong_device_or_for_unknown_channels_are_ignored(svc):
    cid, sub = await live(svc)
    frames(sub)
    for dev, fr in [
        ("phone", data(cid, 9, "x")),
        ("srv", data("chn_ffffffffffffffff", 1, "x")),
        ("srv", {"type": "channel.data"}),
        ("srv", {"type": "channel.data", "channel_id": "../x", "batch": 1, "items": []}),
        ("srv", {"type": "channel.data", "channel_id": cid, "batch": "1", "items": []}),
        ("srv", {"type": "channel.data", "channel_id": cid, "batch": 7, "items": [], "extra": 1}),
        ("srv", {"type": "channel.nope", "channel_id": cid}),
    ]:
        await svc.on_device_frame(dev, fr)
    assert frames(sub) == [] and svc.get(USER, cid)["latest_seq"] == 1


async def test_items_that_do_not_match_the_kind_are_dropped_and_counted_not_stored(svc):
    cid, sub = await live(svc)
    frames(sub)
    bad = {
        "type": "channel.data",
        "channel_id": cid,
        "batch": 2,
        "dropped": 1,
        "items": [{"text": "good", "ts": 1.0}, {"nope": 1}, {"text": "x" * 5000, "ts": 1.0}, {"text": 5, "ts": 1.0}],
    }
    await svc.on_device_frame("srv", bad)
    (d,) = [f for f in frames(sub) if f["type"] == "data"]
    assert [i["text"] for i in d["items"]] == ["good"] and d["dropped"] == 1 + 3


async def test_replay_resumes_from_seq_and_reports_an_exact_gap(make_service):
    svc = make_service(ring_items=10, max_subscribers_per_channel=10)
    cid, _sub = await live(svc)
    for b in range(2, 5):
        await svc.on_device_frame("srv", data(cid, b, *[f"l{b}-{i}" for i in range(5)]))  # 1 + 15 items, ring keeps 10
    late = await svc.attach(USER, cid, from_seq=3)
    out = frames(late)
    assert out[0]["type"] == "hello" and out[0]["oldest_seq"] == 7 and out[0]["latest_seq"] == 16
    assert out[1] == {"type": "gap", "from_seq": 3, "to_seq": 6}
    got = [(f["first_seq"], len(f["items"])) for f in out if f["type"] == "data"]
    assert got == [(7, 10)]
    exact = await svc.attach(USER, cid, from_seq=16)
    assert [f["first_seq"] for f in frames(exact) if f["type"] == "data"] == [16]
    live_only = await svc.attach(USER, cid, from_seq=17)
    assert [f for f in frames(live_only) if f["type"] == "data"] == []
    with pytest.raises(ChannelError) as e:
        await svc.attach(USER, cid, from_seq=18)
    assert e.value.status == 400


async def test_a_second_viewer_gets_the_hello_the_descriptor_and_the_backlog(svc):
    cid, _sub = await live(svc)
    second = await svc.attach(USER, cid)
    out = frames(second)
    assert out[0]["type"] == "hello" and out[0]["kind"]["name"] == "log.tail" and out[0]["channel"]["id"] == cid
    assert [f["type"] for f in out] == ["hello", "data", "state"]


async def test_a_slow_viewer_cannot_stall_another_and_is_closed_when_it_keeps_overflowing(make_service):
    svc = make_service(subscriber_queue=8, slow_overflows=3)
    cid, slow = await live(svc)
    fast = await svc.attach(USER, cid)
    got = 0
    for b in range(2, 60):
        await svc.on_device_frame("srv", data(cid, b, f"line {b}"))
        got += sum(len(f["items"]) for f in frames(fast) if f["type"] == "data")  # the fast one drains each step
    assert got == 59  # the replayed first line + 58 live ones
    tail = frames(slow)
    assert any(f["type"] == "gap" for f in tail) and tail[-1]["type"] == "closed" and tail[-1]["reason"] == "too_slow"
    assert (
        svc.get(USER, cid)["subscribers"] == 1 and svc.get(USER, cid)["state"] == "live"
    )  # the channel itself carries on


# ============================================================ the device refuses or ends it
async def test_a_device_refusal_while_opening_fails_the_channel_in_its_own_words(svc):
    ch = await make(svc)
    sub = await svc.attach(USER, ch["id"])
    frames(sub)
    await svc.on_device_frame(
        "srv",
        {
            "type": "channel.event",
            "channel_id": ch["id"],
            "kind": "source_error",
            "detail": "file sharing needs the Files plugin",
        },
    )
    out = frames(sub)
    assert [f["type"] for f in out] == ["state", "event", "state", "closed"]
    assert out[-1]["reason"] == "source_error" and out[-1]["message"] == "file sharing needs the Files plugin"
    assert svc.get(USER, ch["id"])["state"] == "closed"


async def test_a_live_channel_the_device_ends_closes_with_its_message(svc):
    cid, sub = await live(svc)
    frames(sub)
    await svc.on_device_frame(
        "srv",
        {"type": "channel.event", "channel_id": cid, "kind": "source_error", "detail": "log streaming was turned off"},
    )
    assert frames(sub)[-1] == {"type": "closed", "reason": "source_error", "message": "log streaming was turned off"}


async def test_other_events_are_forwarded_and_can_be_the_first_sign_of_life(svc):
    ch = await make(svc)
    sub = await svc.attach(USER, ch["id"])
    frames(sub)
    await svc.on_device_frame(
        "srv", {"type": "channel.event", "channel_id": ch["id"], "kind": "file_missing", "detail": "not there yet"}
    )
    assert svc.get(USER, ch["id"])["state"] == "live"
    assert {"type": "event", "kind": "file_missing", "detail": "not there yet"} in frames(sub)


# ============================================================ closing
async def test_delete_closes_tells_viewers_and_stops_the_device_and_is_idempotent(svc, fleet, audit):
    cid, sub = await live(svc)
    frames(sub)
    assert (await svc.delete(USER, cid))["state"] == "closed"
    assert frames(sub)[-1]["reason"] == "user_closed"
    (close,) = fleet.of("srv", "channel.close")
    assert close["channel_id"] == cid and close["reason"] == "user_closed"
    again = await svc.delete(USER, cid)
    assert again["state"] == "closed" and len(fleet.of("srv", "channel.close")) == 1
    assert [e.name for e, _ in audit.events if e.name.startswith("CHANNEL_")] == ["CHANNEL_OPENED", "CHANNEL_CLOSED"]


async def test_turning_streaming_off_closes_every_channel_on_that_device_only(svc, fleet):
    cid, sub = await live(svc)
    other = await svc.create(USER, device_id="phone", kind="log.tail", params=PATH, source_device_id="phone")
    frames(sub)
    await svc.streaming_disabled("srv")
    assert frames(sub)[-1]["reason"] == "streaming_disabled"
    assert svc.get(USER, cid)["state"] == "closed" and svc.get(USER, other["id"])["state"] == "requested"


async def test_a_closed_channel_gives_a_late_viewer_a_closed_frame_and_no_old_lines(svc):
    cid, _sub = await live(svc)
    await svc.delete(USER, cid)
    late = await svc.attach(USER, cid)
    out = frames(late)
    assert [f["type"] for f in out] == ["hello", "state", "closed"] and out[-1]["reason"] == "user_closed"


async def test_a_snapshot_ends_after_its_final_batch_and_stays_readable(svc, fleet):
    ch = await make(svc, params={**PATH, "follow": False})
    sub = await svc.attach(USER, ch["id"])
    await svc.on_device_frame("srv", data(ch["id"], 1, "a", "b"))
    await svc.on_device_frame("srv", data(ch["id"], 2, "c", final=True))
    out = frames(sub)
    assert out[-1] == {"type": "closed", "reason": "snapshot_done", "message": "this is the end of the saved log"}
    assert svc.get(USER, ch["id"])["state"] == "closed"
    late = await svc.attach(USER, ch["id"])
    assert [i["text"] for f in frames(late) if f["type"] == "data" for i in f["items"]] == ["a", "b", "c"]
    assert svc.ticket(USER, ch["id"])["ticket"]  # a finished snapshot can still be opened


async def test_a_snapshot_does_not_count_toward_the_limit_once_finished_and_has_no_grace_timers(make_service, clock):
    svc = make_service(max_active_per_user=1)
    ch = await make(svc, params={**PATH, "follow": False})
    sub = await svc.attach(USER, ch["id"])
    await svc.on_device_frame("srv", data(ch["id"], 1, "a"))
    await svc.detach(ch["id"], sub)
    clock.advance(600)
    await svc.tick()
    assert svc.get(USER, ch["id"])["state"] == "live"  # no subscriber-grace close for a snapshot
    await svc.on_device_frame("srv", data(ch["id"], 2, "b", final=True))
    assert (await make(svc))["state"] == "requested"


async def test_shutdown_closes_everything_and_stops_the_devices(svc, fleet):
    cid, sub = await live(svc)
    waiting = await make(svc)
    frames(sub)
    await svc.shutdown()
    assert frames(sub)[-1]["reason"] == "server_stopping"
    assert svc.get(USER, cid)["state"] == "closed" and svc.get(USER, waiting["id"])["state"] == "closed"
    assert [f["channel_id"] for f in fleet.of("srv", "channel.close")] == [cid]  # the never-started one needs no close


# ============================================================ timers (fake clock)
async def test_an_unattached_channel_expires(svc, clock):
    ch = await make(svc)
    clock.advance(59)
    await svc.tick()
    assert svc.get(USER, ch["id"])["state"] == "requested"
    clock.advance(2)
    await svc.tick()
    got = svc.get(USER, ch["id"])
    assert got["state"] == "closed" and got["close_reason"] == "expired"


async def test_open_timeout_fails_a_device_that_never_answers(svc, clock, fleet):
    ch = await make(svc)
    sub = await svc.attach(USER, ch["id"])
    frames(sub)
    clock.advance(11)
    await svc.tick()
    out = frames(sub)
    assert out[-1]["type"] == "closed" and "did not answer" in out[-1]["message"]
    assert fleet.of("srv", "channel.close")  # and it is told to stop, in case it was only slow


async def test_the_subscriber_grace_closes_the_source_only_after_30s_with_nobody_watching(svc, clock, fleet):
    cid, sub = await live(svc)
    await svc.detach(cid, sub)
    clock.advance(29)
    await svc.tick()
    assert svc.get(USER, cid)["state"] == "live"
    back = await svc.attach(USER, cid)  # a reconnect inside the grace keeps it
    await svc.detach(cid, back)
    clock.advance(29)
    await svc.tick()
    assert svc.get(USER, cid)["state"] == "live"
    clock.advance(2)
    await svc.tick()
    got = svc.get(USER, cid)
    assert got["state"] == "closed" and got["close_reason"] == "no_subscribers"
    assert fleet.of("srv", "channel.close")[-1]["reason"] == "no_subscribers"


async def test_keepalives_go_to_the_device_every_third_of_the_lease(svc, clock, fleet):
    cid, _sub = await live(svc)
    for _ in range(3):
        clock.advance(16)
        await svc.tick()
    assert (
        len(fleet.of("srv", "channel.keepalive")) == 3 and fleet.of("srv", "channel.keepalive")[0]["channel_id"] == cid
    )
    clock.advance(1)
    await svc.tick()
    assert len(fleet.of("srv", "channel.keepalive")) == 3  # not more often than lease/3


async def test_device_offline_then_back_reopens_from_the_latest_line(svc, clock, fleet):
    cid, sub = await live(svc)
    await svc.on_device_frame("srv", data(cid, 2, "a", "b"))
    frames(sub)
    fleet.online.discard("srv")
    await svc.device_disconnected("srv")
    assert svc.get(USER, cid)["state"] == "source_lost"
    assert [f["state"] for f in frames(sub) if f["type"] == "state"] == ["source_lost"]
    clock.advance(10)
    fleet.online.add("srv")
    await svc.device_connected("srv")
    assert svc.get(USER, cid)["state"] == "opening"
    reopen = fleet.of("srv", "channel.open")[-1]
    assert reopen["from_seq"] == 4 and reopen["channel_id"] == cid
    await svc.on_device_frame("srv", data(cid, 1, "after"))  # the new reader on the device counts from 1 again
    assert svc.get(USER, cid)["state"] == "live" and svc.get(USER, cid)["latest_seq"] == 4
    assert [i["text"] for f in frames(sub) if f["type"] == "data" for i in f["items"]] == ["after"]


async def test_device_offline_too_long_closes_the_channel(svc, clock, fleet):
    cid, _sub = await live(svc)
    fleet.online.discard("srv")
    await svc.device_disconnected("srv")
    clock.advance(29)
    await svc.tick()
    assert svc.get(USER, cid)["state"] == "source_lost"
    clock.advance(2)
    await svc.tick()
    got = svc.get(USER, cid)
    assert got["state"] == "closed" and got["close_reason"] == "source_error"


async def test_a_device_dropping_while_opening_fails_the_channel_at_once(svc, fleet):
    ch = await make(svc)
    sub = await svc.attach(USER, ch["id"])
    frames(sub)
    fleet.online.discard("srv")
    await svc.device_disconnected("srv")
    assert frames(sub)[-1]["type"] == "closed" and svc.get(USER, ch["id"])["state"] == "closed"


async def test_lifetime_ends_a_channel_and_a_closed_one_is_forgotten_later(svc, clock):
    cid, _sub = await live(svc)
    clock.advance(12 * 3600 + 1)
    await svc.tick()
    assert svc.get(USER, cid)["close_reason"] == "expired"
    clock.advance(CLOSED_KEEP_S + 1)
    await svc.tick()
    with pytest.raises(ChannelError) as e:
        svc.get(USER, cid)
    assert e.value.status == 404


async def test_a_channel_stuck_in_opening_or_source_lost_can_always_be_closed(svc, fleet):
    a = await make(svc)
    await svc.attach(USER, a["id"])  # opening
    b_id, _ = await live(svc)
    fleet.online.discard("srv")
    await svc.device_disconnected("srv")  # b: source_lost (a: failed -> closed)
    assert (await svc.delete(USER, b_id))["state"] == "closed"


async def test_state_changes_are_pushed_to_the_owners_connected_devices_without_data(svc, fleet):
    _cid, _sub = await live(svc)
    pushes = [f for d, f in fleet.sent if f["type"] == "channel.state"]
    assert {d for d, f in fleet.sent if f["type"] == "channel.state"} == {
        "srv",
        "phone",
    }  # both are the owner's and online
    assert {p["channel"]["state"] for p in pushes} >= {"requested", "opening", "live"}
    assert all("items" not in p and "items" not in p["channel"] for p in pushes)
    assert "evil" not in {d for d, f in fleet.sent if f["type"] == "channel.state"}  # never another user's device


# ============================================================ no content anywhere but the ring
async def test_the_audit_log_and_the_service_logs_never_contain_log_lines(svc, audit, fleet):
    from loguru import logger

    seen = []
    handler = logger.add(lambda m: seen.append(str(m)), level="DEBUG")
    marker = "MARKER-UNIQUE-77c1"
    try:
        cid, _sub = await live(svc)
        await svc.on_device_frame("srv", data(cid, 2, f"{marker} password=hunter2"))
        await svc.on_device_frame(
            "srv", {"type": "channel.data", "channel_id": cid, "batch": 3, "items": [{"nope": marker}]}
        )
        await svc.on_device_frame(
            "srv", {"type": "channel.data", "channel_id": cid, "batch": "x", "items": [{"text": marker}]}
        )
        await svc.on_device_frame("phone", data(cid, 9, marker))
        await svc.on_device_frame(
            "srv", {"type": "channel.event", "channel_id": cid, "kind": "rotated", "detail": "rotated"}
        )
        await svc.delete(USER, cid)
        await svc.shutdown()
    finally:
        logger.remove(handler)
    assert marker not in "".join(seen)
    assert marker not in repr(audit.events) and "hunter2" not in repr(audit.events)
    assert all(kw.get("metadata", {}).keys() <= {"channel_id", "kind", "path"} for _, kw in audit.events)
    assert svc.get(USER, cid)["state"] == "closed"
    assert marker not in repr(svc.get(USER, cid))


# ============================================================ folder names (PAI-PLG-015, step 8)


def _placer(roots=("/storage/emulated/0/Download",)):
    from pai.files import resolve_path
    from pai.security.scopes.filesystem import known_folders_from

    known = known_folders_from({"downloads": "/storage/emulated/0/Download"})

    async def place(device_id, text):
        return resolve_path(text, folders=known, allowed_roots=list(roots), device_home=None)

    return place


@pytest.mark.asyncio
async def test_a_folder_name_in_the_log_path_is_placed_before_the_kind_checks_it(make_service):
    svc = make_service()
    svc._path_placer = _placer()
    ch = await make(svc, params={"path": "Downloads/train.log"})
    assert ch["params"]["path"] == "/storage/emulated/0/Download/train.log"


@pytest.mark.asyncio
async def test_a_log_path_that_cannot_be_placed_is_a_400_with_the_plain_message(make_service):
    svc = make_service()
    svc._path_placer = _placer(roots=("/a", "/b"))
    with pytest.raises(ChannelError) as exc:
        await make(svc, params={"path": "train.log"})
    assert exc.value.status == 400 and "relative path" in str(exc.value)
