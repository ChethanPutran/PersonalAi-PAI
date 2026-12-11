"""Code Review routes: dev-only gate, admin only, start/stop/resume/report, path confinement."""
import asyncio
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config  # noqa: E402

from pai.server.factory import create_application  # noqa: E402
from tests.server.test_account_and_remote_access_api import signup  # noqa: E402

CR = "/api/v1/system/dev/code-review"


def _app(tmp_path_factory, *, dev_tools=True, environment="development"):
    cfg = isolated_config(tmp_path_factory.mktemp("cr"))
    cfg.admin.dev_tools = dev_tools
    cfg.admin.history_dir = str(cfg.logging.log_dir.parent / "admin_history")
    cfg.app.environment = environment
    return create_application(cfg)


class ScriptedLLM:
    def __init__(self): self.calls = 0

    async def complete(self, system, user, *, max_tokens):
        self.calls += 1
        await asyncio.sleep(0.01)
        return '{"findings": []}'


def _fixture_repo(tmp_path):
    r = tmp_path / "repo"
    (r / "pkg").mkdir(parents=True)
    for i in range(3):
        (r / "pkg" / f"m{i}.py").write_text(f"def f{i}(x):\n    return x + {i}\n")
    return r


@pytest.mark.parametrize("dev_tools,environment", [(False, "development"), (True, "production"), (False, "production")])
def test_every_route_is_404_unless_dev_switch_and_development(tmp_path_factory, dev_tools, environment):
    with TestClient(_app(tmp_path_factory, dev_tools=dev_tools, environment=environment)) as client:
        admin = signup(client, "a@example.com")
        assert client.get(f"{CR}/defaults", headers=admin).status_code == 404
        assert client.get(f"{CR}/runs", headers=admin).status_code == 404
        assert client.post(f"{CR}/runs", json={}, headers=admin).status_code == 404
        assert client.delete(f"{CR}/runs/20260101-000000-abcdef", headers=admin).status_code == 404


@pytest.fixture()
def lab(tmp_path_factory, tmp_path, monkeypatch):
    app = _app(tmp_path_factory)
    repo = _fixture_repo(tmp_path)
    monkeypatch.setenv("PAI_CODE_REVIEW_ROOTS", str(repo))
    with TestClient(app) as client:
        admin = signup(client, "admin-cr@example.com")
        other = signup(client, "user-cr@example.com")
        from pai.api.routes import dev_code_review as mod
        ctx = app.state.context
        svc = mod.service(ctx)
        svc.llm = ScriptedLLM()
        svc.allowed_roots = [str(repo), str(svc.default_root)]
        yield client, admin, other, repo, svc


def _wait(client, admin, run_id, states, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        r = client.get(f"{CR}/runs/{run_id}", headers=admin).json()
        if r["progress"]["state"] in states:
            return r
        time.sleep(0.05)
    raise AssertionError(f"run never reached {states}: {r}")


def test_only_an_admin_can_use_it(lab):
    client, admin, other, repo, svc = lab
    assert client.get(f"{CR}/runs", headers=admin).status_code == 200
    assert client.get(f"{CR}/runs", headers=other).status_code in (401, 403)
    assert client.post(f"{CR}/runs", json={"root": str(repo)}, headers=other).status_code in (401, 403)


def test_a_run_starts_finishes_and_serves_its_report_in_every_format(lab):
    client, admin, other, repo, svc = lab
    r = client.post(f"{CR}/runs", json={"root": str(repo), "verify": "none", "workers": 2}, headers=admin)
    assert r.status_code == 202 and r.json()["files"] == 3
    run_id = r.json()["id"]
    done = _wait(client, admin, run_id, {"done"})
    assert done["progress"]["chunks_done"] == 3 and done["running"] is False
    assert client.get(f"{CR}/runs", headers=admin).json()["runs"][0]["id"] == run_id
    md = client.get(f"{CR}/runs/{run_id}/report?format=md", headers=admin)
    assert md.status_code == 200 and "Code review" in md.text and "attachment" in md.headers["content-disposition"]
    assert client.get(f"{CR}/runs/{run_id}/report?format=json", headers=admin).json()["progress"]["state"] == "done"
    assert client.get(f"{CR}/runs/{run_id}/report?format=nope", headers=admin).status_code == 422
    assert client.get(f"{CR}/runs/{run_id}/findings", headers=admin).json() == {"findings": []}
    assert client.delete(f"{CR}/runs/{run_id}", headers=admin).status_code == 204
    assert client.get(f"{CR}/runs/{run_id}", headers=admin).status_code == 404


def test_one_run_at_a_time_then_stop_then_resume(lab):
    client, admin, other, repo, svc = lab
    for i in range(30):
        (repo / "pkg" / f"x{i}.py").write_text(f"def g{i}():\n    return {i}\n")
    svc.llm.complete = lambda s, u, max_tokens: _slow()

    async def _slow():
        await asyncio.sleep(0.05)
        return '{"findings": []}'
    run_id = client.post(f"{CR}/runs", json={"root": str(repo), "verify": "none", "workers": 1}, headers=admin).json()["id"]
    second = client.post(f"{CR}/runs", json={"root": str(repo), "verify": "none"}, headers=admin)
    assert second.status_code == 422 and "already running" in second.json()["detail"]
    end = time.time() + 15
    while client.get(f"{CR}/runs/{run_id}", headers=admin).json()["progress"]["chunks_done"] < 2 and time.time() < end:
        time.sleep(0.02)                                              # let it make some progress before stopping
    assert client.post(f"{CR}/runs/{run_id}/stop", headers=admin).json() == {"stopping": True}
    stopped = _wait(client, admin, run_id, {"stopped"})
    assert 0 < stopped["progress"]["chunks_done"] < stopped["progress"]["chunks_total"]
    assert client.post(f"{CR}/runs/{run_id}/resume", headers=admin).status_code == 202
    assert _wait(client, admin, run_id, {"done"})["progress"]["chunks_done"] == stopped["progress"]["chunks_total"]
    assert client.post(f"{CR}/runs/{run_id}/stop", headers=admin).json() == {"stopping": False}


@pytest.mark.parametrize("body", [{"root": "/etc"}, {"root": "/"}, {"paths": "../x"}, {"paths": "/etc/passwd"},
                                   {"include": "**/*.nothing"}, {"verify": "admin", "root": "REPO"}])
def test_bad_requests_are_refused_with_a_plain_message(lab, body):
    client, admin, other, repo, svc = lab
    body = {**body, **({"root": str(repo)} if body.get("root") == "REPO" else {})}
    if "root" not in body:
        body["root"] = str(repo)
    r = client.post(f"{CR}/runs", json=body, headers=admin)
    assert r.status_code == 422 and r.json()["detail"], body


def test_run_ids_cannot_reach_other_folders(lab):
    client, admin, other, repo, svc = lab
    for bad in ("..", "x", "20260101-000000-zzzzzz", "%2e%2e"):
        assert client.get(f"{CR}/runs/{bad}", headers=admin).status_code == 404
        assert client.delete(f"{CR}/runs/{bad}", headers=admin).status_code in (404, 405)
