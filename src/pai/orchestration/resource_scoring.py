"""Shadow-mode resource scorer (design: design_docs/01_orchestration/resource_aware_routing.md, PAI-ORCH-016).

Given the devices that could run a capability and what each last reported (CPU, memory, battery, network ...), say which one
the figures favour and why. Pure: no I/O, never excludes a device, never changes routing. ``ShadowLog`` keeps a BOUNDED ring
of recent decisions plus counters, so the scorer's pick can be compared with the router's pick (and later with the outcome).
"""

from __future__ import annotations

import time
from collections import Counter, deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

#: Weights of each rule (score points). One dict, so a later tuning pass touches one place.
WEIGHTS: dict[str, float] = {
    "cpu": 30.0,  # headroom around 50% busy: idle = +30, saturated = -30
    "memory": 20.0,  # available fraction around 50%
    "battery_low": 40.0,  # not charging and under 20%
    "power_save": 10.0,
    "thermal": 20.0,  # severe; critical counts double
    "metered": 5.0,
    "rtt": 10.0,  # scales up to 2 s round trip to PAI
    "task": 8.0,  # per task already running there (PAI's own, counted server side)
    "requester": 5.0,  # the device that asked is a candidate: saves a hop
    # Only for a capability that declares needsGpu:
    "gpu_present": 20.0,  # a GPU is reported
    "gpu": 25.0,  # headroom around 50% busy on the least busy GPU
    "no_gpu": 60.0,  # data says the device has no GPU at all
    # Only for a capability that declares minMemoryMb:
    "memory_short": 50.0,  # the device reports less available memory than the capability needs
}
CPU_BUSY_PCT = 50.0  # above this the CPU counts as busy (below: idle)
MEMORY_FREE_FRACTION_MID = 0.5
GPU_BUSY_PCT = 50.0
BATTERY_LOW_PCT = 20.0
#: A pick this many points better than the router's pick, while the router's pick carries a penalty, is a "stressed choice".
STRESSED_GAP = 15.0
#: In ``resource_routing: on`` the scorer's pick replaces the router's only when it scores at least this much better and
#: both have fresh data: a small difference is noise, and the router's order (preferred device, device type) stands.
ACT_MARGIN = 10.0


@dataclass
class Scored:
    device_id: str
    score: float
    no_data: bool
    reasons: list[tuple[str, float]] = field(default_factory=list)  # (tag, points); negative = a penalty

    def view(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "score": round(self.score, 1),
            "no_data": self.no_data,
            "reasons": [{"tag": t, "points": round(p, 1)} for t, p in self.reasons],
        }


def score_device(
    device_id: str,
    sample: dict[str, Any] | None,
    in_flight: int = 0,
    is_requester: bool = False,
    weights: dict[str, float] | None = None,
    needs_gpu: bool = False,
    min_memory_mb: int | None = None,
) -> Scored:
    """Score one device. ``sample`` is the service's ``latest()`` (sanitized, with ``stale``) or None."""
    w = {**WEIGHTS, **(weights or {})}
    reasons: list[tuple[str, float]] = []
    usable = sample is not None and not sample.get("stale")
    if usable:
        cpu = sample["cpu"]["percent"]
        if cpu is None and sample["cpu"].get("load1") is not None and sample["cpu"].get("cores"):
            cpu = min(100.0, 100.0 * sample["cpu"]["load1"] / sample["cpu"]["cores"])
        if cpu is not None:
            reasons.append(
                ("cpu_high" if cpu > CPU_BUSY_PCT else "cpu_idle", w["cpu"] * (CPU_BUSY_PCT - cpu) / CPU_BUSY_PCT)
            )
        m = sample["memory"]
        if m.get("total") and m.get("available") is not None:
            reasons.append(
                (
                    "memory_low" if m["available"] / m["total"] < MEMORY_FREE_FRACTION_MID else "memory_free",
                    w["memory"] * (m["available"] / m["total"] - MEMORY_FREE_FRACTION_MID) * 2,
                )
            )
        b = sample.get("battery")
        if b:
            if b.get("charging") is not True and b["percent"] < BATTERY_LOW_PCT:
                reasons.append(("battery_low", -w["battery_low"]))
            if b.get("power_save"):
                reasons.append(("power_save", -w["power_save"]))
        t = sample.get("thermal")
        if t in ("severe", "critical"):
            reasons.append(("thermal", -w["thermal"] * (2 if t == "critical" else 1)))
        n = sample["network"]
        if n.get("metered"):
            reasons.append(("metered", -w["metered"]))
        if n.get("rtt_ms") is not None:
            reasons.append(("rtt_high", -w["rtt"] * min(n["rtt_ms"] / 2000.0, 1.0)))
        if min_memory_mb and m.get("available") is not None and m["available"] < min_memory_mb * 1024 * 1024:
            reasons.append(("memory_short", -w["memory_short"]))  # reports less free memory than the capability needs
        if needs_gpu:
            gpus = sample.get("gpus") or []
            if gpus:
                reasons.append(("gpu_present", w["gpu_present"]))
                utils = [g["util"] for g in gpus if isinstance(g, dict) and g.get("util") is not None]
                if utils:
                    free = min(utils)
                    reasons.append(
                        (
                            "gpu_busy" if free > GPU_BUSY_PCT else "gpu_idle",
                            w["gpu"] * (GPU_BUSY_PCT - free) / GPU_BUSY_PCT,
                        )
                    )
            else:
                reasons.append(("no_gpu", -w["no_gpu"]))  # the device reports, and it has none
    if in_flight:
        reasons.append(("busy", -w["task"] * in_flight))  # known to the server whatever the device reported
    if is_requester:
        reasons.append(("requester", w["requester"]))
    return Scored(device_id, sum(p for _, p in reasons), not usable, reasons)


