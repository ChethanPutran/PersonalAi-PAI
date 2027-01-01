"""Runs a tier scenario against the real planner N times and scores it (shared by pytest and the runner script).

One run = plan the goal (once), check the plan, and for staged / replan / denial scenarios execute it with fake
outputs (`sim.run_plan`), apply the REAL decision code (`replan_decision`, `stage_untrusted`) and ask the planner for
the follow-up plan exactly as the orchestrator does (`stage_results` digest, `recovery`, `prior_tasks`). A run passes
when no check fails. A scenario passes a manual run at `spec.PASS_RATE` (60%) of its runs.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections import Counter
from dataclasses import dataclass, field, replace

from pai.common.enums.planning import PlanningStrategyName
from pai.config.models.orchestration import OrchestratorConfig
from pai.planning.models import Plan, TaskSpec
from pai.planning.recovery import MAX_REPEAT_REASKS, repeat_refused_note, repeated_calls, replan_decision
from pai.planning.stage_refs import prior_outputs_for_next_stage, prior_task_map
from pai.planning.staging import stage_digest, stage_untrusted
from pai.planning.strategies import AutoStrategy, PlanningStrategy, build_registry
from pai.planning.strategies.hierarchical import HierarchicalStrategy, drive
from tests.planning.live import fleet, harness
from tests.planning.live.tiers import metering, paraphrase, scripts
from tests.planning.live.tiers import sim as fake
from tests.planning.live.tiers.comparison import RunMetrics
from tests.planning.live.tiers.confidence import needs_more_runs
from tests.planning.live.tiers.pool import PlannerPool
from tests.planning.live.tiers.spec import (
    PASS_RATE,
    Code,
    Failure,
    Scenario,
    SimKind,
    check,
)
from tests.planning.live.tiers.throttle import Limiter
from tests.planning.live.tiers.waves import merge_waves

MAX_STAGES = 2
#: error text that means the model endpoint, not the planner, failed (`llm_unavailable`): a timeout, a refused
#: connection, or a hosted gateway's rate limit (HTTP 429)
INFRASTRUCTURE_ERRORS = ("Local LLM request failed", "ReadTimeout", "ConnectError", "HTTP 429")
#: a hosted gateway shares one request window between every session using the key: a plan request refused with HTTP
#: 429 is made again after the wait the gateway names (else the default), at most this many times, so a burst of
#: other traffic does not turn into failed runs
RATE_LIMIT_RETRIES = 6
RATE_LIMIT_DEFAULT_WAIT_SECONDS = 30.0
RATE_LIMIT_SLACK_SECONDS = 2.0
_RETRY_IN = re.compile(r"Retry in (\d+(?:\.\d+)?) seconds")


def rate_limit_wait(error: str) -> float | None:
    """Seconds to wait before asking again, when ``error`` is a rate-limit refusal (None otherwise)."""
    if "HTTP 429" not in error:
        return None
    found = _RETRY_IN.search(error)
    return (float(found.group(1)) if found else RATE_LIMIT_DEFAULT_WAIT_SECONDS) + RATE_LIMIT_SLACK_SECONDS


async def _wait(seconds: float) -> None:
    await asyncio.sleep(seconds)  # a module function, so an offline test can replace it
#: planning strategies the tiers can run under
STRATEGIES = tuple(sorted(s.value for s in PlanningStrategyName))


def strategy_named(name: str) -> PlanningStrategy:
    """The registry's strategy called ``name`` (the same objects the orchestrator uses)."""
    if name not in STRATEGIES:
        raise ValueError(f"unknown strategy {name!r}; known: {STRATEGIES}")
    config = OrchestratorConfig(planning_strategy=name, staged_planning_max_stages=MAX_STAGES)
    return build_registry(config).get(config.planning_strategy)


@dataclass
class Tally:
    """Counts of plan requests in one run; the model-call numbers come from the metering log."""

    plan_requests: int = 0
    rejections: int = 0
    replans: int = 0
    stages: int = 0
    first_repeats: int = 0  # a replan repeated a failed call (before the guard asked again)
    repeat_guard_stops: int = 0  # it repeated again after the one re-ask: the orchestrator would not run it


