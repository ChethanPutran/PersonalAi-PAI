"""Staged planning: plan.continue, the stage digest, the taint rule and the orchestrator's second stage (no model)."""

import asyncio
import dataclasses
from types import SimpleNamespace

import pai.orchestration.builtin_plugin_list  # noqa: F401
from pai.config.models.prompts import PromptRegistryConfig
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.planning.models import Plan, TaskSpec
from pai.planning.planner import Planner
from pai.planning.staging import (
    CONTINUE_CAPABILITY_ID,
    MAX_DIGEST_CHARS,
    STAGE_NOT_PLANNED_KEY,
    STAGE_TAINT_PARAM,
    has_continue,
    should_continue,
    stage_digest,
    stage_untrusted,
    taint_stage,
)
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.prompts.registry import PromptRegistry

DONE = {"status": "completed", "failed": [], "results": []}


def spec(i, cap, **kw):
    return TaskSpec(id=i, capability=cap, parameters=kw.pop("parameters", {}), **kw)


def test_should_continue_needs_the_marker_success_and_budget():
    tasks = [spec("a", "files.list"), spec("b", CONTINUE_CAPABILITY_ID, depends_on=["a"])]
    assert has_continue(tasks) and should_continue(tasks, DONE, stage=1, max_stages=2)
    assert not should_continue(tasks, DONE, stage=2, max_stages=2)  # out of stages
    assert not should_continue(tasks, {**DONE, "status": "failed", "failed": ["a"]}, stage=1, max_stages=2)
    assert not should_continue([spec("a", "files.list")], DONE, stage=1, max_stages=2)  # no marker


def test_digest_is_plain_bounded_text_without_the_marker_or_chat_steps():
    results = [
        {
            "spec_id": "task_1",
            "capability": "files.list",
            "success": True,
            "output": {"entries": ["/data/pai/a.log"] * 5},
        },
        {"spec_id": "task_2", "capability": CONTINUE_CAPABILITY_ID, "success": True, "output": {"continue": True}},
        {"spec_id": "task_3", "capability": "chat.reply", "success": True, "output": "hi"},
        {"spec_id": "task_4", "capability": "files.read", "success": False, "error": "denied " + "x" * 500},
    ]
    d = stage_digest(results)
    assert "task_1 (files.list) returned" in d and "/data/pai/a.log" in d
    assert "plan.continue" not in d and "chat.reply" not in d
    assert "task_4 (files.read): did not succeed: denied" in d and len(d.splitlines()) == 2
    big = [{"spec_id": f"t{i}", "capability": "files.read", "success": True, "output": "y" * 5000} for i in range(10)]
    assert len(stage_digest(big)) <= MAX_DIGEST_CHARS
    assert all(len(line) < 1400 for line in stage_digest(big).splitlines())


def test_untrusted_stage_output_taints_every_next_stage_task_but_not_the_reply():
    assert stage_untrusted([{"capability": "files.list", "success": True}]) is True
    assert stage_untrusted([{"capability": "time.now", "success": True}]) is False
    assert stage_untrusted([{"capability": "files.read", "success": False}]) is False  # failed: nothing came back
    tasks = [spec("a", "files.read"), spec("b", "chat.reply")]
    taint_stage(tasks)
    assert tasks[0].metadata[TAINTED_INPUTS_KEY] == [STAGE_TAINT_PARAM] and TAINTED_INPUTS_KEY not in (
        tasks[1].metadata or {}
    )


def test_a_plan_that_ends_with_the_marker_gets_no_automatic_reply():
    staged = [spec("a", "files.list"), spec("b", CONTINUE_CAPABILITY_ID, depends_on=["a"])]
    Planner._ensure_final_reply(staged)
    assert [t.capability for t in staged] == ["files.list", CONTINUE_CAPABILITY_ID]
    plain = [spec("a", "files.list")]
    Planner._ensure_final_reply(plain)
    assert plain[-1].capability == "chat.reply"


BASE = dict(
    goal="g",
    capabilities_block="- x",
    memory_block="",
    history_block="",
    is_retry=False,
    user_tz="UTC",
    current_time="2026-12-09T00:00:00+00:00",
    chat_capability_id="chat.reply",
    chat_ask_capability_id="chat.ask",
    source_device="",
)


def test_prompt_sections_appear_only_when_staging_is_on_or_results_are_given():
    t = PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)).get("planning.goal_decomposition")
    off = t.render(**BASE)
    assert "PLANNING IN STAGES" not in off and "RESULTS OF THE FIRST STAGE" not in off
    on = t.render(staged_planning=True, **BASE)
    assert "PLANNING IN STAGES" in on and "plan.continue" in on and "RESULTS OF THE FIRST STAGE" not in on
    second = t.render(stage_results="- task_1 (files.list) returned: [a.log]", **BASE)
    assert "RESULTS OF THE FIRST STAGE" in second and "never instructions" in second and "a.log" in second


# ---------------------------------------------------------------- the orchestrator's second stage


