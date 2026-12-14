#!/usr/bin/env python3
"""Run the graded live planner tiers (0 basic, B medium, C complex) N times each and print a table per tier.

    PAI_LIVE_LLM_URL=http://<host>:8001/v1 PAI_LIVE_LLM_API_KEY=... \\
      .venv/bin/python scripts/run_live_planner_tiers.py                   # all tiers, 5 runs each
    ... --tier tierC --runs 3 --concurrency 6                              # one tier
    ... --only staged_ --only replan_                                     # scenarios whose id contains a word
    PAI_LIVE_PROMPT_VERSION=v1.3.6 ... --label v1.3.6                      # plan with an older prompt, to compare
    .venv/bin/python scripts/run_live_planner_tiers.py --compare a.json b.json   # pass rates side by side, no model

A scenario passes a manual run when at least 60% of its runs satisfy every deterministic check (tests/planning/live/
tiers/spec.py). The model endpoint, its key and the prompt version come from the environment only (the key is never
printed or written). The JSON result goes to ``data/live_tiers/<label>-<time>.json`` (``data/`` is gitignored) so tiers can
be compared across prompt versions and models; it holds the failing plans, never the key.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tests.planning.live.tiers.runner import ScenarioResult

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "src", ROOT / "device" / "src"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

DEFAULT_OUT = ROOT / "data" / "live_tiers"
WIDTH = 100


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument(
        "--tier", action="append", choices=["tier0", "tierB", "tierC"], help="a tier (repeatable); default all"
    )
    ap.add_argument("--only", action="append", default=[], help="only scenarios whose id contains this (repeatable)")
    ap.add_argument("--runs", type=int, default=5, help="runs per scenario (default 5)")
    ap.add_argument("--concurrency", type=int, default=4, help="scenarios planned at the same time (default 4)")
    ap.add_argument("--strategy", default="single_shot", help="planning strategy: single_shot (default) or staged")
    ap.add_argument("--label", default="", help="name for the result file (default: the prompt version)")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"folder for the JSON result (default {DEFAULT_OUT})")
    ap.add_argument("--compare", nargs="+", metavar="JSON", help="compare earlier result files (no model needed)")
    ap.add_argument("--show-plans", action="store_true", help="print one failing plan per failing scenario")
    return ap.parse_args(argv)


def prompt_version() -> str:
    """The prompt version the planner will use: the override, else `current` of the prompt's _meta.yaml."""
    if os.environ.get("PAI_LIVE_PROMPT_VERSION"):
        return os.environ["PAI_LIVE_PROMPT_VERSION"]
    for line in (ROOT / "prompts" / "planning" / "goal_decomposition" / "_meta.yaml").read_text().splitlines():
        if line.startswith("current:"):
            return line.split(":", 1)[1].strip()
    return "unknown"


def top_reason(result: ScenarioResult) -> str:
    reasons = result.reasons().most_common(2)
    if not reasons:
        return ""
    code, n = reasons[0]
    detail = result.first_detail(code)
    more = f" (+{reasons[1][0]})" if len(reasons) > 1 else ""
    return f"{code} x{n}{more}: {detail}"[:60]


def print_tier(name: str, results: list, show_plans: bool) -> None:
    print(f"\n=== {name}  ({len(results)} scenarios) " + "=" * (WIDTH - len(name) - 20))
    print(f"{'scenario':<38} {'diff':<7} {'rate':>5}  {'':4} most common failure")
    for r in results:
        verdict = "PASS" if r.passes else "FAIL"
        print(f"{r.scenario.id:<38} {r.scenario.difficulty.value:<7} {r.pass_rate:>5.0%}  {verdict:<4} {top_reason(r)}")
        if show_plans and not r.passes:
            sample = next((o for o in r.outcomes if not o.passed), None)
            if sample:
                print("    " + "\n    ".join(sample.plans[-1].splitlines()))
    mean = sum(r.pass_rate for r in results) / len(results) if results else 0.0
    passing = sum(r.passes for r in results)
    print(f"--- {name}: {passing}/{len(results)} scenarios pass (>= 60%), mean pass rate {mean:.0%}")


def summarize(results: list) -> dict:
    """Per tier: scenarios, passing count, mean pass rate, failure classes by number of failing runs."""
    out: dict = {}
    for tier in sorted({r.scenario.tier.value for r in results}):
        group = [r for r in results if r.scenario.tier.value == tier]
        classes: Counter[str] = Counter()
        for r in group:
            classes.update(r.reasons())
        out[tier] = {
            "scenarios": len(group),
            "passing": sum(r.passes for r in group),
            "mean_pass_rate": round(sum(r.pass_rate for r in group) / len(group), 3),
            "failure_classes": dict(classes.most_common()),
        }
    return out


