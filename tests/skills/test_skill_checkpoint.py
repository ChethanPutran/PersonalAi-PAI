"""A checkpoint ends the request with a question; the answer is a new request that goes on from the stored record."""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from pai.planning.staging import EXPAND_CONTEXT_KEY
from pai.planning.strategies.hierarchical import SAID_RECORD_KEY, HierarchicalLimits, StopReason, drive
from pai.server.factory import create_application
from pai.skills.entry import _answer_command, starts_run
from pai.skills.pause import SkillPauses
from pai.skills.run import (
    LAUNCH_RECORD_KEY,
    WAITING_RECORD_KEY,
    WAVE_RECORD_KEY,
    PausedRun,
    SkillStrategy,
    skill_limits,
)
from pai.storage.models import SkillRunModel

sys.path.insert(0, str(Path(__file__).parent))
from test_skill_run import CONTEXT, Planner, Runner, execute, fixed, skill, start, statuses, task
from test_skills_api import API, _config, _draft, _register

QUESTION = "Does this look right?"


def test_the_run_stops_after_the_step_and_is_not_a_failure() -> None:
    runner = Runner()
    run = execute(skill(fixed("a", "x.one", checkpoint=QUESTION), fixed("b", "x.two")), Planner(), runner)
    assert runner.capabilities == ["x.one"] and statuses(run) == ["done", "pending"]
    assert (run.stop, run.question) == (StopReason.CHECKPOINT, QUESTION)
    assert run.carried()["failed"] == []
    assert not run.can_change, "a fixed step has only one result"
    assert run.reply_plan().metadata[WAITING_RECORD_KEY] == 1 and "step 1" in run.reply_plan().goal


def test_nothing_to_wait_for_after_the_last_step_or_a_failed_one() -> None:
    last = execute(skill(fixed("a", "x.one"), fixed("b", "x.two", checkpoint=QUESTION)), Planner(), Runner())
    assert (last.stop, last.question) == (StopReason.COMPLETED, None)
    runner = Runner(fail={"x.one": ("timeout", "slow")})
    failed = execute(skill(fixed("a", "x.one", checkpoint=QUESTION), fixed("b", "x.two")), Planner(), runner)
    assert (failed.stop, failed.question) == (StopReason.STEP_FAILED, None)


def test_what_a_step_only_told_is_there_after_the_pause() -> None:
    """No task has that text, so the plan record keeps it."""
    strategy, run = start(skill({"id": "a", "say": "Judge it", "checkpoint": QUESTION}, fixed("b", "x.two")), Planner())
    assert run.outline is not None
    record = {
        "outline": run.outline.model_dump(mode="json"),
        LAUNCH_RECORD_KEY: strategy.launch.model_dump(mode="json"),
        WAITING_RECORD_KEY: 1,
        WAVE_RECORD_KEY: 1,
        SAID_RECORD_KEY: {"1": "It looks fine."},
    }

    class Rows:
        async def list_for_goal(self, goal_id: str, *, user_id: str | None = None) -> list[dict[str, Any]]:
            return [{"id": "p", "stage": 1, "tasks": [], "extra": record}]

    class Outputs:
        async def latest_completed_outputs(self, *_: Any, **__: Any) -> dict[str, dict[str, Any]]:
            return {}

    waiting = SkillRunModel(id="r", request_id="q", user_id="u")
    paused = asyncio.run(SkillPauses(MagicMock(), Rows(), Outputs()).load(waiting))
    assert [(one["stage"], one["output"]) for one in paused.results] == [(1, "It looks fine.")]


def test_a_change_plans_that_step_again_with_the_note_and_the_old_result_as_data() -> None:
    item = skill({"id": "a", "say": "Write it", "checkpoint": QUESTION}, fixed("b", "x.two"))
    first = execute(item, Planner(plans=[[task("text.summarize")]]), Runner())
    strategy, _ = start(item, Planner())
    paused = PausedRun(strategy.launch, first.outline, step=1, wave=1, results=first.results, note="Shorter")
    planner, runner = Planner(plans=[[task("text.summarize")]]), Runner()
    again = SkillStrategy(strategy.launch, skill_limits(strategy.launch, HierarchicalLimits()), paused=paused)
    run = again.new_run(planner, "", dict(CONTEXT))
    asyncio.run(drive(run, runner))
    goal, context = planner.model_calls[0]
    assert context[EXPAND_CONTEXT_KEY] == "Write it" and "want it changed: Shorter" in goal
    assert "RETURNED BEFORE THE USER ASKED" in context["stage_results"]
    assert "RETURNED BEFORE" not in goal, "a result is data, never part of the instruction"
    assert runner.capabilities == ["text.summarize"] and run.question == QUESTION and run.can_change, (
        "it asks again about the new result"
    )
    assert len([r for r in run.results if r["stage"] == 1]) == 1, "the replaced result is gone"


@pytest.mark.parametrize(
    ("message", "command"),
    [
        ("Continue!", "/skill continue"),
        ("stop", "/skill stop"),
        ("change it: make it shorter", "/skill redo make it shorter"),
        ("Change: two pages", "/skill redo two pages"),
        ("yes", None),
        ("continue with the other report", None),
        ("change the wallpaper", None),
    ],
)
def test_only_plain_answers_are_answers(message: str, command: str | None) -> None:
    assert _answer_command(message) == command


def test_which_messages_run_steps() -> None:
    assert starts_run("/run x") and starts_run("/skill continue") and starts_run("/skill REDO shorter")
    assert not starts_run("/skill stop") and not starts_run("/skill show continue") and not starts_run("continue")


