"""data.select / text.format in plans: plan-time checks (field names, placeholders, grounding) and file handles of a
selected listing entry, in the planner (GoalDecomposer._normalize_tasks) and the verifier (PlanVerifier)."""

from unittest.mock import MagicMock

import pytest

from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.orchestration.builtin_plugins import BuiltinPluginSet
from pai.planning.artifacts import selection_listing_pointer
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.models import Plan, TaskSpec
from pai.planning.plan_verifier import PlanVerifier

_S, _I, _B = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
FILES_LIST_OUT = {
    "type": "object",
    "properties": {
        "path": _S,
        "entries": {"type": "array", "items": _S},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": _S,
                    "kind": {"type": "string", "enum": ["file", "dir"]},
                    "size": _I,
                    "modified": _S,
                },
            },
        },
    },
}
DOCKER_PS_OUT = {
    "type": "object",
    "properties": {
        "entries": _S,
        "containers": {
            "type": "array",
            "items": {"type": "object", "properties": {"name": _S, "image": _S, "state": _S, "status": _S}},
        },
    },
}
NETWORK_OUT = {
    "type": "object",
    "properties": {
        "host": _S,
        "reachable": _B,
        "latency_ms": {"type": "number"},
        "addresses": {"type": "array", "items": _S},
    },
}


def _params(*names):
    return {"type": "object", "properties": {n: _S for n in names}, "required": list(names[:1])}


def _available():
    built = BuiltinPluginSet(ALL_BUILTIN_PLUGINS).build({"llm": MagicMock(), "ocr": None})
    caps = {c.id: c for cs in built.values() for c in cs}
    out = {
        cid: {"output": caps[cid].output, "parameters": caps[cid].parameters} for cid in ("data.select", "text.format")
    }
    return out | {
        "files.list": {"output": FILES_LIST_OUT, "parameters": _params("path")},
        "files.read": {"output": {"type": "object", "properties": {"content": _S}}, "parameters": _params("path")},
        "files.hash": {"output": {"type": "object", "properties": {"sha256": _S}}, "parameters": _params("path")},
        "files.write": {"output": {"type": "object"}, "parameters": _params("path", "content")},
        "files.read_many": {
            "output": {"type": "object"},
            "parameters": {"type": "object", "properties": {"paths": {"type": "array"}}, "required": ["paths"]},
        },
        "docker.ps": {"output": DOCKER_PS_OUT, "parameters": {"type": "object", "properties": {"all": _B}}},
        "docker.logs": {"output": {"type": "object"}, "parameters": _params("container")},
        "network.check": {"output": NETWORK_OUT, "parameters": _params("host")},
        "notes.create": {"output": {"type": "object"}, "parameters": _params("title", "body")},
    }


def ref(task, path=""):
    return {"$ref": {"task": task, **({"path": path} if path else {})}}


def plan(*steps):
    return GoalDecomposer._normalize_tasks(list(steps), _available(), allow_references=True)


def step(id, cap, **params):
    return {"id": id, "capability": cap, "parameters": params}


LIST = step("t1", "files.list", path="/home/amy/Downloads")


# ---------------------------------------------------------------- data.select


def test_newest_pdf_then_hash_is_one_valid_plan():
    tasks = plan(
        LIST,
        step(
            "t2",
            "data.select",
            items=ref("t1", "/items"),
            where=[{"field": "name", "op": "matches_glob", "value": "*.pdf"}],
            sort_by="modified",
            order="desc",
            first=1,
        ),
        step("t3", "files.hash", path=ref("t2", "/first/name")),
    )
    assert [t.capability for t in tasks] == ["files.list", "data.select", "files.hash"]
    assert tasks[2].depends_on == ["t2"]


def test_the_exited_container_logs_plan_is_valid():
    tasks = plan(
        step("t1", "docker.ps", all=True),
        step(
            "t2",
            "data.select",
            items=ref("t1", "/containers"),
            where=[{"field": "state", "op": "eq", "value": "exited"}],
        ),
        step("t3", "docker.logs", container=ref("t2", "/first/name"), tail="30"),
    )
    assert tasks[2].parameters["container"] == ref("t2", "/first/name")


