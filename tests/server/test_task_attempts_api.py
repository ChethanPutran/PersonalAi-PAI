"""GET /tasks/{id}/attempts on the REAL app: the owner reads their task's attempts, nobody else does."""

import base64
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.server.factory import create_application
from pai.tasks.attempts import attempt_values
from pai.tasks.failure import classify_failure
from pai.tasks.models import Task, TaskResult, TaskType
from tests.server.test_account_and_remote_access_api import signup


def _uid(headers):
    payload = headers["Authorization"].split()[1].split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["sub"]


@pytest.mark.asyncio
async def test_a_task_shows_its_attempts_to_its_owner_only(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("attemptsapp")))
    with TestClient(app) as client:
        alice, bob = signup(client, "alice-a@example.com"), signup(client, "bob-a@example.com")
        tm = app.state.context.orchestrator.task_manager
        task = Task(
            name="read",
            type=TaskType.ONE_SHOT,
            capability="files.read",
            user_id=_uid(alice),
            idempotency_key="req-a:task_1",
        )
        await tm.store.create(task)
        await tm.attempt_repo.record(
            attempt_values(
                task,
                TaskResult(task_id=task.id, success=False, error="429"),
                "failed",
                classify_failure("429 rate limit"),
            )
        )
        task.retry_count = 1
        await tm.attempt_repo.record(
            attempt_values(task, TaskResult(task_id=task.id, success=True, output={"n": 3}), "completed")
        )

        r = client.get(f"/api/v1/tasks/{task.id}/attempts", headers=alice).json()
        assert r["count"] == 2 and [a["status"] for a in r["attempts"]] == ["failed", "completed"]
        assert r["attempts"][0]["failure_class"] == "rate_limit" and r["attempts"][1]["output"] == {"n": 3}
        assert len(r["attempts"][1]["output_hash"]) == 64
        assert (
            client.get(f"/api/v1/tasks/{task.id}/attempts", headers=bob).status_code == 404
        )  # like GET /tasks/{id}: not yours = not found
        assert client.get("/api/v1/tasks/nope/attempts", headers=alice).status_code == 404
        assert client.get("/api/v1/tasks/nope", headers=alice).status_code == 404  # was a 500 (TaskNotFoundError)
        assert client.get(f"/api/v1/tasks/{task.id}/attempts").status_code in (401, 403)