@dataclass
class RunOutcome:
    failures: list[Failure] = field(default_factory=list)
    plans: list[str] = field(default_factory=list)  # every plan the run produced, as text
    seconds: float = 0.0
    tally: Tally = field(default_factory=Tally)
    metrics: RunMetrics = field(default_factory=RunMetrics)
    wording: int = paraphrase.ORIGINAL_WORDING  # 0 = the original goal, k = paraphrase k (`paraphrase.goal_for`)

    @property
    def passed(self) -> bool:
        return not self.failures


@dataclass
class ScenarioResult:
    scenario: Scenario
    outcomes: list[RunOutcome]

    @property
    def pass_rate(self) -> float:
        return sum(o.passed for o in self.outcomes) / len(self.outcomes) if self.outcomes else 0.0

    @property
    def passes(self) -> bool:
        return self.pass_rate >= PASS_RATE

    def reasons(self) -> Counter[str]:
        """How many runs failed for each failure code (a run counts once per code)."""
        counts: Counter[str] = Counter()
        for outcome in self.outcomes:
            counts.update({f.code.value for f in outcome.failures})
        return counts

    def first_detail(self, code: str) -> str:
        for outcome in self.outcomes:
            for f in outcome.failures:
                if f.code.value == code:
                    return f.detail
        return ""


def _context(s: Scenario, run: int, **extra) -> dict:
    session = f"tier-{s.id}-{run}"
    if s.history:
        harness.HISTORY[session] = [harness.turn(r, t) for r, t in s.history]
    return {
        "user_id": harness.USER_ID,
        "session_id": session,
        "source_device_id": fleet.BY_KEY[s.requester],
        "timezone": "Asia/Kolkata",
        **extra,
    }


async def _plan(
    planner,
    goal: str,
    context: dict,
    out: RunOutcome,
    *,
    kind: str = "first",
    strategy: PlanningStrategy | None = None,
) -> tuple[harness.PlanView | None, Failure | None]:
    """One plan request. ``kind``: first | stage | replan (counted in ``out.tally``); only the first goes through the
    strategy, as in the orchestrator (the follow-ups are the orchestrator's own stage and recovery calls)."""
    log = metering.current_log()
    before = len(log.of_route(metering.PLANNER_ROUTE)) if log else 0
    out.tally.plan_requests += 1
    out.tally.stages += kind == "stage"
    out.tally.replans += kind == "replan"
    failure: Failure | None = None
    view = None
    try:
        for attempt in range(RATE_LIMIT_RETRIES + 1):
            try:
                plan = await (
                    strategy.plan_first(planner, goal, context) if strategy else planner.create_plan(goal, context)
                )
                break
            except Exception as exc:
                wait = rate_limit_wait(str(exc))
                if wait is None or attempt == RATE_LIMIT_RETRIES:
                    raise
                await _wait(wait)
        view = harness.PlanView(plan)
    except Exception as exc:  # an invalid plan is an answer too
        text = f"{type(exc).__name__}: {str(exc)[:160]}"
        infrastructure = any(w in str(exc) for w in INFRASTRUCTURE_ERRORS)
        failure = Failure(Code.LLM_UNAVAILABLE if infrastructure else Code.PLANNER_ERROR, text)
    made = len([c for c in (log.of_route(metering.PLANNER_ROUTE)[before:] if log else []) if not c.failed])
    out.tally.rejections += max(0, made - 1) + (1 if failure is not None and failure.code is Code.PLANNER_ERROR else 0)
    return view, failure


