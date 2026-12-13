"""GET /plans on the REAL app: a user reads their own persisted plans and nobody else's; a restart marks live ones."""

import base64
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.planning.models import Plan, TaskSpec
from pai.plans.record import plan_row
from pai.server.factory import create_application
from tests.server.test_account_and_remote_access_api import signup


def _uid(headers):
    payload = headers["Authorization"].split()[1].split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["sub"]


def _plan(goal="read the log"):
    return Plan(
        goal=goal,
        tasks=[
            TaskSpec(
                id="task_1",
                name="t",
                input="",
                type="one_shot",
                capability="files.read",
                parameters={"path": "/data/pai/a.log"},
            )
        ],
    )


@pytest.mark.asyncio
async def test_plans_list_get_filter_and_isolation(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("plansapp")))
    with TestClient(app) as client:
        alice, bob = signup(client, "alice-p@example.com"), signup(client, "bob-p@example.com")
        repo = app.state.context.orchestrator.plan_repo
        first, second, secret = _plan(), _plan("open the biggest"), _plan("bob only")
        await repo.create(plan_row(first, goal_id="req-1", user_id=_uid(alice), session_id="s", stage=1))
        await repo.create(
            plan_row(
                second,
                goal_id="req-1",
                user_id=_uid(alice),
                session_id="s",
                stage=2,
                parent_plan_id=first.id,
                kind="stage",
            )
        )
        await repo.create(plan_row(secret, goal_id="req-2", user_id=_uid(bob), session_id="s"))
        await repo.set_status(first.id, "completed", {"completed": ["task_1"], "failed": []})

        r = client.get("/api/v1/plans", headers=alice).json()
        assert r["count"] == 2 and "bob only" not in str(r)
        stages = client.get("/api/v1/plans?goal_id=req-1", headers=alice).json()["plans"]
        assert [p["stage"] for p in stages] == [1, 2] and stages[1]["parent_plan_id"] == first.id
        assert [p["id"] for p in client.get("/api/v1/plans?status=executing", headers=alice).json()["plans"]] == [
            second.id
        ]

        got = client.get(f"/api/v1/plans/{first.id}", headers=alice).json()
        assert (
            got["status"] == "completed"
            and got["tasks"][0]["capability"] == "files.read"
            and got["outcome"]["completed"] == ["task_1"]
        )
        assert client.get(f"/api/v1/plans/{first.id}", headers=bob).status_code == 404  # someone else's
        assert client.get("/api/v1/plans/nope", headers=alice).status_code == 404
        assert client.get("/api/v1/plans?limit=0", headers=alice).status_code == 422
        assert client.get("/api/v1/plans").status_code in (401, 403)


@pytest.mark.asyncio
async def test_a_restart_marks_plans_that_were_running_as_interrupted(tmp_path_factory):
    cfg = isolated_config(tmp_path_factory.mktemp("plansrestart"))
    app = create_application(cfg)
    running, done = _plan(), _plan("finished one")
    with TestClient(app) as client:
        alice = signup(client, "alice-r@example.com")
        repo = app.state.context.orchestrator.plan_repo
        await repo.create(plan_row(running, goal_id="g1", user_id=_uid(alice), session_id="s"))
        await repo.create(plan_row(done, goal_id="g2", user_id=_uid(alice), session_id="s"))
        await repo.set_status(done.id, "completed")
        swept_before = await repo.get(running.id)
        assert swept_before["status"] == "executing"
    # the same database, a new process
    app2 = create_application(cfg)
    with TestClient(app2):
        repo2 = app2.state.context.orchestrator.plan_repo
        assert (await repo2.get(running.id))["status"] == "interrupted"
        assert (await repo2.get(done.id))["status"] == "completed"


def _plan_with(steps):
    return Plan(
        goal="work out two things",
        tasks=[
            TaskSpec(id=i, name=i, input="", type="one_shot", capability=cap, parameters=params)
            for i, cap, params in steps
        ],
    )


async def _wait_for(predicate, seconds=15):
    import asyncio

    for _ in range(int(seconds / 0.1)):
        value = await predicate()
        if value:
            return value
        await asyncio.sleep(0.1)
    raise AssertionError("timed out waiting")


