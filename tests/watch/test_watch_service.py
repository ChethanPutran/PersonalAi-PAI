"""Watchers: validation, the report state machine, notifications, ownership and the planner capabilities."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from pai.watch.handlers import build_watch_capabilities
from pai.watch.models import DEFAULT_ERROR_PATTERNS, LogTarget, ProcessTarget, WatchSpec
from pai.watch.service import MemoryWatchStore, WatchService, apply_report, summarize

T0 = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += timedelta(**kw)


class Devices:
    def __init__(self):
        self.sent = []
        self.connected = {"srv": True}
        self.table = {
            "srv": SimpleNamespace(
                id="srv", name="GPU server", device_type="server", user_id="u1", allow_remote_invoke=True
            ),
            "phone": SimpleNamespace(
                id="phone", name="Phone", device_type="phone", user_id="u1", allow_remote_invoke=True
            ),
            "locked": SimpleNamespace(
                id="locked", name="Locked box", device_type="server", user_id="u1", allow_remote_invoke=False
            ),
            "theirs": SimpleNamespace(
                id="theirs", name="Theirs", device_type="server", user_id="u2", allow_remote_invoke=True
            ),
        }

    async def get(self, did):
        return self.table.get(did)

    async def is_connected(self, did):
        return self.connected.get(did, False)

    async def send(self, did, frame):
        self.sent.append((did, frame))

    async def list_devices(self, user_id):
        return [d for d in self.table.values() if d.user_id == user_id]


class Notifier:
    def __init__(self):
        self.sent = []

    async def notify(self, user_id, title, body, data):
        self.sent.append((user_id, title, body, data))


def make():
    clock, devs, note = Clock(), Devices(), Notifier()
    svc = WatchService(store=MemoryWatchStore(), devices=devs, notifier=note, clock=clock, offline_grace=180)
    return svc, devs, note, clock


SPEC = WatchSpec(
    process=ProcessTarget(cmdline_contains="train.py"),
    log=LogTarget(path="/home/me/train.log", progress_pattern=r"step (?P<step>\d+)/(?P<total>\d+)"),
)


# ---------------------------------------------------------------- validation


def test_a_watch_needs_a_target_and_a_log_gets_default_error_patterns():
    with pytest.raises(ValidationError):
        WatchSpec()
    assert SPEC.log.error_patterns == DEFAULT_ERROR_PATTERNS


@pytest.mark.parametrize("bad", ["(a+)+$", "(.*)*x", "([a-z]+)*", "(", "x" * 201])
def test_dangerous_or_broken_patterns_are_refused(bad):
    with pytest.raises(ValidationError):
        LogTarget(path="/a/b.log", error_patterns=[bad])


@pytest.mark.parametrize("path", ["relative.log", "/a/../etc/shadow", "~/../x"])
def test_log_paths_must_be_absolute_and_not_climb(path):
    with pytest.raises(ValidationError):
        LogTarget(path=path)


def test_progress_pattern_needs_a_named_group():
    with pytest.raises(ValidationError):
        LogTarget(path="/a.log", progress_pattern=r"step \d+")


def test_interval_is_bounded():
    with pytest.raises(ValidationError):
        WatchSpec(process=ProcessTarget(pid=1), interval_seconds=1)


# ---------------------------------------------------------------- state machine


def rec_for(spec=SPEC):
    return {
        "id": "w1",
        "user_id": "u1",
        "device_id": "srv",
        "name": "LLM training",
        "spec": spec.model_dump(mode="json"),
        "status": "active",
        "condition": "ok",
        "sample": {},
        "last_event": None,
        "flags": {},
        "created_at": T0,
        "last_checked_at": None,
        "finished_at": None,
        "expires_at": T0 + timedelta(hours=72),
    }


def test_ok_reports_only_update_the_sample():
    r = rec_for()
    ev = apply_report(
        r,
        {
            "condition": "ok",
            "process": {"running": True, "pid": 7, "uptime_seconds": 3700},
            "progress": {"step": "4200", "total": "10000"},
        },
        T0,
    )
    assert ev is None and r["status"] == "active"
    text = summarize(r, T0)
    assert "running" in text and "step 4200" in text and "61 min" in text


def test_finished_is_terminal_and_tells_the_user():
    r = rec_for()
    ev = apply_report(r, {"condition": "finished", "detail": "process exited", "progress": {"step": "10000"}}, T0)
    assert r["status"] == "finished" and ev["kind"] == "finished" and "finished" in ev["title"]
    assert apply_report(r, {"condition": "ok"}, T0) is None  # a late report changes nothing


def test_error_carries_the_matched_line():
    r = rec_for()
    ev = apply_report(r, {"condition": "error", "matched": "RuntimeError: CUDA out of memory"}, T0)
    assert r["status"] == "error" and "CUDA out of memory" in ev["body"] and "failed" in ev["title"]


def test_stall_is_announced_once_and_recovery_is_quiet():
    r = rec_for()
    stalled = {"condition": "stalled", "log": {"idle_seconds": 900}}
    first = apply_report(r, stalled, T0)
    assert first["kind"] == "stalled" and "15 min" in first["body"]
    assert apply_report(r, stalled, T0) is None  # not again every interval
    back = apply_report(r, {"condition": "ok"}, T0)
    assert back["kind"] == "recovered" and back["quiet"] is True


def test_stall_alerts_can_be_switched_off():
    r = rec_for(WatchSpec(process=ProcessTarget(pid=1), notify_stall=False))
    assert apply_report(r, {"condition": "stalled"}, T0) is None


def test_junk_in_a_report_is_bounded_and_unknown_conditions_are_ok():
    r = rec_for()
    apply_report(
        r,
        {
            "condition": "weird",
            "detail": "x" * 5000,
            "progress": {f"k{i}": "v" * 500 for i in range(50)},
            "secret": "no",
        },
        T0,
    )
    assert r["condition"] == "ok" and len(r["sample"]["detail"]) == 300
    assert len(r["sample"]["progress"]) == 10 and all(len(v) == 100 for v in r["sample"]["progress"].values())
    assert "secret" not in r["sample"]


# ---------------------------------------------------------------- service


@pytest.mark.asyncio
async def test_create_hands_the_watch_to_the_connected_device():
    svc, devs, _, _ = make()
    view = await svc.create("u1", device_id="srv", name="LLM training", spec=SPEC)
    assert view["status"] == "active" and view["device_id"] == "srv"
    did, frame = devs.sent[-1]
    assert did == "srv" and frame["type"] == "watch.set" and [w["id"] for w in frame["watches"]] == [view["id"]]


@pytest.mark.asyncio
async def test_remote_use_must_be_allowed_on_the_device_unless_the_request_comes_from_it():
    svc, _, _, _ = make()
    with pytest.raises(PermissionError):
        await svc.create("u1", device_id="locked", name="x", spec=SPEC, source_device_id="phone")
    assert (await svc.create("u1", device_id="locked", name="x", spec=SPEC, source_device_id="locked"))[
        "status"
    ] == "active"
    with pytest.raises(PermissionError):
        await svc.create("u1", device_id="theirs", name="x", spec=SPEC)  # someone else's device = "not found"


@pytest.mark.asyncio
async def test_finishing_notifies_the_owner_and_removes_the_watch_from_the_device():
    svc, devs, note, _ = make()
    w = await svc.create("u1", device_id="srv", name="LLM training", spec=SPEC)
    await svc.on_report("srv", {"watch_id": w["id"], "condition": "finished", "detail": "the process exited"})
    assert svc.get("u1", w["id"])["status"] == "finished"
    assert note.sent[-1][0] == "u1" and "finished" in note.sent[-1][1] and note.sent[-1][3]["watch_id"] == w["id"]
    assert devs.sent[-1][1] == {"type": "watch.set", "watches": []}


@pytest.mark.asyncio
async def test_only_the_device_that_runs_a_watch_can_report_on_it():
    svc, _, note, _ = make()
    w = await svc.create("u1", device_id="srv", name="x", spec=SPEC)
    assert await svc.on_report("phone", {"watch_id": w["id"], "condition": "finished"}) is None
    assert svc.get("u1", w["id"])["status"] == "active" and note.sent == []


@pytest.mark.asyncio
async def test_watches_are_private_to_their_owner():
    svc, _, _, _ = make()
    w = await svc.create("u1", device_id="srv", name="x", spec=SPEC)
    assert svc.list("u2") == []
    with pytest.raises(KeyError):
        svc.get("u2", w["id"])
    with pytest.raises(KeyError):
        await svc.stop("u2", w["id"])


@pytest.mark.asyncio
async def test_a_silent_device_is_reported_lost_once_and_recovers_quietly():
    svc, _, note, clock = make()
    w = await svc.create("u1", device_id="srv", name="LLM training", spec=SPEC)
    clock.advance(seconds=60)
    await svc.sweep()
    assert note.sent == []  # inside the grace period
    clock.advance(seconds=200)
    await svc.sweep()
    await svc.sweep()
    assert len(note.sent) == 1 and "no news" in note.sent[0][1]
    assert svc.get("u1", w["id"])["condition"] == "device_offline"
    await svc.on_report("srv", {"watch_id": w["id"], "condition": "ok"})
    assert svc.get("u1", w["id"])["condition"] == "ok" and len(note.sent) == 1


@pytest.mark.asyncio
async def test_a_watch_expires_and_the_user_is_told():
    svc, _, note, clock = make()
    spec = WatchSpec(process=ProcessTarget(pid=1), expires_after_hours=1)
    w = await svc.create("u1", device_id="srv", name="short", spec=spec)
    await svc.on_report("srv", {"watch_id": w["id"], "condition": "ok"})
    clock.advance(hours=2)
    await svc.sweep()
    assert svc.get("u1", w["id"])["status"] == "expired" and "stopped watching" in note.sent[-1][1]


@pytest.mark.asyncio
async def test_a_user_cannot_have_unlimited_active_watches():
    svc, _, _, _ = make()
    for i in range(20):
        await svc.create("u1", device_id="srv", name=f"w{i}", spec=SPEC)
    with pytest.raises(ValueError):
        await svc.create("u1", device_id="srv", name="one too many", spec=SPEC)


@pytest.mark.asyncio
async def test_watches_survive_a_restart_and_a_reconnecting_device_gets_them_again():
    store = MemoryWatchStore()
    clock, devs = Clock(), Devices()
    svc = WatchService(store=store, devices=devs, clock=clock)
    w = await svc.create("u1", device_id="srv", name="x", spec=SPEC)
    svc2 = WatchService(store=store, devices=devs, clock=clock)
    await svc2.start()
    try:
        assert [v["id"] for v in svc2.list("u1")] == [w["id"]]
        devs.sent.clear()
        await svc2.sync_device("srv")  # the device connected
        assert [x["id"] for x in devs.sent[-1][1]["watches"]] == [w["id"]]
    finally:
        await svc2.shutdown()


# ---------------------------------------------------------------- planner capabilities


@pytest.mark.asyncio
async def test_watch_create_by_device_name_and_status_answers_in_words():
    svc, _devs, _, _ = make()
    caps = {c.id: c for c in build_watch_capabilities(svc)}
    task = SimpleNamespace(metadata={"source_device_id": "phone"})
    out = await caps["watch.create"].handler(
        {
            "name": "LLM training",
            "device": "gpu server",
            "process": {"cmdline_contains": "train.py"},
            "log": {"path": "/home/me/train.log", "progress_pattern": r"step (?P<step>\d+)"},
        },
        user_id="u1",
        task=task,
    )
    assert out["device_id"] == "srv" and out["status"] == "active"
    await svc.on_report(
        "srv", {"watch_id": out["id"], "condition": "ok", "progress": {"step": "42"}, "process": {"running": True}}
    )
    st = await caps["watch.status"].handler({}, user_id="u1")
    assert "LLM training is running" in st["summary"] and "step 42" in st["summary"]
    assert (await caps["watch.list"].handler({}, user_id="u1"))["watches"][0]["id"] == out["id"]
    stopped = await caps["watch.stop"].handler({"watch_id": out["id"]}, user_id="u1")
    assert stopped["status"] == "stopped"


@pytest.mark.asyncio
async def test_watch_create_explains_what_is_wrong_in_plain_words():
    svc, _, _, _ = make()
    create = {c.id: c for c in build_watch_capabilities(svc)}["watch.create"].handler
    with pytest.raises(ValueError, match=r"Which device|Your devices"):
        await create({"process": {"pid": 5}}, user_id="u1", task=SimpleNamespace(metadata={}))
    with pytest.raises(ValueError, match="do not know a device called"):
        await create({"device": "nope", "process": {"pid": 5}}, user_id="u1")
    with pytest.raises(ValueError, match="invalid watch"):
        await create({"device": "srv"}, user_id="u1")  # nothing to look at
    with pytest.raises(ValueError, match="turned off"):
        await create(
            {"device": "locked", "process": {"pid": 5}},
            user_id="u1",
            task=SimpleNamespace(metadata={"source_device_id": "phone"}),
        )


def test_agents_can_never_be_given_watch_tools():
    """A watch outlives the run that made it and keeps reading a log: only the user (via the planner) sets one up."""
    from pai.agent.errors import AgentSpawnError
    from pai.agent.tools import resolve_tool_patterns

    with pytest.raises(AgentSpawnError):
        resolve_tool_patterns(["watch.create"], ["watch.create", "browser.open"])
    assert resolve_tool_patterns(["*"], ["watch.create", "browser.open"]) == ["browser.open"]


@pytest.mark.asyncio
async def test_the_sql_store_round_trips_a_watch(session_factory):
    from pai.watch.store import SqlWatchStore

    store = SqlWatchStore(session_factory)
    rec = rec_for()
    await store.save(rec)
    rec["status"], rec["finished_at"] = "finished", T0 + timedelta(hours=1)
    await store.save(rec)
    rows = await store.load_all()
    assert len(rows) == 1 and rows[0]["status"] == "finished"
    assert rows[0]["created_at"] == T0 and rows[0]["spec"]["log"]["path"] == "/home/me/train.log"
    await store.delete("w1")
    assert await store.load_all() == []


# ---------------------------------------------------------------- time left


def test_the_time_left_comes_from_how_fast_the_step_counter_moves():
    from pai.watch.service import eta_seconds

    r = rec_for()
    for minutes, step in ((0, 1000), (5, 1500), (10, 2000)):  # 100 steps/min
        apply_report(
            r, {"condition": "ok", "progress": {"step": str(step), "total": "10000"}}, T0 + timedelta(minutes=minutes)
        )
    now = T0 + timedelta(minutes=10)
    assert eta_seconds(r, now) == 80 * 60  # 8000 steps left at 100/min
    assert "about 80 min left" in summarize(r, now)
    assert eta_seconds(r, now + timedelta(minutes=10)) == 70 * 60  # time passes between reports


def test_no_estimate_without_history_without_a_total_or_after_a_restart():
    from pai.watch.service import eta_seconds

    r = rec_for()
    apply_report(r, {"condition": "ok", "progress": {"step": "10", "total": "100"}}, T0)
    assert eta_seconds(r, T0) is None  # one sample
    apply_report(r, {"condition": "ok", "progress": {"step": "20", "total": "100"}}, T0 + timedelta(seconds=30))
    assert eta_seconds(r, T0) is None  # less than a minute of history
    apply_report(r, {"condition": "ok", "progress": {"loss": "1.2"}}, T0 + timedelta(minutes=5))
    assert eta_seconds(r, T0) is None  # nothing countable
    apply_report(r, {"condition": "ok", "progress": {"step": "50", "total": "100"}}, T0 + timedelta(minutes=6))
    apply_report(
        r, {"condition": "ok", "progress": {"step": "5", "total": "100"}}, T0 + timedelta(minutes=9)
    )  # restarted
    assert eta_seconds(r, T0) is None


def test_numbers_with_commas_and_a_finished_watch_have_no_eta():
    from pai.watch.service import eta_seconds

    r = rec_for()
    for m, s in ((0, "1,000"), (3, "2,000")):
        apply_report(r, {"condition": "ok", "progress": {"step": s, "total": "10,000"}}, T0 + timedelta(minutes=m))
    assert eta_seconds(r, T0 + timedelta(minutes=3)) == 24 * 60
    apply_report(r, {"condition": "finished"}, T0 + timedelta(minutes=4))
    assert eta_seconds(r, T0 + timedelta(minutes=4)) is None


@pytest.mark.asyncio
async def test_long_finished_watches_are_deleted_and_active_ones_never():
    svc, _, _, clock = make()
    done = await svc.create(
        "u1", device_id="srv", name="done", spec=WatchSpec(process=ProcessTarget(pid=1), expires_after_hours=1)
    )
    live = await svc.create("u1", device_id="srv", name="live", spec=WatchSpec(process=ProcessTarget(pid=2)))
    svc._watches[live["id"]]["expires_at"] = None  # a watch that never runs out
    clock.advance(hours=2)
    await svc.sweep()  # `done` expires now
    assert svc.get("u1", done["id"])["status"] == "expired"
    clock.advance(days=29)
    await svc.on_report("srv", {"watch_id": live["id"], "condition": "ok"})
    await svc.sweep()
    assert svc.get("u1", done["id"])["status"] == "expired"  # inside the 30 days: still readable
    clock.advance(days=2)
    await svc.on_report("srv", {"watch_id": live["id"], "condition": "ok"})
    await svc.sweep()
    with pytest.raises(KeyError):
        svc.get("u1", done["id"])
    assert done["id"] not in svc._store.rows  # gone from storage too
    assert svc.get("u1", live["id"])["status"] == "active" and live["id"] in svc._store.rows


@pytest.mark.asyncio
async def test_a_failing_store_delete_does_not_break_the_sweep():
    svc, _, _, clock = make()
    await svc.create(
        "u1", device_id="srv", name="done", spec=WatchSpec(process=ProcessTarget(pid=1), expires_after_hours=1)
    )
    clock.advance(hours=2)
    await svc.sweep()

    async def boom(_):
        raise RuntimeError("db down")

    svc._store.delete = boom
    clock.advance(days=31)
    await svc.sweep()  # must not raise


# ---------------------------------------------------------------- one trace per watch


@pytest.fixture
def traces():
    from pai_trace.store import TraceStore
    from pai_trace.tracer import Tracer, get_tracer, set_tracer

    before, store = get_tracer(), TraceStore(persist_dir=None)
    set_tracer(Tracer(store))
    yield store
    set_tracer(before)


@pytest.mark.asyncio
async def test_a_watch_is_one_trace_that_records_changes_not_every_sample(traces):
    svc, _, _, _ = make()
    w = await svc.create("u1", device_id="srv", name="LLM training", spec=SPEC)
    for _ in range(5):
        await svc.on_report("srv", {"watch_id": w["id"], "condition": "ok"})  # routine samples
    await svc.on_report("srv", {"watch_id": w["id"], "condition": "finished", "detail": "the process exited"})
    ev = traces.get_trace(f"watch_{w['id']}")
    assert (ev[0].kind, ev[0].name) == ("trace.start", "watch.run")
    assert ev[0].attributes["watches_log"] is True and "train.log" not in repr(
        [e.attributes for e in ev]
    )  # never the path
    spans = [e.name for e in ev if e.kind == "span.end"]
    assert spans.count("watch.event") == 1 and "watch.notify" in spans and "watch.create" in spans
    end = ev[-1]
    assert end.kind == "trace.end" and end.attributes["status"] == "completed"
    assert end.attributes["watch_status"] == "finished" and end.attributes["report_count"] == 6


@pytest.mark.asyncio
async def test_stopping_a_watch_ends_its_trace_cancelled(traces):
    svc, *_ = make()
    w = await svc.create("u1", device_id="srv", name="x", spec=SPEC)
    await svc.stop("u1", w["id"])
    assert traces.get_summary(f"watch_{w['id']}").status == "cancelled"


@pytest.mark.asyncio
async def test_a_lost_device_is_a_span_of_the_watch_trace(traces):
    svc, _, _, clock = make()
    w = await svc.create("u1", device_id="srv", name="x", spec=SPEC)
    clock.advance(seconds=300)
    await svc.sweep()
    lost = [e for e in traces.get_trace(f"watch_{w['id']}") if e.kind == "span.end" and e.name == "watch.event"]
    assert [e.attributes["event"] for e in lost] == ["lost"] and traces.get_summary(
        f"watch_{w['id']}"
    ).status == "running"


def test_a_bare_number_given_as_the_command_is_a_process_id():
    from pai.watch.handlers import _process_target

    for given in ({"cmdline_contains": 4711}, {"name": "4711"}):
        target = _process_target(given)
        assert (target.pid, target.name, target.cmdline_contains) == (4711, None, None)
    assert _process_target({"cmdline_contains": "sleep 3600"}).pid is None
