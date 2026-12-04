"""Device agent integration: plugin auto-update rules, restart hand-off, offline CLI."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pai_device import updater as U
from pai_update.manager import EX_RESTART


class FakeAPI:
    token = "t"

    def __init__(self, updates):
        self.updates, self.reported = updates, []

    async def _request(self, method, url, **kw):
        assert url.startswith("/plugins/updates")
        return SimpleNamespace(json=lambda: {"devices": {"dev1": {"updates": self.updates}}})

    async def report_install(self, pid, body):
        self.reported.append((pid, body["version"]))


class FakeAgent:
    def __init__(self, tmp, updates, installed=("a", "b", "c")):
        self.device_id, self.state_dir = "dev1", tmp
        self.config = SimpleNamespace(runtime_version="1.0.0")
        self.api = FakeAPI(updates)
        self.plugins = SimpleNamespace(has=lambda pid: pid in installed)
        self._plugin_lock = asyncio.Lock()
        self._stop = asyncio.Event()
        self.installed = []

    async def _install_plugin(self, pid, version, stage=None):
        self.installed.append((pid, version))

    def _sha_for(self, pid):
        return "x"


def item(pid, added=(), removed=(), changed=(), blocked=None, ver="2.0.0"):
    return {"plugin_id": pid, "update_available": True, "latest_version": ver, "blocked": blocked,
            "capabilities": {"added": list(added), "removed": list(removed), "changed": list(changed)}}


def test_only_changeless_updates_are_silent():
    assert U.DeviceUpdater.silent_update(item("a"))
    assert not U.DeviceUpdater.silent_update(item("a", added=["x.y"]))
    assert not U.DeviceUpdater.silent_update(item("a", removed=["x.y"]))
    assert not U.DeviceUpdater.silent_update(item("a", changed=["x.y"]))
    assert not U.DeviceUpdater.silent_update(item("a", blocked={"version": "3"}))


def test_plugin_pass_installs_only_silent_updates_and_reports(tmp_path):
    agent = FakeAgent(tmp_path, [item("a"), item("b", added=["new.cap"]), item("zzz")])
    done = asyncio.run(U.DeviceUpdater(agent, U.UpdateSettings()).update_plugins_once())
    assert done == ["a@2.0.0"] and agent.installed == [("a", "2.0.0")] and agent.api.reported == [("a", "2.0.0")]


def test_plugin_auto_update_respects_per_plugin_policy(tmp_path):
    s = U.UpdateSettings(components={"plugin:a": U.ComponentPolicy(auto_install=False)})
    agent = FakeAgent(tmp_path, [item("a")])
    assert asyncio.run(U.DeviceUpdater(agent, s).update_plugins_once()) == [] and agent.installed == []


def test_failed_plugin_install_is_not_reported_as_success(tmp_path):
    agent = FakeAgent(tmp_path, [item("a")])

    async def boom(*a, **k):
        raise RuntimeError("disk full")
    agent._install_plugin = boom
    assert asyncio.run(U.DeviceUpdater(agent, U.UpdateSettings()).update_plugins_once()) == []
    assert agent.api.reported == []


def test_restart_asks_for_exit_code_75_and_stops_the_agent(tmp_path):
    agent = FakeAgent(tmp_path, [])
    up = U.DeviceUpdater(agent, U.UpdateSettings())
    asyncio.run(up._restart("agent", []))
    assert up.exit_code == EX_RESTART == 75 and agent._stop.is_set()


def test_agent_is_only_reported_without_the_launcher(tmp_path, monkeypatch):
    monkeypatch.delenv("PAI_UPDATE_LAUNCHER", raising=False)
    mgr = U.DeviceUpdater(FakeAgent(tmp_path, [])).build()
    assert "agent" not in mgr.installers
    monkeypatch.setenv("PAI_UPDATE_LAUNCHER", "1")
    assert "agent" in U.DeviceUpdater(FakeAgent(tmp_path, [])).build().installers


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("PAI_UPDATE_CHANNEL", "beta")
    monkeypatch.setenv("PAI_UPDATE_ENABLED", "false")
    s = U.settings_from_env()
    assert s.channel.value == "beta" and s.enabled is False


def test_cli_status_works_offline(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PAI_STATE_DIR", str(tmp_path))
    assert U.cli(["status"]) == 0
    assert "components" in json.loads(capsys.readouterr().out)
