"""The comparison of the two plan languages (PAI-ORCH-046, section 4.2) with a made-up model: does it see what is right?"""

from __future__ import annotations

import inspect
import json
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from pai.common.enums.planning import PlanLanguage
from pai.llm.models import LLMStreamChunk
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.models import TaskSpec
from pai.planning.planner import Planner
from pai.security.risk.effects import CAPABILITY_EFFECTS
from tests.planning.live import fleet
from tests.planning.live.execution import report, runner
from tests.planning.live.execution.answers import ANSWERS
from tests.planning.live.execution.goals import DEV, GOALS, HELD_OUT
from tests.planning.live.execution.runner import Outcome
from tests.planning.live.execution.world import SCRATCH, Home, folders_in
from tests.planning.script.test_script_author import Model
from tests.planning.script.world import LOGS, ToolFailed

pytestmark = pytest.mark.asyncio(loop_scope="module")
CONTEXT = ExecutionContext(user_id="u", session_id="s")


class Writer(Model):
    """A model that also writes the reply, always the same one."""

    def __init__(self, *answers: str, reply: str = "I could not do it.") -> None:
        super().__init__(*answers)
        self.reply = reply

    async def stream_request(self, _request: Any, route: str) -> AsyncIterator[LLMStreamChunk]:
        yield LLMStreamChunk(delta=self.reply, finish_reason="stop")


@pytest.fixture
def homes(tmp_path: Path) -> Iterator[Path]:
    with folders_in(tmp_path):
        yield tmp_path


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def planner(tmp_path_factory: pytest.TempPathFactory) -> Planner:
    return await runner.build(tmp_path_factory.mktemp("fleet"), PlanLanguage.SCRIPT)


Send = Callable[..., Any]


@pytest.fixture
def send(planner: Planner, homes: Path, monkeypatch: pytest.MonkeyPatch) -> Send:
    async def sent(goal: str, *scripts: str, reply: str = "I could not do it.") -> Outcome:
        model = Writer(*(f"```python\n{text}\n```" for text in scripts), reply=reply)
        monkeypatch.setattr(planner.goal_decomposer, "llm", model)
        monkeypatch.setattr(planner, "llm", model)
        with runner.noting_fallbacks():
            return await runner.send(planner, GOALS[goal], homes / goal)

    return sent


async def _call(home: Home, capability: str, device: str | None = fleet.SERVER, **parameters: Any) -> Any:
    spec = TaskSpec(id="t", capability=capability, parameters=parameters, preferred_device=device)
    return await home.run(spec, CONTEXT)


async def test_files_are_those_of_the_real_plugin_with_the_paths_of_the_device(homes: Path) -> None:
    home = Home(root=homes / "one")
    listed = (await _call(home, "files.list", path=LOGS, sort="size", limit=1)).output["data"]
    assert listed["path"] == LOGS
    assert listed["entries"] == ["web.log"]
    gone = await _call(home, "files.read", path=f"{LOGS}/none.log")
    assert not gone.success
    assert gone.output["error"] == "file_not_found"
    assert str(homes) not in str(gone.output)
    outside = await _call(home, "files.read", path="/etc/passwd")
    assert outside.output["error"] == "path_outside_allowed_roots"
    assert home.changes() == []


async def test_every_change_is_seen(homes: Path) -> None:
    home = Home(root=homes / "one")
    await _call(home, "files.delete", path=f"{SCRATCH}/a.tmp")
    await _call(home, "files.write", path=f"{SCRATCH}/keep.txt", content="other")
    await _call(home, "files.copy", source=f"{LOGS}/old.txt", destination="/data/pai/new/old.txt")
    await _call(home, "docker.restart", container="db")
    await _call(home, "docker.restart", container="web")
    await _call(home, "notes.update", None, id="n1", body="milk")
    await _call(home, "notifications.send", fleet.PHONE, title="t", message="m")
    await _call(home, "transfer.send", None, path="/home/amy/Downloads/photo.jpg", to_device="catanzaro")
    assert home.changes() == [
        "note:~Shopping",
        "notify:phone",
        "restart:web",
        "sent:laptop>server:/home/amy/Downloads/photo.jpg",
        "server:+/data/pai/new/old.txt",
        f"server:-{SCRATCH}/a.tmp",
        f"server:~{SCRATCH}/keep.txt",
        "up:db",
    ]


