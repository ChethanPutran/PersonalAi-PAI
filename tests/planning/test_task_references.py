"""Task-to-task references, Phase 1 (planning/references.py, GoalDecomposer, PlanVerifier, DAGScheduler)."""

import asyncio
import json
import uuid

import pytest

from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.large_values import MAX_INLINE_BYTES, MAX_KEPT_BYTES
from pai.planning.models import Plan, TaskSpec
from pai.planning.plan_verifier import PlanVerifier
from pai.planning.references import (
    EMPTY_LIST_CODE,
    EXPECTED_TYPES_KEY,
    MAX_REFS_PER_TASK,
    RefError,
    TaskRef,
    contains_reference,
    embedded_reference_parameters,
    find_refs,
    parse_ref,
    ref_denied,
    resolve_parameters,
    resolve_pointer,
)
from pai.scheduler.validation import ScheduleValidator
from pai.tasks.models import TaskResult
from pai_trace.sensitive import REF_MASK, mask_parameters
from pai_trace.store import TraceStore
from pai_trace.tracer import Tracer, get_tracer, set_tracer


def ref(task, path=""):
    return {"$ref": {"task": task, **({"path": path} if path else {})}}


# ---------------------------------------------------------------- parsing and rules


def test_parse_accepts_the_exact_shape_only():
    assert parse_ref(ref("t1", "/a/0")) == TaskRef("t1", "/a/0")
    for bad in (
        {"$ref": "t1"},
        {"$ref": {"task": "t1", "extra": 1}},
        {"$ref": {"task": ""}},
        {"$ref": {"task": "t1", "path": "a/b"}},
        {"$ref": {"task": "t1"}, "x": 1},
        {"$ref": {}},
    ):
        with pytest.raises(RefError) as e:
            parse_ref(bad)
        assert e.value.code == "reference_invalid"


def test_find_refs_is_top_level_only_and_bounded():
    assert find_refs({"a": ref("t1"), "b": "x"}) == {"a": TaskRef("t1")}
    with pytest.raises(RefError):
        find_refs({"a": {"nested": ref("t1")}})
    with pytest.raises(RefError):
        find_refs({"a": [ref("t1")]})
    with pytest.raises(RefError):
        find_refs({f"p{i}": ref("t1") for i in range(MAX_REFS_PER_TASK + 1)})
    assert contains_reference({"a": {"b": ref("t1")}}) and not contains_reference({"a": "x"})


def test_control_capabilities_and_destination_parameters_never_take_references():
    assert ref_denied("shell.exec", "command") and ref_denied("transfer.send", "path")
    assert ref_denied("input.click", "x") and ref_denied("agent.start", "goal")
    assert ref_denied("files.write", "device_id") and ref_denied("web.open", "to_device")
    assert ref_denied("files.write", "content") is None and ref_denied("llm_reason", "prompt") is None


def test_pointer_walks_dicts_lists_and_escapes():
    data = {"results": [{"title": "A"}, {"title": "B"}], "a/b": {"c~d": 5}}
    assert resolve_pointer(data, "") is data
    assert resolve_pointer(data, "/results/1/title") == "B"
    assert resolve_pointer(data, "/a~1b/c~0d") == 5
    for missing in ("/nope", "/results/9", "/results/x", "/results/0/title/deeper"):
        with pytest.raises(RefError) as e:
            resolve_pointer(data, missing)
        assert e.value.code == "reference_unresolved"


def test_star_projects_one_field_of_every_list_element():
    data = {"results": [{"url": "a", "n": {"x": 1}}, {"url": "b", "n": {"x": 2}}], "star": {"*": 7}}
    assert resolve_pointer(data, "/results/*/url") == ["a", "b"]
    assert resolve_pointer(data, "/results/*/n/x") == [1, 2]
    assert resolve_pointer(data, "/results/*") == data["results"]
    assert resolve_pointer({"results": []}, "/results/*/url") == []
    assert resolve_pointer(data, "/star/*") == 7  # on a dict `*` stays an ordinary key


