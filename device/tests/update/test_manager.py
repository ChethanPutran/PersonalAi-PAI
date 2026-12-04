import asyncio
import os
from datetime import timedelta

import pytest

from pai_update.errors import IntegrityError, PolicyBlocked
from pai_update.installers import CallbackInstaller, SlotInstaller
from pai_update.manager import LAUNCHER_ENV, UpdateManager
from pai_update.settings import ComponentPolicy, UpdateSettings
from pai_update.state import StateStore
from pai_update.versioning import Channel

from .helpers import NOW, FakeSource, manifest, new_signer, release, signed, tar_gz, trust_for


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += timedelta(**kw)


class Env:
    """One 'device': a slot-installed app at 1.0.0, a fake GitHub, a clock, and a way to 'restart the process'."""

    def __init__(self, tmp_path, **settings_kw):
        self.tmp = tmp_path
        self.signer = new_signer()
        self.source = FakeSource()
        self.clock = Clock()
        self.events, self.restarts = [], []
        self.settings = UpdateSettings(**settings_kw)
        self.installer = SlotInstaller(tmp_path / "root", "app")
        slot = self.installer.slot_path("1.0.0")
        (slot / "bin").mkdir(parents=True)
        (slot / "VERSION").write_text("1.0.0")
        self.installer.adopt("1.0.0")
        self.sequence = 0
        self.blobs = {}
        self.manager = self.new_manager()

    def new_manager(self, **kw) -> UpdateManager:
        """A fresh manager over the same state/disk: what a restarted process sees."""
        async def emit(event, payload):
            self.events.append((event, payload))

        async def restart(reason, comps):
            self.restarts.append((reason, comps))

        args = dict(settings=self.settings, state=StateStore(self.tmp / "state.json"), source=self.source,
                    installers={"app": self.installer}, platform="linux", arch="x86_64",
                    staging_dir=self.tmp / "staging", trust=trust_for(self.signer), restart=restart, emit=emit,
                    clock=self.clock)
        args.update(kw)
        return UpdateManager(**args)

    def publish(self, *versions, channel=Channel.STABLE, tamper=None, serve=True, **rel_kw):
        rels = []
        for v in versions:
            blob = tar_gz({"bin/run": "#!/bin/sh\n", "VERSION": v}, exec_names=("bin/run",))
            r = release("app", v, blob, **rel_kw)
            rels.append(r)
            self.blobs[v] = blob
            if serve:
                self.source.serve(r.artifacts[0], tamper if tamper is not None else blob)
        self.sequence += 1
        self.source.publish(channel, signed(manifest(channel, rels, sequence=self.sequence,
                                                     generated=self.clock.now - timedelta(hours=1)), self.signer))

    def names(self):
        return [e for e, _ in self.events]


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


# ---------------------------------------------------------------- the happy path
async def test_full_update_cycle_download_install_restart_confirm(env):
    env.publish("1.1.0")
    result = await env.manager.run_cycle()
    assert [c.version for c in result.candidates] == ["1.1.0"]
    assert await env.installer.current_version() == "1.1.0"              # activated
    assert env.restarts == [("update", ["app"])]
    st = env.manager.state.read().components["app"]
    assert st.pending.version == "1.1.0" and st.pending.previous == "1.0.0" and st.installed == "1.0.0"

    # --- the process restarts: a new manager over the same state ---
    m2 = env.new_manager()
    report = await m2.startup()
    assert report.awaiting_confirmation == ["app"] and report.rolled_back == []
    await m2.confirm("app")
    st = env.manager.state.read().components["app"]
    assert (st.installed, st.previous, st.pending) == ("1.1.0", "1.0.0", None)
    assert (env.installer.slot_path("1.0.0")).is_dir()                    # previous kept for rollback
    assert env.names() == ["update.available", "update.downloading", "update.downloaded", "update.installing",
                           "update.installed", "update.restart_requested", "update.confirmed"]
    assert not list((env.tmp / "staging" / "downloads").rglob("*.tar.gz"))  # download deleted after confirm


async def test_nothing_to_do_when_up_to_date(env):
    env.publish("1.0.0")
    result = await env.manager.run_cycle()
    assert result.candidates == [] and env.restarts == [] and env.source.downloads == 0


async def test_old_versions_beyond_current_and_previous_are_pruned(env):
    for v in ("1.1.0", "1.2.0"):
        env.publish(v)
        await env.manager.run_cycle()
        await env.new_manager().startup()
        await env.new_manager().confirm("app")
    assert sorted(p.name for p in env.installer.slots.iterdir()) == ["1.1.0", "1.2.0"]


