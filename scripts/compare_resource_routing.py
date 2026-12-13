"""Compare the router's pick with the resource scorer's pick on a seeded, synthetic fleet (no server, no network).

``resource_routing: on`` lets the scorer replace the router's first target only when it scores ACT_MARGIN better and both
have fresh data. This replays N random decisions over small fleets and reports how often that happens and what the
replaced pick looked like. It is a model of the policy, NOT field data: compare the live ``/system/routing/shadow``
numbers (agreement, stressed_choice, outcomes) before trusting it. Usage: ``python scripts/compare_resource_routing.py [N] [seed]``.
"""

from __future__ import annotations

import random
import sys
from typing import Any

from pai.orchestration.resource_scoring import ACT_MARGIN, score_candidates


def _sample(rng: random.Random, gpu: bool) -> dict[str, Any]:
    stressed = rng.random() < 0.3
    cpu = rng.uniform(75, 100) if stressed else rng.uniform(2, 60)
    return {
        "stale": False,
        "cpu": {"percent": cpu, "cores": 8},
        "memory": {"total": 16, "available": 16 * (rng.uniform(0.05, 0.3) if stressed else rng.uniform(0.3, 0.9))},
        "battery": rng.choice(
            [None, {"percent": rng.uniform(5, 100), "charging": rng.random() < 0.5, "power_save": False}]
        ),
        "thermal": rng.choice([None, None, None, "severe"]),
        "network": {"metered": rng.random() < 0.2, "rtt_ms": rng.uniform(5, 800)},
        "gpus": [{"util": rng.uniform(0, 100)}] if gpu else [],
    }


def _bad(s: dict[str, Any], in_flight: int) -> bool:
    """A pick a person would call poor: saturated CPU, starving memory, dying battery, hot, or already busy."""
    b = s.get("battery")
    return (
        s["cpu"]["percent"] > 85
        or s["memory"]["available"] / s["memory"]["total"] < 0.15
        or in_flight >= 3
        or s.get("thermal") == "severe"
        or bool(b and not b["charging"] and b["percent"] < 20)
    )


def compare(n: int = 2000, seed: int = 7) -> dict[str, Any]:
    rng = random.Random(seed)
    changed = router_bad = scorer_bad = router_bad_changed = 0
    for _ in range(n):
        k = rng.randint(2, 4)
        gpu_needed = rng.random() < 0.2
        ids = [f"d{i}" for i in range(k)]
        samples = {d: (None if rng.random() < 0.1 else _sample(rng, gpu_needed and rng.random() < 0.6)) for d in ids}
        load = {d: rng.choice([0, 0, 1, 3]) for d in ids}
        scored = score_candidates(ids, samples, load, requester=None, needs_gpu=gpu_needed)
        pick = ids[0]  # the router's order stands unless the scorer acts
        by = {s.device_id: s for s in scored}
        best = scored[0]
        final = pick
        if (
            best.device_id != pick
            and not best.no_data
            and not by[pick].no_data
            and best.score - by[pick].score >= ACT_MARGIN
        ):
            final = best.device_id
        rb = samples[pick] is not None and _bad(samples[pick], load[pick])
        sb = samples[final] is not None and _bad(samples[final], load[final])
        changed += final != pick
        router_bad += rb
        scorer_bad += sb
        router_bad_changed += rb and final != pick
    return {
        "decisions": n,
        "changed": changed,
        "changed_pct": round(100 * changed / n, 1),
        "router_poor_picks": router_bad,
        "scorer_poor_picks": scorer_bad,
        "poor_picks_fixed": router_bad_changed,
    }


if __name__ == "__main__":
    args: list[str] = sys.argv[1:]
    print(compare(int(args[0]) if args else 2000, int(args[1]) if len(args) > 1 else 7))