def test_an_unknown_field_is_refused_with_the_real_field_names():
    with pytest.raises(ValueError) as err:
        plan(
            step("t1", "docker.ps", all=True),
            step(
                "t2",
                "data.select",
                items=ref("t1", "/containers"),
                where=[{"field": "State", "op": "eq", "value": "x"}],
            ),
        )
    assert "'State' is not a field" in str(err.value) and "name, image, state, status" in str(err.value)
    with pytest.raises(ValueError, match=r"`sort_by` 'mtime' is not a field.*name, kind, size, modified"):
        plan(LIST, step("t2", "data.select", items=ref("t1", "/items"), sort_by="mtime"))


def test_a_field_of_a_selected_item_is_checked_against_the_item_shape():
    with pytest.raises(ValueError, match="no '/first/owner'"):
        plan(
            LIST,
            step("t2", "data.select", items=ref("t1", "/items"), first=1),
            step("t3", "notes.create", title="x", body=ref("t2", "/first/owner")),
        )


def test_plain_values_have_no_fields_and_undeclared_items_are_not_checked():
    with pytest.raises(ValueError, match="plain string values with no fields"):
        plan(
            step("t1", "network.check", host="a"), step("t2", "data.select", items=ref("t1", "/addresses"), sort_by="x")
        )
    # a listing's entries are names whatever the platforms declare: the refusal names /items, where the fields are
    with pytest.raises(ValueError, match=r"plain names with no fields.*\"path\": \"/items\".*/first/name"):
        plan(LIST, step("t2", "data.select", items=ref("t1", "/entries"), sort_by="size"))
    # notes.create declares nothing inside its result: the field cannot be checked, so it is accepted (the selector
    # skips items that lack it, and reports them)
    plan(
        step("t1", "notes.create", title="a", body="b"),
        step("t2", "data.select", items=ref("t1", "/whatever"), sort_by="x"),
    )


@pytest.mark.parametrize(
    "params,message",
    [
        ({"items": [{"a": 1}]}, "must be a reference"),
        ({"items": ref("t1", "/items"), "where": [{"field": "size", "op": "between", "value": 1}]}, "not one of"),
        ({"items": ref("t1", "/items"), "sort_by": "a.b"}, "plain top-level"),
    ],
)
def test_malformed_selections_are_refused_at_plan_time(params, message):
    with pytest.raises(ValueError, match=message):
        plan(LIST, step("t2", "data.select", **params))


# ---------------------------------------------------------------- file handles of a selected listing entry


@pytest.mark.parametrize(
    "source,pointer,expected",
    [
        ("/items", "/first/name", "/entries/0"),
        ("/items", "/items/2/name", "/entries/2"),
        ("/items", "/items/*/name", "/entries/*"),
        ("/entries", "/first", "/entries/0"),
        ("/entries", "/items/1", "/entries/1"),
        ("/entries", "/items/*", "/entries/*"),
        ("/items", "/first", None),  # a whole item object is not a name
        ("/entries", "/first/name", None),  # a name has no fields
        ("/items", "/first/size", None),
        ("/details", "/first", None),
    ],
)
def test_a_selection_pointer_stands_for_one_listing_entry(source, pointer, expected):
    assert selection_listing_pointer(source, pointer) == expected


def test_a_selected_name_is_a_file_only_for_a_file_parameter():
    select = step("t2", "data.select", items=ref("t1", "/items"), first=1)
    plan(LIST, select, step("t3", "files.read", path=ref("t2", "/first/name")))
    plan(LIST, select, step("t3", "files.read_many", paths=ref("t2", "/items/*/name")))
    # plain text for a text parameter
    plan(LIST, select, step("t3", "notes.create", title="newest", body=ref("t2", "/first/name")))
    # files.write's path is not a file parameter: a listed name can never choose where something is written
    with pytest.raises(ValueError, match="names a file"):
        plan(LIST, select, step("t3", "files.write", path=ref("t2", "/first/name"), content="x"))


