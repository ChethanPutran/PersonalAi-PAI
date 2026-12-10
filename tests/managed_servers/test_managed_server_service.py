"""ManagedServerService on the real app (database, DeviceManager, enrollment) with a fake container provider."""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config  # noqa: E402

from pai.config.models.managed_servers import ManagedServersConfig  # noqa: E402
from pai.devices.enrollment import redeem_enrollment  # noqa: E402
from pai.devices.models import DeviceStatus  # noqa: E402
from pai.managed_servers import (  # noqa: E402
    ContainerState, ManagedServerError, ManagedServerService, ProviderError, ServerSwitches,
)
from pai.server.factory import create_application  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
from ms_fakes import Devices, FakeProvider  # noqa: E402
from pai.storage.models import ManagedServerModel  # noqa: E402


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("ms")))
    with TestClient(app) as client:
        yield app, client


def signup(client, email):
    r = client.post("/api/v1/auth/register", json={"email": email, "password": "correct-horse-1"})
    assert r.status_code in (200, 201), r.text
    return r.json()["user_id"]


@pytest.fixture()
def kit(world, request):
    app, client = world
    ctx = app.state.context
    ref = {}
    provider = FakeProvider(ref)
    cfg = ManagedServersConfig(enabled=True, start_timeout_seconds=10, check_interval_seconds=5)
    svc = ManagedServerService(config=cfg, provider=provider, devices=Devices(ctx.orchestrator.device_manager),
                               session_factory=ctx.database.sessionmaker, poll_seconds=0.01)
    ref["svc"] = svc
    uid = signup(client, f"u{abs(hash(request.node.name))}@example.com")

    class Kit:
        pass
    k = Kit()
    k.client, k.ctx, k.svc, k.provider, k.uid, k.cfg = client, ctx, svc, provider, uid, cfg
    k.run = lambda coro: client.portal.call(lambda: coro)
    yield k
    try:
        client.portal.call(svc._on_shutdown)
    except Exception:
        pass


def go(k, fn, *a, **kw):
    async def _c():
        return await fn(*a, **kw)
    return k.client.portal.call(_c)


def settle(k):
    go(k, k.svc.wait_idle)


def create(k, **kw):
    out = go(k, k.svc.create, k.uid, name=kw.pop("name", "my server"), **kw)
    settle(k)
    return out


def get(k):
    return go(k, k.svc.get, k.uid)


def test_create_runs_a_container_with_preset_limits_and_no_password(kit):
    view = create(kit, preset="large")
    assert view["status"] == "creating"
    got = get(kit)
    assert got["status"] == "running" and got["device_online"] and got["preset"] == "large"
    spec = kit.provider.specs[0]
    assert (spec.cpus, spec.memory_mb, spec.disk_gb) == (4, 8192, 40)
    assert set(spec.env) == {"PAI_BACKEND_URL", "PAI_ENROLL_TOKEN", "PAI_DEVICE_TYPE", "PAI_DEVICE_NAME"}
    assert not any("password" in k.lower() for k in spec.env)
    assert spec.env["PAI_ENROLL_TOKEN"].startswith("pai_enr_")
    # the leftover secret was revoked once the device connected
    async def redeem():
        async with kit.ctx.database.session() as s:
            return await redeem_enrollment(s, spec.env["PAI_ENROLL_TOKEN"])
    assert go(kit, redeem) is None


def test_enrollment_secret_is_bound_to_this_users_device(kit):
    kit.provider.mode = "never"
    kit.cfg.start_timeout_seconds = 1
    create(kit)
    secret = kit.provider.specs[0].env["PAI_ENROLL_TOKEN"]
    async def redeem():
        async with kit.ctx.database.session() as s:
            return await redeem_enrollment(s, secret)
    assert go(kit, redeem) == (kit.uid, get(kit)["device_id"])
    assert get(kit)["device_online"] is False            # registered, but its container never connected


