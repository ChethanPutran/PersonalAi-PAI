#!/usr/bin/env python3
"""Run the graded live planner tiers (0 basic, B medium, C complex) N times each, under one or all planning strategies,
and print a table per tier (PAI-ORCH-031 section 8).

    PAI_LIVE_LLM_URL=http://<host>:8001/v1 PAI_LIVE_LLM_API_KEY=... \\
      .venv/bin/python scripts/run_live_planner_tiers.py                   # all tiers, single_shot, 5 runs each
    PAI_LIVE_LLM_PROVIDER=airouter \\
      LLM_PROVIDERS__AIROUTER__TEST_API_KEY=... ...                        # hosted gateway, test key only (it costs money):
                                                                          # alibaba/qwen3.7-flash,
                                                                          # PAI_LIVE_LLM_MODEL, PAI_LIVE_LLM_REASONING
    ... --strategy all --tier tierB --runs 3                               # every implemented strategy, side by side
    ... --strategy staged --concurrency 6                                  # one strategy
    ... --only staged_ --only replan_                                     # scenarios whose id contains a word
    ... --adaptive --runs 5 --max-runs 10                                  # extra runs only where they are informative
    ... --concurrency 16 --throttle-from-metrics                           # follow the endpoint's own /metrics (AIMD)
    ... --price-in 0.6 --price-out 2.4                                     # USD per million tokens, for cost per pass
    PAI_LIVE_PROMPT_VERSION=v1.3.6 ... --label v1.3.6                      # plan with an older prompt, to compare
    .venv/bin/python scripts/run_live_planner_tiers.py --compare a.json b.json   # side by side, no model
    ... --split dev                                                        # only development scenarios (fixing the
                                                                          # planner: never look at held-out plans)
    PAI_LIVE_PLAN_LANGUAGE=script ...                                      # plans written as scripts (PAI-ORCH-044)
    ... --paraphrases 3 --runs 4                                           # runs cycle original, paraphrase 1, 2, 3

A scenario passes a manual run when at least 60% of its runs satisfy every deterministic check (tests/planning/live/
tiers/spec.py). Per tier and strategy the table shows pass rate, planner calls, planner tokens in/out, planning latency,
verifier rejections, replans, stages and cost per passed scenario (definitions: tests/planning/live/tiers/comparison.py).
Calls and tokens are counted at the LLM router boundary (tiers/metering.py); production code is not changed. The model
endpoint, its key and the prompt version come from the environment only (the key is never printed or written). Every pass rate
comes with its 95% Wilson interval; the report ends with a paired per-scenario comparison, a per-goal-class summary and
dev vs held-out (tiers/split.py), plus original vs paraphrased wording with the wording-sensitive scenarios when
`--paraphrases N` (tiers/paraphrase.py) is given. Held-out failing plans and failure details are neither printed nor
written unless `--show-heldout-plans`: nobody fixes the planner by reading them.
`--throttle-from-metrics` reads the vLLM /metrics of the endpoint (read-only GET, no key) before and during the run and
moves the concurrency inside [--min-concurrency, --max-concurrency] (AIMD: +2 after a calm window, halve on a timeout
burst or a queue longer than 4); the samples go into the JSON under "server". The
JSON result goes to ``data/live_tiers/<label>-<time>.json`` (``data/`` is gitignored); it holds the failing plans, never
the key. Strategies run one after the other on the same model and prompt, so their latencies are comparable.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tests.planning.live.tiers.comparison import Price
    from tests.planning.live.tiers.runner import ScenarioResult

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "src", ROOT / "device" / "src"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

DEFAULT_OUT = ROOT / "data" / "live_tiers"
ALL_STRATEGIES = "all"
WIDTH = 100


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    from tests.planning.live.tiers.paraphrase import PARAPHRASES_PER_SCENARIO
    from tests.planning.live.tiers.runner import STRATEGIES
    from tests.planning.live.tiers.split import SplitFilter

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument(
        "--tier", action="append", choices=["tier0", "tierB", "tierC", "tierD"], help="a tier (repeatable); default all"
    )
    ap.add_argument("--only", action="append", default=[], help="only scenarios whose id contains this (repeatable)")
    ap.add_argument("--runs", type=int, default=5, help="runs per scenario (default 5)")
    ap.add_argument("--concurrency", type=int, default=4, help="scenarios planned at the same time (default 4)")
    ap.add_argument(
        "--adaptive",
        action="store_true",
        help="run --runs of every scenario, then add runs (up to --max-runs) where strategies disagree by >= 40 points "
        "or the mean sits within 20 points of the 60%% line",
    )
    ap.add_argument("--max-runs", type=int, default=10, help="with --adaptive: most runs per scenario (default 10)")
    ap.add_argument(
        "--throttle-from-metrics",
        action="store_true",
        help="read the endpoint's vLLM /metrics and adjust the concurrency (AIMD); default off",
    )
    ap.add_argument("--min-concurrency", type=int, default=4, help="with the throttle: lowest concurrency (default 4)")
    ap.add_argument("--max-concurrency", type=int, default=24, help="with the throttle: highest concurrency (default 24)")
    ap.add_argument(
        "--strategy",
        action="append",
        choices=[*STRATEGIES, ALL_STRATEGIES],
        help=f"planning strategy (repeatable; default single_shot); {ALL_STRATEGIES} = every implemented one",
    )
    ap.add_argument("--price-in", type=float, help="USD per million prompt tokens (default: models.yaml, else 0)")
    ap.add_argument("--price-out", type=float, help="USD per million completion tokens (default: models.yaml, else 0)")
    ap.add_argument("--label", default="", help="name for the result file (default: the prompt version)")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"folder for the JSON result (default {DEFAULT_OUT})")
    ap.add_argument("--compare", nargs="+", metavar="JSON", help="compare earlier result files (no model needed)")
    ap.add_argument("--show-plans", action="store_true", help="print one failing plan per failing DEV scenario")
    ap.add_argument(
        "--split",
        choices=[f.value for f in SplitFilter],
        default=SplitFilter.ALL.value,
        help="dev | heldout | all (default all); agents fixing the planner use dev",
    )
    ap.add_argument(
        "--show-heldout-plans",
        action="store_true",
        help="also print and store failing plans and failure details of HELD-OUT scenarios (never when fixing)",
    )
    ap.add_argument(
        "--paraphrases",
        type=int,
        default=0,
        choices=range(PARAPHRASES_PER_SCENARIO + 1),
        help="0..3 (default 0): run r of a scenario plans wording r %% (N + 1), 0 = the original goal",
    )
    args = ap.parse_args(argv)
    chosen = args.strategy or ["single_shot"]
    args.strategies = list(STRATEGIES) if ALL_STRATEGIES in chosen else list(dict.fromkeys(chosen))
    return args


def prompt_version() -> str:
    """The prompt version the planner will use: the override, else `current` of the prompt's _meta.yaml."""
    if os.environ.get("PAI_LIVE_PROMPT_VERSION"):
        return os.environ["PAI_LIVE_PROMPT_VERSION"]
    for line in (ROOT / "prompts" / "planning" / "goal_decomposition" / "_meta.yaml").read_text().splitlines():
        if line.startswith("current:"):
            return line.split(":", 1)[1].strip()
    return "unknown"


