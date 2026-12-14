"""The strategy comparison of the live tier runner (PAI-ORCH-031 phase 2), offline: a scripted planner whose model calls
go through a fake router that the metering wraps, so counts, tokens, rejections, replans and the tables are checked
without a model."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from pai.planning.models import TaskSpec
from tests.planning.live.tiers import comparison, metering, runner
from tests.planning.live.tiers.comparison import Price, RunMetrics
from tests.planning.live.tiers.spec import Code, Difficulty, Expect, Failing, Flags, Scenario, Sim, SimKind, Tier


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def step(i, cap, params=None, after=()):
    return TaskSpec(id=i, capability=cap, parameters=params or {}, depends_on=list(after))


def scenario(**kw):
    base = dict(
        id="t",
        tier=Tier.MEDIUM,
        goal="read the report",
        requester="laptop",
        difficulty=Difficulty.EASY,
        exercises=("files",),
    )
    return Scenario(**{**base, **kw})


GOOD = [step("a", "files.read", {"path": "/p"}), step("r", "chat.reply", after=("a",))]
BAD = [step("r", "chat.reply")]


class FakeRouter:
    """Stands in for LLMRouter: answers with a usage block, or raises when told to."""

    def __init__(self, fail_next=0):
        self.fail_next = fail_next

    async def generate_request(self, request, *, route=None):
        if self.fail_next:
            self.fail_next -= 1
            raise TimeoutError("model timed out")
        return SimpleNamespace(content="{}", usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=200))

    async def generate(self, messages, *, route=None, **extra):
        return SimpleNamespace(content="{}", usage=None)


class MeteredPlanner:
    """`create_plan` makes `calls` planner-route model calls for each plan it returns, like a re-plan loop would."""

    def __init__(self, *answers, router=None):
        self.answers = list(answers)  # each: (tasks, number of model calls it took)
        self.contexts = []
        self.router = metering.attach(router or FakeRouter())

    async def create_plan(self, goal, context):
        self.contexts.append(context)
        tasks, calls = self.answers.pop(0)
        for _ in range(calls):
            await self.router.generate_request(SimpleNamespace(), route=metering.PLANNER_ROUTE)
        if isinstance(tasks, Exception):
            raise tasks
        return SimpleNamespace(tasks=tasks)


class Pool:
    def __init__(self, planner):
        self.planner = planner
        self.keys = []

    async def get(self, *key):
        self.keys.append(key)
        return self.planner


# ---------------------------------------------------------------- metering


def test_metering_counts_calls_tokens_and_failures_of_one_run_only():
    router = metering.attach(FakeRouter(fail_next=1))
    assert metering.attach(router) is router  # a second attach does not double count

    async def calls():
        with metering.recording() as log:
            with pytest.raises(TimeoutError):
                await router.generate_request(SimpleNamespace(), route="planner")
            await router.generate_request(SimpleNamespace(), route="planner")
            await router.generate(["m"], route="chat")
        await router.generate_request(SimpleNamespace(), route="planner")  # outside a run: not recorded
        return log

    log = run(calls())
    assert [(c.route, c.failed) for c in log.calls] == [("planner", True), ("planner", False), ("chat", False)]
    ok = log.of_route("planner")[1]
    assert (ok.tokens_in, ok.tokens_out, ok.usage_known) == (1000, 200, True)
    assert log.calls[2].usage_known is False and log.calls[2].tokens_in == 0


def test_concurrent_runs_each_see_only_their_own_calls():
    router = metering.attach(FakeRouter())

    async def one(n):
        with metering.recording() as log:
            for _ in range(n):
                await router.generate_request(SimpleNamespace(), route="planner")
                await asyncio.sleep(0)
        return len(log.calls)

    async def both():
        return await asyncio.gather(one(2), one(5))

    assert run(both()) == [2, 5]


# ---------------------------------------------------------------- one run's numbers


def test_a_clean_single_plan_is_one_call_and_no_rejection():
    outcome = run(
        runner.run_once(
            Pool(MeteredPlanner((GOOD, 1))), scenario(expect=Expect(uses=(("files.read",),))), strategy="single_shot"
        )
    )
    assert outcome.passed
    m = outcome.metrics
    assert (m.planner_calls, m.tokens_in, m.tokens_out, m.plan_requests) == (1, 1000, 200, 1)
    assert (m.rejections, m.replans, m.stages, m.other_calls) == (0, 0, 0, 0)
    assert m.seconds > 0


def test_extra_model_calls_inside_one_plan_request_are_verifier_rejections():
    outcome = run(runner.run_once(Pool(MeteredPlanner((GOOD, 3))), scenario(expect=Expect(uses=(("files.read",),)))))
    assert (outcome.metrics.planner_calls, outcome.metrics.rejections) == (3, 2)


def test_a_planner_error_counts_one_rejection_but_an_unreachable_model_counts_none():
    s = scenario(expect=Expect(uses=(("files.read",),)))
    invalid = run(runner.run_once(Pool(MeteredPlanner((ValueError("plan invalid"), 2))), s))
    assert [f.code for f in invalid.failures] == [Code.PLANNER_ERROR]
    assert (invalid.metrics.planner_calls, invalid.metrics.rejections) == (2, 2)  # one extra call + the final error
    down = run(runner.run_once(Pool(MeteredPlanner((TimeoutError("Local LLM request failed: ReadTimeout"), 1))), s))
    assert [f.code for f in down.failures] == [Code.LLM_UNAVAILABLE] and down.metrics.rejections == 0


def test_a_staged_run_counts_its_second_plan_as_a_stage_and_a_replan_run_as_a_replan():
    staged = scenario(
        flags=Flags(staged_planning=True),
        expect=Expect(uses=(("files.list",),), continue_or_ref=True),
        sim=Sim(
            kind=SimKind.STAGED,
            outputs={"files.list": {"ok": True, "entries": ["/data/pai/app.log"]}},
            then=Expect(uses=(("files.read",),)),
        ),
    )
    stage1 = [step("a", "files.list", {"path": "/data/pai"}), step("m", "plan.continue", {"reason": "r"}, after=("a",))]
    stage2 = [step("b", "files.read", {"path": "/data/pai/app.log"}), step("r", "chat.reply", after=("b",))]
    out = run(runner.run_once(Pool(MeteredPlanner((stage1, 1), (stage2, 1))), staged, strategy="staged"))
    assert out.passed, out.failures
    assert (out.metrics.plan_requests, out.metrics.stages, out.metrics.replans, out.metrics.planner_calls) == (
        2,
        1,
        0,
        2,
    )

    replan = scenario(
        flags=Flags(replan_on_failure=True),
        expect=Expect(uses=(("files.read",),)),
        sim=Sim(
            kind=SimKind.REPLAN,
            fail=Failing("files.read", "invalid_input", "bad path"),
            replan_allowed=True,
            then=Expect(uses=(("files.read",),)),
        ),
    )
    first = [step("a", "files.read", {"path": "/p"}), step("r", "chat.reply", after=("a",))]
    fixed = [step("b", "files.read", {"path": "/q"}), step("r", "chat.reply", after=("b",))]
    out = run(runner.run_once(Pool(MeteredPlanner((first, 1), (fixed, 1))), replan))
    assert out.passed, out.failures
    assert (out.metrics.plan_requests, out.metrics.replans, out.metrics.stages) == (2, 1, 0)


def test_the_strategy_decides_whether_plan_continue_is_offered_and_unknown_names_are_refused():
    planner = MeteredPlanner((GOOD, 1), (GOOD, 1))
    pool = Pool(planner)
    s = scenario(expect=Expect(uses=(("files.read",),)))
    run(runner.run_once(pool, s, strategy="single_shot"))
    run(runner.run_once(pool, s, strategy="staged"))
    assert [k[2] for k in pool.keys] == [False, True]  # the planner pool is keyed by "plan.continue offered"
    assert "max_stages" not in planner.contexts[0] and planner.contexts[1]["stage"] == 1
    with pytest.raises(ValueError, match="unknown strategy"):
        run(runner.run_once(pool, s, strategy="auto"))  # named, not built yet


# ---------------------------------------------------------------- the comparison


def results_for(strategy_calls):
    """Two scenarios (one passes at 60%, one fails) run under a strategy that makes `strategy_calls` calls per run."""
    pool = Pool(None)
    s_ok, s_bad = (
        scenario(id="ok", expect=Expect(uses=(("files.read",),))),
        scenario(id="bad", expect=Expect(uses=(("files.read",),))),
    )

    async def go():
        out = []
        for s, plans in ((s_ok, [GOOD] * 3 + [BAD] * 2), (s_bad, [BAD] * 5)):
            pool.planner = MeteredPlanner(*[(p, strategy_calls) for p in plans])
            out.append(await runner.run_scenario(pool, s, 5))
        return out

    return run(go())


def test_run_strategies_runs_each_strategy_in_turn_and_reports_progress():
    pool = Pool(MeteredPlanner(*[(GOOD, 1)] * 6))
    s = scenario(expect=Expect(uses=(("files.read",),)))
    seen = []
    out = run(runner.run_strategies(pool, [s], 3, 2, ["single_shot", "staged"], lambda name, r: seen.append(name)))
    assert list(out) == ["single_shot", "staged"] and seen == ["single_shot", "staged"]
    assert all(r[0].pass_rate == 1.0 for r in out.values())


def test_tier_stats_aggregate_per_run_means_and_cost_per_passed_scenario():
    stats = comparison.summarize_tier(results_for(2), Price(input_per_million=1.0, output_per_million=2.0))
    assert (stats.scenarios, stats.passing, stats.runs) == (2, 1, 10)
    assert stats.mean_pass_rate == pytest.approx(0.3)
    assert stats.planner_calls_per_run == 2.0 and stats.tokens_in_per_run == 2000 and stats.tokens_out_per_run == 400
    assert stats.rejections_per_run == 1.0
    # 10 runs x (2000 in x $1 + 400 out x $2) per million = $0.028 for one passing scenario
    assert stats.cost_usd == pytest.approx(0.028) and stats.cost_per_passed_scenario == pytest.approx(0.028)
    assert stats.tokens_per_passed_scenario == 24000
    assert stats.failure_classes == {Code.MISSING_CAPABILITY.value: 7}


def test_a_tier_with_no_passing_scenario_has_no_cost_per_pass():
    stats = comparison.summarize_tier([results_for(1)[1]], Price())
    assert stats.passing == 0 and stats.cost_per_passed_scenario is None and stats.tokens_per_passed_scenario is None


def test_the_tier_table_has_a_column_per_strategy_and_a_row_per_metric():
    one, many = results_for(1), results_for(3)
    price = Price()
    text = comparison.render_tier_table(
        "tierB",
        {"single_shot": comparison.summarize_tier(one, price), "staged": comparison.summarize_tier(many, price)},
    )
    lines = {line.split("  ")[0].strip(): line for line in text.splitlines()}
    assert "single_shot" in text and "staged" in text
    for label in (
        "scenarios passing (>=60%)",
        "planner calls / run",
        "planner tokens in / run",
        "planner tokens out / run",
        "planning latency s / run",
        "verifier rejections / run",
        "replans / run",
        "cost / passed scenario",
    ):
        assert label in lines, label
    assert "1.00" in lines["planner calls / run"] and "3.00" in lines["planner calls / run"]
    per = comparison.render_scenarios("tierB", {"single_shot": one, "staged": many})
    assert "60% [23-88] / 1.0" in per and "0% [0-43] / 3.0 F" in per


def test_the_result_file_round_trips_and_old_single_strategy_files_still_compare(tmp_path):
    price = Price()
    record = comparison.strategy_record(results_for(2), price)
    new = tmp_path / "new.json"
    new.write_text(
        json.dumps(
            {
                "version": 2,
                "model": "m/q",
                "prompt_version": "v9",
                "strategies": {"single_shot": record, "staged": record},
            }
        )
    )
    old = tmp_path / "old.json"
    old.write_text(
        json.dumps(
            {
                "model": "m/q",
                "prompt_version": "v8",
                "strategy": "single_shot",
                "summary": {"tierB": {"mean_pass_rate": 0.5}},
                "scenarios": [
                    {"id": "ok", "tier": "tierB", "pass_rate": 0.6, "runs": [{"passed": True, "seconds": 1}]}
                ],
            }
        )
    )
    columns = comparison.load_result_file(new) + comparison.load_result_file(old)
    assert [name for name, _ in columns] == ["v9@q:single_shot", "v9@q:staged", "v8@q:single_shot"]
    text = comparison.render_compare(columns)
    assert "60% / 2.0c" in text and "60%" in text and "MEAN tierB" in text
    assert record["scenarios"][0]["runs"][0]["metrics"]["planner_calls"] == 2
    assert RunMetrics.model_validate(record["scenarios"][0]["runs"][0]["metrics"]).tokens_in == 2000
    assert "key" not in json.dumps(record).lower()
