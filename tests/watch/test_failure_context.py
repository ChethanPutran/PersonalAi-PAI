"""Failure context on the server: opt-in, bounded, kept for the server's retention, and never visible to a model."""
import inspect
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import pai.watch.builtins as builtins_module
from pai.watch.builtins import build_watch_capabilities
from pai.watch.models import LogTarget, ProcessTarget, WatchSpec
from pai.watch.service import apply_report, clean_context, summarize

from tests.watch.test_watch_service import SPEC, T0, make, rec_for

LINES = ["UNIQ-1 step 4200 loss=1.8", "UNIQ-2 saved trace line", "UNIQ-3 RuntimeError: CUDA out of memory"]
SECRET_LINE = "RuntimeError: CUDA out of memory"
ON = WatchSpec(log=LogTarget(path="/home/me/train.log"), context_on_failure=True)


def test_it_is_off_by_default_needs_a_log_and_is_bounded():
    assert SPEC.context_on_failure is False
    with pytest.raises(ValidationError):
        WatchSpec(process=ProcessTarget(pid=3), context_on_failure=True)
    for n in (0, 51):
        with pytest.raises(ValidationError):
            WatchSpec(log=LogTarget(path="/a.log"), context_on_failure=True, context_lines=n)
    assert ON.context_lines == 20


def test_the_lines_are_stored_only_when_the_user_switched_it_on_and_only_on_a_final_report():
    r = rec_for(ON)
    apply_report(r, {"condition": "ok", "context": {"lines": LINES}}, T0)
    assert "failure_context" not in r["flags"]                           # not a final report
    apply_report(r, {"condition": "error", "matched": SECRET_LINE, "context": {"lines": LINES}}, T0)
    assert r["flags"]["failure_context"]["lines"] == LINES
    off = rec_for(SPEC)
    apply_report(off, {"condition": "error", "context": {"lines": LINES}}, T0)
    assert "failure_context" not in off["flags"]                         # a device cannot push it on its own


def test_the_server_bounds_what_a_device_sends():
    big = [f"{i:03d}" + "z" * 9000 for i in range(80)] + [5, None, "ok\x00\x1bline"]
    kept = clean_context({"lines": big}, T0)["lines"]
    assert len(kept) <= 50 and sum(len(x.encode()) for x in kept) <= 16 * 1024
    assert all(len(x.encode()) <= 4096 for x in kept) and kept[-1] == "okline"
    assert clean_context({"lines": []}, T0) is None and clean_context("junk", T0) is None
    note_only = clean_context({"note": "not saved: no folder is allowed"}, T0)
    assert note_only["lines"] == [] and note_only["note"].startswith("not saved")


@pytest.mark.asyncio
async def test_lines_never_appear_in_a_view_summary_notification_or_capability_result():
    svc, devs, note, _ = make()
    created = await svc.create("u1", device_id="srv", name="run", spec=ON)
    await svc.on_report("srv", {"watch_id": created["id"], "condition": "error", "matched": SECRET_LINE,
                                "context": {"lines": LINES}})
    caps = {c.id: c for c in build_watch_capabilities(svc)}
    everything = [svc.get("u1", created["id"]), svc.list("u1"), await caps["watch.status"].handler({}, user_id="u1"),
                  await caps["watch.status"].handler({"watch_id": created["id"]}, user_id="u1"),
                  await caps["watch.list"].handler({}, user_id="u1"), note.sent,
                  summarize(svc._watches[created["id"]], T0)]
    for blob in everything:
        text = repr(blob)
        assert "UNIQ-" not in text                                          # only the matched line is ever in a result
    assert svc.get("u1", created["id"])["failure_context"]["saved"] is True
    assert svc.failure_context("u1", created["id"])["lines"] == LINES        # the owner's REST call is the only reader


def test_no_capability_can_read_the_lines():
    src = inspect.getsource(builtins_module)
    assert "failure_context(" not in src and "flags" not in src