def _say(client: TestClient, headers: dict[str, str], message: str, chat: str | None = None) -> dict[str, Any]:
    body = {"device_id": headers["X-PAI-Device-Id"], "message": message, "session_id": chat}
    response = client.post(f"{API}/chat", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _status(client: TestClient, headers: dict[str, str]) -> list[str]:
    return [r["status"] for r in client.get(f"{API}/skills/runs", headers=headers).json()["runs"]]


def _save(client: TestClient, headers: dict[str, str]) -> None:
    steps = [
        {"id": "sum", "do": "calc.eval", "with": {"expression": "2 * 24"}, "checkpoint": QUESTION},
        {"id": "clock", "do": "time.now", "checkpoint": "And the time?"},
        {"id": "last", "do": "calc.eval", "with": {"expression": "3 * 24"}},
    ]
    body = _draft(name="Two sums", steps=steps, parameters=[])
    assert client.post(f"{API}/skills", json=body, headers=headers).status_code == 201


def _ran(reply: dict[str, Any]) -> list[str]:
    return [r["capability"] for r in reply["prior_results"] if not r["capability"].startswith(("plan.", "chat."))]


def test_pause_restart_continue_twice(tmp_path: Path, quiet_reply: list[dict[str, Any]]) -> None:
    config = _config(tmp_path)
    with TestClient(create_application(config)) as client:
        alice, bob = _register(client, "alice"), _register(client, "bob")
        _save(client, alice)
        paused = _say(client, alice, "/run two-sums")
        chat = paused["session_id"]
        assert paused["status"] == "completed" and QUESTION in paused["message"] and "`continue`" in paused["message"]
        assert _status(client, alice) == ["waiting"] and _ran(quiet_reply[-1]) == ["calc.eval"]
        _say(client, bob, "/skill continue two-sums")
        intruder = {"device_id": bob["X-PAI-Device-Id"], "message": "/skill stop", "session_id": chat}
        assert client.post(f"{API}/chat", json=intruder, headers=bob).status_code == 403
        assert _status(client, alice) == ["waiting"], "nobody else can answer for alice"
        assert "No skill is waiting" in _say(client, alice, "/skill continue")["message"], "another chat"
        assert "cannot be changed here" in _say(client, alice, "change it: 3 * 24", chat)["message"]
        assert _status(client, alice) == ["waiting"], "a refused answer leaves it waiting"
        feed = client.get(f"{API}/notifications", headers=alice).json()["items"]
        assert [(n["title"], n["body"], n["level"]) for n in feed] == [
            ("Two sums is waiting for you", QUESTION, "attention")
        ]

    with TestClient(create_application(config)) as client:  # the server restarted
        assert _status(client, alice) == ["waiting"]
        second = _say(client, alice, "continue", chat)
        assert "And the time?" in second["message"] and _status(client, alice) == ["waiting"]
        assert _ran(quiet_reply[-1]) == ["calc.eval", "time.now"], "what ran before the pause is still known"
        done = _say(client, alice, "continue", chat)
        assert done["message"] == "All done." and _status(client, alice) == ["completed"]
        assert _ran(quiet_reply[-1]) == ["calc.eval", "time.now", "calc.eval"], "every step ran exactly once"


def test_it_goes_on_by_name_in_another_chat_and_is_answered_there(
    tmp_path: Path, quiet_reply: list[dict[str, Any]]
) -> None:
    with TestClient(create_application(_config(tmp_path))) as client:
        alice = _register(client, "alice")
        _save(client, alice)
        _say(client, alice, "/run two-sums")
        second = _say(client, alice, "/skill continue two-sums")  # the Continue button of the Skills list
        assert "And the time?" in second["message"]
        assert _say(client, alice, "continue", second["session_id"])["message"] == "All done."
        assert _status(client, alice) == ["completed"]


def test_stop_and_the_time_limit_end_the_wait(tmp_path: Path, quiet_reply: list[dict[str, Any]]) -> None:
    with TestClient(create_application(_config(tmp_path))) as client:
        alice = _register(client, "alice")
        _save(client, alice)
        chat = _say(client, alice, "/run two-sums")["session_id"]
        assert "were not run" in _say(client, alice, "stop", chat)["message"]
        assert _status(client, alice) == ["stopped"]
        assert "No skill is waiting" in _say(client, alice, "/skill continue", chat)["message"]

        _say(client, alice, "/run two-sums", chat)
        old = datetime.now(UTC) - timedelta(hours=25)

        async def age() -> None:
            async with client.app.state.context.skills._sessions.begin() as session:
                await session.execute(update(SkillRunModel).values(waiting_since=old))

        client.portal.call(age)
        assert "No skill is waiting" in _say(client, alice, "/skill continue", chat)["message"]
        assert _status(client, alice) == ["stopped", "stopped"]


def test_two_answers_go_on_once(tmp_path: Path, quiet_reply: list[dict[str, Any]]) -> None:
    from pai.common.enums.skills import SkillRunStatus

    with TestClient(create_application(_config(tmp_path))) as client:
        alice = _register(client, "alice")
        _save(client, alice)
        _say(client, alice, "/run two-sums")
        run_id = client.get(f"{API}/skills/runs", headers=alice).json()["runs"][0]["id"]
        claim = client.app.state.context.skills._pauses.claim
        assert client.portal.call(claim, run_id, SkillRunStatus.RUNNING) is True
        assert client.portal.call(claim, run_id, SkillRunStatus.RUNNING) is False
