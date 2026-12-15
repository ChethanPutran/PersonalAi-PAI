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

from tests.planning.live.tiers import confidence, groups, paraphrase
from tests.planning.live.tiers.split import SPLIT, Split

if TYPE_CHECKING:
    from tests.planning.live.tiers.runner import RunOutcome as RunOutcomeLike
    from tests.planning.live.tiers.runner import ScenarioResult

TIERS = ("tier0", "tierB", "tierC", "tierD")
RESULT_FILE_VERSION = 4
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


class Pooled(BaseModel, frozen=True):
    """Runs pooled over a set of scenarios: passed of runs, with the 95% Wilson interval."""

    passed: int = Field(default=0, ge=0)
    runs: int = Field(default=0, ge=0)
    low: float = 0.0
    high: float = 1.0

    @property
    def rate(self) -> float:
        return self.passed / self.runs if self.runs else 0.0

    def text(self) -> str:
        return confidence.Interval(self.passed, self.runs, self.low, self.high).text()


def pooled(outcomes: Sequence[RunOutcomeLike]) -> Pooled:
    """Pool a list of runs (anything with ``passed``)."""
    ci = confidence.wilson(sum(o.passed for o in outcomes), len(outcomes))
    return Pooled(passed=ci.passed, runs=ci.runs, low=round(ci.low, 3), high=round(ci.high, 3))


def gap(a: Pooled, b: Pooled) -> float | None:
    """``a`` minus ``b`` in rate points (None when either has no runs)."""
    return round(a.rate - b.rate, 3) if a.runs and b.runs else None


def split_of_result(r: ScenarioResult) -> Split | None:
    """The frozen split of a result's scenario (None for a scenario not in ``split.SPLIT``, e.g. a test double)."""
    return SPLIT.get(r.scenario.id)


def _runs_of(results: Sequence[ScenarioResult], which: Split) -> list:
    return [o for r in results if split_of_result(r) is which for o in r.outcomes]


def _wording_runs(results: Sequence[ScenarioResult], original: bool) -> list:
    return [o for r in results for o in r.outcomes if (o.wording == paraphrase.ORIGINAL_WORDING) == original]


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
    passed_runs: int = 0  # runs (of every scenario of the tier) that satisfied every check
    run_pass_rate: float = 0.0  # passed_runs / runs
    run_pass_low: float = 0.0  # 95% Wilson interval of that pooled rate
    run_pass_high: float = 1.0
    dev: Pooled = Field(default_factory=Pooled)  # runs of the development scenarios (split.py)
    heldout: Pooled = Field(default_factory=Pooled)  # runs of the held-out scenarios
    dev_minus_heldout: float | None = None  # rate points; a large positive gap is the overfitting signal
    original_wording: Pooled = Field(default_factory=Pooled)  # runs that planned the original goal
    paraphrased: Pooled = Field(default_factory=Pooled)  # runs that planned a paraphrase (--paraphrases)
    original_minus_paraphrased: float | None = None


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _p90(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(0.9 * (len(ordered) - 1)))]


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
    interval = confidence.wilson(sum(o.passed for o in runs), len(runs))
    dev, held = pooled(_runs_of(results, Split.DEV)), pooled(_runs_of(results, Split.HELDOUT))
    original, para = pooled(_wording_runs(results, True)), pooled(_wording_runs(results, False))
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
        passed_runs=sum(o.passed for o in runs),
        run_pass_rate=round(interval.rate, 3),
        run_pass_low=round(interval.low, 3),
        run_pass_high=round(interval.high, 3),
        dev=dev,
        heldout=held,
        dev_minus_heldout=gap(dev, held),
        original_wording=original,
        paraphrased=para,
        original_minus_paraphrased=gap(original, para),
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


def _points(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:+.0f} pts"