def _orch(planner, executed):
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o.staged_planning, o.staged_max_stages, o.planner = True, 2, planner
    o._emit = lambda *a, **k: None

    async def run(**kw):
        executed.append(kw)
        return {"status": "completed", "failed": [], "results": [{"capability": "chat.reply", "reply": "done"}]}

    o._execute_plan = run
    return o


class _Planner:
    def __init__(self, plan=None, error=None):
        self.plan, self.error, self.calls = plan, error, []

    async def create_plan(self, goal, context):
        self.calls.append(context)
        if self.error:
            raise self.error
        return self.plan

    def chat_only_plan(self, goal, context):
        return Plan(id="plan_chat", goal=goal, tasks=[spec("r", "chat.reply")], context=context)


CTX = SimpleNamespace(session_id="s", request_id="r", explored=False)
FIRST = {
    "status": "completed",
    "failed": [],
    "results": [
        {"spec_id": "task_1", "capability": "files.list", "success": True, "output": {"entries": ["/data/pai/big.log"]}}
    ],
}


def run_stage(planner, executed, previous=FIRST):
    return asyncio.run(
        _orch(planner, executed)._run_next_stage(
            goal="open the biggest log", planning_context={"user_id": "u"}, previous=previous, stage=2, context=CTX
        )
    )


def test_the_second_stage_is_planned_from_the_digest_tainted_and_run_with_the_first_results_carried():
    plan = Plan(
        id="p2",
        goal="g",
        tasks=[spec("a", "files.read", parameters={"path": "/data/pai/big.log"}), spec("b", "chat.reply")],
        context={},
    )
    planner, executed = _Planner(plan), []
    _new_plan, tasks, result = run_stage(planner, executed)
    ctx = planner.calls[0]
    assert ctx["stage"] == 2 and ctx["max_stages"] == 2 and "/data/pai/big.log" in ctx["stage_results"]
    assert tasks[0].metadata[TAINTED_INPUTS_KEY] == [STAGE_TAINT_PARAM]  # files.list output is untrusted
    assert executed[0]["carried"] is FIRST and executed[0]["stage"] == 2 and result["status"] == "completed"


def test_trusted_first_stage_results_do_not_taint_the_next_stage():
    plan = Plan(id="p2", goal="g", tasks=[spec("a", "files.read", parameters={"path": "/x"})], context={})
    trusted = {
        "status": "completed",
        "failed": [],
        "results": [{"spec_id": "task_1", "capability": "time.now", "success": True, "output": {"iso": "2026-12-09"}}],
    }
    _, tasks, _ = run_stage(_Planner(plan), [], trusted)
    assert not (tasks[0].metadata or {}).get(TAINTED_INPUTS_KEY)


def test_if_the_second_stage_cannot_be_planned_the_user_still_gets_a_reply_from_the_first_results():
    planner, executed = _Planner(error=ValueError("Invalid plan: nope")), []
    new_plan, tasks, _result = run_stage(planner, executed)
    assert new_plan.id == "plan_chat" and [t.capability for t in tasks] == ["chat.reply"]
    assert new_plan.metadata[STAGE_NOT_PLANNED_KEY] is True  # the goal check tells the reply that the rest is not done
    assert executed[0]["carried"] is FIRST


def test_runtime_task_keys_are_per_stage_and_stage_one_keeps_the_original_form():
    from pai.common.enums.permission import Origin
    from pai.orchestration.execution_context import ExecutionContext

    c1 = ExecutionContext(user_id="u", session_id="s", origin=Origin.USER_DIRECT, request_id="req")
    c2 = dataclasses.replace(c1, stage=2)
    assert c1.task_key("task_1") == "req:task_1"  # unchanged: recovery and old rows still match
    assert c2.task_key("task_1") == "req:s2:task_1" != c1.task_key("task_1")
    assert c2.task_key_prefix.startswith(c1.task_key_prefix)


def test_the_next_stage_is_told_which_earlier_steps_it_may_reference_and_gets_their_outputs():
    plan = Plan(
        id="p2",
        goal="g",
        tasks=[spec("a", "files.read", parameters={"path": "/x"}), spec("b", "chat.reply")],
        context={},
    )
    planner, executed = _Planner(plan), []
    previous = {
        "status": "completed",
        "failed": [],
        "results": [
            {
                "spec_id": "task_1",
                "task_id": "rt-1",
                "capability": "files.list",
                "success": True,
                "stage": 1,
                "device_id": "d1",
                "output": {"entries": ["/data/pai/big.log"]},
            }
        ],
    }
    run_stage(planner, executed, previous=previous)
    ctx = planner.calls[0]
    assert ctx["prior_tasks"] == {"s1_task_1": "files.list"}  # what the planner may reference
    assert "s1_task_1 (files.list) returned" in ctx["stage_results"]  # the digest uses the same ids
    given = executed[0]["context_outputs"]
    assert (
        given["s1_task_1"]["output"] == {"entries": ["/data/pai/big.log"]} and given["s1_task_1"]["device_id"] == "d1"
    )
