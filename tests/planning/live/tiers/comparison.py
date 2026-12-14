"""Numbers and tables for comparing planning strategies on the live tiers (PAI-ORCH-031 section 8).

Pure functions over finished ``ScenarioResult``s: no model, no I/O. ``summarize_tier`` turns one strategy's results for
one tier into ``TierStats``; ``render_comparison`` prints one column group per strategy; ``load_result_file`` reads both
the current file layout and the single-strategy files older runs wrote, so ``--compare`` keeps working on them.

Metric definitions (all per RUN unless the name says otherwise):
  planner_calls     model calls on the planner route (what the router counted, retries inside a provider excluded)
  tokens_in / out   prompt / completion tokens the provider reported for those calls
  seconds           wall time of the run: the first plan plus every follow-up plan and the fake execution
  rejections        planner calls beyond the first inside ONE plan request (the checker sent the plan back), plus one
                    for a plan request that ended in a planner error; an unreachable model is not a rejection
  replans           plan requests made with ``recovery`` (a replacement plan after a failed step)
  stages            follow-up plan requests of a staged run (plan.continue)
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from tests.planning.live.tiers.runner import ScenarioResult

TIERS = ("tier0", "tierB", "tierC")
RESULT_FILE_VERSION = 2
TOKENS_PER_MILLION = 1_000_000.0


class Price(BaseModel, frozen=True):
    """USD per million tokens. The local model is free, so a price is usually given with ``--price-in/--price-out``."""

    input_per_million: float = Field(default=0.0, ge=0)
    output_per_million: float = Field(default=0.0, ge=0)

    def cost(self, tokens_in: int, tokens_out: int) -> float:
        return (tokens_in * self.input_per_million + tokens_out * self.output_per_million) / TOKENS_PER_MILLION


class RunMetrics(BaseModel, frozen=True):
    """What one run of one scenario cost the planner (definitions in the module docstring)."""

    planner_calls: int = Field(default=0, ge=0)
    other_calls: int = Field(default=0, ge=0)  # model calls on other routes (the capability selector)
    tokens_in: int = Field(default=0, ge=0)
    tokens_out: int = Field(default=0, ge=0)
    seconds: float = Field(default=0.0, ge=0)
    plan_requests: int = Field(default=0, ge=0)
    rejections: int = Field(default=0, ge=0)
    replans: int = Field(default=0, ge=0)
    stages: int = Field(default=0, ge=0)
    usage_unknown_calls: int = Field(default=0, ge=0)  # calls whose provider reported no usage (tokens under-counted)


class TierStats(BaseModel, frozen=True):
    """One strategy's results for one tier."""

    scenarios: int
    passing: int
    mean_pass_rate: float
    runs: int
    planner_calls_per_run: float
    tokens_in_per_run: float
    tokens_out_per_run: float
    seconds_per_run: float
    seconds_p90: float
    rejections_per_run: float
    replans_per_run: float
    stages_per_run: float
    failure_classes: dict[str, int]
    cost_usd: float
    cost_per_passed_scenario: float | None  # None when no scenario passed
    tokens_per_passed_scenario: float | None
    usage_unknown_calls: int = 0


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _p90(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(0.9 * (len(ordered) - 1))))]


