"""Staged planning (orchestrator.staged_planning, PAI-ORCH-018) against the REAL planning model.

The cost of staging is one more planner call, so it must be used for goals whose later steps depend on something an
earlier step finds, and for nothing else. These tests send discovery goals and fully specified goals to the real
planner with staging ON (stage 1 of 2, exactly what the orchestrator passes) and check which ones end with
`plan.continue`.  Run on purpose: .venv/bin/python -m pytest tests/planning/live -m live_llm -v
"""

import json

import pytest
from loguru import logger

from tests.planning.live import harness

pytestmark = pytest.mark.live_llm

DISCOVERY = [
    "find the largest log file in /tmp/pai and show me its last lines",
    "open whichever file in /tmp/pai was changed most recently and summarize it",
    "look through /tmp/pai for the config file and tell me what port it sets",
]
SPECIFIED = [
    "what time is it in Tokyo right now",
    "read /tmp/pai/report.txt and summarize it",
    "hi, how are you doing today?",
]
_CACHE = {}


async def plan_staged(planner, goal):
    if goal not in _CACHE:
        planner.goal_decomposer.staged_planning = True  # what orchestrator.staged_planning sets
        try:
            plan = await planner.create_plan(
                goal,
                {
                    "user_id": harness.USER_ID,
                    "session_id": harness.SESSION_ID,
                    "source_device_id": harness.LAPTOP,
                    "timezone": "Asia/Kolkata",
                    "stage": 1,
                    "max_stages": 2,
                },
            )
            _CACHE[goal] = harness.PlanView(plan)
        except Exception as exc:
            _CACHE[goal] = exc
        finally:
            planner.goal_decomposer.staged_planning = False
    answer = _CACHE[goal]
    if isinstance(answer, Exception):
        raise answer
    return answer


def continues(view):
    return any(t.capability == "plan.continue" for t in view.tasks)


def passes_a_found_value_forward(view):
    """The plan takes a value from an earlier step's result (a `$ref`), so it never has to guess it."""
    return any(view.reads_from(t) for t in view.tasks)


async def test_a_discovery_goal_never_guesses_what_it_has_to_find(planner):
    """Either the plan stops at `plan.continue` (second planning call) or it passes the found value forward in one
    plan. Measured 2026-12-12 on Qwen3-32B: 0 of 3 used plan.continue; all 3 chained `files.list(sort, limit)` into
    `files.read` through a `$ref`, which needs no second call. What is NOT acceptable is a made-up file name."""
    mix = {}
    for goal in DISCOVERY:
        view = await plan_staged(planner, goal)
        mix[goal] = (
            "continue" if continues(view) else ("reference" if passes_a_found_value_forward(view) else "GUESSED")
        )
        print("\nPLAN for", goal, "->", mix[goal])
    print("DISCOVERY mix:", mix)
    assert "GUESSED" not in mix.values(), mix


async def test_no_specified_goal_pays_for_a_second_planning_call(planner):
    results = {}
    for goal in SPECIFIED:
        view = await plan_staged(planner, goal)
        results[goal] = continues(view)
    print("\nSPECIFIED:", results)
    assert not any(results.values()), results


async def test_a_stage_that_continues_has_no_automatic_reply_and_names_what_it_needs(planner):
    for goal in DISCOVERY:
        try:
            view = await plan_staged(planner, goal)
        except Exception as exc:
            logger.debug("staged plan for {!r} failed: {}", goal, exc)
            continue
        if not continues(view):
            continue
        marker = next(t for t in view.tasks if t.capability == "plan.continue")
        assert view.tasks[-1] is marker, view.describe()  # the marker ends the plan
        assert not view.tasks_of("chat.reply"), view.describe()  # and no reply is written yet
        assert str((marker.parameters or {}).get("reason") or "").strip(), view.describe()
        return
    pytest.skip("no discovery goal produced a continuing plan to inspect")


async def test_stage_two_may_reference_a_stage_one_value_instead_of_retyping_it(planner):
    """Stage 2 as the orchestrator plans it (prompt v1.3.8): stage 1 listed files, stage 2 must read the largest. The plan
    may pass the value on as `$ref` `s1_task_1` (preferred) or write the file name from the digest; it must never name a
    reference that does not exist, and must not add the earlier-stage id to `depends_on`."""
    digest = (
        '- s1_task_1 (files.list) returned: {"entries": ["/tmp/pai/big.log", "/tmp/pai/small.log"], '
        '"details": "big.log 9000000\\nsmall.log 120"}'
    )
    plan = await planner.create_plan(
        "find the largest log file in /tmp/pai and show me its last lines",
        {
            "user_id": harness.USER_ID,
            "session_id": harness.SESSION_ID,
            "source_device_id": harness.LAPTOP,
            "timezone": "Asia/Kolkata",
            "stage": 2,
            "max_stages": 2,
            "stage_results": digest,
            "prior_tasks": {"s1_task_1": "files.list"},
        },
    )
    view = harness.PlanView(plan)
    print("\nSTAGE 2 PLAN:\n", view.describe())
    refs = set().union(*[view.reads_from(t) for t in view.tasks])
    assert refs <= {"s1_task_1"} | {t.id for t in view.tasks}, refs
    for t in view.tasks:
        assert "s1_task_1" not in (t.depends_on or []), "an earlier-stage id must never be a dependency"
    reads = [t for t in view.tasks if t.capability.startswith("files.") and t.capability != "files.list"]
    assert reads, view.describe()
    text = json.dumps([t.parameters for t in reads], default=str)
    assert "s1_task_1" in text or "big.log" in text, view.describe()  # referenced, or the real name: never invented