def test_a_field_of_a_plain_name_is_told_to_read_first_or_to_select_from_items():
    """Live d_biggest_log_tail: a selection of /entries read as /first/name was refused with no way forward."""
    select = step("t2", "data.select", items=ref("t1", "/entries"), first=1)
    wanted = r'plain names, so a selected one is .*"/first"\}\}.*give the data.select /items as its source'
    with pytest.raises(ValueError, match=wanted):
        plan(LIST, select, step("t3", "files.read", path=ref("t2", "/first/name")))
    plan(LIST, select, step("t3", "files.read", path=ref("t2", "/first")))


def test_a_whole_item_or_another_field_is_not_a_file():
    select = step("t2", "data.select", items=ref("t1", "/items"), first=1)
    with pytest.raises(ValueError, match='"/first/name"'):
        plan(LIST, select, step("t3", "files.read", path=ref("t2", "/first")))
    with pytest.raises(ValueError, match="names a file"):
        plan(LIST, select, step("t3", "files.read", path=ref("t2", "/first/kind")))


def test_a_selection_of_something_that_is_not_a_listing_never_names_a_file():
    with pytest.raises(ValueError, match="names a file"):
        plan(
            step("t1", "docker.ps"),
            step("t2", "data.select", items=ref("t1", "/containers"), first=1),
            step("t3", "files.read", path=ref("t2", "/first/name")),
        )


def test_the_verifier_applies_the_same_file_rule():
    v = PlanVerifier(None)
    v.task_references = True
    a = TaskSpec(id="a", capability="files.list", parameters={"path": "/d"})
    b = TaskSpec(id="b", capability="data.select", parameters={"items": ref("a", "/items")}, depends_on=["a"])
    good = TaskSpec(id="c", capability="files.read", parameters={"path": ref("b", "/first/name")}, depends_on=["b"])
    bad = TaskSpec(id="c", capability="files.read", parameters={"path": ref("b", "/first/size")}, depends_on=["b"])
    assert not v._validate_references(Plan(goal="g", tasks=[a, b, good]))
    assert any("names a file" in i for i in v._validate_references(Plan(goal="g", tasks=[a, b, bad])))
    d = TaskSpec(id="a", capability="docker.ps", parameters={})
    assert any("names a file" in i for i in v._validate_references(Plan(goal="g", tasks=[d, b, good])))


# ---------------------------------------------------------------- text.format


CHECKS = [step(f"t{i}", "network.check", host=h) for i, h in ((1, "github.com"), (2, "pypi.org"), (3, "example.org"))]


def _reachability(fmt_params):
    return plan(
        *CHECKS,
        step("t4", "text.format", **fmt_params),
        step("t5", "files.write", path="/tmp/pai/reachability.txt", content=ref("t4", "/text")),
    )


FMT = {
    "template": "github.com: {gh}\npypi.org: {pypi}\nexample.org: {ex}",
    "gh": ref("t1", "/reachable"),
    "pypi": ref("t2", "/reachable"),
    "ex": ref("t3", "/reachable"),
}


def test_the_reachability_report_is_one_plan_and_its_text_is_grounded():
    """d_reachability_report: three checks -> text.format -> files.write content = $ref /text is NOT turned into a
    question by `_ungrounded_content` (a reference is grounded content)."""
    goal = (
        "From my server, check that github.com, pypi.org and example.org are reachable on port 443 and write one "
        "line per host with the result to /tmp/pai/reachability.txt."
    )
    tasks = _reachability(FMT)
    assert sorted(tasks[3].depends_on) == ["t1", "t2", "t3"] and tasks[4].depends_on == ["t4"]
    assert GoalDecomposer._ungrounded_content(tasks, goal, "") == []
    # the text written by the model itself after the checks is still turned into a question
    written = plan(
        *CHECKS,
        {**step("t5", "files.write", path="/tmp/pai/reachability.txt", content="github.com: ok"), "depends_on": ["t1"]},
    )
    assert GoalDecomposer._ungrounded_content(written, goal, "")