@pytest.mark.asyncio
async def test_an_interrupted_plan_is_resumed_through_the_api_reusing_what_finished(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("plansresume")))
    with TestClient(app) as client:
        alice, bob = signup(client, "alice-res@example.com"), signup(client, "bob-res@example.com")
        orch = app.state.context.orchestrator
        repo, attempts, chat = orch.plan_repo, orch.task_manager.attempt_repo, orch.chat_repo
        uid = _uid(alice)
        from pai.storage.repositories.chat import ChatRepository

        async with app.state.context.database.session() as db:  # the orchestrator's repository only reads (no commit)
            await ChatRepository(db).get_or_create_session(uid, "sess-res")
            await db.commit()
        plan = _plan_with([("task_1", "calc.eval", {"expression": "2+3"}), ("task_2", "time.now", {"timezone": "UTC"})])
        await repo.create(plan_row(plan, goal_id="goal-res", user_id=uid, session_id="sess-res", request_id="goal-res"))
        await repo.set_status(plan.id, "interrupted")  # what a restart leaves behind
        from pai.tasks.attempts import attempt_values
        from pai.tasks.models import Task, TaskResult, TaskType

        done = Task(
            name="calc", type=TaskType.ONE_SHOT, capability="calc.eval", user_id=uid, idempotency_key="goal-res:task_1"
        )
        await attempts.record(
            attempt_values(done, TaskResult(task_id=done.id, success=True, output={"result": 5}), "completed")
        )

        assert client.post(f"/api/v1/plans/{plan.id}/resume", headers=bob).status_code == 404  # someone else's
        assert client.post("/api/v1/plans/plan_nope/resume", headers=alice).status_code == 404
        assert client.post("/api/v1/plans/resume", headers=alice).status_code in (404, 405)

        r = client.post(f"/api/v1/plans/{plan.id}/resume", headers=alice)
        assert r.status_code == 202, r.text
        body = r.json()
        assert body["status"] == "resuming" and body["reused"] == ["task_1"] and body["remaining"] == ["task_2"]
        assert body["resumed_from"] == plan.id and body["session_id"] == "sess-res"

        again = client.post(f"/api/v1/plans/{plan.id}/resume", headers=alice)  # already taken
        assert again.status_code == 409 and again.json()["detail"]["code"] == "not_interrupted"

        async def finished():
            rows = await repo.list_for_goal("goal-res", user_id=uid)
            return rows if rows[-1]["status"] in ("completed", "failed") else None

        rows = await _wait_for(finished)
        assert [(x["version"], x["kind"], x["status"]) for x in rows] == [
            (1, "initial", "superseded"),
            (2, "resume", "completed"),
        ]
        assert rows[1]["parent_plan_id"] == plan.id and rows[1]["outcome"]["failed"] == []

        # only the unfinished step ran again, under the resumed run's own request id
        ran = await attempts.for_request(body["request_id"], user_id=uid)
        assert [a["spec_id"] for a in ran] == ["task_2"] and ran[0]["capability"] == "time.now"

        async def reply_stored():
            s = await chat.get_session_with_messages("sess-res", uid)
            return [m for m in s.messages if m.role == "assistant"] or None

        messages = await _wait_for(reply_stored)
        assert messages[-1].plan_id == rows[1]["id"] and messages[-1].status == "completed"
        assert (
            client.post(f"/api/v1/plans/{rows[1]['id']}/resume", headers=alice).status_code == 409
        )  # a completed plan


@pytest.mark.asyncio
async def test_a_plan_that_is_not_interrupted_cannot_be_resumed(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("plansresume2")))
    with TestClient(app) as client:
        alice = signup(client, "alice-res2@example.com")
        repo = app.state.context.orchestrator.plan_repo
        for status in ("executing", "failed", "completed"):
            p = _plan_with([("task_1", "calc.eval", {"expression": "1+1"})])
            await repo.create(plan_row(p, goal_id=f"g-{status}", user_id=_uid(alice), session_id="s"))
            if status != "executing":
                await repo.set_status(p.id, status)
            r = client.post(f"/api/v1/plans/{p.id}/resume", headers=alice)
            assert r.status_code == 409 and r.json()["detail"]["code"] == "not_interrupted", status


@pytest.mark.asyncio
async def test_cancel_a_plan_is_owner_only_and_only_while_it_runs(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("plancancel")))
    with TestClient(app) as client:
        alice, bob = signup(client, "alice-c@example.com"), signup(client, "bob-c@example.com")
        repo = app.state.context.orchestrator.plan_repo
        live, done = _plan(), _plan("finished")
        await repo.create(plan_row(live, goal_id="req-live", user_id=_uid(alice), session_id="s"))
        await repo.create(plan_row(done, goal_id="req-done", user_id=_uid(alice), session_id="s"))
        await repo.set_status(done.id, "completed", {"completed": ["task_1"], "failed": []})

        assert client.post(f"/api/v1/plans/{live.id}/cancel", headers=bob).status_code == 404  # someone else's
        assert client.post("/api/v1/plans/nope/cancel", headers=alice).status_code == 404
        r = client.post(f"/api/v1/plans/{done.id}/cancel", headers=alice)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "plan_not_running"
        r = client.post(f"/api/v1/plans/{live.id}/cancel", headers=alice)  # recorded, but no run here
        assert r.status_code == 404 and r.json()["detail"]["code"] == "no_live_run"
        assert client.post("/api/v1/tasks/dag/req-live/cancel", headers=alice).status_code == 404


@pytest.mark.asyncio
async def test_timeline_orders_stages_and_hides_parameters(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("plansline")))
    with TestClient(app) as client:
        alice, bob = signup(client, "alice-t@example.com"), signup(client, "bob-t@example.com")
        repo = app.state.context.orchestrator.plan_repo
        first, second = _plan(), _plan("open the biggest")
        await repo.create(plan_row(first, goal_id="req-t", user_id=_uid(alice), session_id="s", stage=1))
        await repo.create(
            plan_row(
                second,
                goal_id="req-t",
                user_id=_uid(alice),
                session_id="s",
                stage=2,
                parent_plan_id=first.id,
                kind="stage",
            )
        )
        await repo.set_status(first.id, "completed", {"completed": ["task_1"], "failed": []})
        await repo.set_status(second.id, "failed", {"completed": [], "failed": ["task_1"]})

        t = client.get("/api/v1/plans/req-t/timeline", headers=alice).json()
        assert [s["stage"] for s in t["stages"]] == [1, 2] and t["status"] == "failed"
        assert t["stages"][1]["title"] == "Planned the next stage"
        assert (t["steps_completed"], t["steps_failed"]) == (1, 1)
        assert t["stages"][0]["steps"][0]["capability"] == "files.read"
        assert "/data/pai/a.log" not in str(t)  # parameters stay out
        assert client.get("/api/v1/plans/req-t/timeline", headers=bob).status_code == 404
        assert client.get("/api/v1/plans/nope/timeline", headers=alice).status_code == 404