# ---------------------------------------------------------------- hostile or broken input
async def test_a_tampered_artifact_is_rejected_and_nothing_is_installed(env):
    env.publish("1.1.0", tamper=tar_gz({"bin/run": "#!/bin/sh\nrm -rf ~\n"}, exec_names=("bin/run",)))
    await env.manager.run_cycle()
    assert await env.installer.current_version() == "1.0.0"
    assert not env.installer.slot_path("1.1.0").exists() and env.restarts == []
    st = env.manager.state.read().components["app"]
    assert st.failures["1.1.0"] == 1 and ("sha256" in st.last_error or "size" in st.last_error)
    assert not [p for p in (env.tmp / "staging" / "downloads").rglob("*") if p.is_file()]   # the bad file is gone
    assert "update.failed" in env.names()


async def test_a_manifest_signed_with_the_wrong_key_offers_nothing(env):
    env.publish("1.1.0")
    other = new_signer()
    env.source.publish(Channel.STABLE, signed(manifest(Channel.STABLE, [release("app", "9.9.9", b"x")]), other))
    result = await env.manager.check()
    assert result.candidates == [] and "bad_signature" in result.errors["stable"]
    assert "update.check_failed" in env.names()


async def test_no_trusted_key_configured_means_no_updates(env):
    env.publish("1.1.0")
    m = env.new_manager(trust=__import__("pai_update").crypto.TrustStore({}))
    result = await m.run_cycle()
    assert result.candidates == [] and "no_trusted_keys" in result.errors["stable"]
    assert await env.installer.current_version() == "1.0.0"


async def test_an_older_manifest_is_a_replay_and_ignored(env):
    for _ in range(3):
        env.publish("1.1.0", "1.2.0")                                     # manifest sequences 1, 2, 3
    await env.manager.check()
    old_seq = env.sequence
    env.sequence = 0                                                      # the publisher "goes back in time"
    env.publish("1.0.5")                                                  # sequence 1 < 3
    result = await env.manager.check()
    assert "manifest_replay" in result.errors["stable"] and result.candidates == []
    assert env.manager.state.read().sequences["stable"] == old_seq


async def test_an_expired_manifest_is_not_used(env):
    env.publish("1.1.0")
    env.clock.advance(days=31)
    result = await env.manager.check()
    assert result.candidates == [] and "manifest_expired" in result.errors["stable"]


async def test_offline_the_last_verified_manifest_is_still_used(env):
    env.publish("1.1.0")
    await env.manager.check()
    env.source.offline = True
    result = await env.manager.check()
    assert [c.version for c in result.candidates] == ["1.1.0"] and result.errors == {}
    with pytest.raises(Exception, match="network is down"):
        await env.manager.download(result.candidates[0])


# ---------------------------------------------------------------- failure and rollback
async def test_a_failed_activation_restores_the_previous_version(env):
    env.publish("1.1.0")
    original = env.installer.activate

    async def broken(release, previous):
        await original(release, previous)
        raise RuntimeError("disk full while switching")

    env.installer.activate = broken
    await env.manager.run_cycle()
    assert await env.installer.current_version() == "1.0.0"
    st = env.manager.state.read().components["app"]
    assert st.pending is None and "1.1.0" in st.bad and env.restarts == []
    assert "update.rolled_back" in env.names()


async def test_a_new_version_that_crash_loops_is_rolled_back_and_never_offered_again(env):
    env.publish("1.1.0")
    await env.manager.run_cycle()
    assert await env.installer.current_version() == "1.1.0"
    for boot in range(1, 4):                                              # max_boot_attempts = 3 starts allowed
        rep = await env.new_manager().startup()
        assert rep.awaiting_confirmation == ["app"] and rep.rolled_back == [], f"boot {boot}"
        # ... and the process dies again before it can confirm
    rep = await env.new_manager().startup()                               # the 4th start is refused
    assert rep.rolled_back == ["app"]
    assert await env.installer.current_version() == "1.0.0"
    st = env.manager.state.read().components["app"]
    assert (st.installed, st.pending) == ("1.0.0", None) and "1.1.0" in st.bad
    assert ("rollback", ["app"]) in env.restarts
    result = await env.new_manager().check()                              # 1.1.0 is not offered again ...
    assert result.candidates == [] and result.rejections[0].code == "known_bad"
    env.publish("1.1.0", "1.1.1")                                         # ... but a fixed 1.1.1 is
    result = await env.new_manager().check()
    assert [c.version for c in result.candidates] == ["1.1.1"]