def test_star_fails_the_whole_reference_when_one_element_lacks_the_path():
    data = {"results": [{"url": "a"}, {"title": "no url"}]}
    with pytest.raises(RefError) as e:
        resolve_pointer(data, "/results/*/url")
    assert e.value.code == "reference_unresolved" and "element 1" in str(e.value)
    for bad in ("/results/0/*", "/*/url"):  # `*` on a dict without that key / on a string
        with pytest.raises(RefError):
            resolve_pointer({"results": [{"url": "a"}], "x": 1} if bad != "/results/0/*" else data, bad)


def test_a_path_may_hold_at_most_one_star():
    assert parse_ref({"$ref": {"task": "t1", "path": "/a/*/b"}}).pointer == "/a/*/b"
    with pytest.raises(RefError) as e:
        parse_ref({"$ref": {"task": "t1", "path": "/a/*/b/*/c"}})
    assert e.value.code == "reference_invalid"


def test_a_star_result_is_a_list_that_obeys_the_usual_rules():
    outputs = {
        "t1": {"results": [{"url": "https://one.example"}, {"url": "https://two.example"}]},
        "t2": {"results": []},
    }
    out, inputs = resolve_parameters({"urls": ref("t1", "/results/*/url")}, outputs, expected_types={"urls": "array"})
    assert out["urls"] == ["https://one.example", "https://two.example"]
    assert inputs[0]["kind"] == "list" and inputs[0]["path"] == "/results/*/url" and inputs[0]["item_count"] == 2
    assert "example" not in json.dumps(inputs)  # records never hold the value
    with pytest.raises(RefError) as e:
        resolve_parameters({"u": ref("t1", "/results/*/url")}, outputs, expected_types={"u": "string"})
    assert e.value.code == "reference_type_mismatch"
    with pytest.raises(RefError) as e:  # an empty projection is an empty value
        resolve_parameters({"u": ref("t2", "/results/*/url")}, outputs)
    assert e.value.code == "reference_unresolved"


# ---------------------------------------------------------------- resolution


def test_resolve_fills_values_and_records_never_contain_them():
    out, inputs = resolve_parameters(
        {"path": "/x", "content": ref("t1", "/text"), "n": ref("t2")},
        {"t1": {"text": "the secret summary"}, "t2": 7},
        expected_types={"content": "string", "n": "integer"},
    )
    assert out == {"path": "/x", "content": "the secret summary", "n": 7}
    assert [(i["param"], i["from_task"], i["path"], i["kind"]) for i in inputs] == [
        ("content", "t1", "/text", "text"),
        ("n", "t2", "", "number"),
    ]
    assert "secret summary" not in json.dumps(inputs) and inputs[0]["sha256"]


@pytest.mark.parametrize(
    "outputs, code",
    [
        ({}, "reference_unresolved"),  # the task produced nothing
        ({"t1": None}, "reference_unresolved"),
        ({"t1": ""}, "reference_unresolved"),  # empty is not a value
        ({"t1": b"\x00\x01"}, "reference_kind_unsupported"),  # raw bytes: Phase 2
        ({"t1": {"_pai_file": {"name": "a.png"}}}, "reference_kind_unsupported"),  # files: Phase 2
        ({"t1": "x" * (MAX_INLINE_BYTES + 1)}, "reference_too_large"),
    ],
)
def test_resolve_refuses_what_cannot_be_passed(outputs, code):
    with pytest.raises(RefError) as e:
        resolve_parameters({"content": ref("t1")}, outputs)
    assert e.value.code == code


def test_a_text_for_a_file_may_be_longer():
    """It is kept apart from its task (PAI-ORCH-047, step 3); any other value is still bounded."""
    text = "x" * (MAX_INLINE_BYTES + 1)
    resolved, _ = resolve_parameters({"content": ref("t1")}, {"t1": text}, capability="files.write")
    assert resolved["content"] == text
    for name, capability, size in (
        ("content", "clipboard.write", MAX_INLINE_BYTES + 1),
        ("path", "files.write", MAX_INLINE_BYTES + 1),
        ("content", "files.write", MAX_KEPT_BYTES + 1),
    ):
        with pytest.raises(RefError) as e:
            resolve_parameters({name: ref("t1")}, {"t1": "x" * size}, capability=capability)
        assert e.value.code == "reference_too_large"


