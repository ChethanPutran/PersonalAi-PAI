"""Taint tracking for task references (planning/taint.py, DAGScheduler, TaskManager, ConfirmationInfo)."""

import asyncio
import uuid
from types import SimpleNamespace

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.planning.taint import TAINTED_INPUTS_KEY, mark_inputs, output_untrusted, tainted_inputs
from pai.security.authorization.decision import AuthorizationDecision, DecisionEffect
from pai.security.consent.models import ConsentScope
from pai.security.manager import SecurityManager
from pai.tasks.approval_groups import ApprovalGroups
from pai.tasks.manager import TaskManager
from pai.tasks.models import Task, TaskResult, TaskType
from pai.tasks.reading import ReadingApprovals


def ref(task, path=""):
    return {"$ref": {"task": task, **({"path": path} if path else {})}}


# ---------------------------------------------------------------- pure rules


def test_outside_content_is_untrusted_by_default_and_own_system_data_is_trusted():
    for cap in (
        "web.search",
        "browser.navigate",
        "files.read",
        "clipboard.read",
        "notifications.read",
        "memory.search",
        "llm_reason",
        "some.new.capability",
        None,
    ):
        assert output_untrusted(cap), cap
    for cap in ("calc.eval", "time.now", "device.info", "task.list", "schedule.list", "computer.apps.list"):
        assert not output_untrusted(cap), cap


def test_only_parameters_read_from_a_tainted_task_are_marked():
    inputs = [{"param": "a", "from_task": "t1"}, {"param": "b", "from_task": "t2"}]
    assert tainted_inputs(inputs, {"t1"}) == ["a"] and tainted_inputs(inputs, set()) == []
    marked = mark_inputs(inputs, {"t2"})
    assert marked[1]["untrusted"] is True and "untrusted" not in marked[0] and "untrusted" not in inputs[1]


# ---------------------------------------------------------------- scheduler


class FakeBus:
    async def publish(self, *a, **k):
        pass


class FakeTM:
    def __init__(self, outputs):
        self.outputs, self.ran = outputs, {}

    def is_initialized(self):
        return True

    async def run(self, spec, context, wait=True):
        self.ran[spec.id] = spec
        return TaskResult(task_id=str(uuid.uuid4()), success=True, output=self.outputs.get(spec.id))


def _go(specs, tm, taint=True):
    dag = DAGScheduler(event_bus=FakeBus(), task_manager=tm)
    dag.task_references = True
    dag.taint_tracking = taint
    return asyncio.run(asyncio.wait_for(dag.execute(specs, ExecutionContext(user_id="u", session_id="s")), timeout=5))


def test_a_value_from_a_web_search_marks_the_task_that_reads_it():
    tm = FakeTM({"a": {"text": "hello"}})
    _go(
        [
            TaskSpec(id="a", capability="web.search", parameters={"query": "q"}),
            TaskSpec(id="b", capability="files.write", parameters={"path": "/p", "content": ref("a", "/text")}),
        ],
        tm,
    )
    assert tm.ran["b"].metadata[TAINTED_INPUTS_KEY] == ["content"]
    assert TAINTED_INPUTS_KEY not in (tm.ran["a"].metadata or {})


def test_a_value_from_a_trusted_task_is_not_marked():
    tm = FakeTM({"a": {"value": 4}})
    _go(
        [
            TaskSpec(id="a", capability="calc.eval", parameters={"expression": "2+2"}),
            TaskSpec(id="b", capability="files.write", parameters={"path": "/p", "content": ref("a", "/value")}),
        ],
        tm,
    )
    assert TAINTED_INPUTS_KEY not in (tm.ran["b"].metadata or {})


def test_taint_follows_the_chain_even_through_a_trusted_step():
    tm = FakeTM({"a": {"text": "x"}, "b": {"value": 1}})
    _go(
        [
            TaskSpec(id="a", capability="web.search", parameters={"query": "q"}),
            TaskSpec(id="b", capability="calc.eval", parameters={"expression": ref("a", "/text")}),
            TaskSpec(id="c", capability="files.write", parameters={"path": "/p", "content": ref("b", "/value")}),
        ],
        tm,
    )
    assert tm.ran["c"].metadata[TAINTED_INPUTS_KEY] == ["content"]


def test_a_literal_parameter_is_never_marked_even_after_a_tainted_task():
    tm = FakeTM({"a": {"text": "x"}})
    _go(
        [
            TaskSpec(id="a", capability="web.search", parameters={"query": "q"}),
            TaskSpec(id="b", capability="files.write", parameters={"path": "/p", "content": "mine"}, depends_on=["a"]),
        ],
        tm,
    )
    assert TAINTED_INPUTS_KEY not in (tm.ran["b"].metadata or {})


def test_the_switch_turns_tracking_off():
    tm = FakeTM({"a": {"text": "x"}})
    _go(
        [
            TaskSpec(id="a", capability="web.search", parameters={"query": "q"}),
            TaskSpec(id="b", capability="files.write", parameters={"path": "/p", "content": ref("a", "/text")}),
        ],
        tm,
        taint=False,
    )
    assert TAINTED_INPUTS_KEY not in (tm.ran["b"].metadata or {})


# ---------------------------------------------------------------- approval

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