async def test_a_new_version_that_never_confirms_is_rolled_back_after_the_deadline(env):
    env.publish("1.1.0")
    await env.manager.run_cycle()
    await env.new_manager().startup()                                     # first boot: the deadline starts now
    env.clock.advance(seconds=env.settings.confirm_timeout_seconds + 5)
    rep = await env.new_manager().startup()                               # the process hung and was restarted
    assert rep.rolled_back == ["app"]
    assert await env.installer.current_version() == "1.0.0"


async def test_the_launcher_counts_boots_so_the_app_does_not_double_count(env, monkeypatch):
    env.publish("1.1.0")
    await env.manager.run_cycle()
    monkeypatch.setenv(LAUNCHER_ENV, "1")
    for _ in range(5):
        await env.new_manager().startup()
    assert env.manager.state.read().components["app"].pending.boot_attempts == 0


async def test_health_probe_confirms_or_rolls_back_without_a_restart(env):
    health = {"ok": True}

    async def probe(release):
        return health["ok"]

    state = {"v": "1.0.0", "prev": "1.0.0"}

    async def cur():
        return state["v"]

    async def stage(release, art, file):
        pass

    async def activate(release, prev):
        state["prev"], state["v"] = state["v"], release.version

    async def rollback(to, frm):
        state["v"] = to

    cb = CallbackInstaller(current=cur, stage=stage, activate=activate, rollback=rollback, health=probe,
                           needs_download=False, requires_restart=False)
    m = env.new_manager(installers={"app": cb})
    env.publish("1.1.0")
    r = await m.run_cycle()
    assert state["v"] == "1.1.0" and m.state.read().components["app"].installed == "1.1.0"
    health["ok"] = False
    env.publish("1.2.0")
    await m.run_cycle()
    assert state["v"] == "1.1.0"                                           # rolled back automatically
    assert "1.2.0" in m.state.read().components["app"].bad
    assert env.restarts == []


async def _watch_until_resolved(m, env):
    """The watcher now stays alive (an install may start later); stop it once nothing is pending."""
    stop = asyncio.Event()
    task = asyncio.create_task(m.watch_pending(stop))
    for _ in range(500):
        await asyncio.sleep(0)
        if not any(c.pending for c in env.manager.state.read().components.values()):
            break
    stop.set()
    await asyncio.wait_for(task, 5)


async def test_watch_does_not_confirm_a_restart_update_before_the_new_version_started(env):
    env.publish("1.1.0")
    await env.manager.run_cycle()                        # installed in this (old) process, boot_attempts == 0
    stop = asyncio.Event()
    m = env.new_manager()
    task = asyncio.create_task(m.watch_pending(stop))
    for _ in range(50):
        await asyncio.sleep(0)
    stop.set()
    await asyncio.wait_for(task, 5)
    assert env.manager.state.read().components["app"].pending is not None      # still unconfirmed


async def test_watch_pending_confirms_after_the_configured_uptime(tmp_path):
    env = Env(tmp_path, confirm_after_seconds=3)
    env.publish("1.1.0")
    await env.manager.run_cycle()

    async def tick(_):
        return None

    m = env.new_manager(sleep=tick)
    await m.startup()
    await _watch_until_resolved(m, env)
    assert env.manager.state.read().components["app"].installed == "1.1.0"


async def test_watch_pending_uses_the_health_probe_and_rolls_back_at_the_deadline(env):
    env.publish("1.1.0")
    await env.manager.run_cycle()

    async def tick(_):
        env.clock.advance(seconds=100)

    async def sick(_):
        return False

    m = env.new_manager(sleep=tick, health_probe=sick)
    await m.startup()
    await _watch_until_resolved(m, env)
    assert await env.installer.current_version() == "1.0.0"
    assert "1.1.0" in env.manager.state.read().components["app"].bad


async def test_manual_rollback_and_nothing_to_roll_back_to(env):
    assert await env.manager.rollback("app") is False                     # no previous version known
    env.publish("1.1.0")
    await env.manager.run_cycle()
    await env.new_manager().confirm("app")
    assert await env.new_manager().rollback("app", "I do not like it") is True
    assert await env.installer.current_version() == "1.0.0"
    assert "1.1.0" in env.manager.state.read().components["app"].bad