def test_resolve_checks_the_declared_type_and_converts_nothing():
    with pytest.raises(RefError) as e:
        resolve_parameters({"content": ref("t1")}, {"t1": {"a": 1}}, expected_types={"content": "string"})
    assert e.value.code == "reference_type_mismatch"
    with pytest.raises(RefError):
        resolve_parameters({"n": ref("t1")}, {"t1": "5"}, expected_types={"n": "integer"})
    with pytest.raises(RefError):
        resolve_parameters({"flag": ref("t1")}, {"t1": 1}, expected_types={"flag": "boolean"})


def test_referenced_values_are_hidden_in_traces_but_literals_are_not():
    from pai.planning.references import hide_referenced

    params = {"content": "value from task_1", "path": "/x"}
    assert mask_parameters("notes.add", params)["content"] == "value from task_1"
    with hide_referenced(["content"]):
        shown = mask_parameters("notes.add", params)
    assert shown["content"] == REF_MASK and shown["path"] == "/x"


# ---------------------------------------------------------------- planner (GoalDecomposer)

AVAILABLE = {
    "web.search": {
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}
    },
    "files.write": {
        "parameters": {
            "type": "object",
            "required": ["path", "content"],
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
        }
    },
    "shell.exec": {
        "parameters": {"type": "object", "required": ["command"], "properties": {"command": {"type": "string"}}}
    },
}


def _plan(tasks, allow=True):
    return GoalDecomposer._normalize_tasks(tasks, AVAILABLE, allow_references=allow)


def _two(write_params):
    return [
        {"id": "t1", "capability": "web.search", "parameters": {"query": "world models"}},
        {"id": "t2", "capability": "files.write", "parameters": write_params},
    ]


def test_planner_accepts_a_reference_counts_it_as_given_and_adds_the_dependency():
    t1, t2 = _plan(_two({"path": "/data/pai/s.md", "content": ref("t1", "/text")}))
    assert t2.parameters["content"] == ref("t1", "/text") and t2.depends_on == ["t1"]
    assert t2.metadata[EXPECTED_TYPES_KEY] == {"content": "string"}
    assert t1.parameters == {"query": "world models"}


def test_planner_keeps_a_dependency_the_model_already_wrote_once():
    tasks = _two({"path": "/p", "content": ref("t1")})
    tasks[1]["depends_on"] = ["t1"]
    assert _plan(tasks)[1].depends_on == ["t1"]


def test_planner_still_requires_the_parameters_that_are_not_references():
    with pytest.raises(Exception) as e:
        _plan(_two({"content": ref("t1")}))  # path is neither given nor referenced
    assert "path" in str(e.value) or "ClarificationNeeded" in type(e.value).__name__


@pytest.mark.parametrize(
    "tasks, text",
    [
        (_two({"path": "/p", "content": ref("t2")}), "own output"),
        (_two({"path": "/p", "content": ref("ghost")}), "unknown task"),
        (_two({"path": "/p", "content": {"x": ref("t1")}}), "nested"),
        (
            [
                {"id": "t1", "capability": "web.search", "parameters": {"query": "q"}},
                {"id": "t2", "capability": "shell.exec", "parameters": {"command": ref("t1")}},
            ],
            "cannot take values",
        ),
    ],
)
def test_planner_rejects_bad_references(tasks, text):
    with pytest.raises(ValueError) as e:
        _plan(tasks)
    assert text in str(e.value)


def test_planner_rejects_references_when_the_feature_is_off():
    with pytest.raises(ValueError) as e:
        _plan(_two({"path": "/p", "content": ref("t1")}), allow=False)
    assert "not enabled" in str(e.value)


# ---------------------------------------------------------------- verifier