def summarize_tier(results: Sequence[ScenarioResult], price: Price) -> TierStats:
    """Aggregate the scenarios of one tier (one strategy)."""
    runs = [o for r in results for o in r.outcomes]
    metrics = [o.metrics for o in runs]
    classes: Counter[str] = Counter()
    for r in results:
        classes.update(r.reasons())
    tokens_in, tokens_out = sum(m.tokens_in for m in metrics), sum(m.tokens_out for m in metrics)
    cost = price.cost(tokens_in, tokens_out)
    passing = sum(r.passes for r in results)
    return TierStats(
        scenarios=len(results),
        passing=passing,
        mean_pass_rate=round(_mean([r.pass_rate for r in results]), 3),
        runs=len(runs),
        planner_calls_per_run=round(_mean([m.planner_calls for m in metrics]), 2),
        tokens_in_per_run=round(_mean([m.tokens_in for m in metrics]), 0),
        tokens_out_per_run=round(_mean([m.tokens_out for m in metrics]), 0),
        seconds_per_run=round(_mean([m.seconds for m in metrics]), 1),
        seconds_p90=round(_p90([m.seconds for m in metrics]), 1),
        rejections_per_run=round(_mean([m.rejections for m in metrics]), 2),
        replans_per_run=round(_mean([m.replans for m in metrics]), 2),
        stages_per_run=round(_mean([m.stages for m in metrics]), 2),
        failure_classes=dict(classes.most_common()),
        cost_usd=round(cost, 6),
        cost_per_passed_scenario=round(cost / passing, 6) if passing else None,
        tokens_per_passed_scenario=round((tokens_in + tokens_out) / passing, 0) if passing else None,
        usage_unknown_calls=sum(m.usage_unknown_calls for m in metrics),
    )


def summarize(results: Sequence[ScenarioResult], price: Price) -> dict[str, TierStats]:
    """Per tier, in tier order."""
    return {
        tier: summarize_tier([r for r in results if r.scenario.tier.value == tier], price)
        for tier in TIERS
        if any(r.scenario.tier.value == tier for r in results)
    }


# ------------------------------------------------------------------ tables


def _money(value: float | None) -> str:
    return "-" if value is None else f"${value:.4f}"


def _rows(stats: TierStats) -> dict[str, str]:
    """The metric rows of the per-tier table, as text, for one strategy."""
    return {
        "scenarios passing (>=60%)": f"{stats.passing}/{stats.scenarios}",
        "mean pass rate": f"{stats.mean_pass_rate:.0%}",
        "planner calls / run": f"{stats.planner_calls_per_run:.2f}",
        "planner tokens in / run": f"{stats.tokens_in_per_run:.0f}",
        "planner tokens out / run": f"{stats.tokens_out_per_run:.0f}",
        "planning latency s / run": f"{stats.seconds_per_run:.1f} (p90 {stats.seconds_p90:.1f})",
        "verifier rejections / run": f"{stats.rejections_per_run:.2f}",
        "replans / run": f"{stats.replans_per_run:.2f}",
        "stages / run": f"{stats.stages_per_run:.2f}",
        "cost / passed scenario": _money(stats.cost_per_passed_scenario),
        "tokens / passed scenario": "-"
        if stats.tokens_per_passed_scenario is None
        else f"{stats.tokens_per_passed_scenario:.0f}",
    }


def render_tier_table(tier: str, by_strategy: Mapping[str, TierStats], width: int = 100) -> str:
    """One table for one tier: a row per metric, a column per strategy."""
    names = list(by_strategy)
    first = next(iter(by_strategy.values()))
    head = f"=== {tier}  ({first.scenarios} scenarios, {first.runs // max(first.scenarios, 1)} runs each) "
    lines = [head + "=" * max(0, width - len(head)), f"{'':<30} " + " ".join(f"{n:>22}" for n in names)]
    rows = {n: _rows(s) for n, s in by_strategy.items()}
    for label in rows[names[0]]:
        lines.append(f"{label:<30} " + " ".join(f"{rows[n][label]:>22}" for n in names))
    classes = sorted({c for s in by_strategy.values() for c in s.failure_classes})
    if classes:
        lines.append("failing runs by class:")
        for code in classes:
            lines.append(
                f"  {code:<28} " + " ".join(f"{by_strategy[n].failure_classes.get(code, 0):>22}" for n in names)
            )
    unknown = sum(s.usage_unknown_calls for s in by_strategy.values())
    if unknown:
        lines.append(f"note: {unknown} model call(s) reported no token usage; their tokens are not counted")
    return "\n".join(lines)