def _rows(stats: TierStats) -> dict[str, str]:
    """The metric rows of the per-tier table, as text, for one strategy."""
    return {
        "scenarios passing (>=60%)": f"{stats.passing}/{stats.scenarios}",
        "mean pass rate": f"{stats.mean_pass_rate:.0%}",
        "run pass rate [95% CI]": confidence.Interval(
            stats.passed_runs, stats.runs, stats.run_pass_low, stats.run_pass_high
        ).text(),
        "  dev runs [95% CI]": stats.dev.text(),
        "  held-out runs [95% CI]": stats.heldout.text(),
        "  gap dev - held-out": _points(stats.dev_minus_heldout),
        "  original wording [95% CI]": stats.original_wording.text(),
        "  paraphrased [95% CI]": stats.paraphrased.text(),
        "  gap original - paraphrased": _points(stats.original_minus_paraphrased),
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
        f"{'scenario':<38} " + " ".join(f"{n:>30}" for n in names),
    ]
    for sid in ids:
        cells = []
        for n in names:
            r = index[n].get(sid)
            if r is None or not r.outcomes:
                cells.append("-")
                continue
            calls = _mean([o.metrics.planner_calls for o in r.outcomes])
            ci = scenario_interval(r)
            cells.append(f"{ci.text()} / {calls:.1f}{'' if r.passes else ' F'}")
        lines.append(f"{sid:<38} " + " ".join(f"{c:>30}" for c in cells))
    return "\n".join(lines)


# ------------------------------------------------------------------ result files


def scenario_interval(r: ScenarioResult) -> confidence.Interval:
    """The pass rate of one scenario's runs with its 95% Wilson interval."""
    return confidence.wilson(sum(o.passed for o in r.outcomes), len(r.outcomes))


# ------------------------------------------------------------------ paired comparison and goal classes


def paired_rows(per_strategy: Mapping[str, Sequence[ScenarioResult]]) -> list[confidence.PairedRow]:
    """Strategy A vs B, scenario by scenario (wins, ties, losses; clear = the intervals do not overlap)."""
    return confidence.paired_table(
        {name: {r.scenario.id: scenario_interval(r) for r in rs if r.outcomes} for name, rs in per_strategy.items()}
    )


def render_paired(per_strategy: Mapping[str, Sequence[ScenarioResult]]) -> str:
    """The paired table: for every pair of strategies, scenarios A won / tied / lost and how many were clear."""
    rows = paired_rows(per_strategy)
    if not rows:
        return ""
    lines = [
        "--- paired comparison per scenario (A vs B; clear = the 95% intervals do not overlap)",
        f"{'A':<14} {'B':<14} {'A wins':>7} {'ties':>5} {'A loses':>8} {'clear W/L':>10}  verdict",
    ]
    for row in rows:
        verdict = (
            f"{row.a} clearly better"
            if row.clearly_better
            else f"{row.b} clearly better"
            if row.clear_losses > 0 and row.clear_wins == 0
            else "no clear difference"
            if row.clear_wins == row.clear_losses == 0
            else "mixed"
        )
        lines.append(
            f"{row.a:<14} {row.b:<14} {row.wins:>7} {row.ties:>5} {row.losses:>8} "
            f"{f'{row.clear_wins}/{row.clear_losses}':>10}  {verdict}"
        )
    return "\n".join(lines)


def class_summary(results: Sequence[ScenarioResult]) -> dict[str, dict]:
    """Per goal class (`groups.classes_of`): scenarios, scenarios passing, pooled run pass rate with its interval."""
    out: dict[str, dict] = {}
    for cls in groups.ALL_CLASSES:
        members = [r for r in results if cls in groups.classes_of(r.scenario) and r.outcomes]
        if not members:
            continue
        runs = [o for r in members for o in r.outcomes]
        ci = confidence.wilson(sum(o.passed for o in runs), len(runs))
        dev, held = pooled(_runs_of(members, Split.DEV)), pooled(_runs_of(members, Split.HELDOUT))
        out[cls] = {
            "scenarios": len(members),
            "passing": sum(r.passes for r in members),
            "runs": len(runs),
            "passed_runs": ci.passed,
            "run_pass_rate": round(ci.rate, 3),
            "ci": [round(ci.low, 3), round(ci.high, 3)],
            "dev": dev.model_dump(),
            "heldout": held.model_dump(),
            "dev_minus_heldout": gap(dev, held),
        }
    return out


def render_classes(per_strategy: Mapping[str, Sequence[ScenarioResult]]) -> str:
    """One row per goal class, one column per strategy: scenarios passing and the run pass rate with its interval."""
    names = list(per_strategy)
    summaries = {n: class_summary(rs) for n, rs in per_strategy.items()}
    classes = [c for c in groups.ALL_CLASSES if any(c in summaries[n] for n in names)]
    if not classes:
        return ""
    lines = [
        "--- per goal class: scenarios passing, run pass rate [95% CI]",
        f"{'class':<16} " + " ".join(f"{n:>30}" for n in names),
    ]
    for cls in classes:
        cells = []
        for n in names:
            row = summaries[n].get(cls)
            cells.append(
                "-"
                if row is None
                else f"{row['passing']}/{row['scenarios']} "
                f"{confidence.Interval(row['passed_runs'], row['runs'], row['ci'][0], row['ci'][1]).text()}"
            )
        lines.append(f"{cls:<16} " + " ".join(f"{c:>30}" for c in cells))
    return "\n".join(lines)