def test_a_values_object_is_flattened_into_named_parameters():
    nested = {"template": FMT["template"], "values": {k: v for k, v in FMT.items() if k != "template"}}
    tasks = _reachability(nested)
    assert set(tasks[3].parameters) == {"template", "gh", "pypi", "ex"}


@pytest.mark.parametrize(
    "params,message",
    [
        ({**FMT, "template": "github.com: {gh}\npypi.org: {pypi}"}, "not placeholders"),
        ({**FMT, "template": FMT["template"] + " {other}"}, "no parameter gives them"),
        ({"template": "all fine", "gh": ref("t1", "/reachable")}, "no {name} placeholder"),
        ({"template": "{a} {b}", "a": "x", "b": "y"}, "no value is taken from an earlier step"),
        ({"template": "{a}", "a": {"host": "x"}}, "literal or a reference"),
        ({"template": "{a}", "a": ref("t1", "/nope")}, "no '/nope'"),
    ],
)
def test_text_format_refusals(params, message):
    with pytest.raises(ValueError, match=message):
        plan(*CHECKS, step("t4", "text.format", **params))


def test_a_value_that_chooses_a_device_still_cannot_be_a_reference():
    with pytest.raises(ValueError, match="chooses where"):
        plan(
            step("t1", "network.check", host="github.com"),
            step("t2", "text.format", template="{device}", device=ref("t1", "/host")),
        )


def test_a_selected_name_written_inside_a_path_is_refused_with_the_reference_to_use():
    """Live c_staged_largest_logs: `/data/pai/logs/{first/name}` would read a file literally named that."""
    select = step("t2", "data.select", items=ref("t1", "/items"), sort_by="size", order="desc", first=1)
    for path in ("/data/pai/logs/{first/name}", "/data/pai/logs/{entry}", "/x/{ items/0/name }"):
        with pytest.raises(ValueError, match=r"placeholder inside a path.*/first/name"):
            plan(LIST, select, step("t3", "files.read", path=path))
    # a real path with braces that are not a placeholder, and the reference itself, are fine
    assert plan(LIST, step("t3", "files.read", path="/home/amy/notes {2026}.txt"))
    assert plan(LIST, select, step("t3", "files.read", path=ref("t2", "/first/name")))


def test_a_value_a_declared_field_can_never_hold_is_refused():
    """Live d_newest_pdf_hash: `kind eq "pdf"` (kind is file or dir) selected nothing."""
    pdf = {"field": "kind", "op": "eq", "value": "pdf"}
    with pytest.raises(ValueError, match=r"'kind' is always one of file, dir, never 'pdf'.*matches_glob"):
        plan(LIST, step("t2", "data.select", items=ref("t1", "/items"), where=[pdf]))
    ok = [{"field": "kind", "op": "eq", "value": "File"}, {"field": "name", "op": "matches_glob", "value": "*.pdf"}]
    assert plan(LIST, step("t2", "data.select", items=ref("t1", "/items"), where=ok))


def test_a_field_another_tool_of_the_family_has_is_pointed_at():
    from pai.planning.data_ops import select_problem

    stats = {"type": "object", "properties": {"name": _S, "memory_percent": {"type": "number"}}}
    tools = {
        "docker.ps": {"output": DOCKER_PS_OUT},
        "docker.stats": {"output": {"type": "object", "properties": {"containers": {"type": "array", "items": stats}}}},
        "docker.logs": {},
        "process.list": {"output": {"type": "object", "properties": {"items": {"type": "array", "items": stats}}}},
    }
    params = {"items": {"$ref": {"task": "a", "path": "/containers"}}, "sort_by": "memory_percent"}
    why = select_problem(params, lambda step: "docker.ps", lambda step: DOCKER_PS_OUT, tools) or ""
    assert "docker.stats" in why and "process.list" not in why
    assert "instead" not in (select_problem(params, lambda step: "docker.ps", lambda step: DOCKER_PS_OUT) or "")
