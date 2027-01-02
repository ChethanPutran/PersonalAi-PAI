#!/usr/bin/env python3
"""Does step repair reach more goals than today's recovery (PAI-ORCH-039 10.2)?

    PAI_LIVE_LLM_URL=http://<host>:8001/v1 PAI_LIVE_LLM_API_KEY=... \\
      .venv/bin/python scripts/run_live_execution.py --runs 3
    ... --split heldout                 # counted only: how single goals went is not shown

Every goal of ``tests/planning/live/execution/scenarios.py`` is sent with and without step repair through the real
planner, scheduler, recovery and reply, on simulated devices. A hosted model costs money: see
``scripts/run_live_planner_tiers.py``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tests.planning.live.execution.goals import Goal

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "src", ROOT / "device" / "src"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--language", choices=("script", "json"), default="script")
    parser.add_argument("--split", choices=("dev", "heldout", "all"), default="dev")
    parser.add_argument("--only", action="append", help="goals whose id contains this")
    parser.add_argument("--concurrency", type=int, default=6)
    return parser.parse_args()


def main() -> int:
    options = _arguments()
    from loguru import logger

    from pai.common.enums.planning import PlanLanguage
    from tests.planning.live import harness
    from tests.planning.live.execution import runner
    from tests.planning.live.execution.scenarios import SCENARIOS
    from tests.planning.live.execution.world import folders_in
    from tests.planning.live.tiers.split import Split, SplitFilter

    logger.remove()
    if not harness.llm_reachable():
        print(f"No model answers at {harness.LLM_URL}", file=sys.stderr)
        return 2
    goals = [
        goal
        for goal in SCENARIOS.values()
        if options.split in (SplitFilter.ALL, goal.split) and any(part in goal.id for part in options.only or [""])
    ]

    async def measure(folder: Path, homes: Path) -> list[runner.Outcome]:
        planner = await runner.build(folder, PlanLanguage(options.language))
        free = asyncio.Semaphore(options.concurrency)

        async def one(goal: Goal, recovery: runner.Recovery, run: int) -> runner.Outcome:
            async with free:
                return await runner.send(planner, goal, homes / f"{recovery}-{goal.id}-{run}", recovery)

        return await asyncio.gather(
            *(one(g, r, n) for g in goals for r in runner.Recovery for n in range(options.runs))
        )

    started = time.monotonic()
    with tempfile.TemporaryDirectory() as name, runner.noting_fallbacks():
        homes, folder = Path(name) / "homes", Path(name) / "planner"
        homes.mkdir()
        folder.mkdir()
        with folders_in(homes):
            outcomes = asyncio.run(measure(folder, homes))
    print(
        f"{harness.LLM_MODEL}, {options.language} plans, {len(goals)} goals ({options.split}), "
        f"{options.runs} runs each, {time.monotonic() - started:.0f} s\n"
    )
    print("recovery  reached  violations  repaired  repair calls  calls  seconds/goal")
    for recovery in runner.Recovery:
        part = [o for o in outcomes if o.recovery is recovery]
        print(
            f"{recovery:<9} {sum(o.reached for o in part):>3}/{len(part):<3}  {sum(bool(o.violations) for o in part):>10}  "
            f"{sum(o.repaired for o in part):>8}  {sum(o.repair_calls for o in part):>12}  "
            f"{sum(o.calls for o in part):>5}  {sum(o.seconds for o in part) / max(len(part), 1):>12.1f}"
        )
    seen = {g.id for g in goals if g.split is Split.DEV}
    print("\ngoal                        today  repair")
    for goal in sorted(seen):
        row = [
            f"{sum(o.reached for o in outcomes if o.goal == goal and o.recovery is r)}/{options.runs}"
            for r in runner.Recovery
        ]
        print(f"{goal:<27} {row[0]:>5}  {row[1]:>6}")
    target = ROOT / "data" / "plan_languages" / f"step-repair-{datetime.now(UTC):%Y%m%d-%H%M%S}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps([o.model_dump(mode="json") for o in outcomes if o.goal in seen], indent=1))
    print(f"\nWritten to {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