@pytest.mark.asyncio
async def test_the_planner_cannot_switch_it_on_only_the_owner_can():
    svc, devs, _, _ = make()
    create = {c.id: c for c in build_watch_capabilities(svc)}["watch.create"].handler
    out = await create({"device": "srv", "log": {"path": "/home/me/t.log"}, "context_on_failure": True, "context_lines": 50},
                       user_id="u1", task=SimpleNamespace(metadata={}))
    assert out["spec"]["context_on_failure"] is False
    on = await svc.set_failure_context("u1", out["id"], enabled=True, lines=10)
    assert on["failure_context"]["enabled"] is True
    watch_set = [f for _, f in devs.sent if f["type"] == "watch.set"][-1]
    assert watch_set["watches"][0]["spec"]["context_on_failure"] is True      # the device is told
    assert watch_set["watches"][0]["spec"]["context_lines"] == 10


@pytest.mark.asyncio
async def test_switching_off_deletes_what_was_saved_and_only_the_owner_may_switch():
    svc, _, _, _ = make()
    w = await svc.create("u1", device_id="srv", name="run", spec=ON)
    svc._watches[w["id"]]["flags"]["failure_context"] = {"lines": ["x"], "note": None, "captured_at": T0.isoformat()}
    with pytest.raises(KeyError):
        await svc.set_failure_context("u2", w["id"], enabled=False)
    with pytest.raises(KeyError):
        svc.failure_context("u2", w["id"])
    await svc.set_failure_context("u1", w["id"], enabled=False)
    assert svc.failure_context("u1", w["id"])["lines"] == []
    with pytest.raises(ValueError, match="needs a log"):
        p = await svc.create("u1", device_id="srv", name="proc", spec=WatchSpec(process=ProcessTarget(pid=4)))
        await svc.set_failure_context("u1", p["id"], enabled=True)


@pytest.mark.asyncio
async def test_a_finished_watch_cannot_have_its_switch_changed():
    svc, _, _, _ = make()
    w = await svc.create("u1", device_id="srv", name="run", spec=ON)
    await svc.stop("u1", w["id"])
    with pytest.raises(ValueError, match="over"):
        await svc.set_failure_context("u1", w["id"], enabled=False)


@pytest.mark.asyncio
async def test_the_lines_are_deleted_after_the_servers_retention_and_the_watch_stays():
    svc, _, _, clock = make()                                                # retention: the 48 h default
    w = await svc.create("u1", device_id="srv", name="run", spec=ON)
    await svc.on_report("srv", {"watch_id": w["id"], "condition": "error", "context": {"lines": LINES}})
    shown = svc.failure_context("u1", w["id"])
    assert shown["lines"] == LINES and shown["expires_at"].startswith("2026-11-30T12:00")
    clock.advance(hours=47)
    await svc.sweep()
    assert svc.failure_context("u1", w["id"])["lines"] == LINES
    clock.advance(hours=2)
    await svc.sweep()
    after = svc.failure_context("u1", w["id"])
    assert after["lines"] == [] and svc.get("u1", w["id"])["status"] == "error"
    assert svc._store.rows[w["id"]]["flags"].get("failure_context") is None   # gone from storage too


@pytest.mark.asyncio
async def test_the_sql_store_keeps_the_lines_across_a_restart(session_factory):
    from pai.watch.service import WatchService
    from pai.watch.store import SqlWatchStore
    svc, devs, _, clock = make()
    store = SqlWatchStore(session_factory)
    first = WatchService(store=store, devices=devs, clock=clock)
    w = await first.create("u1", device_id="srv", name="run", spec=ON)
    await first.on_report("srv", {"watch_id": w["id"], "condition": "error", "context": {"lines": LINES}})
    second = WatchService(store=store, devices=devs, clock=clock)
    await second.start()
    await second.shutdown()
    assert second.failure_context("u1", w["id"])["lines"] == LINES
