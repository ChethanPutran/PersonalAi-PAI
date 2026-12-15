"""Wilson intervals, the paired comparison, goal classes, the adaptive rule and the adaptive run (PAI-ORCH-033), offline."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from pai.planning.models import TaskSpec
from tests.planning.live.tiers import comparison, runner
from tests.planning.live.tiers.confidence import Interval, Verdict, compare_pair, needs_more_runs, paired_table, wilson
from tests.planning.live.tiers.runner import RunOutcome, ScenarioResult
from tests.planning.live.tiers.spec import Code, Difficulty, Expect, Failure, Scenario, Tier


def test_wilson_matches_known_values_and_behaves_at_the_edges():
    low, high = wilson(3, 5).low, wilson(3, 5).high
    assert (round(low, 3), round(high, 3)) == (0.231, 0.882)  # the textbook 3 of 5
    zero, full = wilson(0, 5), wilson(5, 5)
    assert zero.low == 0.0 and zero.high == pytest.approx(0.434, abs=1e-3)
    assert full.high == 1.0 and full.low == pytest.approx(0.566, abs=1e-3)
    assert wilson(0, 0) == Interval(0, 0, 0.0, 1.0) and wilson(0, 0).text() == "-"
    assert wilson(30, 50).high - wilson(30, 50).low < wilson(3, 5).high - wilson(3, 5).low  # more runs, tighter
    assert wilson(3, 5).text() == "60% [23-88]"
    with pytest.raises(ValueError):
        wilson(6, 5)


def test_a_pair_is_clear_only_when_the_intervals_do_not_overlap():
    assert compare_pair(wilson(5, 5), wilson(0, 5)) == (Verdict.WIN, True)
    assert compare_pair(wilson(0, 5), wilson(5, 5)) == (Verdict.LOSS, True)
    assert compare_pair(wilson(4, 5), wilson(3, 5)) == (Verdict.WIN, False)  # higher, but the intervals overlap
    assert compare_pair(wilson(3, 5), wilson(3, 5)) == (Verdict.TIE, False)
    assert compare_pair(wilson(6, 10), wilson(3, 5)) == (Verdict.TIE, False)  # same rate, different n


def test_the_paired_table_counts_wins_ties_losses_and_clear_ones():
    per = {
        "a": {"s1": wilson(10, 10), "s2": wilson(3, 5), "s3": wilson(0, 10)},
        "b": {"s1": wilson(0, 10), "s2": wilson(3, 5), "s3": wilson(8, 10)},
    }
    (row,) = paired_table(per)
    assert (row.wins, row.ties, row.losses, row.clear_wins, row.clear_losses) == (1, 1, 1, 1, 1)
    assert not row.clearly_better and row.scenarios == 3
    (row,) = paired_table({"a": {"s": wilson(10, 10)}, "b": {"s": wilson(0, 10)}})
    assert row.clearly_better


def test_the_adaptive_rule_adds_runs_on_disagreement_or_near_the_pass_line_and_never_past_the_cap():
    assert needs_more_runs([1.0, 0.0], 5, 10)  # strategies disagree by 100 points
    assert needs_more_runs([1.0, 0.6], 5, 10)  # exactly 40 points apart counts
    assert not needs_more_runs([1.0, 1.0], 5, 10)
    assert needs_more_runs([0.6, 0.6, 0.6], 5, 10)  # on the line
    assert needs_more_runs([0.4], 5, 10) and needs_more_runs([0.8], 5, 10)  # within 20 points
    assert not needs_more_runs([1.0, 1.0], 5, 10) and not needs_more_runs([0.0, 0.2], 5, 10)
    assert not needs_more_runs([1.0, 0.0], 10, 10) and not needs_more_runs([], 5, 10)


# ------------------------------------------------------------------ the runner


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def step(i, cap, params=None, after=()):
    return TaskSpec(id=i, capability=cap, parameters=params or {}, depends_on=list(after))


GOOD = [step("a", "files.read", {"path": "/p"}), step("r", "chat.reply", after=("a",))]
BAD = [step("r", "chat.reply")]


def scenario(id="t", **kw):
    base = dict(
        id=id, tier=Tier.MEDIUM, goal="read the report", requester="laptop", difficulty=Difficulty.EASY,
        exercises=("files",), expect=Expect(uses=(("files.read",),)),
    )  # fmt: skip
    return Scenario(**{**base, **kw})


class ByStrategyPlanner:
    """Plans by scenario id and strategy so each strategy has its own pass rate: `rates[(id, strategy)]` is the share
    of GOOD plans; counts per key make the answers deterministic."""

    def __init__(self, rates):
        self.rates, self.counts, self.requests = rates, {}, []

    async def create_plan(self, goal, context):
        sid = context["session_id"].split("-")[1]
        strategy = self.current
        key = (sid, strategy)
        n = self.counts[key] = self.counts.get(key, 0) + 1
        self.requests.append((sid, strategy, context["session_id"]))
        return SimpleNamespace(tasks=GOOD if (n - 1) % 5 < round(self.rates[key] * 5) else BAD)


class Pool:
    def __init__(self, planner):
        self.planner = planner

    async def get(self, *_a):
        return self.planner


def test_adaptive_runs_extra_only_where_the_rule_says_and_reports_how_many(monkeypatch):
    planner = ByStrategyPlanner(
        {
            ("steady", "single_shot"): 1.0, ("steady", "staged"): 1.0,  # agree, far from the line: no extra runs
            ("split", "single_shot"): 1.0, ("split", "staged"): 0.0,  # disagree: extra runs
            ("edge", "single_shot"): 0.6, ("edge", "staged"): 0.6,  # on the pass line: extra runs
        }
    )  # fmt: skip
    original = runner.run_once

    async def run_once(pool, s, run=0, strategy="single_shot", paraphrases=0):
        planner.current = strategy
        return await original(pool, s, run, strategy, paraphrases)

    monkeypatch.setattr(runner, "run_once", run_once)
    scenarios = [scenario("steady"), scenario("split"), scenario("edge")]
    # the scenario ids contain no "-", so the planner can read it back from the session id "tier-<id>-<run>"
    by_strategy, report = run(runner.run_adaptive(Pool(planner), scenarios, 5, 10, 3, ["single_shot", "staged"]))
    runs = {n: {r.scenario.id: len(r.outcomes) for r in rs} for n, rs in by_strategy.items()}
    assert runs["single_shot"] == {"steady": 5, "split": 10, "edge": 10} == runs["staged"]
    assert report.extra_runs == 2 * 5 * 2 and sorted(report.extended) == ["edge", "split"]
    sessions = [s for sid, _, s in planner.requests if sid == "split"]
    assert len(set(sessions)) == len(sessions) // 2 == 10  # extra runs are new runs, not repeats of run 0..4


def test_adaptive_with_max_runs_equal_to_runs_adds_nothing():
    planner = ByStrategyPlanner({("t", "single_shot"): 0.6})
    planner.current = "single_shot"
    by_strategy, report = run(runner.run_adaptive(Pool(planner), [scenario("t")], 5, 5, 2, ["single_shot"]))
    assert report.extra_runs == 0 and len(by_strategy["single_shot"][0].outcomes) == 5
    with pytest.raises(ValueError):
        run(runner.run_adaptive(Pool(planner), [scenario("t")], 5, 4, 2, ["single_shot"]))


# ------------------------------------------------------------------ tables and JSON


def result(sid, passes, runs, **kw):
    outcomes = []
    for i in range(runs):
        o = RunOutcome()
        if i >= passes:
            o.failures.append(Failure(Code.MISSING_CAPABILITY, "x"))
        outcomes.append(o)
    return ScenarioResult(scenario(sid, **kw), outcomes)


def test_tables_and_json_carry_the_interval_the_paired_view_and_the_class_summary():
    a = [result("s1", 5, 5), result("s2", 3, 5)]
    b = [result("s1", 0, 5), result("s2", 3, 5)]
    price = comparison.Price()
    stats = comparison.summarize_tier(a, price)
    assert (stats.passed_runs, stats.runs) == (8, 10) and stats.run_pass_low < 0.8 < stats.run_pass_high
    assert "80% [49-94]" in comparison.render_tier_table("tierB", {"x": stats})
    text = comparison.render_scenarios("tierB", {"a": a, "b": b})
    assert "100% [57-100]" in text and "60% [23-88]" in text
    paired = comparison.render_paired({"a": a, "b": b})
    assert "a clearly better" in paired and "paired comparison" in paired
    classes = comparison.render_classes({"a": a, "b": b})
    assert "single" in classes or "chain" in classes
    record = json.loads(json.dumps(comparison.strategy_record(a, price), default=str))
    assert record["scenarios"][1]["ci"] == [0.231, 0.882] and record["scenarios"][0]["classes"]
    assert record["by_class"] and comparison.RESULT_FILE_VERSION >= 3
