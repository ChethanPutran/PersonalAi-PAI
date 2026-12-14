"""resource_routing: on / needsGpu: acting on the scorer, only when it is clearly better, and never beyond what was offered."""

import asyncio
from types import SimpleNamespace

import pytest

from pai.devices.resources import sanitize_sample
from pai.orchestration.capability_router import CapabilityTarget
from pai.orchestration.device_selector import DeviceSelector
from pai.orchestration.resource_scoring import ACT_MARGIN, score_candidates, score_device


def sample(cpu=20, mem_free=0.8, gpus=None):
    raw = {
        "v": 1,
        "cpu": {"percent": cpu, "cores": 4},
        "memory": {"total": 1000, "available": int(1000 * mem_free)},
        "network": {"kind": "wifi"},
        "gpus": gpus or [],
    }
    s = sanitize_sample(raw)
    s["stale"] = False
    return s


def gpu(util):
    return {"name": "RTX", "util": util, "mem_total": 8_000_000_000, "mem_used": 1_000_000_000}


def target(dev):
    return CapabilityTarget(
        capability="files.read", plugin_id="files", device_id=dev, executor_id=f"x-{dev}", device_type="desktop"
    )


class Resources:
    def __init__(self, table):
        self.table = table

    def latest(self, d):
        return self.table.get(d)


def make(mode, table):
    ex = SimpleNamespace(in_flight_count=lambda d: 0)
    sel = DeviceSelector(
        device_manager=None,
        executor_manager=SimpleNamespace(get=lambda n: ex),
        capability_router=None,
        resource_routing=mode,
    )
    sel.resources = Resources(table)
    return sel


def pick(sel, targets, preferred=None, needs_gpu=False):
    return asyncio.run(
        sel.select(
            user_id="u",
            capability="files.read",
            task_spec=SimpleNamespace(id="t1"),
            preferred_device=preferred,
            targets=targets,
            needs_gpu=needs_gpu,
        )
    )


STRESSED_FIRST = {"a": sample(cpu=95, mem_free=0.05), "b": sample(cpu=5)}


# ---------------------------------------------------------------- acting


def test_on_switches_from_a_stressed_first_choice_to_a_clearly_better_device():
    sel = make("on", STRESSED_FIRST)
    ta, tb = target("a"), target("b")
    chosen = pick(sel, [ta, tb])
    assert chosen is tb  # one of the targets it was offered, not a copy
    rec = sel.shadow.summary()["recent"][0]
    assert rec["router_pick"] == "a" and rec["shadow_pick"] == "b" and rec["acted"] is True


def test_a_small_difference_keeps_the_routers_choice():
    close = {"a": sample(cpu=45), "b": sample(cpu=38)}  # a few points apart, far below the margin
    scored = score_candidates(["a", "b"], close, {})
    assert 0 < scored[0].score - scored[1].score < ACT_MARGIN
    sel = make("on", close)
    assert pick(sel, [target("a"), target("b")]).device_id == "a"
    assert sel.shadow.summary()["recent"][0]["acted"] is False


@pytest.mark.parametrize("table", [{}, {"b": sample(cpu=5)}])  # no data at all / data only for the OTHER device
def test_it_never_acts_without_real_data_about_the_better_device(table):
    assert pick(make("on", table), [target("a"), target("b")]).device_id == "a"


def test_a_pinned_device_and_a_single_target_are_never_overridden():
    sel = make("on", STRESSED_FIRST)
    assert pick(sel, [target("a"), target("b")], preferred="a").device_id == "a"
    assert pick(sel, [target("a")]).device_id == "a"


@pytest.mark.parametrize("mode", ["off", "shadow"])
def test_off_and_shadow_never_act_even_when_the_gap_is_huge(mode):
    assert pick(make(mode, STRESSED_FIRST), [target("a"), target("b")]).device_id == "a"


def test_a_failing_scorer_cannot_break_or_change_the_choice_in_on_mode(monkeypatch):
    sel = make("on", STRESSED_FIRST)
    monkeypatch.setattr(
        "pai.orchestration.device_selector.score_candidates",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert pick(sel, [target("a"), target("b")]).device_id == "a"


# ---------------------------------------------------------------- the GPU rule


def test_a_gpu_capability_prefers_an_idle_gpu_over_a_busy_one_over_none():
    table = {"nogpu": sample(cpu=5), "busy": sample(cpu=5, gpus=[gpu(95)]), "idle": sample(cpu=5, gpus=[gpu(5)])}
    ranked = score_candidates(["nogpu", "busy", "idle"], table, {}, needs_gpu=True)
    assert [s.device_id for s in ranked] == ["idle", "busy", "nogpu"]
    tags = {t for t, _ in ranked[2].reasons}
    assert "no_gpu" in tags and {"gpu_present", "gpu_idle"} <= {t for t, _ in ranked[0].reasons}


def test_gpus_are_ignored_unless_the_capability_needs_one():
    table = {"a": sample(cpu=60), "g": sample(cpu=5, gpus=[gpu(5)])}
    plain = score_candidates(["a", "g"], table, {})
    assert all(t not in {"gpu_present", "gpu_idle", "gpu_busy", "no_gpu"} for s in plain for t, _ in s.reasons)
    assert score_device("a", table["a"], needs_gpu=False).score == score_device("a", table["a"]).score


def test_a_device_without_data_is_neutral_for_a_gpu_capability_not_penalized():
    s = score_device("unknown", None, needs_gpu=True)
    assert s.no_data and s.score == 0


def test_on_mode_sends_a_gpu_capability_to_the_device_that_has_one():
    table = {"cpu_only": sample(cpu=5), "gpu_box": sample(cpu=30, gpus=[gpu(10)])}
    sel = make("on", table)
    assert pick(sel, [target("cpu_only"), target("gpu_box")], needs_gpu=True).device_id == "gpu_box"
    assert (
        pick(sel, [target("cpu_only"), target("gpu_box")], needs_gpu=False).device_id == "cpu_only"
    )  # the router's pick stands


def test_without_targets_the_selector_asks_the_router():
    # ISS-0148: the default used to be () so the router was never asked.
    asked = []

    async def resolve(**kw):
        asked.append(kw["capability"])
        return [target("a")]

    sel = make("off", {})
    sel.capability_router = SimpleNamespace(resolve=resolve)
    chosen = asyncio.run(sel.select(user_id="u", capability="files.read", task_spec=SimpleNamespace(id="t1")))
    assert asked == ["files.read"] and chosen.device_id == "a"