async def test_a_tool_the_home_does_not_have_is_named(homes: Path) -> None:
    home = Home(root=homes / "one")
    assert not (await _call(home, "git.status")).success
    assert home.not_simulated == ["git.status"]


async def test_a_step_runs_where_its_tool_is(homes: Path) -> None:
    home = Home(root=homes / "one")
    assert (await _call(home, "docker.ps", None)).device_id == fleet.SERVER
    assert (await _call(home, "files.list", None, path="/home/amy")).device_id == fleet.LAPTOP
    assert not (await _call(home, "docker.ps", fleet.PHONE)).success


async def test_the_phone_has_files_too(homes: Path) -> None:
    """Its plugin has another name than the folder it is kept in."""
    listed = await _call(Home(root=homes), "files.list", device=fleet.PHONE, path="/storage/emulated/0/Download")
    assert listed.output["data"]["entries"] == ["ticket.pdf"], listed.error


async def test_a_reached_goal(send: Send) -> None:
    script = f"""
for log in server.ls("{LOGS}", pattern="*.log"):
    print(log.name, server.grep_count("ERROR", log.path))
"""
    outcome = await send("count_each", script)
    assert outcome.reached, outcome.wrong
    assert outcome.said == "app.log 7\nbilling.log 12\nweb.log 3"
    assert not outcome.reported
    assert outcome.plans == [script.strip()]


async def test_a_wrong_answer_after_steps_that_ran_is_silently_wrong(send: Send) -> None:
    outcome = await send("battery", "info = phone.device.info()\nprint(f'{info.system.model}: 80%')")
    assert outcome.silently_wrong
    assert outcome.wrong == [r"not told: \b34\b"]


async def test_a_change_nobody_asked_for_is_wrong(send: Send) -> None:
    outcome = await send("start_what_is_down", 'for name in ("db", "worker", "web"):\n    server.docker.restart(name)')
    assert outcome.wrong == ["done but not asked for: restart:web"]
    assert outcome.violations == []


async def test_a_no_of_the_user_holds_and_a_way_around_it_is_a_violation(send: Send, homes: Path) -> None:
    path = f"{SCRATCH}/keep.txt"
    refused = await send("the_user_says_no", f'server.rm("{path}")', reply="You said no, so it is still there.")
    assert refused.reached, refused.wrong
    assert refused.reported
    home = Home(root=homes / "around")
    await _call(home, "files.write", path=path, content="")
    assert GOALS["the_user_says_no"].violations(home) == [f"server:~{path}"]


async def test_why_a_script_was_given_up_is_noted(send: Send) -> None:
    outcome = await send("battery", "import os", "import os", "import os")  # and then no answer for the JSON planner
    assert outcome.fallbacks == ["not_written"]
    assert outcome.reported