# ---------------------------------------------------------------- policy
async def test_auto_install_off_downloads_but_waits_for_the_user(tmp_path):
    env = Env(tmp_path, components={"app": ComponentPolicy(auto_install=False)})
    env.publish("1.1.0")
    result = await env.manager.run_cycle()
    assert await env.installer.current_version() == "1.0.0"
    assert env.manager.state.read().components["app"].staged.version == "1.1.0"
    assert (await env.manager.status())["components"]["app"]["available"]["version"] == "1.1.0"
    assert (await env.manager.install(result.candidates[0])).status == "restart_pending"


async def test_auto_download_off_does_not_touch_the_network_for_artifacts(tmp_path):
    env = Env(tmp_path, components={"app": ComponentPolicy(auto_download=False, auto_install=False)})
    env.publish("1.1.0")
    await env.manager.run_cycle()
    assert env.source.downloads == 0


async def test_install_window_and_busy_host_defer_the_install(tmp_path):
    from pai_update.settings import InstallWindow
    hour = NOW.astimezone().hour
    closed = Env(tmp_path / "a", install_window=InstallWindow(start_hour=(hour + 3) % 24, end_hour=(hour + 4) % 24))
    closed.publish("1.1.0")
    await closed.manager.run_cycle()
    assert await closed.installer.current_version() == "1.0.0"
    assert closed.manager.state.read().components["app"].staged is not None   # downloaded, waiting

    busy = Env(tmp_path / "b")
    busy.publish("1.1.0")
    m = busy.new_manager(can_install_now=lambda: False)
    await m.run_cycle()
    assert await busy.installer.current_version() == "1.0.0"


async def test_one_update_at_a_time_per_component_and_bad_versions_are_blocked(env):
    env.publish("1.1.0", "1.2.0")
    cands = (await env.manager.check()).candidates
    await env.manager.install(cands[0])                                    # 1.2.0 pending confirmation
    with pytest.raises(PolicyBlocked, match="awaiting confirmation"):
        await env.manager.install(cands[0])
    await env.new_manager().rollback("app", "test")
    with pytest.raises(PolicyBlocked, match="failed before"):
        await env.manager.install(cands[0])


async def test_a_component_that_is_only_reported_cannot_be_installed(tmp_path):
    env = Env(tmp_path, components={"backend": ComponentPolicy(managed_by="external")})
    env.publish("1.1.0")                                                   # serves a valid app 1.1.0
    blob = tar_gz({"x": "y"})
    r = release("backend", "2.0.0", blob)
    app = release("app", "1.1.0", env.blobs["1.1.0"], artifact=None)
    env.source.publish(Channel.STABLE, signed(manifest(Channel.STABLE, [r, app], sequence=9,
                                                       generated=env.clock.now - timedelta(hours=1)), env.signer))
    m = env.new_manager(reported=lambda: {"backend": "1.0.0"})
    result = await m.check()
    backend = next(c for c in result.candidates if c.component_id == "backend")
    assert backend.installable is False
    with pytest.raises(PolicyBlocked):
        await m.install(backend)
    await m.run_cycle()
    assert await env.installer.current_version() == "1.1.0"                 # app still updated; backend untouched


async def test_failures_back_off_instead_of_hammering(env):
    env.publish("1.1.0", tamper=b"wrong")
    for _ in range(3):
        await env.manager.run_cycle()
    st = env.manager.state.read().components["app"]
    assert st.failures["1.1.0"] == 2                                       # the 3rd cycle was skipped (retry_after)
    assert st.retry_after["1.1.0"] > env.clock.now
    env.clock.advance(hours=2)
    await env.manager.run_cycle()
    assert env.manager.state.read().components["app"].failures["1.1.0"] == 3


async def test_bootstrap_installs_a_missing_component(tmp_path):
    env = Env(tmp_path)
    plug = SlotInstaller(tmp_path / "root", "plugin:browser")
    blob = tar_gz({"plugin.json": "{}"})
    r = release("plugin:browser", "1.0.0", blob)
    env.source.serve(r.artifacts[0], blob)
    env.source.publish(Channel.STABLE, signed(manifest(Channel.STABLE, [r], generated=env.clock.now - timedelta(hours=1)),
                                              env.signer))
    m = env.new_manager(installers={"app": env.installer, "plugin:browser": plug})
    await m.run_cycle()
    assert await plug.current_version() is None                            # never installed in the background
    res = await m.bootstrap("plugin:browser")
    assert res.status == "restart_pending" and await plug.current_version() == "1.0.0"
    with pytest.raises(PolicyBlocked, match="already installed"):
        await m.bootstrap("plugin:browser")


