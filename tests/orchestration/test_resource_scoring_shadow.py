"""Shadow-mode resource scorer (PAI-ORCH-016): the rules, the bounded log, and above all that routing never changes."""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from pai.devices.resources import sanitize_sample
from pai.orchestration.capability_router import CapabilityTarget
from pai.orchestration.device_selector import DeviceSelector
from pai.orchestration.resource_scoring import ShadowLog, score_candidates, score_device

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.server.factory import create_application


def sample(cpu=20, mem_free=0.8, battery=None, charging=True, thermal=None, metered=None, rtt=None, stale=False):
    raw = {
        "v": 1,
        "cpu": {"percent": cpu, "cores": 4},
        "memory": {"total": 1000, "available": int(1000 * mem_free)},
        "network": {"kind": "wifi", "metered": metered, "rtt_ms": rtt},
        "battery": None if battery is None else {"percent": battery, "charging": charging, "power_save": False},
        "thermal": thermal,
    }
    s = sanitize_sample(raw)
    s["stale"] = stale
    return s


# ---------------- the rules ----------------


def test_idle_beats_busy_and_reasons_explain():
    best = score_candidates(["busy", "idle"], {"busy": sample(cpu=95, mem_free=0.1), "idle": sample(cpu=5)}, {})
    assert [s.device_id for s in best] == ["idle", "busy"]
    assert {t for t, p in best[1].reasons if p < 0} == {"cpu_high", "memory_low"}


def test_battery_thermal_metered_and_rtt_are_penalties():
    s = score_device(
        "p", sample(cpu=50, mem_free=0.5, battery=10, charging=False, thermal="critical", metered=True, rtt=4000)
    )
    tags = {t for t, p in s.reasons if p < 0}
    assert {"battery_low", "thermal", "metered", "rtt_high"} <= tags
    charging = score_device("p", sample(cpu=50, mem_free=0.5, battery=10, charging=True))
    assert "battery_low" not in {t for t, _ in charging.reasons}


def test_missing_or_stale_data_is_neutral_and_flagged():
    for smp in (None, sample(cpu=99, stale=True)):
        s = score_device("d", smp)
        assert s.no_data and s.score == 0
    assert score_device("d", None, in_flight=2).score < 0  # what the server knows still counts


def test_requester_bonus_and_stable_ties():
    ranked = score_candidates(["a", "b", "c"], {}, {}, requester="c")
    assert ranked[0].device_id == "c"
    tied = score_candidates(["a", "b"], {}, {})
    assert [s.device_id for s in tied] == ["a", "b"]  # ties keep the router's order
    assert [s.device_id for s in score_candidates(["a", "a", "b"], {}, {})] == ["a", "b"]


# ---------------- the log ----------------


def test_log_is_bounded_and_counts():
    log = ShadowLog(size=5)
    for i in range(50):
        sc = score_candidates(["a", "b"], {"a": sample(cpu=95), "b": sample(cpu=5)}, {})
        log.record(f"k{i}", "files.read", sc, "a")
    assert len(log._ring) == 5 and len(log._by_key) <= 5
    s = log.summary()
    assert s["scored"] == 50 and s["disagree"] == 50 and s["agreement_pct"] == 0.0
    assert s["stressed_choice"] == 50 and s["penalties_on_router_pick"]["cpu_high"] == 50
    assert len(s["recent"]) == 5


def test_outcome_attaches_once_and_agreement_when_router_picked_best():
    log = ShadowLog()
    sc = score_candidates(["a", "b"], {"a": sample(cpu=5), "b": sample(cpu=95)}, {})
    log.record("t1", "x", sc, "a")
    log.note_outcome("t1", False, "boom", 12.0)
    log.note_outcome("t1", True)  # second note ignored
    s = log.summary()
    assert s["agree"] == 1 and s["outcomes"] == {"recorded": 1, "failed": 1}
    assert s["recent"][0]["outcome"]["error"] == "boom"