def score_candidates(
    device_ids: Sequence[str],
    samples: dict[str, dict[str, Any] | None],
    in_flight: dict[str, int],
    requester: str | None = None,
    weights: dict[str, float] | None = None,
    needs_gpu: bool = False,
    min_memory_mb: int | None = None,
) -> list[Scored]:
    """Scores for each distinct device, best first (ties keep the router's order: ``sorted`` is stable)."""
    seen: list[str] = []
    for d in device_ids:
        if d not in seen:
            seen.append(d)
    scored = [
        score_device(d, samples.get(d), in_flight.get(d, 0), d == requester, weights, needs_gpu, min_memory_mb)
        for d in seen
    ]
    return sorted(scored, key=lambda s: -s.score)


class ShadowLog:
    """Counters and the last ``size`` free decisions (bounded: leak tests watch memory growth)."""

    def __init__(self, size: int = 500) -> None:
        self._ring: deque[dict[str, Any]] = deque(maxlen=size)
        self._by_key: dict[str, dict[str, Any]] = {}
        self.counters: Counter[str] = Counter()
        self.penalties: Counter[str] = Counter()  # tags carried by the router's pick (all free decisions)
        self.started_at = time.time()

    def count(self, name: str) -> None:
        self.counters[name] += 1

    def record(self, key: str, capability: str, scored: list[Scored], router_pick: str) -> dict[str, Any]:
        by_id = {s.device_id: s for s in scored}
        chosen, best = by_id.get(router_pick), scored[0]
        agrees = best.device_id == router_pick or (chosen is not None and chosen.score >= best.score)
        stressed = bool(chosen) and any(p < 0 for _, p in chosen.reasons) and best.score - chosen.score >= STRESSED_GAP
        self.counters["scored"] += 1
        self.counters["agree" if agrees else "disagree"] += 1
        if any(s.no_data for s in scored):
            self.counters["some_no_data"] += 1
        if all(s.no_data for s in scored):
            self.counters["all_no_data"] += 1
        if stressed:
            self.counters["stressed_choice"] += 1
        for tag, pts in chosen.reasons if chosen else []:
            if pts < 0:
                self.penalties[tag] += 1
        rec = {
            "at": time.time(),
            "capability": capability,
            "router_pick": router_pick,
            "shadow_pick": best.device_id,
            "agrees": agrees,
            "stressed_choice": stressed,
            "acted": False,
            "candidates": [s.view() for s in scored],
            "outcome": None,
        }
        if len(self._ring) == self._ring.maxlen and self._ring:
            old = self._ring[0]
            self._by_key.pop(old.get("_key", ""), None)  # keep the index as bounded as the ring
        rec["_key"] = key
        self._ring.append(rec)
        self._by_key[key] = rec
        return rec

    def note_outcome(self, key: str, ok: bool, error: str | None = None, run_ms: float | None = None) -> None:
        rec = self._by_key.get(key)
        if rec is not None and rec["outcome"] is None:
            rec["outcome"] = {"ok": bool(ok), "error": (error or "")[:120] or None, "run_ms": run_ms}

    def summary(self, last: int = 50) -> dict[str, Any]:
        c = self.counters
        decisions = c["total"]
        scored = c["scored"]
        out_ok = [r["outcome"] for r in self._ring if r["outcome"]]
        return {
            "since": self.started_at,
            "decisions": decisions,
            "single_target": c["single_target"],
            "pinned": c["pinned"],
            "scored": scored,
            "free_choice_pct": round(100.0 * scored / decisions, 1) if decisions else None,
            "agree": c["agree"],
            "disagree": c["disagree"],
            "agreement_pct": round(100.0 * c["agree"] / scored, 1) if scored else None,
            "some_no_data": c["some_no_data"],
            "all_no_data": c["all_no_data"],
            "stressed_choice": c["stressed_choice"],
            "penalties_on_router_pick": dict(self.penalties.most_common(8)),
            "outcomes": {"recorded": len(out_ok), "failed": sum(1 for o in out_ok if not o["ok"])},
            "recent": [{k: v for k, v in r.items() if k != "_key"} for r in list(self._ring)[-last:]][::-1],
        }