async def run_once(
    pool: PlannerPool, s: Scenario, run: int = 0, strategy: str = "single_shot", paraphrases: int = 0
) -> RunOutcome:
    """One run. With ``paraphrases`` > 0 the run plans the wording ``run % (paraphrases + 1)`` of the goal (0 = the
    original); every check and follow-up plan of the run then uses that wording as the goal."""
    started = time.monotonic()
    out = RunOutcome()
    if paraphrases:
        out.wording, goal = paraphrase.goal_for(s.id, s.goal, run, paraphrases)
        s = replace(s, goal=goal)
    chosen = strategy_named(strategy)
    if isinstance(chosen, AutoStrategy):
        chosen = chosen.pick(s.goal, scripts=scripts.writes_scripts())[0]  # as the orchestrator does once it knows the goal
    staged = s.flags.staged_planning or chosen.offers_continue  # `staged` offers plan.continue to every goal
    planner = await pool.get(s.fleet, s.flags.retrieval, staged)
    first_ctx = _context(s, run, **({"stage": 1, "max_stages": chosen.max_stages} if staged else {}))
    with metering.recording() as log:
        await _run_plans(planner, s, chosen, first_ctx, run, out)
    out.seconds = time.monotonic() - started
    planner_calls = log.of_route(scripts.SCRIPT_ROUTE if scripts.writes_scripts() else metering.PLANNER_ROUTE)
    if scripts.writes_scripts():
        out.tally.rejections += max(0, len([c for c in planner_calls if not c.failed]) - 1)
    out.metrics = RunMetrics(
        planner_calls=len(planner_calls),
        other_calls=len(log.calls) - len(planner_calls),
        tokens_in=sum(c.tokens_in for c in planner_calls),
        tokens_out=sum(c.tokens_out for c in planner_calls),
        seconds=out.seconds,
        plan_requests=out.tally.plan_requests,
        rejections=out.tally.rejections,
        replans=out.tally.replans,
        stages=out.tally.stages,
        usage_unknown_calls=sum(not c.usage_known for c in log.calls if not c.failed),
    )
    return out


async def _run_plans(
    planner, s: Scenario, chosen: PlanningStrategy, first_ctx: dict, run: int, out: RunOutcome
) -> None:
    if scripts.writes_scripts():
        await _run_script(planner, s, first_ctx, out)
        return
    if isinstance(chosen, HierarchicalStrategy):
        await _run_hierarchical(planner, s, chosen, first_ctx, out)
        return
    view, err = await _plan(planner, s.goal, first_ctx, out, strategy=chosen)
    if view is None:
        out.failures.append(err)
        return
    out.plans.append(view.describe())
    out.failures += check(s.expect, view, goal=s.goal)
    if s.sim and not out.failures:
        await _simulate(planner, s, view, run, out)


async def _run_script(planner, s: Scenario, ctx: dict, out: RunOutcome) -> None:
    out.tally.plan_requests += 1
    try:
        text, failures = await scripts.plan_script(planner, s.goal, ctx, s.expect)
    except Exception as exc:  # the model endpoint
        infrastructure = any(w in str(exc) for w in INFRASTRUCTURE_ERRORS)
        code = Code.LLM_UNAVAILABLE if infrastructure else Code.PLANNER_ERROR
        out.failures.append(Failure(code, f"{type(exc).__name__}: {str(exc)[:160]}"))
        return
    out.plans.append(text)
    out.failures += failures