def by_wording(r: ScenarioResult) -> dict[str, Pooled]:
    """One scenario's runs on the original goal and on paraphrases."""
    return {
        "original": pooled([o for o in r.outcomes if o.wording == paraphrase.ORIGINAL_WORDING]),
        "paraphrased": pooled([o for o in r.outcomes if o.wording != paraphrase.ORIGINAL_WORDING]),
    }


def hides_details(r: ScenarioResult, show_heldout_plans: bool) -> bool:
    """A held-out scenario's failing plans and failure details are not shown or stored unless asked for explicitly:
    nobody fixes the planner by reading them (split.py)."""
    return split_of_result(r) is Split.HELDOUT and not show_heldout_plans


def _run_record(o: RunOutcomeLike, hidden: bool) -> dict:
    failures = [{"code": f.code.value} if hidden else {"code": f.code.value, "detail": f.detail} for f in o.failures]
    return {
        "passed": o.passed,
        "wording": o.wording,
        "seconds": round(o.seconds, 1),
        "metrics": o.metrics.model_dump(),
        "failures": failures,
        **({} if o.passed or hidden else {"plans": o.plans}),
    }


def scenario_record(r: ScenarioResult, show_heldout_plans: bool = False) -> dict:
    """The JSON of one scenario of one strategy (failing plans are kept for development scenarios, the key never is;
    a held-out scenario keeps only its failure codes unless ``show_heldout_plans``)."""
    hidden = hides_details(r, show_heldout_plans)
    split = split_of_result(r)
    return {
        "id": r.scenario.id,
        "split": split.value if split else None,
        "tier": r.scenario.tier.value,
        "difficulty": r.scenario.difficulty.value,
        "goal": r.scenario.goal,
        "classes": list(groups.classes_of(r.scenario)),
        "pass_rate": r.pass_rate,
        "ci": [round(scenario_interval(r).low, 3), round(scenario_interval(r).high, 3)],
        "passes": r.passes,
        "reasons": dict(r.reasons()),
        "by_wording": {k: v.model_dump() for k, v in by_wording(r).items()},
        "runs": [_run_record(o, hidden) for o in r.outcomes],
    }


def strategy_record(results: Sequence[ScenarioResult], price: Price, show_heldout_plans: bool = False) -> dict:
    everything = summarize_split(results)
    return {
        "summary": {tier: s.model_dump() for tier, s in summarize(results, price).items()},
        "by_split": everything,
        "by_class": class_summary(results),
        "wording_sensitive": [row.model_dump() for row in wording_sensitive(results)],
        "scenarios": [scenario_record(r, show_heldout_plans) for r in results],
    }


# ------------------------------------------------------------------ dev vs held-out, original vs paraphrased


def summarize_split(results: Sequence[ScenarioResult]) -> dict[str, dict]:
    """Per tier and over all tiers: dev and held-out pooled runs with the gap, and the same for the wording."""
    out: dict[str, dict] = {}
    for tier in (*TIERS, "all"):
        members = [r for r in results if tier == "all" or r.scenario.tier.value == tier]
        if not members:
            continue
        dev, held = pooled(_runs_of(members, Split.DEV)), pooled(_runs_of(members, Split.HELDOUT))
        original, para = pooled(_wording_runs(members, True)), pooled(_wording_runs(members, False))
        out[tier] = {
            "dev": dev.model_dump(),
            "heldout": held.model_dump(),
            "dev_minus_heldout": gap(dev, held),
            "original": original.model_dump(),
            "paraphrased": para.model_dump(),
            "original_minus_paraphrased": gap(original, para),
        }
    return out


class WordingRow(BaseModel, frozen=True):
    """One scenario where paraphrased runs pass clearly less than the original wording."""

    id: str
    tier: str
    split: str | None
    original: Pooled
    paraphrased: Pooled
    clear: bool  # the two 95% intervals do not overlap