def price_for(model: str, price_in: float | None, price_out: float | None) -> Price:
    """USD per million tokens: the flags, else the model's price in config/models.yaml, else free (a local model)."""
    from pai.config.model_registry import load_registry
    from tests.planning.live.tiers.comparison import Price

    listed = load_registry(ROOT / "config" / "models.yaml").llm_pricing().get(model)
    return Price(
        input_per_million=price_in if price_in is not None else (listed.input_per_million if listed else 0.0),
        output_per_million=price_out if price_out is not None else (listed.output_per_million if listed else 0.0),
    )


def top_reason(result: ScenarioResult) -> str:
    reasons = result.reasons().most_common(2)
    if not reasons:
        return ""
    code, n = reasons[0]
    detail = result.first_detail(code)
    more = f" (+{reasons[1][0]})" if len(reasons) > 1 else ""
    return f"{code} x{n}{more}: {detail}"[:60]


def print_failures(
    strategy: str, tier: str, results: list[ScenarioResult], show_plans: bool, show_heldout_plans: bool = False
) -> None:
    """The failing scenarios of one tier and strategy with their most common failure class (and one plan). A held-out
    scenario shows only its failure codes, unless ``show_heldout_plans``."""
    from tests.planning.live.tiers.comparison import hides_details

    failing = [r for r in results if not r.passes]
    if not failing:
        return
    print(f"--- {tier} / {strategy}: failing scenarios")
    for r in failing:
        if hides_details(r, show_heldout_plans):
            codes = ", ".join(f"{c} x{n}" for c, n in r.reasons().most_common())
            print(f"  {r.scenario.id:<38} {r.pass_rate:>5.0%}  [held-out] {codes}"[:110])
            continue
        print(f"  {r.scenario.id:<38} {r.pass_rate:>5.0%}  {top_reason(r)}")
        if show_plans:
            sample = next((o for o in r.outcomes if not o.passed), None)
            if sample and sample.plans:
                print("      " + "\n      ".join(sample.plans[-1].splitlines()))


