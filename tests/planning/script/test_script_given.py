"""The results of earlier steps a script can use by name (PAI-ORCH-044, section 7): which get a name, and what the model
reads of the others. Whole runs are in ``tests/orchestration/test_skill_steps_as_scripts.py``.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
import pytest_asyncio

from pai.planning.models import Plan, ScriptCall, TaskSpec
from pai.planning.plan_verifier import PlanVerifier
from pai.planning.references import computed
from pai.planning.script.catalogue import ScriptCatalogue
from pai.planning.script.check import parse_script
from pai.planning.script.given import (
    MAX_GIVEN_CHARS,
    GivenResults,
    lines_of,
    made_again,
    named_results,
    shown,
    used_in,
    with_given,
)
from pai.planning.script.program import Program
from pai.planning.script.record import SCRIPT_KEY
from pai.prompts.registry import PromptRegistry, PromptRegistryConfig
from tests.planning.live import fleet
from tests.planning.script.fleet_kit import fleet_inputs

LISTING = {"path": "/data/x", "entries": ["a.txt"], "items": [{"name": "a.txt", "kind": "file", "size": 3}]}
CONTAINERS = {"containers": [{"name": "web", "state": "running", "status": "Up"}]}


def entry(stage: int, task: str, capability: str, output: Any, **more: Any) -> dict[str, Any]:  # Any: a result
    """A result as the plan result holds it."""
    device = fleet.SERVER if capability.startswith(("files.", "docker.")) else None
    return {"spec_id": task, "stage": stage, "capability": capability, "output": output, "device_id": device, **more}


def rounds(*texts: str) -> dict[str, Any]:
    """The output of a step in a loop."""
    results = [
        {"index": n, "ok": True, "item": {"path": f"/data/x/{n}.txt"}, "output": {"content": text, "truncated": False}}
        for n, text in enumerate(texts)
    ]
    return {"count": len(results), "ok": len(results), "failed": 0, "results": results}


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def catalogue(tmp_path_factory: pytest.TempPathFactory) -> ScriptCatalogue:
    return ScriptCatalogue(await fleet_inputs(tmp_path_factory.mktemp("fleet")), fleet.LAPTOP)


pytestmark = pytest.mark.asyncio(loop_scope="module")


def names(catalogue: ScriptCatalogue, *entries: dict[str, Any]) -> dict[str, str]:
    """Name -> tool of the results that got one."""
    return {one.name: one.tool for one in named_results(GivenResults(entries=entries), catalogue)}


async def test_names_follow_the_plans_and_not_who_was_ready_first(catalogue: ScriptCatalogue) -> None:
    found = names(
        catalogue,
        entry(2, "c10", "docker.ps", CONTAINERS),
        entry(2, "c9", "files.list", LISTING),
        entry(1, "h1_task_1", "files.list", LISTING),
    )
    assert found == {"step1": "server.ls", "step2_1": "server.ls", "step2_2": "server.docker.ps"}


@pytest.mark.parametrize(
    "result",
    [
        entry(1, "c1", "files.list", "some text"),
        entry(1, "c1", "files.list", {"containers": []}),
        entry(1, "c1", "files.list", LISTING, success=False),
        entry(1, "c1", "files.list", LISTING, status="skipped"),
        entry(1, "c1", "files.list", LISTING, device_id="a-device-that-went-offline"),
        entry(1, "c1", "old.tool", {"x": 1}),
        entry(1, "c1", "plan.said", "two files"),
        entry(1, "c1", "files.read", rounds("one", "two")),
        entry(1, "c1", "docker.inspect", rounds("one", "two")),
    ],
    ids=["text", "other_shape", "failed", "skipped", "device_gone", "tool_gone", "said", "loop", "loop_of_any_shape"],
)
async def test_a_result_that_does_not_fit_a_tool_has_no_name(
    catalogue: ScriptCatalogue, result: dict[str, Any]
) -> None:
    assert names(catalogue, result) == {}
    assert shown(GivenResults(entries=(result,)), []), "the model still reads about it"


async def test_every_call_of_a_loop_is_shown_with_what_it_was_made_for(catalogue: ScriptCatalogue) -> None:
    given = GivenResults(entries=(entry(1, "c1", "files.read", rounds("one", "two")),))
    first, second = shown(given, []).splitlines()
    assert first.startswith('- step 1 (files.read {"path": "/data/x/0.txt"}) returned: ') and "one" in first
    assert second.startswith('- step 1 (files.read {"path": "/data/x/1.txt"}) returned: ') and "two" in second


async def test_a_call_of_a_loop_that_failed_says_so(catalogue: ScriptCatalogue) -> None:
    output = rounds("one", "two")
    output["results"][1] |= {"ok": False, "output": None, "error": "file_not_found"}
    text = shown(GivenResults(entries=(entry(1, "c1", "files.read", output),)), [])
    assert '- step 1 (files.read {"path": "/data/x/1.txt"}) failed: file_not_found' in text


async def test_what_is_shown_is_bounded(catalogue: ScriptCatalogue) -> None:
    long = [entry(1, f"c{n}", "files.read", {"content": "x" * 50_000, "truncated": False}) for n in range(1, 6)]
    given = GivenResults(entries=(*long, entry(2, "c9", "files.read", rounds(*["y" * 100] * 80))), notes="z" * 50_000)
    text = shown(given, [])
    assert len(text) < 2.5 * MAX_GIVEN_CHARS
    assert "more results that are not shown" in text


async def test_the_line_above_names_only_what_is_used(catalogue: ScriptCatalogue) -> None:
    given = GivenResults(
        entries=(entry(1, "c1", "files.list", LISTING), entry(2, "c2", "docker.ps", CONTAINERS)),
    )
    named = named_results(given, catalogue)
    assert lines_of(named, catalogue).startswith("step1 = server.ls(...)  # list of {name, path")
    used = used_in("print(step2[0].name)", named)
    whole = with_given("print(step2[0].name)", used)
    assert whole == "step2 = server.docker.ps()\nprint(step2[0].name)"
    program = parse_script(whole, catalogue, given=[one.label for one in used])
    assert isinstance(program, Program) and program.given == {"c1": "s2_c2"}
    assert with_given("print(1)", used_in("print(1)", named)) == "print(1)"


async def test_step1_is_not_found_in_step10(catalogue: ScriptCatalogue) -> None:
    given = GivenResults(
        entries=(entry(1, "c1", "files.list", LISTING), entry(10, "c2", "docker.ps", CONTAINERS)),
    )
    assert [one.name for one in used_in("print(len(step10))", named_results(given, catalogue))] == ["step10"]


async def test_a_name_that_gets_a_new_value_is_told(catalogue: ScriptCatalogue) -> None:
    used = named_results(GivenResults(entries=(entry(1, "c1", "files.list", LISTING),)), catalogue)
    [issue] = made_again(with_given('print(1)\nstep1 = server.ls("/x")', used), used)
    assert issue.line == 3 and "`step1` is the result of an earlier step" in issue.text
    assert made_again(with_given("print(len(step1))", used), used) == []


async def test_a_step_may_only_wait_for_results_its_record_names() -> None:
    """``given`` of the record is no way to have any step waited for that is not there."""
    call = ScriptCall(line=2, reads=("c1",), computed={"path": "step1[0].path"})
    task = TaskSpec(id="c2", capability="files.read", parameters={"path": computed("step1[0].path")}, script=call)

    async def problems(labels: list[str]) -> str:
        record = {"text": "step1 = server.ls()\nserver.cat(step1[0].path)", "given": labels}
        plan = Plan(id="p", goal="g", tasks=[task], metadata={SCRIPT_KEY: record})
        return " ".join(str(issue) for issue in (await PlanVerifier(MagicMock()).verify(plan))["issues"])

    assert "needs unknown task c1" in await problems([])
    assert "needs unknown task" not in await problems(["s1_c1"])


@pytest.mark.parametrize(
    "more", [{}, {"may_continue": True}, {"script_so_far": "x", "results_so_far": "- c1 returned: 1"}]
)
@pytest.mark.parametrize("reason", ["failed", "asked_for_more", "chose_nothing"])
async def test_the_prompt_of_everything_else_is_unchanged(more: dict[str, Any], reason: str) -> None:
    prompts = PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True))
    values: dict[str, Any] = {
        "device_tools": "server.ls(path)",
        "common_tools": "",
        "other_tools": "",
        "hidden_families": "",
        "temporary_files": False,
        "devices_block": "server",
        "guides_block": "",
        "attachments_block": "",
        "requester": "laptop",
        "memory_block": "",
        "history_block": "",
        "local_time": "Saturday",
        "goal": "list my files",
        "may_continue": False,
        "script_so_far": "",
        "results_so_far": "",
        "given_names": "",
        "reason": "",
        **more,
        **({"reason": reason} if "script_so_far" in more else {}),
    }
    now = prompts.get("planning.script", "v1.4.0").render(**values)
    assert now == prompts.get("planning.script", "v1.3.0").render(**values)