def test_device_record_is_created_for_the_owner_with_the_chosen_switches(kit):
    create(kit, switches=ServerSwitches(allow_remote_install=False, allow_remote_invoke=True,
                                        allow_terminal=True, allow_log_streaming=False))
    dev = go(kit, kit.ctx.orchestrator.device_manager.get, get(kit)["device_id"])
    assert dev.user_id == kit.uid and str(dev.device_type) == "server"
    assert (dev.allow_remote_install, dev.allow_remote_invoke, dev.allow_terminal, dev.allow_log_streaming) == \
        (False, True, True, False)


def test_default_switches_allow_running_tasks_but_not_a_terminal(kit):
    create(kit)
    dev = go(kit, kit.ctx.orchestrator.device_manager.get, get(kit)["device_id"])
    assert (dev.allow_remote_install, dev.allow_remote_invoke, dev.allow_terminal) == (True, True, False)


def test_one_server_per_user(kit):
    create(kit)
    with pytest.raises(ManagedServerError) as e:
        create(kit, name="second")
    assert e.value.code == "server_limit_reached" and e.value.status == 409
    other = signup(kit.client, "someone-else-ms@example.com")
    assert go(kit, kit.svc.create, other, name="theirs")["status"] == "creating"
    settle(kit)


def test_database_itself_refuses_a_second_row(kit):
    create(kit)
    async def dup():
        async with kit.ctx.database.session() as s:
            s.add(ManagedServerModel(user_id=kit.uid, device_id="x", name="n", preset="small",
                                     container_name="c", volume_name="v"))
    with pytest.raises(Exception):
        go(kit, dup)


def test_validation(kit):
    for kw, code in (({"name": "  "}, "invalid_name"), ({"preset": "huge"}, "unknown_preset"),
                     ({"idle_timeout_minutes": 1}, "invalid_idle_timeout"),
                     ({"idle_timeout_minutes": 99999}, "invalid_idle_timeout")):
        with pytest.raises(ManagedServerError) as e:
            go(kit, kit.svc.create, kit.uid, **{"name": "ok", **kw})
        assert e.value.code == code
    assert get(kit) is None


def test_disabled_feature_refuses(kit):
    kit.cfg.enabled = False
    with pytest.raises(ManagedServerError) as e:
        go(kit, kit.svc.create, kit.uid, name="x")
    assert e.value.code == "managed_servers_disabled" and e.value.status == 503


def test_stop_keeps_the_volume_and_start_brings_it_back_with_a_new_secret(kit):
    create(kit)
    first_secret = kit.provider.specs[0].env["PAI_ENROLL_TOKEN"]
    go(kit, kit.svc.stop, kit.uid); settle(kit)
    assert get(kit)["status"] == "stopped" and not kit.provider.containers
    assert kit.provider.volumes and not kit.provider.destroyed
    go(kit, kit.svc.start, kit.uid); settle(kit)
    assert get(kit)["status"] == "running"
    assert kit.provider.specs[1].env["PAI_ENROLL_TOKEN"] != first_secret
    assert kit.provider.specs[1].volume == kit.provider.specs[0].volume


def test_idle_server_is_stopped_but_a_busy_or_recently_used_one_is_not(kit):
    create(kit)
    sid = get(kit)["id"]

    async def age(minutes):
        async with kit.ctx.database.session() as s:
            row = await s.get(ManagedServerModel, sid)
            row.last_active_at = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        kit.svc._active.clear()

    go(kit, age, 10)
    assert go(kit, kit.svc.sweep) == []                       # 10 min < 30 min default
    go(kit, age, 45)
    kit.svc._busy = lambda u, d: asyncio.sleep(0, result=True)
    assert go(kit, kit.svc.sweep) == [] and get(kit)["status"] == "running"      # busy: kept
    go(kit, age, 45)
    kit.svc._busy = None
    kit.svc.touch(get(kit)["device_id"])                      # work just happened
    assert go(kit, kit.svc.sweep) == []
    go(kit, age, 45)
    assert go(kit, kit.svc.sweep) == [sid]
    settle(kit)
    got = get(kit)
    assert got["status"] == "stopped" and got["status_reason"] == "idle" and kit.provider.volumes