def _verifier(enabled=True):
    v = PlanVerifier(None)
    v.task_references = enabled
    return v


def _plan_of(*specs):
    return Plan(goal="g", tasks=list(specs))


def test_verifier_checks_references_whoever_wrote_the_plan():
    a = TaskSpec(id="a", capability="web.search", parameters={"query": "q"})
    ok = TaskSpec(id="b", capability="files.write", parameters={"path": "/p", "content": ref("a")}, depends_on=["a"])
    assert _verifier()._validate_references(_plan_of(a, ok)) == []
    off = _verifier(False)._validate_references(_plan_of(a, ok))
    assert any("not enabled" in i for i in off)
    no_dep = TaskSpec(id="b", capability="files.write", parameters={"path": "/p", "content": ref("a")})
    assert any("does not depend" in i for i in _verifier()._validate_references(_plan_of(a, no_dep)))
    ghost = TaskSpec(id="b", capability="files.write", parameters={"content": ref("zz")}, depends_on=["a"])
    assert any("unknown task" in i for i in _verifier()._validate_references(_plan_of(a, ghost)))
    sh = TaskSpec(id="b", capability="shell.exec", parameters={"command": ref("a")}, depends_on=["a"])
    assert any("cannot take values" in i for i in _verifier()._validate_references(_plan_of(a, sh)))


# ---------------------------------------------------------------- scheduler


class FakeBus:
    async def publish(self, *a, **k):
        pass


class FakeTM:
    """Returns each task's configured output and records the spec it was really given and what a span would show."""

    def __init__(self, outputs, fail=()):
        self.outputs, self.fail = outputs, set(fail)
        self.ran, self.shown = {}, {}

    def is_initialized(self):
        return True

    async def run(self, spec, context, wait=True):
        self.ran[spec.id] = spec
        self.shown[spec.id] = mask_parameters(spec.capability, spec.parameters)
        ok = spec.id not in self.fail
        return TaskResult(
            task_id=str(uuid.uuid4()), success=ok, output=self.outputs.get(spec.id), error=None if ok else "boom"
        )


def _go(specs, tm, enabled=True):
    dag = DAGScheduler(event_bus=FakeBus(), task_manager=tm)
    dag.task_references = enabled
    ctx = ExecutionContext(user_id="u", session_id="s")
    return asyncio.run(asyncio.wait_for(dag.execute(specs, ctx), timeout=5))


def _search_then_write(**kw):
    a = TaskSpec(id="a", capability="web.search", parameters={"query": "q"})
    b = TaskSpec(id="b", capability="notes.add", parameters={"path": "/p", "content": ref("a", "/text")}, **kw)
    return [a, b]


def test_the_task_runs_with_the_real_value_after_its_producer_finishes():
    tm = FakeTM({"a": {"text": "the summary"}})
    out = _go(_search_then_write(), tm)  # no depends_on written: implied
    assert out.status == "completed" and set(out.completed) == {"a", "b"}
    assert tm.ran["b"].parameters == {"path": "/p", "content": "the summary"}
    assert tm.ran["b"].depends_on == ["a"]
    assert tm.shown["b"]["content"] == REF_MASK and tm.shown["b"]["path"] == "/p"  # spans never show the value


def test_the_span_records_where_the_value_came_from_not_the_value():
    store = TraceStore(persist_dir=None)
    previous = get_tracer()
    set_tracer(Tracer(store))
    try:

        async def go():
            with get_tracer().start_trace("t", trace_id="tr"):
                dag = DAGScheduler(event_bus=FakeBus(), task_manager=FakeTM({"a": {"text": "PRIVATE-SUMMARY"}}))
                dag.task_references = True
                return await dag.execute(_search_then_write(), ExecutionContext(user_id="u", session_id="s"))

        assert asyncio.run(go()).status == "completed"
    finally:
        set_tracer(previous)
    events = store.get_trace("tr")
    inputs = [e.attributes["inputs"] for e in events if e.kind == "span.end" and "inputs" in e.attributes]
    assert inputs == [
        [
            {
                "param": "content",
                "from_task": "a",
                "path": "/text",
                "kind": "text",
                "size_bytes": 15,
                "sha256": inputs[0][0]["sha256"],
                "media_type": "text/plain",
                "untrusted": True,
            }
        ]
    ]  # web.search output: taint tracking marks it
    # The consumer's own spans never show the value. (The producer's output is traced as it always was.)
    consumer = [e.attributes for e in events if e.name.endswith("notes.add")]
    assert consumer and "PRIVATE-SUMMARY" not in json.dumps(consumer)


