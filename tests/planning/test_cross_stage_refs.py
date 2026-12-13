"""A later stage can pass a value an earlier stage's step returned (`$ref`), instead of retyping it from a cut digest."""

import asyncio
import uuid

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.models import Plan, TaskSpec
from pai.planning.plan_verifier import PlanVerifier
from pai.planning.stage_refs import prior_outputs_for_next_stage, prior_task_map, stage_label
from pai.planning.staging import stage_digest
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.tasks.models import TaskResult


def ref(task, path=""):
    return {"$ref": {"task": task, "path": path}}


STAGE1 = [
    {
        "spec_id": "task_1",
        "task_id": "rt-1",
        "capability": "files.list",
        "success": True,
        "stage": 1,
        "device_id": "dev-1",
        "output": {"entries": ["/tmp/pai/a.log", "/tmp/pai/b.log"]},
    },
    {"spec_id": "task_2", "capability": "web.search", "success": True, "stage": 1, "output": {"text": "x"}},
    {"spec_id": "task_3", "capability": "files.read", "success": False, "stage": 1, "error": "nope"},
    {"task_id": "c", "capability": "chat.reply", "status": "completed", "stage": 1, "reply": "hi"},
    {"spec_id": "task_9", "capability": "plan.continue", "success": True, "stage": 1, "output": {"continue": True}},
    {"task_id": "n", "capability": "plan.replan", "success": True, "output": {"replaced_steps": []}},
]


# ------------------------------------------------------------------ the helper


def test_only_finished_tool_steps_of_a_known_stage_can_be_referenced_and_they_get_a_stage_prefix():
    prior = prior_outputs_for_next_stage(STAGE1)
    assert set(prior) == {"s1_task_1", "s1_task_2"}  # not the failed one, the reply, the markers
    assert prior["s1_task_1"] == {
        "output": {"entries": ["/tmp/pai/a.log", "/tmp/pai/b.log"]},
        "capability": "files.list",
        "device_id": "dev-1",
        "task_id": "rt-1",
    }
    assert prior_task_map(prior) == {"s1_task_1": "files.list", "s1_task_2": "web.search"}


def test_two_stages_that_both_numbered_a_step_task_1_stay_apart():
    results = [
        {"spec_id": "task_1", "capability": "files.list", "success": True, "stage": 1, "output": {"a": 1}},
        {"spec_id": "task_1", "capability": "files.read", "success": True, "stage": 2, "output": {"b": 2}},
    ]
    prior = prior_outputs_for_next_stage(results)
    assert set(prior) == {"s1_task_1", "s2_task_1"} and prior["s2_task_1"]["capability"] == "files.read"


def test_entries_without_a_stage_are_not_offered_and_the_digest_uses_the_same_ids():
    assert (
        prior_outputs_for_next_stage([{"spec_id": "t", "capability": "files.list", "success": True, "output": {}}])
        == {}
    )
    digest = stage_digest(STAGE1)
    assert "s1_task_1 (files.list) returned" in digest and "s1_task_3 (files.read): did not succeed" in digest
    assert stage_label({"spec_id": "x", "stage": 3}) == "s3_x" and stage_label({"spec_id": "x"}) is None


# ------------------------------------------------------------------ the decomposer

CAPS = {
    "files.list": {
        "description": "list",
        "parameters": {"properties": {"path": {"type": "string"}}, "required": ["path"]},
        "metadata": {},
    },
    "files.read": {
        "description": "read",
        "parameters": {"properties": {"path": {"type": "string", "x-pai-kind": "file"}}, "required": ["path"]},
        "metadata": {},
    },
    "chat.reply": {
        "description": "reply",
        "parameters": {"properties": {"answer": {"type": "string"}}},
        "metadata": {},
    },
}


def normalize(raw, prior=None):
    return GoalDecomposer._normalize_tasks(raw, CAPS, allow_references=True, prior_tasks=prior)


def test_a_reference_to_a_prior_stage_step_is_accepted_and_adds_no_dependency():
    raw = [{"id": "task_1", "capability": "files.read", "parameters": {"path": ref("s1_task_1", "/entries/0")}}]
    tasks = normalize(raw, prior={"s1_task_1": "files.list"})
    assert tasks[0].depends_on == []  # nothing in THIS plan to wait for
    assert "$ref" in str(tasks[0].parameters["path"]) or tasks[0].parameters["path"]


