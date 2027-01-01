"""Admin plugin policies (pai.plugins.policies, PAI-PLG-017): "Enabled for new users" and "Ask before each use".

Unit level: the service (fail-closed), the task gate (no grant / pre-approval answers, built-ins too), the dialog
(once only), agent session grants and schedule preflight. HTTP level, on the real app: admin only, new accounts get the
defaults (existing ones untouched), device plugins cannot be on for new users, and every change is audited.
"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from pai.plugins.policies import ADMIN_ASKS_KEY, ASK_EACH_USE_REASON, PluginPolicyService
from pai.security.authorization.decision import AuthorizationDecision, DecisionEffect
from pai.security.consent.models import ConfirmationInfo, ConsentScope
from pai.security.manager import SecurityManager
from pai.tasks.approval_groups import ApprovalGroups
from pai.tasks.manager import TaskManager
from pai.tasks.models import Task, TaskType
from pai.tasks.reading import ReadingApprovals

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.server.factory import create_application

API = "/api/v1"


def _builtin_of(cap: str) -> str | None:
    return "notes" if cap.startswith("notes.") else None


# ---------------------------------------------------------------- service


@pytest.mark.asyncio
async def test_policies_are_stored_and_off_by_default(session_factory):
    svc = PluginPolicyService(session_factory, _builtin_of)
    assert (await svc.get("notes")).ask_each_use is False
    assert await svc.asks_each_use("files", "files.read") is False
    await svc.set("notes", admin_id="a", ask_each_use=True)
    await svc.set("maps", admin_id="a", enabled_for_new_users=True)
    # a built-in capability run by the backend is found through its family
    assert await svc.asks_each_use("builtin", "notes.create") is True
    assert await svc.asks_each_use(None, "notes.create") is True
    assert await svc.asks_each_use("files", "files.read") is False
    assert await svc.new_user_plugins() == ["maps"]
    # a fresh service reads the same rows (they are stored, not only cached)
    again = PluginPolicyService(session_factory, _builtin_of)
    assert (await again.get("notes")).ask_each_use and (await again.get("notes")).updated_by == "a"
    await svc.set("notes", admin_id="a", ask_each_use=False)
    assert await svc.asks_each_use(None, "notes.create") is False


@pytest.mark.asyncio
async def test_an_unreadable_policy_table_makes_every_action_ask():
    def broken():
        raise OperationalError("SELECT plugin_policies", {}, ConnectionRefusedError("database down"))

    svc = PluginPolicyService(broken)  # type: ignore[arg-type]
    assert await svc.asks_each_use("files", "files.read") is True


# ---------------------------------------------------------------- task gate

CTX = SimpleNamespace(
    agent_id=None,
    origin=None,
    source_device_id="d1",
    pre_approved=False,
    allowed_devices=["d1"],
    filesystem_roots=[],
    network_hosts=[],
    user_roles=[],
)


class Store:
    async def save(self, task):
        pass


async def _value(v):
    return v


async def _none(*a, **k):
    return None


def _scope(ctx):
    from pai.security.authorization.context import ScopeContext

    return ScopeContext()


class Policies:
    def __init__(self, asks: bool) -> None:
        self.asks = asks

    async def asks_each_use(self, plugin_id, capability):
        return self.asks


def _manager(asks: bool):
    m = TaskManager.__new__(TaskManager)
    m.store = Store()
    m._pre_approved_ids = set()
    m.plugin_policies = Policies(asks)
    spec = SimpleNamespace(requireConfirmation=False)
    m.authorizer = SimpleNamespace(
        authorize_task=lambda task: _value(m.decision),
        _cap_spec=lambda plugin, cap: (None, spec),
        audit_auto_approved=lambda *a, **k: None,
        record_grant_use=_none,
    )
    m.reading = ReadingApprovals(_none)
    m.groups = ApprovalGroups(_none)
    return m


def _task():
    return Task(name="r", type=TaskType.ONE_SHOT, capability="files.read", user_id="u", device_id="d1", plugin="files")


def _allow(grant=None):
    return AuthorizationDecision(DecisionEffect.ALLOW, "ok", "r", consent_grant_id=grant)


@pytest.mark.asyncio
@pytest.mark.parametrize("grant", [None, "g1"])
async def test_ask_each_use_makes_an_allowed_or_remembered_action_ask(monkeypatch, grant):
    monkeypatch.setattr("pai.tasks.manager.ScopeContext.from_execution_context", _scope)
    m, t = _manager(asks=True), _task()
    await m._mark_admin_asks(t, "files")
    m.decision = _allow(grant)
    await m.apply_authorization(t, m.decision, CTX)
    assert t.requires_confirmation and t.authorization.pending and t.authorization.grant_id is None
    assert t.confirmation_reason == ASK_EACH_USE_REASON


@pytest.mark.asyncio
async def test_ask_each_use_beats_a_pre_approval(monkeypatch):
    monkeypatch.setattr("pai.tasks.manager.ScopeContext.from_execution_context", _scope)
    ctx = SimpleNamespace(**{**CTX.__dict__, "pre_approved": True})
    m, t = _manager(asks=True), _task()
    await m._mark_admin_asks(t, "files")
    m.decision = _allow()
    await m.apply_authorization(t, m.decision, ctx)
    assert t.requires_confirmation and t.authorization.pre_approved is False and t.id not in m._pre_approved_ids


@pytest.mark.asyncio
async def test_without_the_policy_nothing_changes(monkeypatch):
    monkeypatch.setattr("pai.tasks.manager.ScopeContext.from_execution_context", _scope)
    m, t = _manager(asks=False), _task()
    await m._mark_admin_asks(t, "files")
    m.decision = _allow("g1")
    await m.apply_authorization(t, m.decision, CTX)
    assert ADMIN_ASKS_KEY not in t.metadata
    assert not t.requires_confirmation and t.authorization.grant_id == "g1"


@pytest.mark.asyncio
async def test_the_gate_ignores_pre_approval_and_grants_for_an_admin_asked_task():
    m, t = _manager(asks=True), _task()
    t.metadata = {ADMIN_ASKS_KEY: True}
    t.requires_confirmation = True
    t.authorization.pre_approved = True
    asked: list[str] = []
    approved: list[str] = []

    async def find_grant_for_task(task):
        asked.append(task.id)
        return SimpleNamespace(id="g1")

    m.authorizer.find_grant_for_task = find_grant_for_task
    m.authorizer.audit_auto_approved = lambda task, why: approved.append(why)
    m.authorizer.confirmation_info = lambda task: _value(None)

    from pai.tasks.lifecycle import InvalidTaskTransition

    with pytest.raises(InvalidTaskTransition):  # got as far as pausing for the person's answer
        await m._confirm_if_needed(t, asyncio.Event())
    assert asked == [] and approved == []


@pytest.mark.asyncio
async def test_the_dialog_offers_once_only_and_says_why(monkeypatch):
    base = ConfirmationInfo(
        capability="files.read",
        plugin_id="files",
        device_id="d1",
        risk="low",
        allowed_scopes=[ConsentScope.ONCE, ConsentScope.SESSION, ConsentScope.ALWAYS],
        can_bind_params=True,
        agent_tools=["files.list"],
    )

    async def fake(self, **kw):
        return base

    monkeypatch.setattr(SecurityManager, "confirmation_info_for", fake)
    sm = SecurityManager.__new__(SecurityManager)
    task = SimpleNamespace(
        user_id="u",
        plugin="files",
        capability="files.read",
        device_id="d1",
        parameters={},
        confirmation_reason="",
        session_id="s",
        metadata={ADMIN_ASKS_KEY: True, "agent_tools": ["files.list"]},
    )
    info = await SecurityManager.confirmation_info(sm, task)
    assert info.allowed_scopes == [ConsentScope.ONCE] and info.admin_asks_each_use
    assert not info.can_bind_params and info.agent_tools == [] and info.reason == ASK_EACH_USE_REASON
    task.metadata = {}
    plain = await SecurityManager.confirmation_info(sm, task)
    assert ConsentScope.ALWAYS in plain.allowed_scopes and not plain.admin_asks_each_use


@pytest.mark.asyncio
async def test_an_agent_cannot_get_a_session_grant_for_an_admin_asked_plugin(monkeypatch):
    sm = SecurityManager.__new__(SecurityManager)
    sm.plugin_policies = Policies(asks=True)
    built: list[str] = []

    async def info_for(self, **kw):
        built.append(kw["capability"])
        raise AssertionError("must not be reached")

    monkeypatch.setattr(SecurityManager, "confirmation_info_for", info_for)
    task = SimpleNamespace(capability="files.read", metadata={"agent_tools": ["files.read", "files.list"]})

    async def resolve(cap):
        return ("files", None)

    assert await SecurityManager.grant_agent_tools(sm, task, user_id="u", resolve=resolve) == []
    assert built == []


@pytest.mark.asyncio
async def test_a_schedule_refuses_an_admin_asked_plugin():
    from pai.scheduler.validation import ScheduleValidator

    v = ScheduleValidator(
        capability_router=None,
        device_manager=None,
        security_manager=SimpleNamespace(plugin_policies=Policies(asks=True)),
    )
    pre = await v.preflight(
        user_id="u",
        capability="notes.create",
        plugin_id="notes",
        device_id="server",
        executor_id="builtin",
        parameters={},
    )
    assert pre.effect == "deny" and "admin" in pre.reason


# ---------------------------------------------------------------- HTTP


def signup(client, email):
    r = client.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"})
    assert r.status_code in (200, 201), r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}, r.json()["user_id"]


def enabled(client, headers):
    rows = client.get(f"{API}/account/plugins", headers=headers).json()
    items = rows if isinstance(rows, list) else rows.get("plugins", [])
    return {p.get("id") or p.get("plugin_id") for p in items if p.get("enabled") or p.get("is_enabled")}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("policies")))
    with TestClient(app) as client:
        admin, _ = signup(client, "admin@example.com")  # the first account is the admin
        bob, bob_id = signup(client, "bob@example.com")
        audit = app.state.context.orchestrator.security_manager.audit_logger
        yield client, admin, bob, bob_id, audit


def test_only_an_admin_reads_or_changes_a_policy(world):
    client, admin, bob, _, _ = world
    assert client.get(f"{API}/system/plugins/notes/policy", headers=bob).status_code == 403
    assert client.put(f"{API}/system/plugins/notes/policy", json={"ask_each_use": True}, headers=bob).status_code == 403
    assert client.get(f"{API}/system/plugin-policies", headers=bob).status_code == 403
    r = client.get(f"{API}/system/plugins/notes/policy", headers=admin)
    assert r.status_code == 200 and r.json()["builtin"] is True and r.json()["ask_each_use"] is False
    assert client.get(f"{API}/system/plugins/no-such/policy", headers=admin).status_code == 404
    bad = client.put(f"{API}/system/plugins/notes/policy", json={"ask_each_use": True, "x": 1}, headers=admin)
    assert bad.status_code == 422


def test_new_accounts_get_the_default_plugins_and_existing_ones_do_not(world):
    client, admin, bob, _, audit = world
    before = enabled(client, bob)
    r = client.put(f"{API}/system/plugins/notes/policy", json={"enabled_for_new_users": True}, headers=admin)
    assert r.status_code == 200 and r.json()["enabled_for_new_users"] is True
    assert enabled(client, bob) == before  # existing account untouched
    carol, _ = signup(client, "carol@example.com")
    assert "notes" in enabled(client, carol)
    made = client.post(
        f"{API}/system/users", json={"email": "dan@example.com", "password": "correct-horse-1"}, headers=admin
    )
    assert made.status_code == 201 and made.json()["plugins_enabled"] == ["notes"]
    events = [e for e in audit.repository.query(limit=1000) if e.event_type.value == "plugin_policy_changed"]
    assert events and events[-1].plugin_id == "notes" and events[-1].metadata["enabled_for_new_users"] is True
    client.put(f"{API}/system/plugins/notes/policy", json={"enabled_for_new_users": False}, headers=admin)
    erin, _ = signup(client, "erin@example.com")
    assert "notes" not in enabled(client, erin)


def test_a_device_plugin_cannot_be_on_for_new_users_but_can_ask_each_use(world):
    client, admin, _, _, _ = world
    pm = client.app.state.context.orchestrator.plugin_manager
    device_plugin = next((p.id for p in pm.get_catalog() if p.id and not pm.is_builtin_plugin(p.id)), None)
    if device_plugin is None:
        pytest.skip("no device plugin in the test catalog")
    r = client.put(f"{API}/system/plugins/{device_plugin}/policy", json={"enabled_for_new_users": True}, headers=admin)
    assert r.status_code == 422
    r = client.put(f"{API}/system/plugins/{device_plugin}/policy", json={"ask_each_use": True}, headers=admin)
    assert r.status_code == 200 and r.json()["ask_each_use"] is True and r.json()["builtin"] is False
    listed = {p["plugin_id"] for p in client.get(f"{API}/system/plugin-policies", headers=admin).json()}
    assert device_plugin in listed
