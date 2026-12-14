"""Runs a tier scenario against the real planner N times and scores it (shared by pytest and the runner script).

One run = plan the goal (once), check the plan, and for staged / replan / denial scenarios execute it with fake
outputs (`sim.run_plan`), apply the REAL decision code (`replan_decision`, `stage_untrusted`) and ask the planner for
the follow-up plan exactly as the orchestrator does (`stage_results` digest, `recovery`, `prior_tasks`). A run passes
when no check fails. A scenario passes a manual run at `spec.PASS_RATE` (60%) of its runs.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from dataclasses import dataclass, field

from pai.planning.recovery import repeated_calls, replan_decision
from pai.planning.stage_refs import prior_outputs_for_next_stage, prior_task_map
from pai.planning.staging import stage_digest, stage_untrusted
from tests.planning.live import fleet, harness
from tests.planning.live.tiers import sim as fake
from tests.planning.live.tiers.pool import PlannerPool
from tests.planning.live.tiers.spec import (
    PASS_RATE,
    Code,
    Failure,
    Scenario,
    SimKind,
    check,
)

MAX_STAGES = 2
#: planning strategies the tiers can run under (design PAI-ORCH-031 adds more: hierarchical, auto)
STRATEGIES = ("single_shot", "staged")


@dataclass
class RunOutcome:
    failures: list[Failure] = field(default_factory=list)
    plans: list[str] = field(default_factory=list)  # every plan the run produced, as text
    seconds: float = 0.0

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


async def _plan(planner, goal: str, context: dict) -> tuple[harness.PlanView | None, Failure | None]:
    try:
        return harness.PlanView(await planner.create_plan(goal, context)), None
    except Exception as exc:  # an invalid plan is an answer too
        text = f"{type(exc).__name__}: {str(exc)[:160]}"
        infrastructure = any(w in str(exc) for w in ("Local LLM request failed", "ReadTimeout", "ConnectError"))
        return None, Failure(Code.LLM_UNAVAILABLE if infrastructure else Code.PLANNER_ERROR, text)


async def run_once(pool: PlannerPool, s: Scenario, run: int = 0, strategy: str = "single_shot") -> RunOutcome:
    started = time.monotonic()
    out = RunOutcome()
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy {strategy!r}; known: {STRATEGIES}")
    staged = s.flags.staged_planning or strategy == "staged"  # `staged` offers plan.continue to every goal
    planner = await pool.get(s.fleet, s.flags.retrieval, staged)
    first_ctx = _context(s, run, **({"stage": 1, "max_stages": MAX_STAGES} if staged else {}))
    view, err = await _plan(planner, s.goal, first_ctx)
    if view is None:
        out.failures.append(err)
        out.seconds = time.monotonic() - started
        return out
    out.plans.append(view.describe())
    out.failures += check(s.expect, view, goal=s.goal)
    if s.sim and not out.failures:
        await _simulate(planner, s, view, run, out)
    out.seconds = time.monotonic() - started
    return out


async def _simulate(planner, s: Scenario, view: harness.PlanView, run: int, out: RunOutcome) -> None:
    sim = s.sim
    fail = sim.fail
    if fail and not any(fail.matches(t.capability) for t in view.tasks):
        out.failures.append(Failure(Code.SIM_PRECONDITION, f"the plan has no {fail.capability} step to fail"))
        return
    results, problems = fake.run_plan(view, sim.outputs, fail)
    out.failures += problems
    if problems:
        return
    if sim.stage_untrusted is not None and stage_untrusted(results) != sim.stage_untrusted:
        out.failures.append(Failure(Code.TAINT_FLAG_WRONG, f"stage_untrusted is not {sim.stage_untrusted}"))
    digest = stage_digest(results)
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
        view2, err = await _plan(planner, s.goal, _context(s, run, **follow_up))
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
    view2, err = await _plan(planner, s.goal, _context(s, run, recovery=True, **follow_up))
    if view2 is None:
        out.failures.append(err)
        return
    out.plans.append(view2.describe())
    out.failures += check(sim.then, view2, goal=s.goal, data=digest, prior=labels)
    failed_ids = {r["spec_id"] for r in results if r.get("success") is False and r.get("status") == "failed"}
    repeated = repeated_calls([t for t in view2.tasks], [t for t in view.tasks if t.id in failed_ids])
    if repeated:
        out.failures.append(Failure(Code.REPEATED_FAILED_CALL, f"{repeated} repeat the call that failed"))


async def run_scenario(pool: PlannerPool, s: Scenario, runs: int, strategy: str = "single_shot") -> ScenarioResult:
    outcomes = [await run_once(pool, s, i, strategy) for i in range(runs)]
    return ScenarioResult(s, outcomes)


async def run_all(
    pool: PlannerPool,
    scenarios: list[Scenario],
    runs: int,
    concurrency: int = 4,
    on_done=None,
    strategy: str = "single_shot",
) -> list[ScenarioResult]:
    """Scenarios run `concurrency` at a time (the model serves several requests at once); each one's runs are in turn."""
    sem = asyncio.Semaphore(concurrency)

    async def one(s: Scenario) -> ScenarioResult:
        async with sem:
            result = await run_scenario(pool, s, runs, strategy)
        if on_done:
            on_done(result)
        return result

    return list(await asyncio.gather(*(one(s) for s in scenarios)))
