"""The graded tiers (0 basic, B medium, C complex) against the real planning model.

Each scenario runs `PAI_LIVE_RUNS` times (default 5, a fresh model answer each time) and passes when at least 60% of
its runs satisfy every deterministic check (`tiers/spec.py`). One scenario:  -k b_newest_log_summary
A whole tier with a table of pass rates and failure classes: `scripts/run_live_planner_tiers.py`.

    .venv/bin/python -m pytest tests/planning/live/test_tiers_live.py -m live_llm -o addopts="" -v
"""

import os

import pytest
import pytest_asyncio

from tests.planning.live.tiers.known_gaps import KNOWN_TIER_GAPS
from tests.planning.live.tiers.pool import PlannerPool
from tests.planning.live.tiers.registry import ALL
from tests.planning.live.tiers.runner import run_scenario
from tests.planning.live.tiers.spec import DEFAULT_RUNS, PASS_RATE
from tests.planning.live.tiers.split import SPLIT, Split

pytestmark = pytest.mark.live_llm

RUNS = int(os.environ.get("PAI_LIVE_RUNS", DEFAULT_RUNS))
#: held-out failing plans are not shown (tiers/split.py: nobody fixes the planner by reading them) unless this is "1"
SHOW_HELDOUT_PLANS = os.environ.get("PAI_LIVE_SHOW_HELDOUT_PLANS") == "1"


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def pool():
    return PlannerPool()


def _param(s):
    gap = KNOWN_TIER_GAPS.get(s.id)
    marks = [pytest.mark.xfail(reason=gap, strict=False)] if gap else []
    return pytest.param(s, id=s.id, marks=marks)


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", [_param(s) for s in ALL])
async def test_scenario_passes_in_most_runs(pool, scenario):
    result = await run_scenario(pool, scenario, RUNS)
    if result.pass_rate < PASS_RATE:
        sample = next((o for o in result.outcomes if not o.passed), None)
        reasons = ", ".join(f"{code} x{n}" for code, n in result.reasons().most_common())
        if SPLIT.get(scenario.id) is Split.HELDOUT and not SHOW_HELDOUT_PLANS:
            pytest.fail(f"[{scenario.id}] held-out: {result.pass_rate:.0%} of {RUNS} runs pass: {reasons}")
        pytest.fail(
            f"[{scenario.id}] {result.pass_rate:.0%} of {RUNS} runs pass (need {PASS_RATE:.0%}): {reasons}\n"
            f"goal: {scenario.goal}\n"
            + "\n".join(f"  {f.code.value}: {f.detail}" for f in (sample.failures if sample else []))
            + "\n--- a failing plan ---\n"
            + "\n--- next plan ---\n".join(sample.plans if sample else [])
        )