def test_a_reference_to_a_step_nobody_knows_is_still_rejected():
    raw = [{"id": "task_1", "capability": "files.read", "parameters": {"path": ref("s9_task_9", "/entries/0")}}]
    with pytest.raises(ValueError):
        normalize(raw, prior={"s1_task_1": "files.list"})
    with pytest.raises(ValueError):
        normalize(raw)


def test_the_producer_rules_apply_to_a_prior_step_too():
    """A prior step's capability decides what its value may feed: a listing must not become a file parameter whole."""
    raw = [{"id": "task_1", "capability": "files.read", "parameters": {"path": ref("s1_task_1")}}]
    with pytest.raises(ValueError):
        normalize(raw, prior={"s1_task_1": "files.list"})


# ------------------------------------------------------------------ the verifier


def verify_refs(tasks, prior):
    plan = Plan(goal="g", tasks=tasks, context={"prior_tasks": prior})
    v = PlanVerifier.__new__(PlanVerifier)
    v.task_references = True
    return v._validate_references(plan)


def read_with(ref_task, path="/entries/0", depends=()):
    return TaskSpec(
        id="task_1",
        name="t",
        input="",
        type="one_shot",
        capability="files.read",
        parameters={"path": ref(ref_task, path)},
        depends_on=list(depends),
    )


def test_the_verifier_accepts_a_prior_stage_reference_without_a_depends_on():
    assert verify_refs([read_with("s1_task_1")], {"s1_task_1": "files.list"}) == []


def test_the_verifier_still_flags_unknown_ids_and_local_references_that_do_not_depend():
    assert any("unknown task" in i for i in verify_refs([read_with("s9_x")], {"s1_task_1": "files.list"}))
    a = TaskSpec(id="a", name="a", input="", type="one_shot", capability="files.list", parameters={"path": "/x"})
    b = TaskSpec(
        id="b",
        name="b",
        input="",
        type="one_shot",
        capability="files.read",
        parameters={"path": ref("a", "/entries/0")},
    )
    assert any("does not depend" in i for i in verify_refs([a, b], {}))


# ------------------------------------------------------------------ the scheduler


class Bus:
    async def publish(self, *a, **k):
        pass


class TM:
    def __init__(self):
        self.ran = {}

    def is_initialized(self):
        return True

    async def run(self, spec, context, wait=True):
        self.ran[spec.id] = spec
        return TaskResult(task_id=str(uuid.uuid4()), success=True, output={"ok": 1})


def run_dag(specs, outputs, refs=True):
    tm, dag = TM(), DAGScheduler(event_bus=Bus(), task_manager=TM())
    dag.task_manager = tm
    dag.task_references = refs
    out = asyncio.run(
        asyncio.wait_for(
            dag.execute(specs, ExecutionContext(user_id="u", session_id="s"), context_outputs=outputs), timeout=5
        )
    )
    return out, tm


def test_the_scheduler_resolves_a_reference_to_a_prior_stage_output_and_does_not_run_or_list_it():
    spec = TaskSpec(
        id="task_1",
        name="t",
        input="",
        type="one_shot",
        capability="notes.add",
        parameters={"content": ref("s1_task_1", "/entries/0")},
    )
    out, tm = run_dag([spec], {"s1_task_1": {"output": {"entries": ["/tmp/pai/a.log"]}, "capability": "files.list"}})
    assert out.status == "completed" and out.completed == ["task_1"] and out.reused == []
    assert tm.ran["task_1"].parameters == {"content": "/tmp/pai/a.log"}
    assert [r.spec_id for r in out.results] == ["task_1"]  # the prior step is not a result of this run


def test_a_prior_output_from_an_untrusted_capability_taints_its_consumer():
    spec = TaskSpec(
        id="task_1",
        name="t",
        input="",
        type="one_shot",
        capability="notes.add",
        parameters={"content": ref("s1_task_1", "/text")},
    )
    _out, tm = run_dag([spec], {"s1_task_1": {"output": {"text": "from the web"}, "capability": "web.search"}})
    assert tm.ran["task_1"].metadata.get(TAINTED_INPUTS_KEY) == ["content"]


def test_a_reference_to_an_id_that_was_not_handed_over_still_skips_the_task():
    spec = TaskSpec(
        id="task_1",
        name="t",
        input="",
        type="one_shot",
        capability="notes.add",
        parameters={"content": ref("s7_nope", "/x")},
    )
    out, tm = run_dag([spec], {"s1_task_1": {"output": {}, "capability": "files.list"}})
    assert out.status == "failed" and out.skipped == ["task_1"] and tm.ran == {}