def test_touch_ignores_devices_that_are_not_managed(kit):
    kit.svc.touch("some-laptop")
    assert "some-laptop" not in kit.svc._active


def test_destroy_removes_container_volume_device_and_record_then_a_new_one_can_be_made(kit):
    create(kit)
    dev_id = get(kit)["device_id"]
    go(kit, kit.svc.destroy, kit.uid); settle(kit)
    assert get(kit) is None and not kit.provider.volumes and kit.provider.destroyed
    assert go(kit, kit.ctx.orchestrator.device_manager.get, dev_id) is None
    create(kit, name="again")
    assert get(kit)["status"] == "running"


def test_provider_failure_is_reported_and_start_can_be_retried(kit):
    kit.provider.mode = "fail"
    create(kit)
    got = get(kit)
    assert got["status"] == "failed" and "image not found" in got["error"]
    kit.provider.mode = "connect"
    go(kit, kit.svc.start, kit.uid); settle(kit)
    assert get(kit)["status"] == "running" and get(kit)["error"] is None


def test_server_that_never_connects_times_out_and_is_cleaned_up(kit):
    kit.provider.mode, kit.cfg.start_timeout_seconds = "never", 1
    create(kit)
    got = get(kit)
    assert got["status"] == "failed" and "did not connect" in got["error"]
    assert not kit.provider.containers


def test_container_that_exits_at_once_fails_fast(kit):
    kit.provider.mode = "exit"
    create(kit)
    got = get(kit)
    assert got["status"] == "failed" and "stopped right after starting" in got["error"]


def test_reconcile_after_a_backend_restart(kit):
    create(kit)
    sid = get(kit)["id"]
    kit.provider.containers.clear()                           # the container vanished while PAI was down
    go(kit, kit.svc.reconcile)
    got = get(kit)
    assert got["status"] == "stopped" and got["status_reason"] == "lost" and "gone" in got["error"]

    async def mark(status):
        async with kit.ctx.database.session() as s:
            (await s.get(ManagedServerModel, sid)).status = status
    go(kit, mark, "starting")                                 # died mid-start, no container
    go(kit, kit.svc.reconcile)
    assert get(kit)["status"] == "failed"
    go(kit, mark, "starting")                                 # died mid-start, container is up and connected
    kit.provider.containers.add(go(kit, kit.svc._get, sid).container_name)
    go(kit, kit.svc.reconcile); settle(kit)
    assert get(kit)["status"] == "running"


def test_update_name_and_idle_timeout_only_in_range(kit):
    create(kit)
    got = go(kit, kit.svc.update, kit.uid, name="renamed", idle_timeout_minutes=60)
    assert got["name"] == "renamed" and got["idle_timeout_minutes"] == 60
    with pytest.raises(ManagedServerError):
        go(kit, kit.svc.update, kit.uid, idle_timeout_minutes=2)


def test_server_for_device_finds_the_managed_one_only(kit):
    create(kit)
    dev = get(kit)["device_id"]
    assert go(kit, kit.svc.server_for_device, dev)["id"] == get(kit)["id"]
    assert go(kit, kit.svc.server_for_device, "a-phone") is None


def test_stop_and_start_without_a_server_say_so(kit):
    for fn in (kit.svc.stop, kit.svc.start, kit.svc.destroy):
        with pytest.raises(ManagedServerError) as e:
            go(kit, fn, kit.uid)
        assert e.value.code == "no_server"


def test_config_rejects_a_default_preset_that_does_not_exist():
    with pytest.raises(ValueError):
        ManagedServersConfig(default_preset="nope")