def to_json(
    by_strategy: dict[str, list[ScenarioResult]],
    args: argparse.Namespace,
    seconds: float,
    price: Price,
    server: dict | None = None,
    adaptive: dict | None = None,
) -> dict:
    from tests.planning.live import harness
    from tests.planning.live.tiers.comparison import RESULT_FILE_VERSION, strategy_record

    return {
        "version": RESULT_FILE_VERSION,
        "when": datetime.now(UTC).isoformat(timespec="seconds"),
        "model": harness.LLM_MODEL,
        "provider": harness.LLM_PROVIDER,
        "reasoning": harness.LLM_REASONING or None,
        "prompt_version": prompt_version(),
        "runs": args.runs,
        "split": args.split,
        "paraphrases": args.paraphrases,
        "heldout_details_stored": args.show_heldout_plans,
        "concurrency": {
            "start": args.concurrency,
            "throttled": args.throttle_from_metrics,
            "min": args.min_concurrency,
            "max": args.max_concurrency,
        },
        **({"server": server} if server else {}),
        **({"adaptive": adaptive} if adaptive else {}),
        "seconds": round(seconds, 1),
        "price": price.model_dump(),
        "strategies": {
            name: strategy_record(results, price, args.show_heldout_plans) for name, results in by_strategy.items()
        },
    }


def compare(paths: list[str]) -> None:
    """The same scenarios across several result files and strategies (e.g. two prompt versions, or all strategies)."""
    from tests.planning.live.tiers.comparison import load_result_file, render_compare

    columns = [col for path in paths for col in load_result_file(path)]
    print(render_compare(columns))


