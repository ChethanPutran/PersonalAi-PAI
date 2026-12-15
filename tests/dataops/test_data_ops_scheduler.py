"""data.select / text.format at run time (DAGScheduler): a selected listing entry as a file on the listing device,
refusals, and taint as a pass-through."""

import asyncio
import uuid

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401  (registers the built-in families' metadata)
from pai.dataops.format import format_text, format_values
from pai.dataops.select import select_items
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.artifacts import FILE_LIST_REFS_KEY, FILE_REFS_KEY
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.planning.taint import TAINTED_INPUTS_KEY, output_tainted, output_untrusted
from pai.tasks.models import TaskResult


def ref(task, path=""):
    return {"$ref": {"task": task, **({"path": path} if path else {})}}


class Bus:
    async def publish(self, *a, **k):
        pass


class TM:
    """Canned outputs for device steps; the two pure builtins really run (on the resolved parameters)."""

    def __init__(self, outputs, device="srv"):
        self.outputs, self.device, self.ran = outputs, device, {}

    def is_initialized(self):
        return True

    async def run(self, spec, context, wait=True):
        self.ran[spec.id] = spec
        p = spec.parameters
        if spec.capability == "data.select":
            out = select_items(p["items"], where=p.get("where"), sort_by=p.get("sort_by"), order=p.get("order"), first=p.get("first")).model_dump()  # fmt: skip
            device = None
        elif spec.capability == "text.format":
            out, device = format_text(p["template"], format_values(p)).model_dump(), None
        else:
            out, device = self.outputs.get(spec.id), self.device
        return TaskResult(task_id=str(uuid.uuid4()), success=True, output=out, device_id=device)


def go(specs, tm):
    dag = DAGScheduler(event_bus=Bus(), task_manager=tm)
    dag.task_references = True
    dag.taint_tracking = True
    return asyncio.run(asyncio.wait_for(dag.execute(specs, ExecutionContext(user_id="u", session_id="s")), timeout=5))


LISTING = {
    "ok": True,
    "data": {
        "path": "/home/amy/Downloads",
        "entries": ["a.pdf", "b.pdf", "c.txt"],
        "items": [
            {"name": "a.pdf", "kind": "file", "size": 10, "modified": "2026-12-01T00:00:00Z"},
            {"name": "b.pdf", "kind": "file", "size": 20, "modified": "2026-12-14T00:00:00Z"},
            {"name": "c.txt", "kind": "file", "size": 30, "modified": "2026-12-15T00:00:00Z"},
        ],
    },
}
NEWEST_PDF = {
    "items": ref("l", "/items"),
    "where": [{"field": "name", "op": "matches_glob", "value": "*.pdf"}],
    "sort_by": "modified",
    "order": "desc",
    "first": 1,
}


def steps(consumer_cap, param, pointer, select=None, listing_cap="files.list"):
    return [
        TaskSpec(id="l", capability=listing_cap, parameters={"path": "/home/amy/Downloads"}),
        TaskSpec(id="s", capability="data.select", depends_on=["l"], parameters=select or NEWEST_PDF),
        TaskSpec(id="c", capability=consumer_cap, depends_on=["s"], parameters={param: ref("s", pointer)}),
    ]


def test_the_newest_pdf_is_hashed_on_the_device_that_listed_it():
    tm = TM({"l": LISTING})
    out = go(steps("files.hash", "path", "/first/name"), tm)
    assert out.status == "completed"
    c = tm.ran["c"]
    assert c.parameters["path"] == "/home/amy/Downloads/b.pdf" and c.preferred_device == "srv"
    assert c.metadata[FILE_REFS_KEY] == {"path": "srv"}
    assert c.metadata[TAINTED_INPUTS_KEY] == ["path"]  # a listing is untrusted, and so is what is selected from it


def test_a_selection_of_plain_entries_works_the_same_way():
    tm = TM({"l": LISTING})
    sel = {"items": ref("l", "/entries"), "where": [{"op": "endswith", "value": ".txt"}]}
    out = go(steps("files.read", "path", "/first", select=sel), tm)
    assert out.status == "completed" and tm.ran["c"].parameters["path"] == "/home/amy/Downloads/c.txt"


def test_every_selected_entry_for_a_list_of_files():
    tm = TM({"l": LISTING})
    sel = {**NEWEST_PDF, "first": 2}
    out = go(steps("files.read_many", "paths", "/items/*/name", select=sel), tm)
    assert out.status == "completed"
    assert tm.ran["c"].parameters["paths"] == ["/home/amy/Downloads/b.pdf", "/home/amy/Downloads/a.pdf"]
    assert tm.ran["c"].metadata[FILE_LIST_REFS_KEY] == {"paths": "srv"}


def test_a_name_the_listing_never_returned_is_not_a_file():
    """Defence in depth: even if a selection held a name its listing did not return, it is no file handle."""
    tm = TM({"l": LISTING})
    dag = DAGScheduler(event_bus=Bus(), task_manager=tm)
    dag.task_references = True
    from pai.planning.artifacts import file_from_output

    handles = {"l": file_from_output("files.list", LISTING, "srv", "l")}
    spec = TaskSpec(id="c", capability="files.read", depends_on=["s"], parameters={"path": ref("s", "/first/name")})
    forged = {"first": {"name": "../../etc/passwd"}, "items": []}
    with pytest.raises(ValueError, match="reference_unresolved"):
        dag._resolve_task_references(spec, {"l": LISTING, "s": forged}, handles, {"s": "l"})
    forged = {"first": {"name": "/etc/shadow"}, "items": []}
    with pytest.raises(ValueError, match="reference_unresolved"):
        dag._resolve_task_references(spec, {"l": LISTING, "s": forged}, handles, {"s": "l"})


def test_an_empty_selection_fails_the_step_that_needs_it():
    tm = TM({"l": LISTING})
    sel = {**NEWEST_PDF, "where": [{"field": "name", "op": "endswith", "value": ".docx"}]}
    out = go(steps("files.hash", "path", "/first/name", select=sel), tm)
    assert out.status != "completed" and "c" not in tm.ran


def test_a_selected_name_is_text_for_a_text_parameter_and_refused_for_a_path_one():
    tm = TM({"l": LISTING})
    out = go(steps("text.summarize", "text", "/first/name"), tm)
    assert out.status == "completed" and tm.ran["c"].parameters == {"text": "b.pdf"}
    tm = TM({"l": LISTING})
    out = go(steps("files.write", "path", "/first/name"), tm)
    assert out.status != "completed" and "c" not in tm.ran


def test_a_selection_of_something_that_is_not_a_listing_names_no_file():
    tm = TM({"l": LISTING})
    out = go(steps("files.read", "path", "/first/name", listing_cap="notes.list"), tm)
    assert out.status != "completed" and "c" not in tm.ran


# ---------------------------------------------------------------- taint


def test_taint_is_a_pass_through():
    assert output_untrusted("data.select") and output_untrusted("text.format")  # alone (a stage digest): untrusted
    assert not output_tainted("data.select", reads_tainted=False)
    assert output_tainted("data.select", reads_tainted=True)
    assert output_tainted("files.list", reads_tainted=False)


def test_a_selection_of_trusted_data_stays_trusted_and_of_outsider_data_does_not():
    trusted = {"tasks": [{"id": "1", "status": "failed"}, {"id": "2", "status": "done"}]}
    tm = TM({"l": trusted})
    specs = [
        TaskSpec(id="l", capability="task.list", parameters={}),
        TaskSpec(
            id="s",
            capability="data.select",
            depends_on=["l"],
            parameters={"items": ref("l", "/tasks"), "where": [{"field": "status", "op": "eq", "value": "failed"}]},
        ),
        TaskSpec(
            id="c",
            capability="notes.create",
            depends_on=["s"],
            parameters={"title": "t", "body": ref("s", "/first/id")},
        ),
    ]
    assert go(specs, tm).status == "completed"
    assert TAINTED_INPUTS_KEY not in (tm.ran["c"].metadata or {})


def test_text_format_is_tainted_when_any_value_is():
    tm = TM({"w": {"text": "page"}, "t": {"iso": "2026-12-15"}})
    specs = [
        TaskSpec(id="t", capability="time.now", parameters={}),
        TaskSpec(id="w", capability="web.search", parameters={"query": "q"}),
        TaskSpec(
            id="f",
            capability="text.format",
            depends_on=["t"],
            parameters={"template": "{when}", "when": ref("t", "/iso")},
        ),
        TaskSpec(
            id="g",
            capability="text.format",
            depends_on=["t", "w"],
            parameters={"template": "{when}: {page}", "when": ref("t", "/iso"), "page": ref("w", "/text")},
        ),
        TaskSpec(
            id="n1", capability="notes.create", depends_on=["f"], parameters={"title": "a", "body": ref("f", "/text")}
        ),
        TaskSpec(
            id="n2", capability="notes.create", depends_on=["g"], parameters={"title": "b", "body": ref("g", "/text")}
        ),
    ]
    assert go(specs, tm).status == "completed"
    assert tm.ran["g"].metadata[TAINTED_INPUTS_KEY] == ["page"]
    assert TAINTED_INPUTS_KEY not in (tm.ran["n1"].metadata or {})
    assert tm.ran["n2"].metadata[TAINTED_INPUTS_KEY] == ["body"]
    assert tm.ran["n2"].parameters["body"] == "2026-12-15: page"