# ---------------- the selector never changes the choice ----------------


def target(dev, score=0.0):
    return CapabilityTarget(
        capability="files.read",
        plugin_id="files",
        device_id=dev,
        executor_id=f"x-{dev}",
        device_type="desktop",
        score=score,
    )


class Resources:
    def __init__(self, table):
        self.table = table

    def latest(self, d):
        return self.table.get(d)


def make(mode, table=None):
    ex = SimpleNamespace(in_flight_count=lambda d: 0)
    sel = DeviceSelector(
        device_manager=None,
        executor_manager=SimpleNamespace(get=lambda n: ex),
        capability_router=None,
        resource_routing=mode,
    )
    sel.resources = Resources(table or {})
    return sel


def pick(sel, targets, preferred=None):
    return asyncio.run(
        sel.select(
            user_id="u",
            capability="files.read",
            task_spec=SimpleNamespace(id="t1"),
            preferred_device=preferred,
            targets=targets,
        )
    )


TABLE = {"a": sample(cpu=95, mem_free=0.05), "b": sample(cpu=5)}


@pytest.mark.parametrize("mode", ["off", "shadow"])
def test_choice_is_the_routers_whatever_the_mode(mode):
    sel = make(mode, TABLE)
    assert pick(sel, [target("a"), target("b")]).device_id == "a"  # the router's order wins even if 'a' is stressed
    if mode == "shadow":
        rec = sel.shadow.summary()["recent"][0]
        assert rec["router_pick"] == "a" and rec["shadow_pick"] == "b" and rec["stressed_choice"] is True
    else:
        assert sel.shadow.summary()["decisions"] == 0


def test_a_failing_scorer_cannot_change_or_break_the_choice(monkeypatch):
    sel = make("shadow", TABLE)
    monkeypatch.setattr(
        "pai.orchestration.device_selector.score_candidates",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert pick(sel, [target("a"), target("b")]).device_id == "a"


def test_single_target_and_pinned_are_counted_not_scored():
    sel = make("shadow", TABLE)
    pick(sel, [target("a")])
    pick(sel, [target("a"), target("b")], preferred="a")
    s = sel.shadow.summary()
    assert (s["decisions"], s["single_target"], s["pinned"], s["scored"]) == (2, 1, 1, 0)


def test_outcome_is_linked_by_task_id():
    sel = make("shadow", TABLE)
    pick(sel, [target("a"), target("b")])
    sel.note_outcome("t1", {"status": "completed"}, 7.0)
    assert sel.shadow.summary()["recent"][0]["outcome"] == {"ok": True, "error": None, "run_ms": 7.0}
    sel.note_outcome("t1", SimpleNamespace(success=False, error="x"))  # already attached: ignored


def test_device_executor_counts_in_flight_per_device():
    from pai.executors.device import DeviceExecutor

    ex = DeviceExecutor(device_manager=None)
    ex._in_flight.update({"t1": ("r1", "a"), "t2": ("r2", "a"), "t3": ("r3", "b")})
    assert (ex.in_flight_count("a"), ex.in_flight_count("b"), ex.in_flight_count("c")) == (2, 1, 0)


# ---------------- HTTP ----------------


def test_admin_endpoint(tmp_path):
    app = create_application(isolated_config(tmp_path))
    with TestClient(app) as client:

        def reg(e):
            return {
                "Authorization": "Bearer "
                + client.post("/api/v1/auth/register", json={"email": e, "password": "correct-horse-1"}).json()[
                    "access_token"
                ]
            }

        admin, bob = reg("admin@example.com"), reg("bob@example.com")
        assert client.get("/api/v1/system/routing/shadow", headers=bob).status_code == 403
        body = client.get("/api/v1/system/routing/shadow", headers=admin).json()
        assert body["mode"] in ("off", "shadow", "on") and body["decisions"] == 0 and body["recent"] == []
