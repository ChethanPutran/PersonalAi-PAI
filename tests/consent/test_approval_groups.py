"""One question for several steps of a script that wait for the user (PAI-ORCH-045, 4.2): real scheduler, gate, routes."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from pai.common.enums.permission import Origin
from pai.event_bus.events import EventType
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_models import DagResult
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.tasks.approval_groups import MAX_GROUPS, TOO_MANY_QUESTIONS, may_share_a_question
from pai.tasks.models import Task
from tests.consent.test_reading_question import LOGS, Bench, bench

__all__ = ["bench"]

pytestmark = pytest.mark.asyncio

WRITE_TWO = """
server.open("/data/pai/a.txt", "w").write("a")
server.open("/data/pai/b.txt", "w").write("b")
"""
WRITE_AND_DELETE = f"""
server.open("/data/pai/a.txt", "w").write("a")
server.rm("{LOGS}/00.log")
"""
DELETE_ALL = f"""
for file in server.ls("{LOGS}"):
    server.rm(file.path)
"""


def _did(bench: Bench) -> list[tuple[str, str]]:
    return [
        (f["capability"], f["parameters"]["path"])
        for f in bench.kit.invokes
        if f["capability"] not in {"files.list", "files.read"}
    ]


async def _groups(bench: Bench) -> list[dict[str, Any]]:
    """The open groups once nothing else moves."""
    await bench.waiting()
    return list((await bench.http.get("/approvals")).json()["groups"])


async def _group(bench: Bench) -> dict[str, Any]:
    (group,) = await _groups(bench)
    return group


def _ids(group: dict[str, Any]) -> list[str]:
    return [item["task_id"] for item in group["items"]]


def _paths(group: dict[str, Any]) -> list[str]:
    shown = [{p["name"]: p["value_preview"] for p in i["confirmation"]["parameters_summary"]} for i in group["items"]]
    return [one.get("path") or one["source"] for one in shown]


async def _answer(bench: Bench, group: dict[str, Any], **body: list[str]) -> httpx.Response:
    return await bench.http.post(f"/approvals/{group['id']}", json=body)


async def _listed(bench: Bench) -> None:
    task = await bench.question()
    assert task.capability == "files.list"
    await bench.confirm(task)


async def test_two_changes_are_one_question_and_nothing_runs_before_the_answer(bench: Bench) -> None:
    bench.start(WRITE_TWO)
    group = await _group(bench)
    assert group["status"] == "open" and group["user_id"] == bench.kit.user and group["session_id"] == "s1"
    assert _paths(group) == ["/data/pai/a.txt", "/data/pai/b.txt"] and not _did(bench)
    answer = await _answer(bench, group, approve=_ids(group))
    assert [one["outcome"] for one in answer.json()["results"]] == ["approved", "approved"]
    assert (await bench.result()).status == "completed"
    assert len(_did(bench)) == 2 and not await _groups(bench)


async def test_what_is_hard_to_undo_comes_first_and_is_marked(bench: Bench) -> None:
    bench.start(WRITE_AND_DELETE)
    group = await _group(bench)
    lines = [(item["confirmation"]["capability"], item["alone"]) for item in group["items"]]
    assert lines == [("files.delete", True), ("files.write", False)]


async def test_every_round_of_a_loop_is_a_line_and_they_act_in_order(bench: Bench) -> None:
    """Twelve rounds, more than the four places of a plan: waiting steps hold none."""
    bench.start(DELETE_ALL, changing_loops=True)
    await _listed(bench)
    group = await _group(bench)
    wanted = [f"{LOGS}/{number:02}.log" for number in range(12)]
    assert _paths(group) == wanted and not _did(bench)
    path_of = dict(zip(_ids(group), _paths(group), strict=True))
    declined = [task for task, path in path_of.items() if path == wanted[3]]
    # whatever order the client sends
    approved = [task for task in reversed(_ids(group)) if task not in declined]
    assert (await _answer(bench, group, approve=approved, decline=declined)).status_code == 200
    result = await bench.result()
    assert [path for _, path in _did(bench)] == [*wanted[:3], *wanted[4:]]
    rounds = result.outcomes["c2"].rounds
    assert rounds is not None and [one.ok for one in rounds.results] == [number != 3 for number in range(12)]


async def test_a_round_acts_only_after_the_round_before_it_was_answered(bench: Bench) -> None:
    bench.start(DELETE_ALL.replace('")', '", limit=3)'), changing_loops=True)
    await _listed(bench)
    group = await _group(bench)
    by_path = dict(zip(_paths(group), _ids(group), strict=True))
    first, second, third = (by_path[f"{LOGS}/{number:02}.log"] for number in range(3))
    await _answer(bench, group, approve=[second])
    left = await _group(bench)
    assert set(_ids(left)) == {first, third} and not _did(bench), "what was not named stays waiting"
    await _answer(bench, left, approve=[third], decline=[first])
    await bench.result()
    assert [path for _, path in _did(bench)] == [f"{LOGS}/01.log", f"{LOGS}/02.log"]


async def test_no_group_while_something_still_runs(bench: Bench) -> None:
    release = asyncio.Event()
    original = bench.kit.tm.scheduler.schedule_task

    async def slow(task: Task, executor_id: str) -> Any:
        if task.capability == "docker.ps":
            await release.wait()
        return await original(task=task, executor_id=executor_id)

    bench.kit.tm.scheduler.schedule_task = slow
    bench.start("print(server.docker.ps())\n" + WRITE_TWO)
    first = await _group(bench)
    assert [item["confirmation"]["capability"] for item in first["items"]] == [
        "docker.ps",
        "files.write",
        "files.write",
    ]
    await _answer(bench, first, approve=_ids(first)[:1])
    assert len(await bench.waiting()) == 2 and not await _groups(bench)
    release.set()
    assert len(_ids(await _group(bench))) == 2


async def test_old_clients_answer_one_by_one(bench: Bench) -> None:
    bench.start(WRITE_TWO)
    group = await _group(bench)
    first, second = [await bench.kit.tm.get(task) for task in _ids(group)]
    await bench.confirm(first)
    await bench.waiting()
    left = await _group(bench)
    assert left["id"] == group["id"] and _ids(left) == [second.id], "one line less, the same question"
    await bench.deny(second)
    await bench.result()
    assert not await _groups(bench) and len(_did(bench)) == 1


async def test_steps_of_a_json_plan_are_one_question_too(bench: Bench) -> None:
    tasks = [
        TaskSpec(
            id=f"t{number}",
            capability="files.write",
            parameters={"path": f"/data/pai/{number}.txt", "content": "x"},
            preferred_device=bench.kit.device,
        )
        for number in range(2)
    ]
    context = ExecutionContext(
        user_id=bench.kit.user, session_id="s1", origin=Origin.USER_DIRECT, metadata=bench.rights
    )
    scheduler = DAGScheduler(event_bus=bench.kit.rig.bus, task_manager=bench.kit.tm)

    async def go() -> DagResult:
        with bench.kit.tm.groups.of_plan(bench.kit.user, context.request_id, tasks) as steps:
            return await scheduler.execute(tasks, context, approvals=steps)

    running = asyncio.ensure_future(go())
    group = await _group(bench)
    await _answer(bench, group, approve=_ids(group))
    assert (await running).status == "completed" and len(_did(bench)) == 2


async def test_a_lone_question_is_no_group(bench: Bench) -> None:
    bench.start('server.open("/data/pai/a.txt", "w").write("a")')
    assert len(await bench.waiting()) == 1 and not await _groups(bench)


async def test_a_declined_step_stops_only_what_needs_it(bench: Bench) -> None:
    bench.start(
        f"""
