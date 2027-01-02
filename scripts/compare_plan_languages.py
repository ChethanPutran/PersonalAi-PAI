#!/usr/bin/env python3
"""Compare plans written as scripts with JSON plans by what is done in the end (PAI-ORCH-046, section 4.2).

    PAI_LIVE_LLM_URL=http://<host>:8001/v1 PAI_LIVE_LLM_API_KEY=... \\
      .venv/bin/python scripts/compare_plan_languages.py --runs 5          # the development goals, both languages
    ... --language script --only copy_biggest --only rename_each           # some goals, one language
    ... --split heldout                                                    # counted only: how they went is not shown

Every goal is planned by the real planner, run on simulated devices (``tests/planning/live/execution/world.py``) and
answered by the real reply step; then the end state and the answer are checked. A hosted model costs money: see
``PAI_LIVE_LLM_PROVIDER`` in ``scripts/run_live_planner_tiers.py``. The result goes to ``data/plan_languages/`` (not in
git) and never holds the key.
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
    from tests.planning.live.execution.runner import Outcome

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "src", ROOT / "device" / "src"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", type=int, default=3, help="how often each goal is sent in each language")
    parser.add_argument("--language", choices=("script", "json"), action="append", help="default: both, one by one")
    parser.add_argument("--split", choices=("dev", "heldout", "all"), default="dev")
    parser.add_argument("--only", action="append", help="goals whose id contains this")
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--label", default="run")
    parser.add_argument("--details", action="store_true", help="also show why development goals were missed")
    return parser.parse_args()


async def _compare(goals: list[Goal], options: argparse.Namespace) -> list[Outcome]:
    from pai.common.enums.planning import PlanLanguage
    from tests.planning.live.execution import runner
    from tests.planning.live.execution.report import LANGUAGES
    from tests.planning.live.execution.world import folders_in

    async def in_language(language: PlanLanguage, folder: Path, homes: Path) -> list[Outcome]:
        folder.mkdir()
        planner = await runner.build(folder, language)
        free = asyncio.Semaphore(options.concurrency)

        async def one(goal: Goal, run: int) -> Outcome:
            async with free:
                return await runner.send(planner, goal, homes / f"{language.value}-{goal.id}-{run}")

        return await asyncio.gather(*(one(goal, run) for goal in goals for run in range(options.runs)))

    languages = LANGUAGES if options.language is None else [PlanLanguage(one) for one in options.language]
    outcomes: list[Outcome] = []
    with tempfile.TemporaryDirectory() as name, runner.noting_fallbacks():
        homes = Path(name) / "homes"
        homes.mkdir()
        with folders_in(homes):
            for language in languages:  # one after the other, so that their seconds can be compared
                outcomes += await in_language(language, Path(name) / language.value, homes)
    return outcomes


def main() -> int:
    """Run the comparison and print the tables."""
    options = _arguments()
    from loguru import logger

    from tests.planning.live import harness
    from tests.planning.live.execution import report
    from tests.planning.live.execution.goals import GOALS
    from tests.planning.live.tiers.split import SplitFilter

    logger.remove()
    if not harness.llm_reachable():
        print(f"No model answers at {harness.LLM_URL}", file=sys.stderr)
        return 2
    goals = [
        goal
        for goal in GOALS.values()
        if options.split in (SplitFilter.ALL, goal.split) and any(part in goal.id for part in options.only or [""])
    ]
    started = time.monotonic()
    outcomes = asyncio.run(_compare(goals, options))
    print(f"{harness.LLM_MODEL}, {len(goals)} goals, {options.runs} runs each, {time.monotonic() - started:.0f} s\n")
    for part in (report.summary(outcomes), report.goal_table(outcomes), report.reasons(outcomes)):
        print(f"{part}\n")
    if options.details:
        print(report.details(outcomes))
    target = ROOT / "data" / "plan_languages" / f"{options.label}-{datetime.now(UTC):%Y%m%d-%H%M%S}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps([report.to_keep(one) for one in outcomes], indent=1))
    print(f"Written to {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
