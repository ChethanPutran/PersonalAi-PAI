"""What a trace keeps of a script for the admin panel (PAI-OBS-014, section 4.1)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest

from pai.observability.views import MAX_PASSED_CHARS, passed_values_view
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.catalogue import ScriptCatalogue
from pai.planning.script.check import parse_script
from pai.planning.script.models import ScriptLimits
from pai.planning.script.program import Program
from pai.planning.script.trace_view import script_view
from pai_trace import Tracer, TraceStore, get_tracer, sensitive, set_tracer
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import fleet_inputs
from tests.planning.script.test_script_compile import compiled
from tests.planning.script.world import LOGS, World, run

PRIVATE = "a private line"


@pytest.fixture
async def inputs(tmp_path: Path) -> PlanningInputs:
    """What the planner knows in the simulated fleet."""
    return await fleet_inputs(tmp_path)


@pytest.fixture(params=["hidden", "declared", "full"])
def kept(request: pytest.FixtureRequest) -> Iterator[str]:
    """Each setting of ``tracing.tool_results``."""
    before = sensitive.result_capture_mode()
    sensitive.configure_result_capture(request.param)
    yield request.param
    sensitive.configure_result_capture(before)


@pytest.fixture
async def store() -> AsyncIterator[TraceStore]:
    """A trace store of this test alone."""
    before, store = get_tracer(), TraceStore(persist_dir=None)
    set_tracer(Tracer(store=store))
    yield store
    set_tracer(before)


async def traced(store: TraceStore, script: str, inputs: PlanningInputs, world: World | None = None) -> dict[str, Any]:
    """Run a script in a trace: name of a span -> what it holds when it ended (the script: when it started)."""
    with get_tracer().start_trace("request", trace_id="t1"):
        await run(compiled(script, inputs), world)
    spans: dict[str, Any] = {}
    for event in store.get_trace("t1"):
        if event.kind == "span.start" and event.name == "dag.execute":
            spans["script"] = event.attributes["script"]
        if event.kind == "span.end":
            spans[event.name] = event.attributes
    return spans


PLACES = f'''names = [f.name for f in server.ls("{LOGS}")]
phone.notify("é ü", "\u65e5\u672c"); phone.notify(
    "Files",
    ", ".join(names),
)
with server.open("{LOGS}/sum.txt", "w") as out:
    out.write("x")
def tell(text):
    phone.notify("Told", text)
tell("a")
tell("b")'''


async def test_each_call_is_found_in_the_text(inputs: PlanningInputs) -> None:
    program = parse_script(PLACES, ScriptCatalogue(inputs, fleet.LAPTOP), ScriptLimits())
    assert isinstance(program, Program)
    view = script_view(program)
    assert "\n".join(view.lines) == PLACES
    for call in view.calls:
        assert view.lines[call.line - 1][call.column : call.end_column] == call.name == call.tool
    places = [(call.id, call.name, call.line, call.last_line) for call in view.calls]
    assert places == [
        ("c1", "server.ls", 1, 1),
        ("c2", "phone.notify", 2, 2),
        ("c3", "phone.notify", 2, 5),
        ("c4", "server.open", 6, 6),
        ("c5", "phone.notify", 9, 9),  # one place in the text, called twice
        ("c6", "phone.notify", 9, 9),
    ]


async def test_the_script_is_there_when_the_run_starts(inputs: PlanningInputs, store: TraceStore) -> None:
    """A viewer shows it while the steps run, and the ids of the calls are those of the steps."""
    script = f'for f in server.ls("{LOGS}"):\n    print(server.cat(f.path))'
    spans = await traced(store, script, inputs)
    assert spans["script"]["lines"] == script.split("\n")
    assert {call["id"] for call in spans["script"]["calls"]} == {task["id"] for task in spans["dag.execute"]["tasks"]}


async def test_values_from_results_are_kept_only_with_full(
    kept: str, inputs: PlanningInputs, store: TraceStore
) -> None:
    world = World()
    world.files[fleet.SERVER][f"{LOGS}/app.log"] = PRIVATE
    script = f'phone.notify("Log", server.cat("{LOGS}/app.log"))\nfor f in server.ls("{LOGS}", pattern="*.log"):\n    print(server.cat(f.path))'
    spans = await traced(store, script, inputs, world)
    one, loop = spans["script.prepare:c2"], spans["script.prepare:c4"]
    assert [(r["param"], r["from_steps"]) for r in one["inputs"]] == [("message", ["c1"])]
    assert [r["inputs"][0]["param"] for r in loop["rounds"]] == ["path", "path"]
    if kept == "full":
        assert one["values"] == {"message": PRIVATE}
        assert [r["values"]["path"] for r in loop["rounds"]] == [f"{LOGS}/app.log", f"{LOGS}/web.log"]
    else:
        assert "values" not in one and not any("values" in r for r in loop["rounds"])
        assert PRIVATE not in str(one) + str(loop)


async def test_why_a_call_is_not_made(inputs: PlanningInputs, store: TraceStore) -> None:
    script = f'text = server.cat("{LOGS}/none.log")\nphone.notify("Log", text)\nif len(laptop.ls("/home/amy")) > 9:\n    phone.notify("Many", "files")'
    spans = await traced(store, script, inputs)
    assert spans["script.prepare:c2"]["outcome"] == "Blocked" and spans["script.prepare:c2"]["needs"] == "c1"
    assert spans["script.prepare:c4"]["outcome"] == "NotNeeded"
    assert "c2" in spans["dag.execute"]["skipped_reasons"] and spans["dag.execute"]["not_needed"] == ["c4"]


def test_what_is_kept_of_a_value_is_short_and_without_secrets() -> None:
    before = sensitive.result_capture_mode()
    sensitive.configure_result_capture("full")
    try:
        kept = passed_values_view("any.tool", {"text": "x" * 5000, "headers": {"password": "abc"}})
        assert kept is not None and len(kept["text"]) < MAX_PASSED_CHARS + 50
        assert kept["headers"]["password"] == "***"
    finally:
        sensitive.configure_result_capture(before)