server.cp("{LOGS}/00.log", "/data/pai/copy.log")
server.open("/data/pai/b.txt", "w").write(server.cat("/data/pai/copy.log"))
server.rm("{LOGS}/01.log")
"""
    )
    first = await _group(bench)
    by_path = dict(zip(_paths(first), _ids(first), strict=False)) if first["items"] else {}
    assert by_path
    copy = [i["task_id"] for i in first["items"] if i["confirmation"]["capability"] == "files.copy"]
    await _answer(bench, first, decline=copy, approve=[task for task in _ids(first) if task not in copy])
    result = await bench.result()
    assert [capability for capability, _ in _did(bench)] == ["files.delete"]
    assert result.status == "failed"


# ------------------------------------------------------------------ what an answer may not do


async def test_changed_parameters_are_not_approved(bench: Bench) -> None:
    bench.start(WRITE_TWO)
    group = await _group(bench)
    first, second = _ids(group)
    task = await bench.kit.tm.get(first)
    task.parameters = {**task.parameters, "path": "/data/pai/other.txt"}
    await bench.kit.tm.store.save(task)
    answer = (await _answer(bench, group, approve=[first, second])).json()["results"]
    assert {one["task_id"]: one["outcome"] for one in answer} == {first: "not_answered", second: "approved"}
    await bench.deny(await bench.kit.tm.get(first))
    await bench.result()
    assert [path for _, path in _did(bench)] == ["/data/pai/b.txt"]


@pytest.mark.parametrize(
    "body", [{}, {"approve": ["x"], "decline": ["x"]}, {"approve": ["x", "x"]}, {"scope": "always"}]
)
async def test_an_unclear_answer_is_refused(bench: Bench, body: dict[str, Any]) -> None:
    bench.start(WRITE_TWO)
    group = await _group(bench)
    assert (await bench.http.post(f"/approvals/{group['id']}", json=body)).status_code == 422
    assert not _did(bench) and len(_ids(await _group(bench))) == 2


async def test_a_step_of_another_question_is_refused_and_nothing_is_answered(bench: Bench) -> None:
    bench.start(WRITE_TWO)
    group = await _group(bench)
    answer = await _answer(bench, group, approve=[_ids(group)[0], "another"])
    assert answer.status_code == 422 and answer.json()["detail"]["code"] == "not_in_group"
    await bench.waiting()
    assert not _did(bench) and (await _group(bench))["id"] == group["id"]


async def test_another_user_sees_and_answers_nothing(bench: Bench) -> None:
    bench.start(WRITE_TWO)
    group = await _group(bench)
    groups = bench.kit.tm.groups
    assert groups.open_for("somebody else") == []
    with pytest.raises(KeyError), groups.answering(group["id"], "somebody else"):
        pass
    assert (await bench.http.post("/approvals/unknown", json={"approve": ["x"]})).status_code == 404


async def test_a_second_answer_finds_nothing_open(bench: Bench) -> None:
    bench.start(WRITE_TWO)
    group = await _group(bench)
    both = await asyncio.gather(*[_answer(bench, group, approve=_ids(group)) for _ in range(2)])
    assert sorted(one.status_code for one in both) in ([200, 404], [200, 409])
    await bench.result()
    assert len(_did(bench)) == 2
    assert (await _answer(bench, group, approve=_ids(group))).status_code == 404


async def test_the_group_ends_with_its_plan(bench: Bench) -> None:
    told: list[dict[str, Any]] = []

    async def keep(event: Any) -> None:
        told.append(event.data)

    await bench.kit.rig.bus.subscribe(EventType.APPROVAL_GROUP, keep)
    bench.start(WRITE_TWO)
    group = await _group(bench)
    await bench.stop()
    await asyncio.sleep(0.1)
    assert [(one["id"], one["status"]) for one in told] == [(group["id"], "open"), (group["id"], "expired")]
    assert (await _answer(bench, group, approve=_ids(group))).status_code == 404 and not _did(bench)


# ------------------------------------------------------------------ what is never in a group


async def test_a_question_about_reading_is_no_line_of_a_group(bench: Bench) -> None:
    """It has its own lines; the two changes beside it are one question."""
    bench.start(f'for file in server.ls("{LOGS}", limit=2):\n    print(server.cat(file.path))\n{WRITE_TWO}')
    group = await _group(bench)
    assert [item["confirmation"]["capability"] for item in group["items"]] == ["files.write"] * 2
    reading = [task for task in await bench.waiting() if task.id not in _ids(group)]
    assert len(reading) == 1 and reading[0].confirmation is not None and reading[0].confirmation.places


@pytest.mark.parametrize("capability", ["shell.exec", "process.kill", "keyboard.type", "computer.click", "input.start"])
async def test_some_actions_always_ask_alone(bench: Bench, capability: str) -> None:
    bench.start(WRITE_TWO)
    task = await bench.kit.tm.get(_ids(await _group(bench))[0])
    assert may_share_a_question(task, admin_asks=False) and not may_share_a_question(task, admin_asks=True)
    task.capability = capability
    assert not may_share_a_question(task, admin_asks=False)


async def test_the_fourth_question_for_several_steps_fails(bench: Bench) -> None:
    """Every pair of changes needs what was read after the pair before it."""
    steps = [
        f"""
text{n} = server.cat("/data/pai/notes.txt")
server.open("/data/pai/{n}a.txt", "w").write(text{n})
server.open("/data/pai/{n}b.txt", "w").write(text{n})
"""
        for n in range(MAX_GROUPS + 1)
    ]
    bench.start("".join(steps))
    reading = await bench.question()
    await bench.confirm(reading, places=[place.id for place in reading.confirmation.places])
    for _ in range(MAX_GROUPS):
        group = await _group(bench)
        await _answer(bench, group, approve=_ids(group))
    result = await bench.result()
    assert len(_did(bench)) == 2 * MAX_GROUPS and result.status == "failed"
    assert any(TOO_MANY_QUESTIONS in str(getattr(one, "error", "")) for one in result.results)