def test_unconfigured_provider_explains_itself_and_never_rewrites_records(kit):
    from pai.managed_servers.provider import UnconfiguredProvider
    create(kit)
    assert get(kit)["status"] == "running"
    kit.svc._provider = UnconfiguredProvider()
    go(kit, kit.svc.reconcile)                                  # cannot tell what is running: leave the record alone
    assert get(kit)["status"] == "running"
    go(kit, kit.svc.destroy, kit.uid); settle(kit)
    got = get(kit)
    assert got["status"] == "failed" and "PAI_PROVISIONER_TOKEN" in got["error"]


def test_starting_with_no_provisioner_secret_fails_with_what_to_set(kit):
    from pai.managed_servers.provider import UnconfiguredProvider
    kit.svc._provider = UnconfiguredProvider()
    create(kit)
    got = get(kit)
    assert got["status"] == "failed" and "PAI_PROVISIONER_TOKEN" in got["error"]


# ---------------------------------------------------------------- phase 5: sandbox and compute quota
def test_required_sandbox_blocks_a_server_when_the_runtime_is_not_there_and_allows_it_when_it_is(kit):
    kit.cfg.require_sandbox_runtime = True
    go(kit, kit.svc.create, kit.uid, name="x"); settle(kit)
    got = get(kit)
    assert got["status"] == "failed" and "sandbox" in got["error"].lower() and not kit.provider.specs
    kit.provider.sandbox_name = "runsc"
    go(kit, kit.svc.start, kit.uid); settle(kit)
    assert get(kit)["status"] == "running" and kit.provider.specs


def test_without_the_requirement_a_missing_sandbox_does_not_block(kit):
    assert create(kit)["status"] in ("creating", "starting", "running") and get(kit)["status"] == "running"


def _set_usage(kit, **fields):
    async def _do():
        async with kit.ctx.database.session() as s:
            row = await s.get(ManagedServerModel, (await kit.svc._row(kit.uid)).id)
            for k, v in fields.items():
                setattr(row, k, v)
    go(kit, _do)


def test_usage_is_counted_and_a_user_over_the_limit_cannot_start(kit):
    kit.cfg.default_monthly_hours_limit = 2
    create(kit)
    assert get(kit)["usage"]["limit_hours"] == 2 and not get(kit)["usage"]["exceeded"]
    go(kit, kit.svc.stop, kit.uid); settle(kit)
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    _set_usage(kit, usage_month=month, usage_seconds=2 * 3600)
    assert get(kit)["usage"] == {"used_hours": 2.0, "limit_hours": 2, "exceeded": True}
    with pytest.raises(ManagedServerError) as e:
        go(kit, kit.svc.start, kit.uid)
    assert e.value.code == "compute_quota_exceeded" and e.value.status == 403
    assert get(kit)["status"] == "stopped"


def test_a_new_month_starts_from_zero(kit):
    kit.cfg.default_monthly_hours_limit = 2
    create(kit)
    go(kit, kit.svc.stop, kit.uid); settle(kit)
    _set_usage(kit, usage_month="2000-01", usage_seconds=99 * 3600)
    assert get(kit)["usage"]["used_hours"] == 0
    go(kit, kit.svc.start, kit.uid); settle(kit)
    assert get(kit)["status"] == "running"


def test_a_run_that_ends_is_added_to_the_month(kit):
    create(kit)
    _set_usage(kit, started_at=datetime.now(timezone.utc) - timedelta(hours=3), usage_month=None, usage_seconds=0)
    assert 2.9 < get(kit)["usage"]["used_hours"] < 3.1          # the run in progress counts
    go(kit, kit.svc.stop, kit.uid); settle(kit)
    assert 2.9 < get(kit)["usage"]["used_hours"] < 3.1          # and stays after it ended, not doubled


def test_sweep_stops_a_running_server_that_reached_its_limit_even_if_busy(kit):
    kit.cfg.default_monthly_hours_limit = 1
    create(kit)
    sid = get(kit)["id"]
    _set_usage(kit, started_at=datetime.now(timezone.utc) - timedelta(hours=2))
    kit.svc._busy = lambda u, d: asyncio.sleep(0, result=True)
    assert go(kit, kit.svc.sweep) == [sid]
    settle(kit)
    assert get(kit)["status"] == "stopped" and get(kit)["status_reason"] == "quota"


