"""A failed span records WHERE in PAI's source the error was raised, and the admin AI can follow it (trace 194f5523)."""

import asyncio
import contextlib
import re
import uuid
from pathlib import Path

from pai.admin_ai import build_tools
from pai.admin_ai.source import SourceReader
from pai.observability.views import error_view
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.tasks.models import TaskResult
from pai_trace.code_refs import code_refs, origin_text
from pai_trace.store import TraceStore
from pai_trace.tracer import Tracer, get_tracer, set_tracer

REPO = Path(__file__).resolve().parents[2]


class _Bus:
    async def publish(self, *a, **k):
        pass


class _TM:
    def is_initialized(self):
        return True

    async def run(self, spec, context, wait=True):
        return TaskResult(task_id=str(uuid.uuid4()), success=True, output={"text": "some text"}, device_id="d")


def _failing_trace():
    """A real DAG whose second step takes TEXT as a file path: RefError reference_not_allowed, as in the trace."""
    before = get_tracer()
    store = TraceStore(persist_dir=None)
    set_tracer(Tracer(store))
    try:
        specs = [
            TaskSpec(id="a", capability="web.search", parameters={"query": "x"}),
            TaskSpec(
                id="b",
                capability="files.grep",
                depends_on=["a"],
                parameters={"pattern": "e", "path": {"$ref": {"task": "a", "path": "/text"}}},
            ),
        ]
        dag = DAGScheduler(event_bus=_Bus(), task_manager=_TM())
        dag.task_references = True
        with get_tracer().start_trace("run", trace_id="tr"):
            asyncio.run(dag.execute(specs, ExecutionContext(user_id="u", session_id="s")))
    finally:
        set_tracer(before)
    return store


def test_the_failed_step_records_the_file_line_and_function_where_the_rule_was_raised():
    store = _failing_trace()
    span = next(e for e in store.get_trace("tr") if e.name == "dag.task:files.grep" and e.kind == "span.end")
    detail = span.attributes["error_detail"]
    assert detail["type"] == "RefError"
    first = detail["code_refs"][0]
    assert first["file"] == "src/pai/planning/dag_scheduler.py" and first["function"] == "_resolve_task_references"
    assert detail["origin"] == f"src/pai/planning/dag_scheduler.py:{first['line']} in _resolve_task_references"
    assert span.attributes.get("code_refs") is None  # not stored twice
    # only locations: no absolute path, no source text, no values
    blob = str(detail["code_refs"])
    assert str(REPO) not in blob and "reference_not_allowed" not in blob and "some text" not in blob


def test_read_source_opens_exactly_the_recorded_place():
    ref = next(
        e for e in _failing_trace().get_trace("tr") if e.name == "dag.task:files.grep" and e.kind == "span.end"
    ).attributes["error_detail"]["code_refs"][0]
    out = SourceReader(REPO).read({"path": ref["file"], "start": ref["line"] - 2, "end": ref["line"] + 2})
    assert "reference_not_allowed" in out["code"]
    assert re.search(rf"^{ref['line']}: .*raise RefError", out["code"], re.M)


def test_the_admin_ai_trace_errors_tool_hands_the_location_over():
    tools = build_tools(store=_failing_trace(), source=SourceReader(REPO))
    res = asyncio.run(tools["trace_errors"].run({"trace_id": "tr"}))
    row = next(r for r in res["errors"] if r["span"] == "dag.task:files.grep")
    assert row["origin"].startswith("src/pai/planning/dag_scheduler.py:") and row["origin"].endswith(
        "in _resolve_task_references"
    )
    assert row["code_refs"][0]["file"] == "src/pai/planning/dag_scheduler.py"
    assert "read_source" in tools["trace_errors"].description and "read_source" in tools["diagnose"].description
    diag = asyncio.run(tools["diagnose"].run({"trace_id": "tr"}))
    assert "summary" in diag  # still a normal diagnosis; code_refs added when the root cause has them


def test_any_failing_span_gets_error_origin_even_without_error_view():
    from pai.planning.references import resolve_pointer  # raises RefError from inside PAI

    before = get_tracer()
    store = TraceStore(persist_dir=None)
    set_tracer(Tracer(store))
    try:
        with contextlib.suppress(Exception):
            with get_tracer().start_trace("run", trace_id="t2"):
                with get_tracer().span("some.work"):
                    resolve_pointer({}, "/nope")
    finally:
        set_tracer(before)
    span = next(e for e in store.get_trace("t2") if e.name == "some.work" and e.kind == "span.end")
    assert span.error.startswith("RefError")
    assert span.attributes["error_origin"].startswith("src/pai/planning/references.py:")
    functions = [r["function"] for r in span.attributes["code_refs"]]
    assert (
        functions[0] == "_walk" and "resolve_pointer" in functions
    )  # innermost first: raised in _walk, called by resolve_pointer


def test_frames_outside_pai_and_exceptions_without_a_traceback_give_nothing():
    assert code_refs(None) == [] and code_refs(ValueError("never raised")) == [] and origin_text([]) is None
    try:
        raise KeyError("raised in a test file, which is not part of pai")
    except KeyError as exc:
        assert code_refs(exc) == [] and "origin" not in error_view(exc) and "code_refs" not in error_view(exc)


def test_the_admin_ai_reads_the_standalone_packages_and_finds_their_tests():
    """ISS-0402: the tracer, the causal engine, ... live in `packages/<name>/`; the source reader must open them, label
    their tests as tests, and name the package module (not a `packages.x.src.` path) when it looks for covering tests."""
    reader = SourceReader(REPO)
    out = reader.read({"path": "packages/pai-trace/src/pai_trace/redact.py", "start": 1, "end": 5})
    assert "redaction" in out["code"].lower()

    cover = reader.tests_for({"path": "packages/pai-trace/src/pai_trace/redact.py"})
    assert cover["module"] == "pai_trace.redact"
    assert cover["covered"] and any(t["path"].startswith("packages/pai-trace/tests/") for t in cover["tests"])

    refs = reader.references({"symbol": "configure_code_roots"})
    defined = [m["path"] for m in refs["matches"] if m["kind"] == "definition"]
    assert defined == ["packages/pai-trace/src/pai_trace/code_refs.py"]
    assert refs["counts"]["test"] >= 1  # the package's own tests (and tests/conftest) count as tests, not as "use"
    assert refs["counts"]["use"] >= 1