async def main(args: argparse.Namespace) -> int:
    from loguru import logger

    logger.remove()  # the planner logs every capability at INFO/DEBUG: keep the tables readable
    logger.add(sys.stderr, level="ERROR")

    from tests.planning.live import harness
    from tests.planning.live.tiers.comparison import (
        TIERS,
        render_classes,
        render_paired,
        render_scenarios,
        render_split,
        render_tier_table,
        summarize,
    )
    from tests.planning.live.tiers.pool import PlannerPool
    from tests.planning.live.tiers.registry import ALL
    from tests.planning.live.tiers.runner import run_adaptive, run_strategies
    from tests.planning.live.tiers.split import missing, select
    from tests.planning.live.tiers.throttle import (
        ConcurrencyController,
        HttpMetricsSource,
        Limiter,
        ServerRecord,
        watching,
    )

    unassigned = missing(ALL)
    if unassigned:
        print(f"no dev/held-out split for {unassigned}: add them to tiers/split.py", file=sys.stderr)
        return 2
    if not harness.llm_reachable():
        print(f"planning model not reachable at {harness.LLM_URL} (set PAI_LIVE_LLM_URL)", file=sys.stderr)
        return 2
    chosen = [
        s
        for s in select(ALL, args.split)
        if (not args.tier or s.tier.value in args.tier) and (not args.only or any(w in s.id for w in args.only))
    ]
    if not chosen:
        print("no scenario matches", file=sys.stderr)
        return 2
    price = price_for(harness.LLM_MODEL, args.price_in, args.price_out)
    print(
        f"{len(chosen)} scenarios x {args.runs} runs x {len(args.strategies)} strategy(ies) {args.strategies}, "
        f"model {harness.LLM_MODEL}, prompt {prompt_version()}, split {args.split}, paraphrases {args.paraphrases}"
    )
    started = time.monotonic()
    done = 0

    def progress(strategy: str, result: ScenarioResult) -> None:
        nonlocal done
        done += 1
        print(
            f"  [{done}/{len(chosen) * len(args.strategies)}] {strategy}: {result.scenario.id}: {result.pass_rate:.0%}",
            file=sys.stderr,
            flush=True,
        )

    start = args.concurrency
    controller = None
    source = None
    if args.throttle_from_metrics and harness.LLM_PROVIDER != "local":
        print("--throttle-from-metrics reads a vLLM /metrics page: needs PAI_LIVE_LLM_PROVIDER=local", file=sys.stderr)
        return 2
    if args.throttle_from_metrics:
        controller = ConcurrencyController(args.min_concurrency, args.max_concurrency, start)
        start = controller.limit
        source = HttpMetricsSource(harness.LLM_URL)
    limiter = Limiter(start)
    record = ServerRecord(url=source.url if source else "", throttled=controller is not None)
    adaptive: dict | None = None
    async with watching(source, controller, limiter, record):
        if args.adaptive:
            by_strategy, report = await run_adaptive(
                PlannerPool(),
                chosen,
                args.runs,
                args.max_runs,
                limiter,
                args.strategies,
                progress,
                paraphrases=args.paraphrases,
            )
            adaptive = {
                "base_runs": report.base_runs,
                "max_runs": report.max_runs,
                "extra_runs": report.extra_runs,
                "scenarios_extended": len(report.extended),
                "extended": report.extended,
            }
            print(
                f"adaptive: {report.extra_runs} extra runs on {len(report.extended)} of {len(chosen)} scenarios "
                f"(up to {args.max_runs} runs each)"
            )
        else:
            by_strategy = await run_strategies(
                PlannerPool(), chosen, args.runs, limiter, args.strategies, progress, paraphrases=args.paraphrases
            )
    if source is not None:
        print(
            f"server: peak running {record.peak_running:.0f}, peak waiting {record.peak_waiting:.0f}, "
            f"peak kv cache {record.peak_kv_cache}, avg queue {record.avg_queue_seconds}s, "
            f"avg e2e {record.avg_e2e_seconds}s, concurrency {record.concurrency_min}..{record.concurrency_max}"
            f"{'' if record.readable else ' (metrics NOT readable: no throttling happened)'}"
        )
    seconds = time.monotonic() - started
    order = {s.id: i for i, s in enumerate(ALL)}
    for results in by_strategy.values():
        results.sort(key=lambda r: order[r.scenario.id])
    stats = {name: summarize(results, price) for name, results in by_strategy.items()}
    for tier in TIERS:
        if not all(tier in stats[name] for name in by_strategy):
            continue
        print()
        print(render_tier_table(tier, {name: stats[name][tier] for name in by_strategy}, WIDTH))
        per_strategy = {
            name: [r for r in results if r.scenario.tier.value == tier] for name, results in by_strategy.items()
        }
        print(render_scenarios(tier, per_strategy))
        for name, group in per_strategy.items():
            print_failures(name, tier, group, args.show_plans, args.show_heldout_plans)
    print()
    print(render_paired(by_strategy))
    print(render_classes(by_strategy))
    print(render_split(by_strategy))
    print(f"\nrun time {seconds / 60:.1f} min")
    args.out.mkdir(parents=True, exist_ok=True)
    label = args.label or prompt_version()
    target = args.out / f"{label}-{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    target.write_text(json.dumps(to_json(by_strategy, args, seconds, price, record.model_dump() if source else None, adaptive), indent=1, default=str))
    print(f"result written to {target}")
    return 0


if __name__ == "__main__":
    parsed = parse_args()
    if parsed.compare:
        compare(parsed.compare)
        sys.exit(0)
    sys.exit(asyncio.run(main(parsed)))