def test_a_reference_that_does_not_resolve_fails_that_task_and_skips_the_rest():
    tm = FakeTM({"a": {"other": "x"}})
    c = TaskSpec(id="c", capability="llm_reason", parameters={"prompt": "p"}, depends_on=["b"])
    out = _go([*_search_then_write(), c], tm)
    assert out.status == "failed" and out.failed == ["b"] and out.skipped == ["c"]
    assert "b" not in tm.ran and "reference_unresolved" in next(r.error for r in out.results if r.task_id and r.error)


def test_a_failed_producer_skips_the_consumer():
    out = _go(_search_then_write(), FakeTM({}, fail=["a"]))
    assert out.failed == ["a"] and out.skipped == ["b"]


def test_a_reference_never_runs_when_the_feature_is_off():
    tm = FakeTM({"a": {"text": "x"}})
    out = _go(_search_then_write(depends_on=["a"]), tm, enabled=False)
    assert "b" not in tm.ran and out.failed == ["b"]
    assert any("references_disabled" in (r.error or "") for r in out.results)


def test_control_capabilities_are_refused_at_run_time_too():
    a = TaskSpec(id="a", capability="web.search", parameters={"query": "q"})
    sh = TaskSpec(id="b", capability="shell.exec", parameters={"command": ref("a")}, depends_on=["a"])
    tm = FakeTM({"a": "rm -rf /"})
    out = _go([a, sh], tm)
    assert "b" not in tm.ran and out.failed == ["b"]
    assert any("reference_not_allowed" in (r.error or "") for r in out.results)


def test_plans_without_references_are_untouched():
    tm = FakeTM({})
    spec = TaskSpec(id="a", capability="web.search", parameters={"query": {"looks": "like data"}})
    assert _go([spec], tm).status == "completed" and tm.ran["a"] is spec


# ---------------------------------------------------------------- schedules


def test_a_schedule_cannot_use_another_tasks_output():
    pf = asyncio.run(
        ScheduleValidator.preflight(
            object(),
            user_id="u",
            capability="files.write",
            plugin_id="files",
            device_id="d",
            executor_id="device_executor",
            parameters={"path": "/p", "content": ref("a")},
        )
    )
    assert pf.effect == "deny" and "another task" in pf.reason


# A device answers {"ok": true, "data": {...}}; the manifest outputSchema (and the planner's `result:` line) describe
# only `data`. Trace 31f34878: the plan said /text, the real output had it at /data/text, and the step failed.
BROWSER_RESULT = {
    "ok": True,
    "data": {"ok": True, "url": "https://github.com/x", "status": 200, "title": "x", "text": "profile page"},
}


def test_a_reference_reads_inside_the_device_envelope_as_the_manifest_describes_it():
    resolved, records = resolve_parameters({"text": ref("t1", "/text")}, {"t1": BROWSER_RESULT})
    assert resolved["text"] == "profile page" and records[0]["path"] == "/text"


def test_the_envelope_path_and_a_top_level_key_still_work():
    assert resolve_parameters({"text": ref("t1", "/data/text")}, {"t1": BROWSER_RESULT})[0]["text"] == "profile page"
    assert resolve_parameters({"ok": ref("t1", "/ok")}, {"t1": BROWSER_RESULT})[0]["ok"] is True


def test_an_output_that_is_not_an_envelope_is_unchanged_and_a_missing_path_still_fails():
    plain = {"data": "not a dict", "text": "hello"}
    assert resolve_parameters({"text": ref("t1", "/text")}, {"t1": plain})[0]["text"] == "hello"
    with pytest.raises(RefError, match="does not exist"):
        resolve_parameters({"text": ref("t1", "/nope")}, {"t1": BROWSER_RESULT})