def _scope(ctx):
    from pai.security.authorization.context import ScopeContext

    return ScopeContext()


def _manager(*, requires_confirmation=True):
    m = TaskManager.__new__(TaskManager)
    m.store = Store()
    m._pre_approved_ids = set()
    spec = SimpleNamespace(requireConfirmation=requires_confirmation)
    m.authorizer = SimpleNamespace(
        authorize_task=lambda task: _async_value(m.decision),
        _cap_spec=lambda plugin, cap: (None, spec),
        audit_auto_approved=lambda *a, **k: None,
        record_grant_use=_async_none,
    )
    m.reading = ReadingApprovals(_async_none)
    m.groups = ApprovalGroups(lambda *_: None)
    return m


async def _async_none(*a, **k):
    return None


async def _async_value(v):
    return v


def _task(tainted):
    meta = {TAINTED_INPUTS_KEY: ["content"]} if tainted else {}
    return Task(name="w", type=TaskType.ONE_SHOT, capability="files.write", user_id="u", device_id="d1", metadata=meta)


def _allow(grant=None):
    return AuthorizationDecision(DecisionEffect.ALLOW, "ok", "r", consent_grant_id=grant)


@pytest.mark.asyncio
async def test_a_remembered_approval_does_not_cover_a_tainted_value(monkeypatch):
    monkeypatch.setattr("pai.tasks.manager.ScopeContext.from_execution_context", _scope)
    m, t = _manager(), _task(tainted=True)
    m.decision = _allow("g1")
    await m.apply_authorization(t, m.decision, CTX)
    assert t.requires_confirmation and t.authorization.pending and t.authorization.grant_id is None
    assert "content" in t.confirmation_reason and "someone else" in t.confirmation_reason


@pytest.mark.asyncio
async def test_the_same_grant_still_works_without_taint(monkeypatch):
    monkeypatch.setattr("pai.tasks.manager.ScopeContext.from_execution_context", _scope)
    m, t = _manager(), _task(tainted=False)
    m.decision = _allow("g1")
    await m.apply_authorization(t, m.decision, CTX)
    assert not t.requires_confirmation and t.authorization.grant_id == "g1"


@pytest.mark.asyncio
async def test_pre_approval_does_not_cover_a_tainted_value(monkeypatch):
    monkeypatch.setattr("pai.tasks.manager.ScopeContext.from_execution_context", _scope)
    ctx = SimpleNamespace(**{**CTX.__dict__, "pre_approved": True})
    m, t = _manager(), _task(tainted=True)
    m.decision = _allow()
    await m.apply_authorization(t, m.decision, ctx)
    assert t.requires_confirmation and t.id not in m._pre_approved_ids
    assert t.authorization.pre_approved is False  # ISS-0016: the stored flag must not carry a pre-approval either


@pytest.mark.asyncio
async def test_an_action_that_never_asks_is_not_made_to_ask(monkeypatch):
    monkeypatch.setattr("pai.tasks.manager.ScopeContext.from_execution_context", _scope)
    ctx = SimpleNamespace(**{**CTX.__dict__, "pre_approved": True})
    m, t = _manager(requires_confirmation=False), _task(tainted=True)
    m.decision = _allow()
    await m.apply_authorization(t, m.decision, ctx)
    assert not t.requires_confirmation


@pytest.mark.asyncio
async def test_the_gate_skips_standing_grants_for_a_tainted_task():
    m, t = _manager(), _task(tainted=True)
    t.requires_confirmation = True
    asked = []

    async def find_grant_for_task(task):
        asked.append(task.id)
        return SimpleNamespace(id="g1")

    m.authorizer.find_grant_for_task = find_grant_for_task
    m.authorizer.confirmation_info = lambda task: _async_value(None)

    from pai.tasks.lifecycle import InvalidTaskTransition

    with pytest.raises(InvalidTaskTransition):  # got as far as pausing for the person's answer
        await m._confirm_if_needed(t, asyncio.Event())
    assert asked == []


@pytest.mark.asyncio
async def test_the_dialog_offers_once_only_for_a_tainted_task(monkeypatch):
    from pai.security.consent.models import ConfirmationInfo

    base = ConfirmationInfo(
        capability="files.write",
        plugin_id="files",
        device_id="d1",
        risk="high",
        allowed_scopes=[ConsentScope.ONCE, ConsentScope.SESSION],
        can_bind_params=True,
    )

    async def fake(self, **kw):
        return base

    monkeypatch.setattr(SecurityManager, "confirmation_info_for", fake)
    sm = SecurityManager.__new__(SecurityManager)
    task = SimpleNamespace(
        user_id="u",
        plugin="files",
        capability="files.write",
        device_id="d1",
        parameters={},
        confirmation_reason="",
        session_id="s",
        metadata={TAINTED_INPUTS_KEY: ["content"]},
    )
    info = await SecurityManager.confirmation_info(sm, task)
    assert (
        info.allowed_scopes == [ConsentScope.ONCE] and info.untrusted_inputs == ["content"] and not info.can_bind_params
    )
    task.metadata = {}
    plain = await SecurityManager.confirmation_info(sm, task)
    assert ConsentScope.SESSION in plain.allowed_scopes and plain.untrusted_inputs == []
