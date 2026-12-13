"""Plugin Lab (PAI-PLG-014): dev-only gate, manifest detail, invoke wrapper and the LLM-test verdict."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.server.factory import create_application
from tests.server.test_account_and_remote_access_api import add_device, signup

LAB = "/api/v1/system/dev/plugins"


def _app(tmp_path_factory, *, dev_tools, environment="development"):
    cfg = isolated_config(tmp_path_factory.mktemp("lab"))
    cfg.admin.dev_tools = dev_tools
    cfg.admin.history_dir = str(cfg.logging.log_dir.parent / "admin_history")  # the saved cases live here
    cfg.app.environment = environment
    return create_application(cfg)


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    app = _app(tmp_path_factory, dev_tools=True)
    with TestClient(app) as client:
        admin = signup(client, "admin-lab@example.com")  # the first user is the admin
        other = signup(client, "user-lab@example.com")
        yield app, client, admin, other


def _minimal(spec):
    """Smallest valid parameters for a capability (required ones only, by type)."""
    params = spec.get("parameters") or {}
    props = params.get("properties") or {}
    fill = {"string": "x", "integer": 1, "number": 1, "boolean": True, "array": [], "object": {}}
    out = {}
    for k in params.get("required") or []:
        p = props[k]
        out[k] = (p.get("enum") or [None])[0] if p.get("enum") else fill.get(p.get("type"), "x")
    return out


def _plugin_with_capability(client, admin):
    cat = client.get("/api/v1/system/plugins", headers=admin).json()
    p = next(p for p in cat if p["id"] == "files_server")
    return p["id"], p["capabilities"][0]


@pytest.mark.parametrize("dev_tools,environment", [(False, "development"), (True, "production"), (False, "production")])
def test_every_route_is_404_unless_dev_switch_and_development(tmp_path_factory, dev_tools, environment):
    app = _app(tmp_path_factory, dev_tools=dev_tools, environment=environment)
    with TestClient(app) as client:
        admin = signup(client, "a@example.com")
        assert client.get(f"{LAB}/files_server", headers=admin).status_code == 404
        assert client.get(f"{LAB}/runs", headers=admin).status_code == 404
        assert client.post(f"{LAB}/files_server/invoke", json={"capability": "x"}, headers=admin).status_code == 404
        assert client.post(f"{LAB}/ask", json={"prompt": "hi"}, headers=admin).status_code == 404
        assert client.get("/api/v1/admin/overview", headers=admin).json()["dev_tools_enabled"] is False


def test_overview_reports_the_lab_and_non_admins_are_refused(lab):
    _, client, admin, other = lab
    assert client.get("/api/v1/admin/overview", headers=admin).json()["dev_tools_enabled"] is True
    assert client.get(f"{LAB}/files_server", headers=other).status_code == 403
    assert client.get(f"{LAB}/runs", headers=other).status_code == 403
    assert client.get(f"{LAB}/files_server").status_code in (401, 403)


def test_detail_returns_the_full_manifest_and_installs(lab):
    _, client, admin, _ = lab
    d = client.get(f"{LAB}/files_server", headers=admin)
    assert d.status_code == 200, d.text
    body = d.json()
    assert body["info"]["id"] == "files_server" and body["manifest"]["id"] == "files_server"
    ids = [c["id"] for c in body["capabilities"]]
    assert ids and ids == [c["id"] for c in body["manifest"]["capabilities"]]
    assert all("risk" in c and "parameters" in c for c in body["capabilities"])
    assert body["installs"] == [] and isinstance(body["issues"], list)
    assert client.get(f"{LAB}/no_such_plugin", headers=admin).status_code == 404


def test_invoke_checks_capability_schema_and_device_ownership(lab, monkeypatch):
    app, client, admin, other = lab
    plugin_id, cap = _plugin_with_capability(client, admin)
    detail = client.get(f"{LAB}/{plugin_id}", headers=admin).json()
    spec = next(c for c in detail["capabilities"] if c["id"] == cap)

    # not a capability of this plugin
    assert client.post(f"{LAB}/{plugin_id}/invoke", json={"capability": "notes.list"}, headers=admin).status_code == 400
    # wrong parameter type -> schema issues, nothing executed
    calls = []

    async def fake_execute(**kw):
        calls.append(kw)
        return {
            "status": "completed",
            "task_id": "t1",
            "device_id": kw.get("device_id"),
            "executor_id": "device",
            "result": {"ok": 1},
        }

    monkeypatch.setattr(app.state.context.orchestrator, "execute_action", fake_execute)
    required = (spec["parameters"] or {}).get("required") or []
    if required:  # missing required parameters -> schema issues, nothing executed
        bad = client.post(f"{LAB}/{plugin_id}/invoke", headers=admin, json={"capability": cap, "parameters": {}})
        assert bad.status_code == 422 and bad.json()["detail"]["issues"] and not calls
    # someone else's device is "not found"
    dev = add_device(client, other)
    r = client.post(
        f"{LAB}/{plugin_id}/invoke",
        headers=admin,
        json={"capability": cap, "parameters": _minimal(spec), "device_id": dev},
    )
    assert r.status_code == 404, r.text
    assert not any(c.get("device_id") == dev for c in calls)


def test_invoke_goes_through_execute_action_and_is_recorded(lab, monkeypatch):
    app, client, admin, _ = lab
    pm = app.state.context.orchestrator.plugin_manager
    info = pm.get_plugin("files_server")
    manifest = pm.get_manifest("files_server", info.version).model_dump(mode="json", by_alias=True, exclude_none=True)
    cap = manifest["capabilities"][0]
    seen = {}

    async def fake_execute(**kw):
        seen.update(kw)
        return {
            "status": "completed",
            "task_id": "t9",
            "device_id": None,
            "executor_id": "device:x",
            "result": {"entries": ["a"]},
        }

    monkeypatch.setattr(app.state.context.orchestrator, "execute_action", fake_execute)
    r = client.post(
        f"{LAB}/files_server/invoke", headers=admin, json={"capability": cap["id"], "parameters": _minimal(cap)}
    )
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "completed" and run["result"] == {"entries": ["a"]} and run["executor_id"] == "device:x"
    assert run["trace_id"].startswith("devlab-") and seen["request_id"] == run["trace_id"]
    assert seen["capability"] == cap["id"] and "source_device_id" not in seen  # counts as "from outside"
    assert client.get(f"{LAB}/runs", headers=admin).json()["runs"][0]["trace_id"] == run["trace_id"]


def test_instant_completion_without_an_executor_is_flagged(lab, monkeypatch):
    app, client, admin, _ = lab
    pm = app.state.context.orchestrator.plugin_manager
    manifest = pm.get_manifest("files_server", pm.get_plugin("files_server").version).model_dump(
        mode="json", by_alias=True
    )
    cap = manifest["capabilities"][0]

    async def fake_execute(**kw):
        return {"status": "completed", "result": {}}

    monkeypatch.setattr(app.state.context.orchestrator, "execute_action", fake_execute)
    run = client.post(
        f"{LAB}/files_server/invoke", headers=admin, json={"capability": cap["id"], "parameters": _minimal(cap)}
    ).json()
    assert any("did not run anything" in w for w in run["warnings"])


def test_ask_plan_only_reports_used_outside_and_expected(lab, monkeypatch):
    app, client, admin, _ = lab
    orch = app.state.context.orchestrator
    caps = app.state.context.orchestrator.plugin_manager.get_plugin("files_server").capabilities
    seen = {}

    async def fake_plan(goal, ctx=None):
        seen["goal"], seen["ctx"] = goal, ctx
        tasks = [
            SimpleNamespace(id="t1", capability=caps[0], parameters={}, depends_on=[]),
            SimpleNamespace(id="t2", capability="notes.create", parameters={}, depends_on=["t1"]),
        ]
        return SimpleNamespace(id="p1", goal=goal, status="verified", metadata={}, verification_issues=[], tasks=tasks)

    monkeypatch.setattr(orch.planner, "create_plan", fake_plan)
    r = client.post(
        f"{LAB}/ask",
        headers=admin,
        json={"prompt": "list my files", "plugin_id": "files_server", "expected_capability": caps[0]},
    )
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["mode"] == "plan_only" and b["capabilities_used"] == [caps[0], "notes.create"]
    assert b["outside_plugin"] == ["notes.create"] and b["matched_expected"] is True
    assert seen["goal"] == "list my files"  # the prompt is not touched ...
    assert seen["ctx"]["only_capabilities"] == list(caps) and b["restricted"]  # ... the planner is really filtered
    free = client.post(
        f"{LAB}/ask", headers=admin, json={"prompt": "x", "plugin_id": "files_server", "restrict": False}
    ).json()
    assert "only_capabilities" not in seen["ctx"] and not free["restricted"]
    assert client.post(f"{LAB}/ask", headers=admin, json={"prompt": "x", "plugin_id": "nope"}).status_code == 404


def test_ask_real_run_uses_the_orchestrator(lab, monkeypatch):
    app, client, admin, _ = lab
    orch = app.state.context.orchestrator
    seen = {}

    async def fake_run(**kw):
        seen.update(kw)
        return {
            "status": "completed",
            "results": [{"capability": "chat.reply", "status": "completed", "reply": "hello"}],
        }

    monkeypatch.setattr(orch, "run", fake_run)
    b = client.post(f"{LAB}/ask", headers=admin, json={"prompt": "hi", "plan_only": False}).json()
    assert b["mode"] == "run" and b["reply"] == "hello" and b["trace_id"] == seen["request_id"]


def _first_cap(app):
    pm = app.state.context.orchestrator.plugin_manager
    return pm.get_manifest("files_server", pm.get_plugin("files_server").version).model_dump(
        mode="json", by_alias=True
    )["capabilities"][0]


def test_background_run_shows_live_progress_then_the_result(lab, monkeypatch):
    import asyncio
    import time

    app, client, admin, _ = lab
    cap = _first_cap(app)
    gate = {}

    async def slow_execute(**kw):
        gate["seen"] = kw
        await asyncio.sleep(1.2)
        return {"status": "completed", "task_id": "t7", "executor_id": "device:x", "result": {"done": True}}

    monkeypatch.setattr(app.state.context.orchestrator, "execute_action", slow_execute)
    r = client.post(
        f"{LAB}/files_server/invoke/start", headers=admin, json={"capability": cap["id"], "parameters": _minimal(cap)}
    )
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "running" and run["run_id"].startswith("run-") and run["result"] is None
    mid = client.get(f"{LAB}/runs/{run['run_id']}", headers=admin).json()
    assert mid["status"] == "running"
    for _ in range(40):
        done = client.get(f"{LAB}/runs/{run['run_id']}", headers=admin).json()
        if done["status"] != "running":
            break
        time.sleep(0.2)
    assert done["status"] == "completed" and done["result"] == {"done": True} and done["live"] is None
    assert done["task_id"] == "t7" and done["trace_id"] == gate["seen"]["request_id"]
    assert client.get(f"{LAB}/runs/nope", headers=admin).status_code == 404


def test_live_view_reads_the_task_while_it_runs(lab, monkeypatch):
    import asyncio
    import time

    app, client, admin, _ = lab
    cap = _first_cap(app)
    from pai.tasks.models import Task, TaskStatus

    fake_task = Task(
        id="t-live",
        name="live",
        capability=cap["id"],
        status=TaskStatus.RUNNING,
        device_id="dev1",
        executor_id="device:dev1",
    )

    async def list_tasks(**kw):
        return [fake_task]

    async def slow_execute(**kw):
        await asyncio.sleep(1.6)
        return {"status": "completed", "result": {}}

    monkeypatch.setattr(app.state.context.orchestrator.task_manager, "list", list_tasks)
    monkeypatch.setattr(app.state.context.orchestrator, "execute_action", slow_execute)
    run = client.post(
        f"{LAB}/files_server/invoke/start", headers=admin, json={"capability": cap["id"], "parameters": _minimal(cap)}
    ).json()
    live = None
    for _ in range(20):
        live = client.get(f"{LAB}/runs/{run['run_id']}", headers=admin).json()["live"]
        if live and live.get("task_id"):
            break
        time.sleep(0.2)
    assert (
        live
        and live["task_id"] == "t-live"
        and live["task_status"] == "running"
        and live["executor_id"] == "device:dev1"
    )


def test_a_running_run_can_be_cancelled_and_a_finished_one_cannot(lab, monkeypatch):
    import asyncio
    import time

    app, client, admin, _ = lab
    cap = _first_cap(app)
    cancelled = []

    async def forever(**kw):
        await asyncio.sleep(30)

    async def cancel(task_id, reason=None):
        cancelled.append(task_id)

    monkeypatch.setattr(app.state.context.orchestrator, "execute_action", forever)
    monkeypatch.setattr(app.state.context.orchestrator.task_manager, "cancel", cancel)
    run = client.post(
        f"{LAB}/files_server/invoke/start",
        headers=admin,
        json={"capability": cap["id"], "parameters": _minimal(cap), "timeout_seconds": 1},
    ).json()
    # no task known yet -> nothing to cancel
    assert client.post(f"{LAB}/runs/{run['run_id']}/cancel", headers=admin).status_code == 409
    for _ in range(30):
        done = client.get(f"{LAB}/runs/{run['run_id']}", headers=admin).json()
        if done["status"] != "running":
            break
        time.sleep(0.2)
    assert done["status"] == "waiting" and "approve it in the app" in done["error"]
    assert client.post(f"{LAB}/runs/{run['run_id']}/cancel", headers=admin).status_code == 409


def test_saved_cases_are_stored_judged_and_deleted(lab, monkeypatch):
    app, client, admin, other = lab
    orch = app.state.context.orchestrator
    caps = list(orch.plugin_manager.get_plugin("files_server").capabilities)
    plans = {"find my logs": [caps[0]], "wrong": ["notes.create"], "nothing": []}

    async def fake_plan(goal, ctx=None):
        tasks = [
            SimpleNamespace(id=f"t{i}", capability=c, parameters={}, depends_on=[]) for i, c in enumerate(plans[goal])
        ]
        return SimpleNamespace(id="p", goal=goal, status="verified", metadata={}, verification_issues=[], tasks=tasks)

    monkeypatch.setattr(orch.planner, "create_plan", fake_plan)

    def mk(**b):
        return client.post(f"{LAB}/files_server/cases", headers=admin, json=b)

    ok = mk(name="logs", prompt="find my logs", expected_capability=caps[0]).json()
    bad = mk(prompt="wrong", expected_capability=caps[0]).json()
    free = mk(prompt="nothing").json()
    assert ok["id"].startswith("case-") and ok["last_result"] is None and bad["name"] == "wrong"
    assert mk(prompt="  ").status_code == 422
    assert mk(prompt="x", expected_capability="notes.create").status_code == 422  # not this plugin's capability
    assert client.post(f"{LAB}/nope/cases", headers=admin, json={"prompt": "x"}).status_code == 404
    assert client.get(f"{LAB}/files_server/cases", headers=other).status_code == 403
    assert len(client.get(f"{LAB}/files_server/cases", headers=admin).json()["cases"]) >= 3

    out = client.post(
        f"{LAB}/files_server/cases/run", headers=admin, json={"case_ids": [ok["id"], bad["id"], free["id"]]}
    ).json()
    by = {r["case_id"]: r for r in out["results"]}
    assert by[ok["id"]]["passed"] is True and by[bad["id"]]["passed"] is False and by[free["id"]]["passed"] is False
    assert by[bad["id"]]["capabilities_used"] == ["notes.create"] and by[bad["id"]]["outside_plugin"] == [
        "notes.create"
    ]
    assert out["passed"] == 1 and out["total"] == 3
    stored = {c["id"]: c for c in client.get(f"{LAB}/files_server/cases", headers=admin).json()["cases"]}
    assert stored[ok["id"]]["last_result"]["passed"] is True and "plan" not in stored[ok["id"]]["last_result"]

    for c in (ok, bad, free):
        assert client.delete(f"{LAB}/cases/{c['id']}", headers=admin).status_code == 204
    assert client.delete(f"{LAB}/cases/{ok['id']}", headers=admin).status_code == 404