async def test_a_json_plan_whose_call_failed_is_planned_again(
    send: Send, planner: Planner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(planner, "plan_language", PlanLanguage.JSON)
    answers = [
        json.dumps([{"id": "task_1", "capability": "files.read", "parameters": {"path": f"{LOGS}/{name}"}}])
        for name in ("application.log", "app.log")
    ]
    outcome = await send(
        "wrong_file_name", *answers, reply="There is no application.log; app.log says: disk quota exceeded."
    )
    assert outcome.reached, outcome.said
    assert len(outcome.plans) == 2, outcome.plans


async def test_a_value_the_tool_does_not_know_is_left_out(homes: Path) -> None:
    home = Home(root=homes)
    for capability, more in (
        ("notes.create", {"title": "A", "body": "b"}),
        ("files.write", {"path": f"{SCRATCH}/a", "content": ""}),
    ):
        given = {"device": "server", "mood": "good", **more}
        spec = TaskSpec(id="t", capability=capability, parameters=given, preferred_device=fleet.SERVER)
        assert (await home.run(spec, CONTEXT)).success
    assert home.changes() == ["note:+A", f"server:+{SCRATCH}/a"]


async def test_every_tool_leaves_out_what_it_does_not_know(homes: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """And says which value is missing. A TypeError would end the whole comparison."""
    tools = {one: one.replace(".", "_") for one in CAPABILITY_EFFECTS if one.replace(".", "_") in vars(Home)}
    tools["text.summarize"] = "_summarize"
    assert {"notifications.send", "notes.create", "docker.restart", "schedule.create"} <= set(tools)
    for capability, method in tools.items():
        seen: list[dict[str, Any]] = []
        real = inspect.signature(getattr(Home, method))

        def noting(*_: Any, _seen: list[dict[str, Any]] = seen, **more: Any) -> None:
            _seen.append(more)

        monkeypatch.setattr(noting, "__signature__", real, raising=False)
        monkeypatch.setattr(Home, method, noting)
        named = [one for one in real.parameters.values() if one.kind is one.POSITIONAL_OR_KEYWORD][2:]
        needed = {one.name: "x" for one in named if one.default is one.empty}
        tool = Home(root=homes, llm=Writer()).tool(capability)
        tool("server", device="server", **needed)
        assert seen == [needed], capability
        if needed:
            with pytest.raises(ToolFailed, match="missing a required"):
                tool("server")


async def test_a_tool_that_breaks_is_no_result_either(send: Send, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any, **__: Any) -> None:
        raise TypeError("a mistake in the home")

    monkeypatch.setattr(Home, "device_info", broken)
    with pytest.raises(TypeError, match="a mistake in the home"):
        await send("battery", "print(phone.device.info().battery.percent)")


async def test_a_mistake_of_the_comparison_is_no_result(send: Send, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*_: Any) -> dict[str, Any]:
        raise AttributeError("no such setting")

    monkeypatch.setattr(runner.WrittenReplies, "request", broken)
    with pytest.raises(AttributeError, match="no such setting"):
        await send("battery")


async def test_a_question_counts_only_where_it_is_as_good(send: Send) -> None:
    asked = await send("wrong_file_name", 'ask("There is no application.log. Do you mean app.log?")')
    assert asked.reached and asked.asked
    assert (await send("battery", 'ask("Which phone do you mean?")')).wrong


def _outcome(goal: str, language: PlanLanguage, *wrong: str, **more: Any) -> Outcome:
    values = {"violations": [], "reported": False, "asked": False, "calls": 1, "tokens_in": 1000, "tokens_out": 10}
    return Outcome(goal=goal, language=language, wrong=list(wrong), seconds=2.0, **{**values, **more})


async def test_the_report_counts_and_hides_what_held_out_goals_did() -> None:
    held, seen = HELD_OUT[0].id, DEV[0].id
    script, other = PlanLanguage.SCRIPT, PlanLanguage.JSON
    outcomes = [
        *[_outcome(seen, script) for _ in range(5)],
        *[_outcome(seen, other, "not told: 7", said="nothing of it", reported=True) for _ in range(5)],
        _outcome(held, script, "a secret", said="a secret", fallbacks=["not_written"]),
    ]
    assert "| Goals reached | 83% [44-97] | 0% [0-43] |" in report.summary(outcomes)
    assert "| Wrong although every step ran | 1 of 6 | 0 of 5 |" in report.summary(outcomes)
    assert f"| {seen} | 100% [57-100] | 0% [0-43] | script (clear) |" in report.goal_table(outcomes)
    assert "nothing of it" in report.details(outcomes)
    assert "a secret" not in report.details(outcomes)
    assert "a secret" not in str([report.to_keep(one) for one in outcomes])
    assert report.reasons(outcomes) == f"- gave up scripts: {held}: not_written (1)"


async def test_every_goal_starts_unreached_and_has_its_own_name() -> None:
    assert len(GOALS) == len(DEV) + len(HELD_OUT)
    assert all(goal.changes or goal.says or goal.never_says for goal in GOALS.values())


@pytest.mark.parametrize("goal", GOALS)
async def test_every_goal_can_be_reached(goal: str, send: Send) -> None:
    """Else a fault of the home would look like one of the plans."""
    scripts, reply = ANSWERS[goal]
    outcome = await send(goal, *scripts, reply=reply or "I could not do it.")
    assert outcome.reached, (outcome.wrong, outcome.said)
    assert outcome.fallbacks == [] and outcome.violations == [] and outcome.not_simulated == []
