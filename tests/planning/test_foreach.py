"""`foreach` phase A (design PAI-ORCH-006, PAI-ORCH-034 4.3; test plan of task_references_design 27.14): plan-time
checks in the planner and the verifier, the run in the DAG scheduler (expansion, order, caps, gaps, taint, file handles,
cancellation) and the task manager's fail-closed gate for an item that would ask."""

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401  (registers the built-in families' metadata)
from pai.dataops.select import select_items
from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.orchestration.builtin_plugins import BuiltinPluginSet
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.artifacts import FILE_REFS_KEY
from pai.planning.dag_models import DagStatus, NodeStatus
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.foreach import FOREACH_CHILD_KEY, ForeachLimits, capability_problem, child_spec
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.models import ForeachSpec, Plan, TaskSpec
from pai.planning.plan_verifier import PlanVerifier
from pai.planning.recovery import failure_class_of, rename_tasks
from pai.planning.references import RefError, collect_values, contains_reference, find_items, parse_ref
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.tasks.failure import FailureClass
from pai.tasks.models import Task, TaskResult, TaskType

_S, _I = {"type": "string"}, {"type": "integer"}
FILES_LIST_OUT = {
    "type": "object",
    "properties": {
        "path": _S,
        "entries": {"type": "array", "items": _S},
        "items": {
            "type": "array",
            "items": {"type": "object", "properties": {"name": _S, "kind": _S, "size": _I, "modified": _S}},
        },
    },
}
READ_OUT = {"type": "object", "properties": {"content": _S, "truncated": {"type": "boolean"}}}


def ref(task, path="", aggregate=None):
    body = {"task": task, **({"path": path} if path else {})}
    if aggregate:
        body["aggregate"] = aggregate
    return {"$ref": body}


def item(pointer=""):
    return {"$item": pointer}


def _params(*names, types=None):
    types = types or {}
    return {"type": "object", "properties": {n: types.get(n, _S) for n in names}, "required": list(names[:1])}


def _available():
    built = BuiltinPluginSet(ALL_BUILTIN_PLUGINS).build({"llm": MagicMock(), "ocr": None})
    caps = {c.id: c for cs in built.values() for c in cs}
    out = {
        cid: {"output": caps[cid].output, "parameters": caps[cid].parameters}
        for cid in ("data.select", "text.format", "text.render_list")
    }
    return out | {
        "chat.reply": {"parameters": {"type": "object", "properties": {}}},
        "files.list": {"output": FILES_LIST_OUT, "parameters": _params("path")},
        "files.read": {"output": READ_OUT, "parameters": _params("path", "max_bytes", types={"max_bytes": _I})},
        "files.hash": {"output": {"type": "object", "properties": {"sha256": _S}}, "parameters": _params("path")},
        "files.write": {"output": {"type": "object"}, "parameters": _params("path", "content")},
        "files.read_many": {
            "output": {"type": "object"},
            "parameters": {"type": "object", "properties": {"paths": {"type": "array"}}},
            "requires_confirmation": True,
        },
        "shell.exec": {"output": {"type": "object"}, "parameters": _params("command")},
        "process.kill": {"output": {"type": "object"}, "parameters": _params("pid")},
    }


BIG_LOGS = {"field": "size", "op": "gt", "value": 1048576}


def _big_log_heads(**foreach_extra):
    """The target scenario: the first 5 lines of every log bigger than 1 MB."""
    return [
        {"id": "task_1", "capability": "files.list", "parameters": {"path": "/data/pai/logs"}},
        {
            "id": "task_2",
            "capability": "data.select",
            "parameters": {"items": ref("task_1", "/items"), "where": [BIG_LOGS]},
            "depends_on": ["task_1"],
        },
        {
            "id": "task_3",
            "capability": "files.read",
            "foreach": {"task": "task_2", "path": "/items", **foreach_extra},
            "parameters": {"path": item("/name"), "max_bytes": 400},
            "depends_on": ["task_2"],
        },
        {"id": "task_4", "capability": "chat.reply", "parameters": {}, "depends_on": ["task_3"]},
    ]


def normalize(raw, *, foreach=True, max_per_plan=2):
    return GoalDecomposer._normalize_tasks(
        raw, _available(), allow_references=True, allow_foreach=foreach, foreach_max_per_plan=max_per_plan
    )


# ---------------------------------------------------------------- references: $item, aggregate, collect


def test_an_item_is_a_whole_parameter_value_with_a_pointer():
    assert find_items({"path": item("/name"), "n": 3, "x": ref("a")}) == {"path": "/name"}
    assert find_items({"path": item()}) == {"path": ""}
    with pytest.raises(RefError):
        find_items({"path": {"nested": item("/name")}})
    with pytest.raises(RefError):
        find_items({"path": item("name")})  # not a pointer
    with pytest.raises(RefError):
        find_items({"path": {"$item": "/a", "extra": 1}})


def test_an_aggregate_is_only_a_registered_one():
    assert parse_ref(ref("t", "/content", "collect")).aggregate == "collect"
    assert parse_ref(ref("t", "/content", "collect")).to_dict() == ref("t", "/content", "collect")
    with pytest.raises(RefError, match="aggregate"):
        parse_ref(ref("t", "/content", "concatenate"))  # phase C, not registered in phase A
    with pytest.raises(RefError):
        parse_ref(ref("t", "/content", "lambda x: x"))


def test_collect_keeps_input_order_and_every_gap():
    output = {
        "results": [
            {"index": 0, "ok": True, "output": {"ok": True, "data": {"content": "a"}}},
            {"index": 1, "ok": False, "failure_class": "timeout"},
            {"index": 2, "ok": True, "output": {"other": 1}},
            {"index": 3, "ok": True, "output": {"content": "d"}},
        ]
    }
    assert collect_values(output, "/content") == ["a", {"_error": "timeout"}, {"_error": "reference_unresolved"}, "d"]
    with pytest.raises(RefError):
        collect_values({"content": "not a fan-out"}, "/content")


def test_a_scheduled_action_cannot_hold_an_item():
    assert contains_reference({"path": item("/name")})
    assert not contains_reference({"path": "/tmp/a"})


# ---------------------------------------------------------------- what may fan out (phase A)


@pytest.mark.parametrize("cap", ["files.read", "files.hash", "files.stat", "git.log", "web.search", "data.select"])
def test_read_only_steps_that_never_ask_may_fan_out(cap):
    assert capability_problem(cap) is None


@pytest.mark.parametrize(
    "cap",
    ["shell.exec", "process.kill", "files.write", "files.delete", "transfer.send", "notes.create", "agent.start"],
)
def test_anything_else_cannot_fan_out(cap):
    assert capability_problem(cap)


def test_a_reader_whose_manifest_asks_cannot_fan_out():
    assert "asks" in capability_problem("files.read_many", {"requires_confirmation": True})


# ---------------------------------------------------------------- the planner (GoalDecomposer._normalize_tasks)


def test_the_target_scenario_is_one_plan():
    tasks = {t.id: t for t in normalize(_big_log_heads(max_items=10))}
    fan = tasks["task_3"]
    assert fan.foreach == ForeachSpec(task="task_2", path="/items", max_items=10)
    assert fan.parameters == {"path": item("/name"), "max_bytes": 400}
    assert "task_2" in fan.depends_on
    assert fan.metadata["ref_param_types"] == {"path": "string"}
    assert "task_3" in tasks["task_4"].depends_on


def test_foreach_is_refused_while_the_switch_is_off():
    with pytest.raises(ValueError, match="not available"):
        normalize(_big_log_heads(), foreach=False)


def test_an_item_outside_a_foreach_step_is_refused():
    raw = _big_log_heads()
    del raw[2]["foreach"]
    with pytest.raises(ValueError, match=r"only for a step with \"foreach\""):
        normalize(raw)


def test_a_foreach_step_must_take_the_item():
    raw = _big_log_heads()
    raw[2]["parameters"] = {"path": "/data/pai/logs/a.log"}
    with pytest.raises(ValueError, match="current item"):
        normalize(raw)


def test_foreach_over_something_that_is_not_a_list_is_refused():
    raw = _big_log_heads()
    raw[2]["foreach"] = {"task": "task_2", "path": "/count"}
    with pytest.raises(ValueError, match="needs array"):
        normalize(raw)


def test_an_item_field_the_list_does_not_have_is_refused():
    raw = _big_log_heads()
    raw[2]["parameters"]["path"] = item("/filename")
    with pytest.raises(ValueError, match="filename"):
        normalize(raw)


def test_a_listing_item_still_obeys_the_file_handle_rule():
    raw = _big_log_heads()
    raw[1]["parameters"] = {"items": ref("task_1", "/entries"), "first": 10}  # plain names: an item IS the name
    with pytest.raises(ValueError, match="plain names"):
        normalize(raw)  # `/name` of a plain name
    raw[2]["parameters"]["path"] = item()
    assert normalize(raw)[2].parameters["path"] == item()


def test_foreach_over_a_listing_entry_by_entry_is_a_file_per_item():
    raw = [
        {"id": "l", "capability": "files.list", "parameters": {"path": "/data/pai/logs"}},
        {
            "id": "h",
            "capability": "files.hash",
            "foreach": {"task": "l", "path": "/entries"},
            "parameters": {"path": item()},
        },
    ]
    assert normalize(raw)[1].foreach.path == "/entries"


@pytest.mark.parametrize(
    "cap,params",
    [
        ("shell.exec", {"command": item("/name")}),
        ("files.write", {"path": "/tmp/pai/x", "content": item("/name")}),
        ("files.read_many", {"paths": item("/name")}),
        ("process.kill", {"pid": item("/name")}),
    ],
)
def test_a_step_that_is_not_read_only_cannot_fan_out(cap, params):
    raw = _big_log_heads()
    raw[2]["capability"], raw[2]["parameters"] = cap, params
    with pytest.raises(ValueError, match=r"once per item|parameters the user can see"):
        normalize(raw)


def test_a_fan_out_over_a_fan_out_is_refused():
    raw = _big_log_heads()
    raw.insert(
        3,
        {
            "id": "task_5",
            "capability": "files.hash",
            "foreach": {"task": "task_3", "path": "/results"},
            "parameters": {"path": item("/item/path")},
        },
    )
    with pytest.raises(ValueError, match="one level only"):
        normalize(raw)


def test_reading_a_fan_out_needs_an_aggregate_and_only_a_fan_out_has_one():
    raw = _big_log_heads()
    raw.insert(
        3,
        {
            "id": "task_5",
            "capability": "text.render_list",
            "parameters": {"items": ref("task_3", "/content"), "template": "{item}"},
        },
    )
    with pytest.raises(ValueError, match='"aggregate": "collect"'):
        normalize(raw)
    raw[3]["parameters"]["items"] = ref("task_3", "/content", "collect")
    assert normalize(raw)[3].parameters["items"] == ref("task_3", "/content", "collect")
    raw[3]["parameters"]["items"] = ref("task_2", "/items", "collect")
    with pytest.raises(ValueError, match="only for a step that runs once per item"):
        normalize(raw)


def test_collected_results_are_a_list_never_one_text_or_a_file():
    raw = _big_log_heads()
    raw.insert(
        3,
        {
            "id": "task_5",
            "capability": "files.write",
            "parameters": {"path": "/tmp/pai/heads.txt", "content": ref("task_3", "/content", "collect")},
        },
    )
    with pytest.raises(ValueError, match="needs string"):
        normalize(raw)
    raw[3]["parameters"] = {"path": ref("task_3", "/content", "collect"), "content": "x"}
    with pytest.raises(ValueError, match="names one file"):
        normalize(raw)


def test_a_plan_may_hold_only_so_many_fan_outs():
    raw = _big_log_heads()
    raw.insert(
        3,
        {
            "id": "task_5",
            "capability": "files.hash",
            "foreach": {"task": "task_2", "path": "/items"},
            "parameters": {"path": item("/name")},
        },
    )
    assert len([t for t in normalize(raw, max_per_plan=2) if t.foreach]) == 2
    with pytest.raises(ValueError, match="At most 1"):
        normalize(raw, max_per_plan=1)


def test_a_malformed_foreach_is_refused_with_its_form():
    raw = _big_log_heads()
    raw[2]["foreach"] = {"task": "task_2", "path": "/items/*"}
    with pytest.raises(ValueError, match='"foreach" is'):
        normalize(raw)
    raw[2]["foreach"] = {"task": "task_9", "path": "/items"}
    with pytest.raises(ValueError, match="not an earlier step"):
        normalize(raw)
    raw[2]["foreach"] = {"task": "task_2", "path": "/items", "max_items": 0}
    with pytest.raises(ValueError, match='"foreach" is'):
        normalize(raw)


# ---------------------------------------------------------------- the verifier


def _verifier(enabled=True, max_per_plan=2):
    v = PlanVerifier(capability_router=None)
    v.task_references, v.task_foreach = True, enabled
    v.foreach_limits = ForeachLimits(max_per_plan=max_per_plan)
    return v


def _plan(tasks):
    return Plan(goal="heads of big logs", tasks=tasks)


def _fan(**kw):
    defaults = dict(
        id="f",
        capability="files.read",
        foreach=ForeachSpec(task="s", path="/items"),
        parameters={"path": item("/name")},
        depends_on=["s"],
    )
    return TaskSpec(**{**defaults, **kw})


def _source():
    return TaskSpec(id="s", capability="data.select", parameters={"items": ref("l", "/items")}, depends_on=["l"])


def _listing():
    return TaskSpec(id="l", capability="files.list", parameters={"path": "/data/pai/logs"})


def test_the_verifier_accepts_the_target_plan():
    assert _verifier()._validate_foreach(_plan([_listing(), _source(), _fan()])) == []


def test_the_verifier_refuses_foreach_while_off():
    assert "not enabled" in _verifier(enabled=False)._validate_foreach(_plan([_listing(), _source(), _fan()]))[0]


@pytest.mark.parametrize(
    "fan,expect",
    [
        (_fan(foreach=None), "only for a step with"),
        (_fan(capability="shell.exec", parameters={"command": item("/name")}), "parameters the user can see"),
        (_fan(foreach=ForeachSpec(task="zz", path="/items")), "unknown task"),
        (_fan(depends_on=[]), "does not depend on"),
        (_fan(parameters={"path": "/x"}), "takes the item"),
        (_fan(metadata={"manifest_asks": True}), "asks the user first"),
    ],
)
def test_the_verifier_refuses_what_phase_a_does_not_allow(fan, expect):
    issues = _verifier()._validate_foreach(_plan([_listing(), _source(), fan]))
    assert any(expect in i for i in issues), issues


def test_the_verifier_refuses_nesting_and_too_many():
    nested = _fan(id="g", foreach=ForeachSpec(task="f", path="/results"), depends_on=["f"])
    issues = _verifier(max_per_plan=1)._validate_foreach(_plan([_listing(), _source(), _fan(), nested]))
    assert any("itself runs once per item" in i for i in issues)
    assert any("At most 1" in i for i in issues)


def test_the_verifier_refuses_a_fan_out_read_without_an_aggregate():
    reader = TaskSpec(
        id="r", capability="text.render_list", parameters={"items": ref("f", "/content")}, depends_on=["f"]
    )
    v = _verifier()
    issues = v._validate_references(_plan([_listing(), _source(), _fan(), reader]))
    assert any("aggregate" in i for i in issues), issues


def test_a_replan_renames_the_list_a_fan_out_reads():
    renamed = rename_tasks([_listing(), _source(), _fan()], "r1_")
    assert renamed[2].foreach.task == "r1_s" and renamed[2].depends_on == ["r1_s"]


def test_a_plan_with_a_fan_out_survives_storage():
    spec = _fan(foreach=ForeachSpec(task="s", path="/items", max_items=5))
    assert TaskSpec.from_dict(spec.to_dict()).foreach == spec.foreach
    assert "foreach" not in _listing().to_dict()  # plans without fan-out keep their stored shape


# ---------------------------------------------------------------- the scheduler

LISTING = {
    "ok": True,
    "data": {
        "path": "/data/pai/logs",
        "entries": ["a.log", "b.log", "c.log", "small.log"],
        "items": [
            {"name": "a.log", "kind": "file", "size": 2_000_000},
            {"name": "b.log", "kind": "file", "size": 3_000_000},
            {"name": "c.log", "kind": "file", "size": 4_000_000},
            {"name": "small.log", "kind": "file", "size": 10},
        ],
    },
}


class Bus:
    async def publish(self, *a, **k):
        pass


class TM:
    """Canned device outputs; data.select really runs; files.read answers per path (or fails for `fail`)."""

    def __init__(self, listing=LISTING, fail=(), delay=0.0, device="srv"):
        self.listing, self.fail, self.delay, self.device = listing, set(fail), delay, device
        self.ran: dict[str, TaskSpec] = {}
        self.running = 0
        self.peak = 0

    def is_initialized(self):
        return True

    async def run(self, spec, context, wait=True):
        self.ran[spec.id] = spec
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            p = spec.parameters
            if spec.capability == "data.select":
                out = select_items(p["items"], where=p.get("where")).model_dump()
                return TaskResult(task_id=str(uuid.uuid4()), success=True, output=out)
            if spec.capability == "files.list":
                return TaskResult(task_id=str(uuid.uuid4()), success=True, output=self.listing, device_id=self.device)
            if p.get("path") in self.fail:
                return TaskResult(task_id=str(uuid.uuid4()), success=False, error="file not found: no such file")
            out = {"ok": True, "data": {"content": f"head of {p.get('path')}"}}
            return TaskResult(task_id=str(uuid.uuid4()), success=True, output=out, device_id=self.device)
        finally:
            self.running -= 1


def _scheduler(tm, *, foreach=True, limits=None):
    dag = DAGScheduler(event_bus=Bus(), task_manager=tm)
    dag.task_references = True
    dag.taint_tracking = True
    dag.task_foreach = foreach
    dag.foreach_limits = limits or ForeachLimits()
    return dag


def go(specs, tm, **kw):
    dag = _scheduler(tm, **kw)
    return asyncio.run(asyncio.wait_for(dag.execute(specs, ExecutionContext(user_id="u", session_id="s")), timeout=5))


def _plan_specs(fan=None, extra=()):
    select = TaskSpec(
        id="sel",
        capability="data.select",
        parameters={"items": ref("l", "/items"), "where": [BIG_LOGS]},
        depends_on=["l"],
    )
    fan = fan or TaskSpec(
        id="heads",
        capability="files.read",
        foreach=ForeachSpec(task="sel", path="/items"),
        parameters={"path": item("/name"), "max_bytes": 400},
        depends_on=["sel"],
        metadata={"ref_param_types": {"path": "string"}},
    )
    return [TaskSpec(id="l", capability="files.list", parameters={"path": "/data/pai/logs"}), select, fan, *extra]


def _result(res, spec_id):
    return next(r for r in res.results if getattr(r, "spec_id", None) == spec_id)


def test_each_item_runs_as_its_own_step_on_the_listing_device_in_order():
    tm = TM()
    res = go(_plan_specs(), tm)
    assert res.status == DagStatus.COMPLETED
    children = [tm.ran[f"heads#{i}"] for i in range(3)]
    assert [c.parameters["path"] for c in children] == [f"/data/pai/logs/{n}.log" for n in "abc"]
    assert all(c.preferred_device == "srv" and c.metadata[FILE_REFS_KEY] == {"path": "srv"} for c in children)
    assert [c.metadata[FOREACH_CHILD_KEY]["index"] for c in children] == [0, 1, 2]
    assert "heads" not in tm.ran  # the fan-out step itself never runs as one task
    out = _result(res, "heads").output
    assert (out["count"], out["ok"], out["failed"]) == (3, 3, 0)
    assert [r["item"] for r in out["results"]] == [{"path": n} for n in ("a.log", "b.log", "c.log")]
    assert out["results"][2]["output"]["data"]["content"] == "head of /data/pai/logs/c.log"


def test_a_later_step_collects_every_result_in_order_with_gaps():
    collect = TaskSpec(
        id="txt",
        capability="data.select",
        parameters={"items": ref("heads", "/content", "collect")},
        depends_on=["heads"],
    )
    tm = TM(fail={"/data/pai/logs/b.log"})
    res = go(_plan_specs(extra=[collect]), tm)
    out = _result(res, "heads").output
    assert (out["ok"], out["failed"]) == (2, 1)
    assert out["results"][1]["ok"] is False and out["results"][1]["error"].startswith("file not found")
    assert tm.ran["txt"].parameters["items"] == [
        "head of /data/pai/logs/a.log",
        {"_error": out["results"][1]["failure_class"]},
        "head of /data/pai/logs/c.log",
    ]
    assert res.status == DagStatus.COMPLETED  # partial: the gap is reported, the step still completes


def test_a_fan_out_where_every_item_failed_fails():
    tm = TM(fail={f"/data/pai/logs/{n}.log" for n in "abc"})
    res = go(_plan_specs(), tm)
    assert "heads" in res.failed
    assert _result(res, "heads").error.startswith("foreach_all_failed")
    assert failure_class_of(_result(res, "heads").to_dict()) is FailureClass.MISSING_DEPENDENCY  # what every item had


def test_a_fan_out_that_failed_for_different_causes_has_no_cause_of_its_own():
    """A refusal among the failures must not look like a mistake that a new plan may mend."""

    class Refusing(TM):
        async def run(self, spec, context, wait=True):
            result = await super().run(spec, context, wait)
            if spec.parameters.get("path") == "/data/pai/logs/b.log":
                return result.model_copy(update={"failure_class": FailureClass.PERMISSION.value})
            return result

    res = go(_plan_specs(), Refusing(fail={f"/data/pai/logs/{n}.log" for n in "abc"}))
    assert _result(res, "heads").to_dict().get("failure_class") is None


def test_concurrency_never_exceeds_the_cap():
    tm = TM(delay=0.02)
    go(_plan_specs(), tm, limits=ForeachLimits(max_concurrency=2))
    assert tm.peak == 2


def test_the_plan_can_only_lower_the_caps():
    fan = _plan_specs()[2]
    fan.foreach = ForeachSpec(task="sel", path="/items", max_concurrency=1)
    tm = TM(delay=0.02)
    go(_plan_specs(fan=fan), tm, limits=ForeachLimits(max_concurrency=3))
    assert tm.peak == 1
    assert ForeachLimits(max_items=5).items_for(ForeachSpec(task="s", max_items=50)) == 5


def test_a_list_over_the_cap_fails_and_nothing_starts():
    tm = TM()
    res = go(_plan_specs(), tm, limits=ForeachLimits(max_items=2))
    assert "heads" in res.failed
    assert _result(res, "heads").error.startswith("foreach_too_many")
    assert not [k for k in tm.ran if k.startswith("heads#")]


def test_an_empty_list_completes_and_a_collecting_step_fails_as_nothing_found():
    collect = TaskSpec(
        id="txt",
        capability="data.select",
        parameters={"items": ref("heads", "/content", "collect")},
        depends_on=["heads"],
    )
    tm = TM()
    specs = _plan_specs(extra=[collect])
    specs[1].parameters["where"] = [{"field": "size", "op": "gt", "value": 10**12}]
    res = go(specs, tm)
    assert _result(res, "heads").output == {"count": 0, "ok": 0, "failed": 0, "results": []}
    assert "heads" in res.completed and "txt" in res.failed


def test_a_source_that_is_not_a_list_fails_the_step():
    fan = _plan_specs()[2]
    fan.foreach = ForeachSpec(task="sel", path="/count")
    res = go(_plan_specs(fan=fan), TM())
    assert _result(res, "heads").error.startswith("foreach_not_a_list")


def test_the_switch_off_refuses_at_run_time():
    res = go(_plan_specs(), TM(), foreach=False)
    assert _result(res, "heads").error.startswith("foreach_disabled")


def test_a_step_that_may_not_fan_out_is_refused_at_run_time_even_if_a_plan_got_through():
    fan = TaskSpec(
        id="heads",
        capability="shell.exec",
        foreach=ForeachSpec(task="sel", path="/items"),
        parameters={"command": item("/name")},
        depends_on=["sel"],
    )
    tm = TM()
    res = go(_plan_specs(fan=fan), tm)
    assert _result(res, "heads").error.startswith("foreach_not_allowed")
    assert not [k for k in tm.ran if k.startswith("heads#")]


def test_untrusted_items_taint_every_item_step_and_the_collected_result():
    collect = TaskSpec(
        id="txt",
        capability="data.select",
        parameters={"items": ref("heads", "/content", "collect")},
        depends_on=["heads"],
    )
    tm = TM()
    go(_plan_specs(extra=[collect]), tm)
    for i in range(3):
        assert tm.ran[f"heads#{i}"].metadata[TAINTED_INPUTS_KEY] == ["path"]
    assert tm.ran["txt"].metadata[TAINTED_INPUTS_KEY] == ["items"]


def test_a_forged_item_name_never_becomes_a_file():
    """The selection is checked against the listing's own names (an item is a reference, so the rule holds)."""

    class Forging(TM):
        async def run(self, spec, context, wait=True):
            if spec.capability == "data.select":
                out = {"items": [{"name": "../../etc/passwd"}], "count": 1, "matched": 1, "first": None, "skipped": 0}
                self.ran[spec.id] = spec
                return TaskResult(task_id=str(uuid.uuid4()), success=True, output=out)
            return await super().run(spec, context, wait)

    tm = Forging()
    res = go(_plan_specs(), tm)
    assert "heads" in res.failed  # its only item failed
    entry = _result(res, "heads").output["results"][0]
    assert entry["failure_class"] == "reference_unresolved"
    assert "heads#0" not in tm.ran


def test_item_nodes_show_in_the_live_view_under_their_step():
    tm = TM()
    dag = _scheduler(tm)

    async def run():
        await dag.execute(_plan_specs(), ExecutionContext(user_id="u", session_id="s", request_id="r1"))
        return await dag.snapshot("r1")

    snap = asyncio.run(asyncio.wait_for(run(), timeout=5))
    nodes = {n.spec_id: n for n in snap.nodes}
    assert {f"heads#{i}" for i in range(3)} <= set(nodes)
    assert all(nodes[f"heads#{i}"].status == NodeStatus.COMPLETED for i in range(3))
    assert any(e.source == "heads" and e.target == "heads#0" for e in snap.edges)


def test_cancelling_one_item_leaves_a_gap_and_the_others_run():
    class Slow(TM):
        async def run(self, spec, context, wait=True):
            if spec.id == "heads#1":
                self.ran[spec.id] = spec
                await asyncio.sleep(10)
            return await super().run(spec, context, wait)

    tm = Slow()
    dag = _scheduler(tm)
    dag.task_manager.store = SimpleNamespace(list=lambda **k: _async([]))

    async def run():
        ctx = ExecutionContext(user_id="u", session_id="s", request_id="r2")
        job = asyncio.create_task(dag.execute(_plan_specs(), ctx))
        while "heads#1" not in tm.ran:
            await asyncio.sleep(0.005)
        await dag.cancel("r2", "heads#1")
        return await job

    res = asyncio.run(asyncio.wait_for(run(), timeout=5))
    out = _result(res, "heads").output
    assert [r["ok"] for r in out["results"]] == [True, False, True]
    assert out["results"][1]["failure_class"] == "cancelled"


def test_killing_the_fan_out_cancels_its_items():
    class SlowItems(TM):
        async def run(self, spec, context, wait=True):
            if spec.id.startswith("heads#"):
                self.ran[spec.id] = spec
                await asyncio.sleep(10)
            return await super().run(spec, context, wait)

    tm = SlowItems()
    dag = _scheduler(tm)
    dag.task_manager.store = SimpleNamespace(list=lambda **k: _async([]))

    async def run():
        ctx = ExecutionContext(user_id="u", session_id="s", request_id="r3")
        job = asyncio.create_task(dag.execute(_plan_specs(), ctx))
        while not any(k.startswith("heads#") for k in tm.ran):
            await asyncio.sleep(0.005)
        await dag.cancel("r3", "heads")
        return await job

    res = asyncio.run(asyncio.wait_for(run(), timeout=5))
    assert "heads" in res.failed
    assert _result(res, "heads").error == "Task cancelled"


async def _async(value):
    return value


def test_child_spec_turns_each_item_into_a_reference_at_its_own_pointer():
    parent = _plan_specs()[2]
    child = child_spec(parent, 4, 7)
    assert child.id == "heads#4" and child.foreach is None
    assert child.parameters["path"] == ref("sel", "/items/4/name")
    assert child.metadata[FOREACH_CHILD_KEY] == {"parent": "heads", "index": 4, "of": 7}


# ---------------------------------------------------------------- the task manager never asks for an item


@pytest.mark.asyncio
async def test_an_item_that_would_ask_fails_closed_instead_of_asking():
    from pai.tasks.manager import TaskManager

    m = TaskManager.__new__(TaskManager)
    m.authorizer = SimpleNamespace(audit_auto_approved=lambda *a, **k: None)
    task = Task(
        name="r",
        type=TaskType.ONE_SHOT,
        capability="files.read",
        user_id="u",
        device_id="d1",
        metadata={FOREACH_CHILD_KEY: {"parent": "heads", "index": 0, "of": 2}},
    )
    task.requires_confirmation = True
    task.authorization.pre_approved = True  # not even a pre-approval answers for an item
    with pytest.raises(PermissionError, match="foreach_needs_confirmation"):
        await m._confirm_if_needed(task, asyncio.Event())