def render_scenarios(tier: str, per_strategy: Mapping[str, Sequence[ScenarioResult]]) -> str:
    """A row per scenario: pass rate and planner calls per run, for every strategy."""
    names = list(per_strategy)
    index = {n: {r.scenario.id: r for r in rs} for n, rs in per_strategy.items()}
    ids = [r.scenario.id for r in next(iter(per_strategy.values()))]
    lines = [
        f"--- {tier} scenarios: pass rate / planner calls per run",
        f"{'scenario':<38} " + " ".join(f"{n:>16}" for n in names),
    ]
    for sid in ids:
        cells = []
        for n in names:
            r = index[n].get(sid)
            if r is None or not r.outcomes:
                cells.append("-")
                continue
            calls = _mean([o.metrics.planner_calls for o in r.outcomes])
            cells.append(f"{r.pass_rate:.0%} / {calls:.1f}{'' if r.passes else ' F'}")
        lines.append(f"{sid:<38} " + " ".join(f"{c:>16}" for c in cells))
    return "\n".join(lines)


# ------------------------------------------------------------------ result files


def scenario_record(r: ScenarioResult) -> dict:
    """The JSON of one scenario of one strategy (failing plans are kept, the key never is)."""
    return {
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
                "metrics": o.metrics.model_dump(),
                "failures": [{"code": f.code.value, "detail": f.detail} for f in o.failures],
                **({} if o.passed else {"plans": o.plans}),
            }
            for o in r.outcomes
        ],
    }


def strategy_record(results: Sequence[ScenarioResult], price: Price) -> dict:
    return {
        "summary": {tier: s.model_dump() for tier, s in summarize(results, price).items()},
        "scenarios": [scenario_record(r) for r in results],
    }


def load_result_file(path: str | Path) -> list[tuple[str, dict]]:
    """``[(column name, {"summary": ..., "scenarios": [...]})]`` for each strategy in a result file. A file written
    before strategies were compared holds one strategy at the top level."""
    doc = json.loads(Path(path).read_text())
    stem = f"{doc.get('prompt_version', '?')}@{str(doc.get('model', '?')).split('/')[-1][:14]}"
    if "strategies" in doc:
        return [(f"{stem}:{name}", rec) for name, rec in doc["strategies"].items()]
    return [(f"{stem}:{doc.get('strategy', 'single_shot')}", doc)]


def render_compare(columns: Sequence[tuple[str, dict]]) -> str:
    """Pass rate (and mean planner calls when recorded) of the same scenarios across files and strategies."""
    names = [n for n, _ in columns]
    lines = [f"{'scenario':<38} " + " ".join(f"{n[-26:]:>26}" for n in names)]
    ids = list(dict.fromkeys(s["id"] for _, rec in columns for s in rec["scenarios"]))
    for sid in ids:
        cells = []
        for _, rec in columns:
            found = next((s for s in rec["scenarios"] if s["id"] == sid), None)
            if found is None:
                cells.append("-")
                continue
            calls = [r["metrics"]["planner_calls"] for r in found["runs"] if "metrics" in r]
            cells.append(f"{found['pass_rate']:.0%}" + (f" / {_mean(calls):.1f}c" if calls else ""))
        lines.append(f"{sid:<38} " + " ".join(f"{c:>26}" for c in cells))
    tiers = sorted({s["tier"] for _, rec in columns for s in rec["scenarios"]})
    for tier in tiers:
        cells = []
        for _, rec in columns:
            summary = rec["summary"].get(tier, {})
            rate = f"{summary.get('mean_pass_rate', 0):.0%}"
            if "planner_calls_per_run" in summary:
                rate += f" / {summary['planner_calls_per_run']:.1f}c"
            cells.append(rate)
        lines.append(f"{'MEAN ' + tier:<38} " + " ".join(f"{c:>26}" for c in cells))
    lines.append("(cells: pass rate / planner calls per run, c = calls; older files have no call counts)")
    return "\n".join(lines)


__all__ = [
    "RESULT_FILE_VERSION",
    "TIERS",
    "Price",
    "RunMetrics",
    "TierStats",
    "load_result_file",
    "render_compare",
    "render_scenarios",
    "render_tier_table",
    "scenario_record",
    "strategy_record",
    "summarize",
    "summarize_tier",
]
