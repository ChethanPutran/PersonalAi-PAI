"""Task references, Phase 2: file handles (planning/artifacts.py, DAGScheduler, TaskManager device check)."""

import asyncio
import uuid

import pytest

from pai.orchestration.execution_context import ExecutionContext
from pai.planning.artifacts import FILE_REFS_KEY, file_from_output, is_file_param
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.tasks.models import TaskResult
from pai_trace.sensitive import mask_parameters

PHOTO = "/data/user/0/app/cache/IMG_1.jpg"


def ref(task, path=""):
    return {"$ref": {"task": task, **({"path": path} if path else {})}}


class Bus:
    async def publish(self, *a, **k):
        pass


class TM:
    def __init__(self, outputs, device="phone"):
        self.outputs, self.device, self.ran = outputs, device, {}

    def is_initialized(self):
        return True

    async def run(self, spec, context, wait=True):
        self.ran[spec.id] = spec
        return TaskResult(
            task_id=str(uuid.uuid4()), success=True, output=self.outputs.get(spec.id), device_id=self.device
        )


def go(specs, tm):
    dag = DAGScheduler(event_bus=Bus(), task_manager=tm)
    dag.task_references = True
    return asyncio.run(asyncio.wait_for(dag.execute(specs, ExecutionContext(user_id="u", session_id="s")), timeout=5))


def snap():
    return TaskSpec(id="a", capability="camera.capture", parameters={})


def test_handle_comes_from_a_producer_with_a_device_and_an_absolute_path():
    h = file_from_output("camera.capture", {"ok": True, "path": PHOTO}, "phone", "a")
    assert (h.name, h.media_type, h.device_id) == ("IMG_1.jpg", "image/jpeg", "phone")
    assert file_from_output("web.search", {"path": PHOTO}, "phone", "a") is None
    assert file_from_output("camera.capture", {"path": "relative.jpg"}, "phone", "a") is None
    assert file_from_output("camera.capture", {"path": PHOTO}, None, "a") is None
    assert is_file_param("files.read", "path") and not is_file_param("files.write", "path")


@pytest.mark.parametrize("pointer", ["", "/path"])
def test_a_file_reference_becomes_the_path_pinned_to_the_producing_device(pointer):
    tm = TM({"a": {"ok": True, "path": PHOTO}})
    out = go([snap(), TaskSpec(id="b", capability="files.stat", parameters={"path": ref("a", pointer)})], tm)
    assert out.status == "completed"
    b = tm.ran["b"]
    assert b.parameters == {"path": PHOTO} and b.preferred_device == "phone"
    assert b.metadata[FILE_REFS_KEY] == {"path": "phone"}
    assert mask_parameters("files.stat", b.parameters)  # still masked for traces via hide_referenced


def test_a_file_is_refused_by_parameters_that_do_not_take_files():
    tm = TM({"a": {"ok": True, "path": PHOTO}})
    out = go([snap(), TaskSpec(id="b", capability="notes.add", parameters={"content": ref("a")})], tm)
    assert "b" not in tm.ran and "b" in {s.task_id for s in out.results if getattr(s, "error", None)} | set(out.failed)


def test_text_can_never_fill_a_path_parameter():
    a = TaskSpec(id="a", capability="web.search", parameters={"query": "q"})
    b = TaskSpec(id="b", capability="files.stat", parameters={"path": ref("a", "/text")})
    tm = TM({"a": {"text": "/etc/passwd"}})
    out = go([a, b], tm)
    assert "b" not in tm.ran and "b" in set(out.failed)


def test_a_consumer_pinned_to_another_device_is_refused():
    tm = TM({"a": {"ok": True, "path": PHOTO}})
    b = TaskSpec(id="b", capability="files.stat", parameters={"path": ref("a")}, preferred_device="laptop")
    out = go([snap(), b], tm)
    assert "b" not in tm.ran and "b" in set(out.failed)


# ---------------------------------------------------------------- Phase 2 part 2: manifest keyword, plan-time checks

from pai.planning import artifacts
from pai.planning.artifacts import file_reference_problem
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.models import Plan
from pai.planning.plan_verifier import PlanVerifier


@pytest.fixture(autouse=True)
def _clean_registry():
    artifacts.reset()
    yield
    artifacts.reset()


def test_a_manifest_can_declare_a_file_parameter():
    from pai.plugins.manifest_models import CapabilityParameter

    p = CapabilityParameter.model_validate({"type": "string", "x-pai-kind": "file"})
    assert p.pai_kind == "file"

    class Cap:  # what load_manifest reads
        id = "photos.upload"

        class parameters:
            properties = {"image": p, "caption": CapabilityParameter(type="string")}

    class M:
        capabilities = [Cap]

    assert artifacts.load_manifest(M) == 1
    assert is_file_param("photos.upload", "image") and not is_file_param("photos.upload", "caption")
    assert file_reference_problem("camera.capture", "photos.upload", "image", "") is None