def test_one_entry_of_a_files_list_is_a_file_on_the_listing_device():
    from pai.planning.artifacts import file_from_output, file_reference_problem, listing_entry_handle

    out = {"path": "/data/pai", "entries": ["a.log", "/data/pai/x/b.log", "../etc"]}
    assert file_reference_problem("files.list", "files.grep", "path", "/entries/0") is None
    assert file_reference_problem("files.list", "text.summarize", "text", "/entries/0") is None  # plain text parameter
    assert (
        file_reference_problem("files.list", "shell.exec", "command", "/entries/0") is None
    )  # (refs to shell are denied elsewhere)
    assert "names a file" in file_reference_problem(
        "files.list", "files.write", "path", "/entries/0"
    )  # path-like, not a file parameter
    assert "ONE file at a time" in file_reference_problem(
        "files.list", "files.grep", "path", "/entries"
    )  # the whole listing: names what works
    h = file_from_output("files.list", out, "dev", "task_1")
    assert listing_entry_handle(h, out, "/entries/0").path == "/data/pai/a.log"
    assert listing_entry_handle(h, out, "/entries/1").path == "/data/pai/x/b.log"
    assert listing_entry_handle(h, out, "/entries/2") is None and listing_entry_handle(h, out, "/entries/9") is None
    assert listing_entry_handle(h, {"path": "/data/pai", "entries": "a.log\n"}, "/entries/0") is None  # old text shape


def test_non_ascii_digit_in_a_list_index_is_a_reference_error_not_a_crash():
    # ISS-0149: "²".isdigit() is True but int("²") raises ValueError.
    from pai.planning.references import RefError, resolve_pointer

    with pytest.raises(RefError):
        resolve_pointer({"items": ["a", "b"]}, "/items/²")


def test_device_choosing_parameter_denial_ignores_case():
    # ISS-0150: the deny-list was compared case-sensitively.
    from pai.planning.references import ref_denied

    assert ref_denied("files.read", "Device_ID") is not None
    assert ref_denied("files.read", "TO_DEVICE") is not None


def test_an_index_into_an_empty_list_is_its_own_code_naming_where():
    """The earlier step found nothing: `reference_empty`, not a plan error (ISS-0420)."""
    for data, pointer, where in (
        ({"documents": []}, "/documents/0/id", "/documents"),
        ([], "/0", "its result"),
        ({"a": {"items": []}}, "/a/items/2", "/a/items"),
    ):
        with pytest.raises(RefError) as e:
            resolve_pointer(data, pointer)
        assert e.value.code == EMPTY_LIST_CODE == "reference_empty" and where in str(e.value)
    with pytest.raises(RefError) as e:  # past the end of a list that has items is still the planner's mistake
        resolve_pointer({"documents": [{"id": "d1"}]}, "/documents/3/id")
    assert e.value.code == "reference_unresolved"


@pytest.mark.parametrize(
    "text",
    [
        "Disk:\n$ref(task_3)/entries",
        'Disk:\n$ref: {"task": "task_3", "path": ""}',
        'Disk: {"$ref": {"task": "task_3", "path": "/free"}} left',
    ],
)
def test_a_reference_inside_a_text_is_found(text: str) -> None:
    assert embedded_reference_parameters({"body": text, "title": "Audit"}) == ["body"]


@pytest.mark.parametrize("text", ['{"$ref": "#/definitions/pet"}', "the $ref keyword", "costs $5 (ref 3)", ""])
def test_ordinary_text_about_references_is_not_one(text: str) -> None:
    assert embedded_reference_parameters({"body": text, "real": ref("t1")}) == []


def test_text_format_takes_as_many_values_as_a_step_may_reference() -> None:
    from pai.dataops.format import MAX_VALUES

    assert MAX_VALUES == MAX_REFS_PER_TASK