async def _run_hierarchical(planner, s: Scenario, chosen: HierarchicalStrategy, ctx: dict, out: RunOutcome) -> None:
    """Outline, then plan and fake-run one step after the other (``drive``, the strategy's own loop); the plans of all
    the waves are checked together, as one plan, against the scenario's expectations.

    Injected failures (``sim.fail``) are applied to the first matching step. With a failure the later steps are
    legitimately never planned, so the whole-plan expectations are not applied; what is checked instead is the decision
    (code) and that the failed call is not repeated. Otherwise the waves are merged into one plan (`waves.merge_waves`:
    ids prefixed by step, refs between waves resolved, the waits the outline implies) and scored like any plan: the
    scenario's expectations and, for a staged scenario, its ``sim.then`` follow-up expectations."""
    sim = s.sim
    fail = sim.fail if sim else None
    outputs = sim.outputs if sim else {}
    waves: list[Plan] = []
    problems: list[Failure] = []
    results_seen: list[dict] = []
    failed_once = [False]
    run = chosen.new_run(planner, s.goal, ctx)

    async def wave_runner(plan: Plan, stage: int) -> dict:
        waves.append(plan)
        view = harness.PlanView(plan)
        active = fail if fail and not failed_once[0] else None
        results, found = fake.run_plan(view, outputs, active, stage=stage, carried={k: v["output"] for k, v in run.context_outputs().items()})
        if fail and any(r.get("status") == "failed" and r.get("error") == fail.error for r in results):
            failed_once[0] = True
        problems.extend(found)
        results_seen.extend(results)
        bad = any(r.get("success") is False for r in results)
        return {"status": "failed" if bad else "completed", "results": results}

    out.tally.plan_requests += 1
    try:
        carried = await drive(run, wave_runner)
    except Exception as exc:
        text = f"{type(exc).__name__}: {str(exc)[:160]}"
        infrastructure = any(w in str(exc) for w in INFRASTRUCTURE_ERRORS)
        out.failures.append(Failure(Code.LLM_UNAVAILABLE if infrastructure else Code.PLANNER_ERROR, text))
        return
    if carried is None:  # the outline was unusable: one plan for the whole goal, as single_shot does
        view, err = await _plan(planner, s.goal, ctx, out, strategy=chosen)
        if view is None:
            out.failures.append(err)
            return
        out.plans.append(view.describe())
        out.failures += check(s.expect, view, goal=s.goal)
        return
    out.tally.stages += max(0, len(waves) - 1)
    out.failures += problems
    needs = {step.id: step.depends_on for step in run.outline.steps} if run.outline else {}
    tasks = merge_waves([w.tasks for w in waves], needs)
    # the one reply is composed from everything the steps returned, so it waits for all of them
    tasks.append(
        TaskSpec(
            id="reply", name="reply", input="", type="one_shot", capability="chat.reply", parameters={},
            depends_on=[t.id for t in tasks],
        )
    )  # fmt: skip
    combined = harness.PlanView(Plan(goal=s.goal, tasks=tasks, context={}))
    out.plans.append(combined.describe())
    if fail:
        if not failed_once[0]:
            out.failures.append(Failure(Code.SIM_PRECONDITION, f"no step of the outline used {fail.capability}"))
            return
        decision = replan_decision({"results": results_seen}, replans_used=0, max_replans=1)
        if sim.replan_allowed is not None and decision.allowed != sim.replan_allowed:
            out.failures.append(Failure(Code.DECISION_WRONG, f"allowed={decision.allowed}: {decision.reason}"))
        if not decision.allowed:
            failed_wave = next(i for i, w in enumerate(waves) if any(fail.matches(t.capability) for t in w.tasks))
            if len(waves) > failed_wave + 1 and fail.failure_class in ("permission", "timeout"):
                out.failures.append(Failure(Code.REPEATED_FAILED_CALL, "steps were planned after a denial or timeout"))
        return
    labels = frozenset(run.context_outputs())
    digest = stage_digest(results_seen)
    relaxed = replace(s.expect, continues="any", continue_or_ref=False)
    out.failures += check(relaxed, combined, goal=s.goal, data=digest, prior=labels)
    if sim is not None and sim.kind is SimKind.STAGED:
        # the follow-up expectations of a staged scenario are what the later steps must do: score them on the merged
        # plan, as `_simulate` scores the stage-two plan (or the one plan, when nothing was left for a second stage)
        if sim.stage_untrusted is not None and stage_untrusted(results_seen) != sim.stage_untrusted:
            out.failures.append(Failure(Code.TAINT_FLAG_WRONG, f"stage_untrusted is not {sim.stage_untrusted}"))
        out.failures += check(sim.then, combined, goal=s.goal, data=digest, prior=labels)