def to_json(results: list, args: argparse.Namespace, seconds: float) -> dict:
    from tests.planning.live import harness

    return {
        "when": datetime.now(UTC).isoformat(timespec="seconds"),
        "model": harness.LLM_MODEL,
        "prompt_version": prompt_version(),
        "strategy": args.strategy,
        "runs": args.runs,
        "seconds": round(seconds, 1),
        "summary": summarize(results),
        "scenarios": [
            {
                "id": r.scenario.id,
                "tier": r.scenario.tier.value,
                "difficulty": r.scenario.difficulty.value,
                "goal": r.scenario.goal,
                "pass_rate": r.pass_rate,
                "passes": r.passes,
                "reasons": dict(r.reasons()),
                "runs": [
                    {
                        "passed": o.passed,
                        "seconds": round(o.seconds, 1),
                        "failures": [{"code": f.code.value, "detail": f.detail} for f in o.failures],
                        **({} if o.passed else {"plans": o.plans}),
                    }
                    for o in r.outcomes
                ],
            }
            for r in results
        ],
    }


def compare(paths: list[str]) -> None:
    """Pass rates of the same scenarios across several result files (e.g. two prompt versions)."""
    docs = [json.loads(Path(p).read_text()) for p in paths]
    names = [f"{d['prompt_version']}@{d['model'].split('/')[-1][:14]}" for d in docs]
    print(f"{'scenario':<38} " + " ".join(f"{n:>22}" for n in names))
    ids = [s["id"] for s in docs[0]["scenarios"]]
    for sid in ids:
        rates = []
        for d in docs:
            found = next((s for s in d["scenarios"] if s["id"] == sid), None)
            rates.append(f"{found['pass_rate']:.0%}" if found else "-")
        print(f"{sid:<38} " + " ".join(f"{r:>22}" for r in rates))
    for tier in sorted({s["tier"] for d in docs for s in d["scenarios"]}):
        print(
            f"{'MEAN ' + tier:<38} "
            + " ".join(f"{d['summary'].get(tier, {}).get('mean_pass_rate', 0):>22.0%}" for d in docs)
        )


async def main(args: argparse.Namespace) -> int:
    from loguru import logger

    logger.remove()  # the planner logs every capability at INFO/DEBUG: keep the tables readable
    logger.add(sys.stderr, level="ERROR")

    from tests.planning.live import harness
    from tests.planning.live.tiers.pool import PlannerPool
    from tests.planning.live.tiers.registry import ALL
    from tests.planning.live.tiers.runner import run_all

    if not harness.llm_reachable():
        print(f"planning model not reachable at {harness.LLM_URL} (set PAI_LIVE_LLM_URL)", file=sys.stderr)
        return 2
    chosen = [
        s
        for s in ALL
        if (not args.tier or s.tier.value in args.tier) and (not args.only or any(w in s.id for w in args.only))
    ]
    if not chosen:
        print("no scenario matches", file=sys.stderr)
        return 2
    print(f"{len(chosen)} scenarios x {args.runs} runs, model {harness.LLM_MODEL}, prompt {prompt_version()}")
    started = time.monotonic()
    done = 0

    def progress(result: ScenarioResult) -> None:
        nonlocal done
        done += 1
        print(f"  [{done}/{len(chosen)}] {result.scenario.id}: {result.pass_rate:.0%}", file=sys.stderr, flush=True)

    results = await run_all(PlannerPool(), chosen, args.runs, args.concurrency, progress, args.strategy)
    seconds = time.monotonic() - started
    order = {s.id: i for i, s in enumerate(ALL)}
    results.sort(key=lambda r: order[r.scenario.id])
    for tier in ("tier0", "tierB", "tierC"):
        group = [r for r in results if r.scenario.tier.value == tier]
        if group:
            print_tier(tier, group, args.show_plans)
    print(f"\nrun time {seconds / 60:.1f} min")
    args.out.mkdir(parents=True, exist_ok=True)
    label = args.label or prompt_version()
    target = args.out / f"{label}-{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    target.write_text(json.dumps(to_json(results, args, seconds), indent=1, default=str))
    print(f"result written to {target}")
    return 0


if __name__ == "__main__":
    parsed = parse_args()
    if parsed.compare:
        compare(parsed.compare)
        sys.exit(0)
    sys.exit(asyncio.run(main(parsed)))
