"""Device-side resource reporting: the collector's output matches the contract, nothing leaks beyond aggregates,
and the heartbeat carries figures only while the owner's switch is on."""
import asyncio

import pytest

psutil = pytest.importorskip("psutil")

from pai_device.agent.agent import DeviceAgent  # noqa: E402
from pai_device.resources import ResourceCollector  # noqa: E402


def test_sample_follows_the_contract(tmp_path):
    c = ResourceCollector(disk_path=tmp_path, tasks=lambda: 2)
    c.sample()                                   # primes the network and CPU deltas
    s = c.sample(rtt_ms=12.5)
    assert s["v"] == 1 and s["sampled_at"].endswith("+00:00")
    assert s["memory"]["total"] >= s["memory"]["available"] > 0
    assert s["disk"]["total"] >= s["disk"]["free"]
    assert s["network"]["rtt_ms"] == 12.5 and s["pai"]["tasks_running"] == 2
    assert isinstance(s["gpus"], list)
    flat = repr(s)
    assert str(tmp_path) not in flat             # no paths, process names or command lines leave the device


def test_profile_is_static_hardware(tmp_path):
    p = ResourceCollector(disk_path=tmp_path).profile()
    assert p["cores"] and p["ram_total"] and "gpus" in p and isinstance(p["has_battery"], bool)


def test_a_failing_probe_never_raises(tmp_path, monkeypatch):
    c = ResourceCollector(disk_path=tmp_path)
    monkeypatch.setattr(psutil, "virtual_memory", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert c.sample() is None


def _agent(tmp_path, on=True):
    a = object.__new__(DeviceAgent)
    a.device_switches = {"allow_resource_reporting": on}
    a._resources = ResourceCollector(disk_path=tmp_path)
    a._rtt_ms = 7.0
    return a


def test_heartbeat_carries_figures_only_while_sharing(tmp_path):
    a = _agent(tmp_path)
    first = asyncio.run(a._resource_extra(0))
    assert "resources" in first and "profile" in first                    # the first beat also carries the profile
    assert first["resources"]["network"]["rtt_ms"] == 7.0
    assert "profile" not in asyncio.run(a._resource_extra(1))             # then only every PROFILE_EVERY_BEATS
    assert "profile" in asyncio.run(a._resource_extra(DeviceAgent.PROFILE_EVERY_BEATS))
    a.device_switches["allow_resource_reporting"] = False
    assert asyncio.run(a._resource_extra(0)) == {}


def test_switch_frames_default_to_on(tmp_path):
    a = _agent(tmp_path)
    asyncio.run(DeviceAgent._apply_device_switches(a, {"allow_resource_reporting": False}))
    assert a.device_switches["allow_resource_reporting"] is False
    asyncio.run(DeviceAgent._apply_device_switches(a, {"allow_resource_reporting": True}))
    assert a.device_switches["allow_resource_reporting"] is True