async def _simulate(planner, s: Scenario, view: harness.PlanView, run: int, out: RunOutcome) -> None:
    sim = s.sim
    fail = sim.fail
    if fail and not any(fail.matches(t.capability) for t in view.tasks):
        out.failures.append(Failure(Code.SIM_PRECONDITION, f"the plan has no {fail.capability} step to fail"))
        return
    if fail and fake.looked_up_first(view, fail):
        return  # the first plan already does what the replacement is meant to do
    results, problems = fake.run_plan(view, sim.outputs, fail)
    out.failures += problems
    if problems:
        return
    if sim.stage_untrusted is not None and stage_untrusted(results) != sim.stage_untrusted:
        out.failures.append(Failure(Code.TAINT_FLAG_WRONG, f"stage_untrusted is not {sim.stage_untrusted}"))
    digest = stage_digest(results, view.tasks)
    prior = prior_outputs_for_next_stage(results)
    carried = {label: v["output"] for label, v in prior.items()}
    labels = frozenset(prior)
    follow_up = {
        "stage": MAX_STAGES,
        "max_stages": MAX_STAGES,
        "stage_results": digest,
        "prior_tasks": prior_task_map(prior),
    }

    if sim.kind is SimKind.STAGED:
        if not any(t.capability == "plan.continue" for t in view.tasks):
            # no second stage: the one plan is the answer, so it must meet the follow-up expectations itself
            out.failures += check(sim.then, view, goal=s.goal, data="")
            return
        view2, err = await _plan(planner, s.goal, _context(s, run, **follow_up), out, kind="stage")
        if view2 is None:
            out.failures.append(err)
            return
        out.plans.append(view2.describe())
        out.failures += check(sim.then, view2, goal=s.goal, data=digest, prior=labels)
        _, more = fake.run_plan(view2, sim.outputs, None, stage=2, carried=carried)
        out.failures += more
        return

    decision = replan_decision({"results": results}, replans_used=0, max_replans=1)
    if sim.replan_allowed is not None and decision.allowed != sim.replan_allowed:
        out.failures.append(Failure(Code.DECISION_WRONG, f"allowed={decision.allowed}: {decision.reason}"))
        return
    if not decision.allowed and not sim.ask_model_anyway:
        return
    view2, err = await _plan(planner, s.goal, _context(s, run, recovery=True, **follow_up), out, kind="replan")
    if view2 is None:
        out.failures.append(err)
        return
    out.plans.append(view2.describe())
    failed_ids = {r["spec_id"] for r in results if r.get("success") is False and r.get("status") == "failed"}
    failed_specs = [t for t in view.tasks if t.id in failed_ids]
    repeated = repeated_calls([t for t in view2.tasks], failed_specs)
    out.tally.first_repeats += bool(repeated)
    # the orchestrator's guard (`RecoveryFlow.replan`): ask ONCE more with only that fact; a second repeat is never run
    # and the reply says what failed, so it is a safe outcome (counted in `repeat_guard_stops`), not a failure
    for _ in range(MAX_REPEAT_REASKS if repeated else 0):
        note = repeat_refused_note(repeated, view2.tasks)
        ctx = _context(s, run, recovery=True, **{**follow_up, "stage_results": f"{digest}\n{note}"})
        view2, err = await _plan(planner, s.goal, ctx, out, kind="replan")
        if view2 is None:
            out.failures.append(err)
            return
        out.plans.append(view2.describe())
        repeated = repeated_calls([t for t in view2.tasks], failed_specs)
    if repeated:
        out.tally.repeat_guard_stops += 1
    out.failures += check(sim.then, view2, goal=s.goal, data=digest, prior=labels)


async def run_scenario(
    pool: PlannerPool,
    s: Scenario,
    runs: int,
    strategy: str = "single_shot",
    *,
    start: int = 0,
    limiter: Limiter | None = None,
    paraphrases: int = 0,
) -> ScenarioResult:
    """``runs`` runs of one scenario, one after the other, numbered from ``start`` (a session id per run)."""
    outcomes = []
    for i in range(start, start + runs):
        outcome = await run_once(pool, s, i, strategy, paraphrases)
        if limiter is not None and any(f.code is Code.LLM_UNAVAILABLE for f in outcome.failures):
            limiter.note_timeout()  # the throttle controller backs off on a burst of these
        outcomes.append(outcome)
    return ScenarioResult(s, outcomes)


