"""GET /plans on the REAL app: a user reads their own persisted plans and nobody else's; a restart marks live ones."""
import base64
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config  # noqa: E402

from pai.plans.record import plan_row  # noqa: E402
from pai.planning.models import Plan, TaskSpec  # noqa: E402
from pai.server.factory import create_application  # noqa: E402
from tests.server.test_account_and_remote_access_api import signup  # noqa: E402


def _uid(headers):
    payload = headers["Authorization"].split()[1].split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["sub"]


def _plan(goal="read the log"):
    return Plan(goal=goal, tasks=[TaskSpec(id="task_1", name="t", input="", type="one_shot", capability="files.read",
                                            parameters={"path": "/data/pai/a.log"})])


@pytest.mark.asyncio
async def test_plans_list_get_filter_and_isolation(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("plansapp")))
    with TestClient(app) as client:
        alice, bob = signup(client, "alice-p@example.com"), signup(client, "bob-p@example.com")
        repo = app.state.context.orchestrator.plan_repo
        first, second, secret = _plan(), _plan("open the biggest"), _plan("bob only")
        await repo.create(plan_row(first, goal_id="req-1", user_id=_uid(alice), session_id="s", stage=1))
        await repo.create(plan_row(second, goal_id="req-1", user_id=_uid(alice), session_id="s", stage=2,
                                   parent_plan_id=first.id, kind="stage"))
        await repo.create(plan_row(secret, goal_id="req-2", user_id=_uid(bob), session_id="s"))
        await repo.set_status(first.id, "completed", {"completed": ["task_1"], "failed": []})

        r = client.get("/api/v1/plans", headers=alice).json()
        assert r["count"] == 2 and "bob only" not in str(r)
        stages = client.get("/api/v1/plans?goal_id=req-1", headers=alice).json()["plans"]
        assert [p["stage"] for p in stages] == [1, 2] and stages[1]["parent_plan_id"] == first.id
        assert [p["id"] for p in client.get("/api/v1/plans?status=executing", headers=alice).json()["plans"]] == [second.id]

        got = client.get(f"/api/v1/plans/{first.id}", headers=alice).json()
        assert got["status"] == "completed" and got["tasks"][0]["capability"] == "files.read" and got["outcome"]["completed"] == ["task_1"]
        assert client.get(f"/api/v1/plans/{first.id}", headers=bob).status_code == 404         # someone else's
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
    with TestClient(app2) as client2:
        repo2 = app2.state.context.orchestrator.plan_repo
        assert (await repo2.get(running.id))["status"] == "interrupted"
        assert (await repo2.get(done.id))["status"] == "completed"