def test_file_reference_problems_use_only_capability_ids():
    assert file_reference_problem("camera.capture", "files.stat", "path", "") is None
    assert file_reference_problem("camera.capture", "files.stat", "path", "/path") is None
    assert "does not take a file" in file_reference_problem("camera.capture", "notes.add", "content", "")
    assert "takes a file" in file_reference_problem("web.search", "files.stat", "path", "/text")


def test_opening_a_server_made_file_says_how_to_make_it_on_the_device():
    assert "files.write" in file_reference_problem("artifact.create", "app.open", "url", "")
    assert "files.write" not in file_reference_problem("artifact.create", "notes.add", "content", "")
    assert file_reference_problem("web.search", "files.write", "content", "/text") is None
    assert file_reference_problem("camera.capture", "notes.add", "content", "/width") is None


AVAIL = {
    "camera.capture": {"parameters": {"type": "object", "properties": {}}},
    "web.search": {"parameters": {"type": "object", "properties": {"query": {"type": "string"}}}},
    "files.stat": {"parameters": {"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}}}},
}


def test_the_planner_accepts_a_photo_for_a_file_parameter_and_rejects_text():
    ok = GoalDecomposer._normalize_tasks(
        [
            {"id": "t1", "capability": "camera.capture", "parameters": {}},
            {"id": "t2", "capability": "files.stat", "parameters": {"path": ref("t1")}},
        ],
        AVAIL,
        allow_references=True,
    )
    assert ok[1].depends_on == ["t1"]
    with pytest.raises(ValueError, match="takes a file"):
        GoalDecomposer._normalize_tasks(
            [
                {"id": "t1", "capability": "web.search", "parameters": {"query": "q"}},
                {"id": "t2", "capability": "files.stat", "parameters": {"path": ref("t1", "/text")}},
            ],
            AVAIL,
            allow_references=True,
        )


def test_the_verifier_applies_the_same_rule():
    v = PlanVerifier(None)
    v.task_references = True
    a = TaskSpec(id="a", capability="web.search", parameters={"query": "q"})
    b = TaskSpec(id="b", capability="files.stat", parameters={"path": ref("a", "/text")}, depends_on=["a"])
    assert any("takes a file" in i for i in v._validate_references(Plan(goal="g", tasks=[a, b])))


LISTING = {"ok": True, "path": "/data/pai", "entries": ["a.log", "b.log", "c.log"]}


def test_a_listing_entry_becomes_a_path_on_the_device_that_listed():
    tm = TM({"a": LISTING}, device="srv")
    specs = [TaskSpec(id="a", capability="files.list", parameters={"path": "/data/pai"})]
    specs += [
        TaskSpec(
            id=f"g{i}",
            capability="files.grep",
            depends_on=["a"],
            parameters={"path": ref("a", f"/entries/{i}"), "pattern": "error"},
        )
        for i in range(3)
    ]
    out = go(specs, tm)
    assert out.status == "completed"
    assert [tm.ran[f"g{i}"].parameters["path"] for i in range(3)] == [
        "/data/pai/a.log",
        "/data/pai/b.log",
        "/data/pai/c.log",
    ]
    assert all(tm.ran[f"g{i}"].preferred_device == "srv" for i in range(3))


@pytest.mark.parametrize("pointer", ["", "/entries", "/path", "/entries/7"])
def test_the_listing_itself_or_a_missing_entry_is_not_a_file(pointer):
    tm = TM({"a": LISTING}, device="srv")
    out = go(
        [
            TaskSpec(id="a", capability="files.list", parameters={"path": "/data/pai"}),
            TaskSpec(
                id="g",
                capability="files.grep",
                depends_on=["a"],
                parameters={"path": ref("a", pointer), "pattern": "x"},
            ),
        ],
        tm,
    )
    assert out.status != "completed" and "g" not in tm.ran


def test_a_listing_entry_is_plain_text_for_a_text_parameter_and_refused_for_a_path_parameter():
    tm = TM({"a": LISTING}, device="srv")
    out = go(
        [
            TaskSpec(id="a", capability="files.list", parameters={"path": "/data/pai"}),
            TaskSpec(
                id="s", capability="text.summarize", depends_on=["a"], parameters={"text": ref("a", "/entries/0")}
            ),
        ],
        tm,
    )
    assert out.status == "completed" and tm.ran["s"].parameters == {"text": "a.log"}
    out = go(
        [
            TaskSpec(id="a", capability="files.list", parameters={"path": "/data/pai"}),
            TaskSpec(
                id="w",
                capability="files.write",
                depends_on=["a"],
                parameters={"path": ref("a", "/entries/0"), "content": "x"},
            ),
        ],
        TM({"a": LISTING}, device="srv"),
    )
    assert out.status != "completed"


ART = "art_0123456789abcdef"


def _created():
    return TaskSpec(id="m", capability="artifact.create", parameters={"name": "r.txt", "content": "x"})


@pytest.mark.parametrize("pointer", ["", "/file"])
def test_a_files_create_file_goes_straight_to_transfer_send_and_always_asks(pointer):
    tm = TM({"m": {"file": ART, "name": "r.txt"}}, device="self")
    send = TaskSpec(id="s", capability="transfer.send", parameters={"path": ref("m", pointer), "to_device": "phone"})
    out = go([_created(), send], tm)
    assert out.status == "completed"
    s = tm.ran["s"]
    assert s.parameters == {"path": ART, "from_device": "server", "to_device": "phone"}
    assert s.metadata.get("tainted_inputs") == ["path"]  # once-only approval, no remembered grant
    assert FILE_REFS_KEY not in (s.metadata or {})


def test_transfer_send_takes_no_other_reference():
    from pai.planning.artifacts import file_reference_problem
    from pai.planning.references import ref_denied

    assert ref_denied("transfer.send", "path", producer="artifact.create", pointer="/file") is None
    assert ref_denied("transfer.send", "path", producer="camera.capture", pointer="") is not None
    assert ref_denied("transfer.send", "to_device", producer="artifact.create", pointer="/file") is not None
    assert ref_denied("transfer.send", "path", producer="artifact.create", pointer="/name") is not None
    assert file_reference_problem("artifact.create", "transfer.send", "path", "/file") is None
    assert file_reference_problem("camera.capture", "transfer.send", "path", "") is not None
    assert file_reference_problem("web.search", "transfer.send", "path", "/x") is not None


# Trace 194f5523: pai-device wraps every plugin result as {"ok": true, "data": {...}}. The handle code read the top level,
# found no `path`/`entries`, made no handle, and files.grep's `path` ref failed with reference_not_allowed.
SERVER_LIST = {
    "ok": True,
    "data": {
        "ok": True,
        "path": "/data/pai",
        "count": 3,
        "truncated": True,
        "entries": ["/data/pai/app/server.log", "/data/pai/app/worker.log", "/data/pai/db/postgres.log"],
    },
}


def test_handles_are_found_inside_the_device_envelope():
    h = file_from_output("files.list", SERVER_LIST, "srv", "task_1")
    assert h is not None and h.path == "/data/pai" and h.device_id == "srv"
    from pai.planning.artifacts import listing_entry_handle

    assert listing_entry_handle(h, SERVER_LIST, "/entries/2").path == "/data/pai/db/postgres.log"
    assert file_from_output("camera.capture", {"ok": True, "data": {"path": PHOTO}}, "pc", "a").path == PHOTO


def test_files_grep_takes_each_entry_of_an_enveloped_files_list():
    tm = TM({"task_1": SERVER_LIST}, device="srv")
    specs = [TaskSpec(id="task_1", capability="files.list", parameters={"path": "/data/pai"})] + [
        TaskSpec(
            id=f"task_{i + 2}",
            capability="files.grep",
            depends_on=["task_1"],
            preferred_device="srv",
            parameters={"pattern": "error", "path": ref("task_1", f"/entries/{i}")},
        )
        for i in range(3)
    ]
    out = go(specs, tm)
    assert out.status == "completed", out
    assert [tm.ran[f"task_{i}"].parameters["path"] for i in (2, 3, 4)] == [
        "/data/pai/app/server.log",
        "/data/pai/app/worker.log",
        "/data/pai/db/postgres.log",
    ]


@pytest.mark.parametrize("pointer", ["/entries", "/details", "/entries/*/x"])
def test_a_whole_listing_for_read_many_gets_a_hint_that_names_what_works(pointer):
    """Trace 6faad075: files.read_many with paths = /entries was refused with a generic 'not text' message."""
    msg = file_reference_problem("files.list", "files.read_many", "paths", pointer)
    assert msg and "files.grep" in msg and "/entries/0" in msg and "max_files" in msg
    assert (
        "names a file, so it takes a file from an earlier task" not in msg
    )  # not the ask-the-user path of the planner


def test_one_entry_of_a_listing_is_still_accepted_for_a_file_parameter():
    assert file_reference_problem("files.list", "files.read", "path", "/entries/0") is None


# ---- `/entries/*`: every entry of a listing, for a parameter that takes a LIST of files (files.read_many paths)


def test_all_entries_is_accepted_only_for_a_list_file_parameter():
    assert file_reference_problem("files.list", "files.read_many", "paths", "/entries/*") is None
    for consumer, param in (("files.read", "path"), ("files.grep", "path"), ("files.write", "path")):
        assert file_reference_problem("files.list", consumer, param, "/entries/*")  # a one-file parameter: refused
    assert file_reference_problem("document.search", "files.read_many", "paths", "/entries/*")  # not a files.list


def test_files_read_many_takes_every_entry_of_a_listing_on_the_listing_device():
    tm = TM({"task_1": SERVER_LIST}, device="srv")
    specs = [
        TaskSpec(id="task_1", capability="files.list", parameters={"path": "/data/pai"}),
        TaskSpec(
            id="task_2",
            capability="files.read_many",
            depends_on=["task_1"],
            preferred_device="srv",
            parameters={"paths": ref("task_1", "/entries/*")},
        ),
    ]
    out = go(specs, tm)
    assert out.status == "completed", out
    ran = tm.ran["task_2"]
    assert ran.parameters["paths"] == [
        "/data/pai/app/server.log",
        "/data/pai/app/worker.log",
        "/data/pai/db/postgres.log",
    ]
    assert ran.preferred_device == "srv" and ran.metadata["file_list_refs"] == {"paths": "srv"}


def test_an_empty_or_unusable_listing_is_refused_not_passed_as_an_empty_or_partial_list():
    for entries in ([], ["a.log", "../../etc/passwd"], ["a.log", ""]):
        listing = {"ok": True, "data": {"path": "/data/pai", "entries": entries}}
        tm = TM({"task_1": listing}, device="srv")
        specs = [
            TaskSpec(id="task_1", capability="files.list", parameters={"path": "/data/pai"}),
            TaskSpec(
                id="task_2",
                capability="files.read_many",
                depends_on=["task_1"],
                preferred_device="srv",
                parameters={"paths": ref("task_1", "/entries/*")},
            ),
        ]
        out = go(specs, tm)
        assert "task_2" not in tm.ran, entries
        assert out.status != "completed"


def test_a_task_pinned_to_another_device_than_the_listing_is_refused():
    tm = TM({"task_1": SERVER_LIST}, device="srv")
    specs = [
        TaskSpec(id="task_1", capability="files.list", parameters={"path": "/data/pai"}),
        TaskSpec(
            id="task_2",
            capability="files.read_many",
            depends_on=["task_1"],
            preferred_device="laptop",
            parameters={"paths": ref("task_1", "/entries/*")},
        ),
    ]
    out = go(specs, tm)
    assert "task_2" not in tm.ran and out.status != "completed"


def test_the_stager_never_copies_a_listing_to_another_device():
    from pai.transfer.staging import FileStager, StagingError

    spec = TaskSpec(
        id="t",
        capability="files.read_many",
        parameters={"paths": ["/data/pai/a.log"]},
        metadata={"file_list_refs": {"paths": "srv"}},
    )
    with pytest.raises(StagingError, match="listing on another device"):
        asyncio.run(FileStager(service=None, run_task=None).stage(spec, "laptop", None))
    assert asyncio.run(FileStager(service=None, run_task=None).stage(spec, "srv", None)).parameters["paths"] == [
        "/data/pai/a.log"
    ]


def test_a_field_of_a_listing_entry_is_told_to_use_the_entry_itself_ISS_0315():
    """`/entries/0/name`: an entry IS the name. The message says what to write and is fixable (no 'ask the user')."""
    from pai.planning.artifacts import LISTING_AS_FILES, file_reference_problem

    why = file_reference_problem("files.list", "files.read", "path", "/entries/0/name") or ""
    assert '"/entries/0"' in why and "no fields" in why and "file name" in why
    assert LISTING_AS_FILES not in why  # that wording makes the planner give up and ask
    assert file_reference_problem("files.list", "files.read", "path", "/entries/2") is None
    assert LISTING_AS_FILES in (file_reference_problem("files.list", "files.read", "path", "/entries") or "")


def test_a_reference_into_transfer_send_says_how_to_send_a_capture_ISS_0315():
    from pai.planning.artifacts import file_reference_problem

    why = file_reference_problem("screen.capture", "transfer.send", "path", "") or ""
    assert "output path parameter" in why and "same path" in why
    assert file_reference_problem("artifact.create", "transfer.send", "path", "") is None