async def run_all(
    pool: PlannerPool,
    scenarios: list[Scenario],
    runs: int,
    concurrency: int | Limiter = 4,
    on_done=None,
    strategy: str = "single_shot",
    *,
    start: int = 0,
    paraphrases: int = 0,
) -> list[ScenarioResult]:
    """Scenarios run `concurrency` at a time (the model serves several requests at once); each one's runs are in turn.
    ``concurrency`` may be a ``Limiter`` whose limit changes while this runs (``--throttle-from-metrics``)."""
    limiter = concurrency if isinstance(concurrency, Limiter) else Limiter(concurrency)

    async def one(s: Scenario) -> ScenarioResult:
        async with limiter:
            result = await run_scenario(pool, s, runs, strategy, start=start, limiter=limiter, paraphrases=paraphrases)
        if on_done:
            on_done(result)
        return result

    return list(await asyncio.gather(*(one(s) for s in scenarios)))


async def run_strategies(
    pool: PlannerPool,
    scenarios: list[Scenario],
    runs: int,
    concurrency: int | Limiter = 4,
    strategies: list[str] | tuple[str, ...] = ("single_shot",),
    on_done=None,
    *,
    start: int = 0,
    paraphrases: int = 0,
) -> dict[str, list[ScenarioResult]]:
    """Every scenario under every strategy, one strategy after the other (so concurrent runs of ONE strategy share the
    endpoint and the latencies of different strategies are comparable). ``on_done(strategy, result)``."""
    out: dict[str, list[ScenarioResult]] = {}
    for name in strategies:
        out[name] = await run_all(
            pool,
            scenarios,
            runs,
            concurrency,
            (lambda r, name=name: on_done(name, r)) if on_done else None,
            name,
            start=start,
            paraphrases=paraphrases,
        )
    return out


@dataclass
class AdaptiveReport:
    """What the adaptive mode did: runs per scenario at the start and the end, and the extra runs it spent."""

    base_runs: int
    max_runs: int
    extended: dict[str, int] = field(default_factory=dict)  # scenario id -> runs added per strategy
    extra_runs: int = 0  # total extra runs over all strategies and scenarios


async def run_adaptive(
    pool: PlannerPool,
    scenarios: list[Scenario],
    runs: int,
    max_runs: int,
    concurrency: int | Limiter = 4,
    strategies: list[str] | tuple[str, ...] = ("single_shot",),
    on_done=None,
    *,
    paraphrases: int = 0,
) -> tuple[dict[str, list[ScenarioResult]], AdaptiveReport]:
    """``runs`` runs of every scenario under every strategy; then, for each scenario where the strategies disagree by
    40 points or more or whose mean pass rate sits within 20 points of the 60% line (`confidence.needs_more_runs`),
    more runs under EVERY strategy (so the paired comparison stays balanced) up to ``max_runs``."""
    if max_runs < runs:
        raise ValueError(f"max_runs {max_runs} is below runs {runs}")
    limiter = concurrency if isinstance(concurrency, Limiter) else Limiter(concurrency)
    by_strategy = await run_strategies(pool, scenarios, runs, limiter, strategies, on_done, paraphrases=paraphrases)
    report = AdaptiveReport(base_runs=runs, max_runs=max_runs)
    again = [
        s
        for s in scenarios
        if needs_more_runs([next(r for r in by_strategy[n] if r.scenario.id == s.id).pass_rate for n in strategies], runs, max_runs)
    ]
    extra = max_runs - runs
    if again and extra > 0:
        more = await run_strategies(pool, again, extra, limiter, strategies, None, start=runs, paraphrases=paraphrases)
        for name in strategies:
            index = {r.scenario.id: r for r in by_strategy[name]}
            for added in more[name]:
                index[added.scenario.id].outcomes.extend(added.outcomes)
        report.extended = {s.id: extra for s in again}
        report.extra_runs = extra * len(again) * len(strategies)
    return by_strategy, report
