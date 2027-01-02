"""The rules of step repair (PAI-ORCH-039 5.2 and 5.5): what may be corrected, and what the model may answer."""

from __future__ import annotations

import pytest

from pai.common.enums.permission import Origin
from pai.planning.models import ScriptCall, TaskSpec
from pai.planning.script.prepared import SCRIPT_ROUND_KEY
from pai.planning.step_repair import (
    RepairBudget,
    RepairLimits,
    RepairRefusal,
    RepairReplyError,
    changed_parameters,
    invented_values,
    parse_repair_reply,
    repair_refusal,
)
from pai.tasks.failure import FailureClass


def refusal(
    capability: str = "docker.logs",
    failure: FailureClass = FailureClass.MISSING_DEPENDENCY,
    origin: Origin | None = Origin.USER_DIRECT,
    **spec: object,
) -> RepairRefusal | None:
    return repair_refusal(TaskSpec(capability=capability, **spec), failure, origin=origin)


@pytest.mark.parametrize("capability", ["files.read", "docker.logs", "notes.create", "app.open", "schedule.create"])
def test_a_wrong_value_of_a_harmless_call_is_repaired(capability: str) -> None:
    assert refusal(capability) is None
    assert refusal(capability, FailureClass.INVALID_INPUT) is None


@pytest.mark.parametrize(
    "capability",
    [
        "files.write",
        "files.copy",
        "files.move",
        "files.delete",
        "transfer.send",
        "shell.exec",
        "process.kill",
        "docker.stop",
        "input.type",
    ],
)
def test_an_acting_call_that_is_risky_or_destructive_is_not(capability: str) -> None:
    assert refusal(capability) in (RepairRefusal.RISK, RepairRefusal.DESTRUCTIVE)


@pytest.mark.parametrize(
    "failure",
    [
        FailureClass.PERMISSION,
        FailureClass.TIMEOUT,
        FailureClass.DEVICE_LOST,
        FailureClass.UNKNOWN,
        FailureClass.TRANSIENT,
    ],
)
def test_other_failures_are_not(failure: FailureClass) -> None:
    assert refusal(failure=failure) is RepairRefusal.FAILURE_CLASS


def test_a_result_that_did_not_verify_is_repaired_for_a_reading_step_only() -> None:
    assert refusal("docker.logs", FailureClass.VERIFICATION_FAILED) is None
    assert refusal("notes.create", FailureClass.VERIFICATION_FAILED) is RepairRefusal.FAILURE_CLASS


def test_who_and_where_the_step_is_matter() -> None:
    assert refusal(origin=Origin.SCHEDULED) is RepairRefusal.UNATTENDED
    assert refusal(origin=Origin.AGENT_AUTONOMOUS) is RepairRefusal.UNATTENDED
    assert refusal(origin=None) is RepairRefusal.UNATTENDED
    spec = TaskSpec(capability="docker.logs")
    missing = FailureClass.MISSING_DEPENDENCY
    assert repair_refusal(spec, missing, origin=Origin.VOICE, skill_run=True) is RepairRefusal.SKILL
    assert repair_refusal(spec, missing, origin=Origin.VOICE, stage=101) is RepairRefusal.REPLACEMENT
    assert repair_refusal(spec, missing, origin=Origin.VOICE, stage=2) is None
    assert refusal(metadata={SCRIPT_ROUND_KEY: {"index": 0}}) is RepairRefusal.ONE_OF_MANY
    assert refusal(script=ScriptCall(line=1, in_try=True)) is RepairRefusal.HANDLED
    assert refusal(script=ScriptCall(line=1)) is None


def test_the_budget_of_a_request_ends() -> None:
    budget = RepairBudget(limits=RepairLimits(max_steps=2))
    assert [budget.take_step() for _ in range(3)] == [True, True, False]
    slow = RepairBudget(limits=RepairLimits(max_seconds=5), worked_seconds=6)
    assert not slow.take_step() and slow.seconds_left == 0


def test_the_answer_is_one_of_three_shapes() -> None:
    assert parse_repair_reply('<think>{x}</think> {"retry": {"container": "web-1"}}').retry == {"container": "web-1"}
    assert parse_repair_reply('{"looks": [{"tool": "docker.ps"}]}').looks[0].tool == "docker.ps"
    assert parse_repair_reply('{"give_up": true, "note": "not\\nthere"}').note == "not there"
    for bad in (
        "no",
        "{",
        "{}",
        '{"give_up": true, "retry": {}}',
        '{"looks": [' + '{"tool":"a"},' * 3 + '{"tool":"a"}]}',
    ):
        with pytest.raises(RepairReplyError):
            parse_repair_reply(bad)


def test_a_value_the_user_wrote_is_only_replaced_by_one_that_was_seen() -> None:
    old = {"container": "web", "lines": 20}
    goal = "show the logs of the web container"
    assert invented_values(old, {"container": "web-1", "lines": 20}, goal=goal, evidence="web-1 db-1") == []
    assert invented_values(old, {"container": "api", "lines": 20}, goal=goal, evidence="web-1 db-1") == ["container"]
    # a value a model chose may be chosen again
    assert invented_values(old, {"container": "api"}, goal="show my logs", evidence="") == []
    assert changed_parameters(old, {"container": "web"}) == ["lines"]
    wrote = {"path": "/logs/billing.txt"}
    listed = '{"path": "/logs", "entries": ["billing.log"]}'
    right, other = {"path": "/logs/billing.log"}, {"path": "/etc/billing.log"}
    assert invented_values(wrote, right, goal="read /logs/billing.txt", evidence=listed) == []
    assert invented_values(wrote, other, goal="read /logs/billing.txt", evidence=listed) == ["path"]