#: paraphrased runs this many rate points below the original wording flag a scenario as wording-sensitive
WORDING_SENSITIVE_POINTS = confidence.DISAGREE_POINTS


def wording_sensitive(results: Sequence[ScenarioResult]) -> list[WordingRow]:
    """Scenarios whose paraphrased runs pass at least ``WORDING_SENSITIVE_POINTS`` below their original-wording runs
    (with few runs per wording this is a lead to re-measure, ``clear`` says whether the intervals separate)."""
    rows = []
    for r in results:
        w = by_wording(r)
        original, para = w["original"], w["paraphrased"]
        if not original.runs or not para.runs or original.rate - para.rate < WORDING_SENSITIVE_POINTS - 1e-9:
            continue
        split = split_of_result(r)
        rows.append(
            WordingRow(
                id=r.scenario.id,
                tier=r.scenario.tier.value,
                split=split.value if split else None,
                original=original,
                paraphrased=para,
                clear=original.low > para.high,
            )
        )
    return rows


def render_split(per_strategy: Mapping[str, Sequence[ScenarioResult]]) -> str:
    """Dev vs held-out (and original vs paraphrased, when any run used a paraphrase) per tier, per class and in all,
    one block per strategy."""
    lines = ["--- dev vs held-out (run pass rate [95% CI]; gap = dev - held-out)"]
    for name, results in per_strategy.items():
        table = summarize_split(results)
        lines.append(f"{name}:")
        lines.append(f"  {'tier/class':<16} {'dev':>18} {'held-out':>18} {'gap':>9}")
        rows = [(tier, row) for tier, row in table.items()]
        rows += [(cls, row) for cls, row in class_summary(results).items()]
        for label, row in rows:
            dev, held = Pooled(**row["dev"]), Pooled(**row["heldout"])
            lines.append(f"  {label:<16} {dev.text():>18} {held.text():>18} {_points(row['dev_minus_heldout']):>9}")
        if any(row["paraphrased"]["runs"] for row in table.values()):
            lines.append(f"  {'wording':<16} {'original':>18} {'paraphrased':>18} {'gap':>9}")
            for tier, row in table.items():
                original, para = Pooled(**row["original"]), Pooled(**row["paraphrased"])
                lines.append(
                    f"  {tier:<16} {original.text():>18} {para.text():>18} {_points(row['original_minus_paraphrased']):>9}"
                )
            sensitive = wording_sensitive(results)
            lines.append(
                f"  wording-sensitive (paraphrased >= {WORDING_SENSITIVE_POINTS * 100:.0f} pts below original): "
                + ("none" if not sensitive else str(len(sensitive)))
            )
            for row in sensitive:
                lines.append(
                    f"    {row.id:<38} {row.split or '-':<8} original {row.original.text():>14} "
                    f"paraphrased {row.paraphrased.text():>14}{'  CLEAR' if row.clear else ''}"
                )
    return "\n".join(lines)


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
    lines = [f"{'scenario':<38} " + " ".join(f"{n[-34:]:>34}" for n in names)]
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
        lines.append(f"{sid:<38} " + " ".join(f"{c:>34}" for c in cells))
    tiers = sorted({s["tier"] for _, rec in columns for s in rec["scenarios"]})
    for tier in tiers:
        cells = []
        for _, rec in columns:
            summary = rec["summary"].get(tier, {})
            rate = f"{summary.get('mean_pass_rate', 0):.0%}"
            if "planner_calls_per_run" in summary:
                rate += f" / {summary['planner_calls_per_run']:.1f}c"
            cells.append(rate)
        lines.append(f"{'MEAN ' + tier:<38} " + " ".join(f"{c:>34}" for c in cells))
    lines.append("(cells: pass rate / planner calls per run, c = calls; older files have no call counts)")
    return "\n".join(lines)


__all__ = [
    "RESULT_FILE_VERSION",
    "TIERS",
    "Pooled",
    "Price",
    "RunMetrics",
    "TierStats",
    "WordingRow",
    "by_wording",
    "class_summary",
    "gap",
    "hides_details",
    "load_result_file",
    "paired_rows",
    "pooled",
    "render_classes",
    "render_compare",
    "render_paired",
    "render_scenarios",
    "render_split",
    "render_tier_table",
    "scenario_interval",
    "scenario_record",
    "strategy_record",
    "summarize",
    "summarize_split",
    "summarize_tier",
    "wording_sensitive",
]