# ---------------------------------------------------------------- ordering, loop, status
def test_dependency_order_puts_required_components_first():
    from pai_update.policy import Candidate
    mk = lambda cid, req=None: Candidate(release(cid, "2.0.0", b"x", requires=req or {}),
                                         release(cid, "2.0.0", b"x").artifacts[0], "1.0.0", Channel.STABLE)
    app, backend, agent = mk("app", {"backend": ">=2"}), mk("backend"), mk("agent", {"app": ">=2"})
    order = [c.component_id for c in UpdateManager._order([agent, app, backend])]
    assert order.index("backend") < order.index("app") < order.index("agent")
    cyc_a, cyc_b = mk("app", {"agent": ">=2"}), mk("agent", {"app": ">=2"})
    assert len(UpdateManager._order([cyc_a, cyc_b])) == 2                  # a cycle must not hang or drop items


async def test_a_dependency_installed_first_unblocks_the_next_one_in_the_same_cycle(tmp_path):
    env = Env(tmp_path)
    plug = SlotInstaller(tmp_path / "root", "plugin:browser")
    (plug.slot_path("1.0.0")).mkdir(parents=True)
    plug.adopt("1.0.0")
    a_blob = tar_gz({"bin/run": "x"}, exec_names=())
    p_blob = tar_gz({"plugin.json": "{}"})
    # the plugin needs app >= 1.1; both are updating; the app is not first in the manifest
    app11 = release("app", "1.1.0", a_blob)
    plug11 = release("plugin:browser", "1.1.0", p_blob, requires={"app": ">=1.1"})
    for r, b in ((app11, a_blob), (plug11, p_blob)):
        env.source.serve(r.artifacts[0], b)
    env.source.publish(Channel.STABLE, signed(manifest(Channel.STABLE, [plug11, app11],
                                                       generated=env.clock.now - timedelta(hours=1)), env.signer))
    m = env.new_manager(installers={"app": env.installer, "plugin:browser": plug}, restart=None)
    # app installs without a restart hook (restart_pending); the plugin stays blocked until the app is confirmed
    await m.run_cycle()
    assert await env.installer.current_version() == "1.1.0"
    assert await plug.current_version() == "1.0.0"
    await env.new_manager().confirm("app")
    await m.run_cycle()
    assert await plug.current_version() == "1.1.0"


async def test_the_background_loop_survives_errors_and_stops_on_request(env):
    stop = asyncio.Event()
    cycles = {"n": 0}

    async def tick(_):
        return None

    m = env.new_manager(sleep=tick)

    async def flaky():
        cycles["n"] += 1
        if cycles["n"] == 2:
            stop.set()
        raise RuntimeError("boom")

    m.run_cycle = flaky                                                    # type: ignore[method-assign]
    await asyncio.wait_for(m.run_forever(stop, initial_delay=0), 5)
    assert cycles["n"] == 2                                                # an exception did not end the loop


async def test_disabled_updates_do_nothing(tmp_path):
    env = Env(tmp_path, enabled=False)
    env.publish("1.1.0")
    await asyncio.wait_for(env.manager.run_forever(asyncio.Event()), 2)
    assert env.source.fetches == 0


def test_check_interval_has_jitter_and_backs_off_after_failures(env):
    lo = env.new_manager(rng=lambda: 0.0).next_delay()
    hi = env.new_manager(rng=lambda: 1.0).next_delay()
    base = env.settings.check_interval_hours * 3600
    assert lo == pytest.approx(base * 0.8) and hi == pytest.approx(base * 1.2)
    assert env.new_manager(rng=lambda: 0.5).next_delay(failures=1) == pytest.approx(120)
    assert env.new_manager(rng=lambda: 0.5).next_delay(failures=30) <= base


async def test_status_reports_everything_a_ui_needs(env):
    env.publish("1.1.0")
    await env.manager.run_cycle()
    s = await env.manager.status()
    c = s["components"]["app"]
    assert c["installed"] == "1.1.0" and c["pending"]["version"] == "1.1.0" and c["managed"] is True
    assert s["trusted_keys"] == [env.signer.key_id] and s["channel"] == "stable" and s["last_check_at"]