def test_admin_limit_beats_the_default_and_can_be_cleared(kit):
    kit.cfg.default_monthly_hours_limit = 1
    create(kit)
    assert go(kit, kit.svc.set_hours_limit, kit.uid, 10)["usage"]["limit_hours"] == 10
    assert go(kit, kit.svc.set_hours_limit, kit.uid, None)["usage"]["limit_hours"] == 1
    for bad in (0, -1, 1000):
        with pytest.raises(ManagedServerError):
            go(kit, kit.svc.set_hours_limit, kit.uid, bad)


def test_log_level_reaches_the_container_and_nothing_else_is_configurable(kit):
    create(kit, agent_settings={"log_level": "debug"})
    assert get(kit)["agent_settings"] == {"log_level": "DEBUG"}
    assert kit.provider.specs[0].env["PAI_LOG_LEVEL"] == "DEBUG"
    for bad in ({"log_level": "LOUD"}, {"heartbeat_interval": 5}, {"reconcile_interval": 5}, {"log_dir": "/x"}, {"home": "/x"}):
        with pytest.raises(ManagedServerError) as e:
            go(kit, kit.svc.update, kit.uid, agent_settings=bad)
        assert e.value.code == "invalid_setting"


def test_log_level_can_be_changed_and_cleared(kit):
    create(kit)
    assert get(kit)["agent_settings"] == {}
    assert go(kit, kit.svc.update, kit.uid, agent_settings={"log_level": "WARNING"})["agent_settings"] == {"log_level": "WARNING"}
    assert go(kit, kit.svc.update, kit.uid, agent_settings={"log_level": None})["agent_settings"] == {}


# ------------------------------------------------------------------ every state change is a trace

@pytest.fixture()
def traces():
    from pai.observability.store import TraceStore
    from pai.observability.tracer import Tracer, get_tracer, set_tracer
    before, store = get_tracer(), TraceStore(persist_dir=None)
    set_tracer(Tracer(store))
    yield store
    set_tracer(before)


def _ops(store):
    return {s.name: s for s in store.list_traces(limit=100)}


def _names(store, trace_id):
    return [e.name for e in store.get_trace(trace_id) if e.kind == "span.end"]


def test_provisioning_is_a_trace_with_the_provider_call_and_the_wait_for_the_device(kit, traces):
    create(kit)
    ops = _ops(traces)
    names = _names(traces, ops["managed_server.provision"].trace_id)
    assert "managed_server.provider_start" in names and "managed_server.await_online" in names
    assert ops["managed_server.provision"].status == "completed" and ops["managed_server.provision"].user_id == kit.uid
    secret = kit.provider.specs[0].env["PAI_ENROLL_TOKEN"]
    assert secret not in repr([e.attributes for s in traces.list_traces(limit=100) for e in traces.get_trace(s.trace_id)])


def test_a_failed_start_is_a_failed_trace_with_the_code_not_the_message(kit, traces):
    kit.provider.mode = "fail"
    create(kit)
    s = _ops(traces)["managed_server.provision"]
    assert s.status == "failed"
    ev = traces.get_trace(s.trace_id)
    fail = [e for e in ev if e.kind == "span.end" and e.name == "managed_server.fail"]
    assert fail and fail[0].error and fail[0].attributes["headline"] == "Could not create the server"
    assert "image not found" not in repr([e.attributes for e in ev])


def test_stop_and_destroy_are_traces_too(kit, traces):
    create(kit)
    go(kit, kit.svc.stop, kit.uid, reason="user")
    settle(kit)
    go(kit, kit.svc.destroy, kit.uid)
    settle(kit)
    ops = _ops(traces)
    assert ops["managed_server.stop"].status == "completed" and "managed_server.provider_stop" in _names(traces, ops["managed_server.stop"].trace_id)
    assert "managed_server.provider_destroy" in _names(traces, ops["managed_server.destroy"].trace_id)
