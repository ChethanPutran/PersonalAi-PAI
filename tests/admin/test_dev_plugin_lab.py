"""Plugin Lab (PAI-PLG-014): dev-only gate, manifest detail, invoke wrapper and the LLM-test verdict."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config  # noqa: E402

from pai.server.factory import create_application  # noqa: E402
from tests.server.test_account_and_remote_access_api import add_device, signup  # noqa: E402

LAB = "/api/v1/system/dev/plugins"


def _app(tmp_path_factory, *, dev_tools, environment="development"):
    cfg = isolated_config(tmp_path_factory.mktemp("lab"))
    cfg.admin.dev_tools = dev_tools
    cfg.app.environment = environment
    return create_application(cfg)


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    app = _app(tmp_path_factory, dev_tools=True)
    with TestClient(app) as client:
        admin = signup(client, "admin-lab@example.com")        # the first user is the admin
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
        return {"status": "completed", "task_id": "t1", "device_id": kw.get("device_id"), "executor_id": "device", "result": {"ok": 1}}

    monkeypatch.setattr(app.state.context.orchestrator, "execute_action", fake_execute)
    required = (spec["parameters"] or {}).get("required") or []
    if required:   # missing required parameters -> schema issues, nothing executed
        bad = client.post(f"{LAB}/{plugin_id}/invoke", headers=admin, json={"capability": cap, "parameters": {}})
        assert bad.status_code == 422 and bad.json()["detail"]["issues"] and not calls
    # someone else's device is "not found"
    dev = add_device(client, other)
    r = client.post(f"{LAB}/{plugin_id}/invoke", headers=admin,
                    json={"capability": cap, "parameters": _minimal(spec), "device_id": dev})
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
        return {"status": "completed", "task_id": "t9", "device_id": None, "executor_id": "device:x", "result": {"entries": ["a"]}}

    monkeypatch.setattr(app.state.context.orchestrator, "execute_action", fake_execute)
    r = client.post(f"{LAB}/files_server/invoke", headers=admin, json={"capability": cap["id"], "parameters": _minimal(cap)})
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "completed" and run["result"] == {"entries": ["a"]} and run["executor_id"] == "device:x"
    assert run["trace_id"].startswith("devlab-") and seen["request_id"] == run["trace_id"]
    assert seen["capability"] == cap["id"] and "source_device_id" not in seen      # counts as "from outside"
    assert client.get(f"{LAB}/runs", headers=admin).json()["runs"][0]["trace_id"] == run["trace_id"]


def test_instant_completion_without_an_executor_is_flagged(lab, monkeypatch):
    app, client, admin, _ = lab
    pm = app.state.context.orchestrator.plugin_manager
    manifest = pm.get_manifest("files_server", pm.get_plugin("files_server").version).model_dump(mode="json", by_alias=True)
    cap = manifest["capabilities"][0]

    async def fake_execute(**kw):
        return {"status": "completed", "result": {}}

    monkeypatch.setattr(app.state.context.orchestrator, "execute_action", fake_execute)
    run = client.post(f"{LAB}/files_server/invoke", headers=admin, json={"capability": cap["id"], "parameters": _minimal(cap)}).json()
    assert any("did not run anything" in w for w in run["warnings"])


def test_ask_plan_only_reports_used_outside_and_expected(lab, monkeypatch):
    app, client, admin, _ = lab
    orch = app.state.context.orchestrator
    caps = app.state.context.orchestrator.plugin_manager.get_plugin("files_server").capabilities
    seen = {}

    async def fake_plan(goal, ctx=None):
        seen["goal"] = goal
        tasks = [SimpleNamespace(id="t1", capability=caps[0], parameters={}, depends_on=[]),
                 SimpleNamespace(id="t2", capability="notes.create", parameters={}, depends_on=["t1"])]
        return SimpleNamespace(id="p1", goal=goal, status="verified", metadata={}, verification_issues=[], tasks=tasks)

    monkeypatch.setattr(orch.planner, "create_plan", fake_plan)
    r = client.post(f"{LAB}/ask", headers=admin,
                    json={"prompt": "list my files", "plugin_id": "files_server", "expected_capability": caps[0]})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["mode"] == "plan_only" and b["capabilities_used"] == [caps[0], "notes.create"]
    assert b["outside_plugin"] == ["notes.create"] and b["matched_expected"] is True
    assert "Developer test" in seen["goal"] and caps[0] in seen["goal"]
    assert client.post(f"{LAB}/ask", headers=admin, json={"prompt": "x", "plugin_id": "nope"}).status_code == 404


def test_ask_real_run_uses_the_orchestrator(lab, monkeypatch):
    app, client, admin, _ = lab
    orch = app.state.context.orchestrator
    seen = {}

    async def fake_run(**kw):
        seen.update(kw)
        return {"status": "completed", "results": [{"capability": "chat.reply", "status": "completed", "reply": "hello"}]}

    monkeypatch.setattr(orch, "run", fake_run)
    b = client.post(f"{LAB}/ask", headers=admin, json={"prompt": "hi", "plan_only": False}).json()
    assert b["mode"] == "run" and b["reply"] == "hello" and b["trace_id"] == seen["request_id"]
