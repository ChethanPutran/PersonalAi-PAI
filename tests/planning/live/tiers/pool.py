"""Planners for the tiers, one per (fleet, retrieval mode, staged planning) so scenarios can run concurrently.

`staged_planning` is an attribute of the decomposer, so two scenarios that differ in it must not share a planner.
A fleet variant is a subset of the fake fleet (`fleet.FLEET`: server, laptop, phone) or a fleet without a plugin.
"""

from __future__ import annotations

import asyncio
import tempfile
from collections.abc import Callable
from pathlib import Path

from pai.planning.planner import Planner
from tests.planning.live import fleet, harness
from tests.planning.live.tiers import metering


def _only(*keys: str) -> tuple:
    return tuple(d for d in fleet.FLEET if d[0] in {fleet.BY_KEY[k] for k in keys})


def _without(*plugins: str) -> tuple:
    return tuple((*d[:3], tuple(p for p in d[3] if p not in plugins), *d[4:]) for d in fleet.FLEET)


#: name -> the devices of the variant
FLEETS: dict[str, Callable[[], tuple]] = {
    "default": lambda: fleet.FLEET,
    "solo_laptop": lambda: _only("laptop"),
    "server_and_phone": lambda: _only("server", "phone"),
    "no_shell": lambda: _without("shell", "shell_server"),
}


def devices_of(name: str) -> tuple:
    return FLEETS[name]()


def user_plugins_of(name: str) -> frozenset[str]:
    return frozenset(fleet.BUILTIN_FAMILIES | {p for d in devices_of(name) for p in d[3]})


class PlannerPool:
    """Builds each planner once, on first use (the build reads every manifest, so it is not free)."""

    def __init__(self) -> None:
        self._planners: dict[tuple[str, str, bool], Planner] = {}
        self._lock = asyncio.Lock()
        self._tmp = tempfile.TemporaryDirectory(prefix="live_tiers_")

    async def get(self, fleet_name: str, retrieval: str, staged: bool) -> Planner:
        key = (fleet_name, retrieval, staged)
        async with self._lock:
            if key not in self._planners:
                tmp = Path(self._tmp.name) / f"p{len(self._planners)}"
                tmp.mkdir()
                planner = await harness.build_planner(
                    tmp, devices=devices_of(fleet_name), user_plugins=user_plugins_of(fleet_name), retrieval=retrieval
                )
                planner.goal_decomposer.folder_facts = fleet.folder_facts
                metering.attach(planner.goal_decomposer.llm)  # count the planner's model calls per run
                planner.goal_decomposer.staged_planning = staged  # what orchestrator.staged_planning sets
                self._planners[key] = planner
            return self._planners[key]
