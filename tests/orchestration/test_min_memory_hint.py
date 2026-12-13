"""``minMemoryMb``: a capability that needs memory prefers a device that reports it free; never excludes one."""

import asyncio
from types import SimpleNamespace

from pai.devices.resources import sanitize_sample
from pai.orchestration.capability_router import CapabilityTarget
from pai.orchestration.device_selector import DeviceSelector
from pai.orchestration.resource_scoring import ACT_MARGIN, score_candidates, score_device
from pai.tasks.manager import TaskManager

GIB = 1024**3


def sample(avail_gib, cpu=20, total_gib=16):
    s = sanitize_sample(
        {
            "v": 1,
            "cpu": {"percent": cpu, "cores": 4},
            "memory": {"total": total_gib * GIB, "available": int(avail_gib * GIB)},
            "network": {"kind": "wifi"},
        }
    )
    s["stale"] = False
    return s


def tags(scored):
    return {t for t, _ in scored.reasons}


def test_a_device_with_less_free_memory_than_needed_is_penalized_and_the_roomy_one_wins():
    table = {"tight": sample(1), "roomy": sample(10)}
    ranked = score_candidates(["tight", "roomy"], table, {}, min_memory_mb=4096)
    assert [s.device_id for s in ranked] == ["roomy", "tight"]
    assert "memory_short" in tags(ranked[1]) and "memory_short" not in tags(ranked[0])


def test_nothing_changes_for_a_capability_that_declares_no_minimum():
    table = {"tight": sample(1), "roomy": sample(10)}
    plain = score_candidates(["tight", "roomy"], table, {})
    assert all("memory_short" not in tags(s) for s in plain)
    assert (
        score_device("tight", table["tight"]).score == score_device("tight", table["tight"], min_memory_mb=None).score
    )


def test_enough_memory_is_not_a_bonus_and_an_unknown_device_is_neutral():
    ok = score_device("a", sample(10), min_memory_mb=4096)
    assert "memory_short" not in tags(ok)
    assert score_device("a", sample(10)).score == ok.score
    unknown = score_device("u", None, min_memory_mb=4096)
    assert unknown.no_data and unknown.score == 0  # not reported = unknown, not worse


def target(dev):
    return CapabilityTarget(
        capability="x.y", plugin_id="p", device_id=dev, executor_id=f"x-{dev}", device_type="desktop"
    )


class Resources:
    def __init__(self, table):
        self.table = table

    def latest(self, d):
        return self.table.get(d)


def select(mode, table, **kw):
    ex = SimpleNamespace(in_flight_count=lambda d: 0)
    sel = DeviceSelector(
        device_manager=None,
        executor_manager=SimpleNamespace(get=lambda n: ex),
        capability_router=None,
        resource_routing=mode,
    )
    sel.resources = Resources(table)
    return asyncio.run(
        sel.select(
            user_id="u",
            capability="x.y",
            task_spec=SimpleNamespace(id="t"),
            targets=[target("tight"), target("roomy")],
            **kw,
        )
    )


def test_in_on_mode_the_selector_moves_a_memory_hungry_task_off_the_tight_device():
    # Same free FRACTION (50%), so the general memory rule cannot tell them apart: only the absolute need can.
    table = {"tight": sample(2, total_gib=4), "roomy": sample(32, total_gib=64)}
    assert select("on", table, min_memory_mb=8192).device_id == "roomy"
    assert select("on", table).device_id == "tight"  # no hint: the router's pick stands
    assert select("shadow", table, min_memory_mb=8192).device_id == "tight"  # shadow only records
    assert 50.0 >= ACT_MARGIN


def _spec(**kw):
    cap = SimpleNamespace(**kw)
    return SimpleNamespace(get_capability=lambda c: cap)


def test_the_task_manager_passes_only_the_hints_the_manifest_declares():
    hint = TaskManager._gpu_hint
    assert hint("c", _spec()) == {}
    assert hint("c", _spec(needsGpu=True)) == {"needs_gpu": True}
    assert hint("c", _spec(minMemoryMb=2048)) == {"min_memory_mb": 2048}
    assert hint("c", _spec(needsGpu=True, minMemoryMb=2048)) == {"needs_gpu": True, "min_memory_mb": 2048}
    for bad in (0, -5, True, "big", None, 1.5):
        assert hint("c", _spec(minMemoryMb=bad)) == {}
    assert hint(None, _spec(minMemoryMb=1)) == {} and hint("c", None) == {}
