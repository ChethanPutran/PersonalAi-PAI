"""The confirmation gate shows up in the trace: how it was resolved and how long the person took."""

import asyncio
from types import SimpleNamespace

import pytest

from pai.tasks.approval_groups import ApprovalGroups
from pai.tasks.manager import TaskManager
from pai.tasks.models import Task, TaskStatus, TaskType
from pai.tasks.reading import ReadingApprovals
from pai_trace.store import TraceStore
from pai_trace.tracer import Tracer, get_tracer, set_tracer


@pytest.fixture(autouse=True)
def _restore_tracer():
    before = get_tracer()
    yield
    set_tracer(before)


class _Store:
    async def save(self, task):
        return task


async def _none(*a, **k):
    return None


def _manager(**auth):
    m = TaskManager.__new__(TaskManager)
    m.store = _Store()
    m._publish = _none
    m._emit = lambda *a, **k: None
    m.authorizer = SimpleNamespace(audit_auto_approved=lambda *a, **k: None, record_grant_use=_none, **auth)
    m.reading = ReadingApprovals(_none)
    m.groups = ApprovalGroups(lambda *_: None)
    return m


def _task(requires=True, pre_approved=False):
    t = Task(name="shot", type=TaskType.ONE_SHOT, capability="camera.capture", user_id="u", device_id="d1")
    t.requires_confirmation = requires
    t.confirmation_reason = "Take a photo"
    t.authorization.pre_approved = pre_approved
    t.status = TaskStatus.RUNNING
    return t


def _store():
    store = TraceStore(persist_dir=None)
    set_tracer(Tracer(store))
    return store


def _confirm(store):
    return [e for e in store.get_trace("tr") if e.kind == "span.end" and e.name == "task.confirm"]


async def test_no_span_when_the_task_needs_no_confirmation():
    store = _store()
    with get_tracer().start_trace("run", trace_id="tr"):
        await _manager()._confirm_if_needed(_task(requires=False), asyncio.Event())
    assert _confirm(store) == []


async def test_a_pre_approval_is_recorded_as_such():
    store = _store()
    with get_tracer().start_trace("run", trace_id="tr"):
        await _manager()._confirm_if_needed(_task(pre_approved=True), asyncio.Event())
    (ev,) = _confirm(store)
    assert (
        ev.attributes["outcome"] == "pre_approved"
        and ev.attributes["capability"] == "camera.capture"
        and ev.error is None
    )


async def test_a_standing_grant_is_recorded_with_its_id():
    store = _store()
    m = _manager(find_grant_for_task=lambda task: _value(SimpleNamespace(id="g1")))
    with get_tracer().start_trace("run", trace_id="tr"):
        await m._confirm_if_needed(_task(), asyncio.Event())
    (ev,) = _confirm(store)
    assert ev.attributes["outcome"] == "grant" and ev.attributes["grant_id"] == "g1"


async def _value(v):
    return v


async def test_asking_the_person_records_the_wait_and_the_approval():
    store = _store()
    m = _manager(confirmation_info=lambda task: _value(None))
    ev_ = asyncio.Event()

    async def person():
        await asyncio.sleep(0.05)
        ev_.set()

    with get_tracer().start_trace("run", trace_id="tr"):
        await asyncio.gather(m._confirm_if_needed(_task(), ev_), person())
    (ev,) = _confirm(store)
    assert ev.attributes["outcome"] == "approved" and ev.attributes["wait_ms"] >= 40 and ev.error is None


async def test_cancelling_while_waiting_is_recorded_as_cancelled():
    store = _store()
    m = _manager(confirmation_info=lambda task: _value(None))
    with get_tracer().start_trace("run", trace_id="tr"):
        job = asyncio.ensure_future(m._confirm_if_needed(_task(), asyncio.Event()))
        await asyncio.sleep(0.05)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
    (ev,) = _confirm(store)
    assert ev.attributes["outcome"] == "cancelled"


async def test_answering_announces_that_the_prompt_is_resolved_so_other_screens_close_it():
    """approve on the phone -> the web/voice dialogs close; deny (cancel) too."""
    sent = []
    m = _manager(confirmation_info=lambda task: _value(None))
    m._emit = lambda event_type, data: sent.append((getattr(event_type, "value", event_type), data))
    task = _task()
    task.session_id = "chat1"
    ev_ = asyncio.Event()

    async def person():
        await asyncio.sleep(0.02)
        ev_.set()

    await asyncio.gather(m._confirm_if_needed(task, ev_), person())
    kinds = [k for k, _ in sent]
    assert kinds == ["task.confirmation_requested", "task.confirmation_resolved"]
    assert sent[1][1]["outcome"] == "approved" and sent[1][1]["session_id"] == "chat1" and sent[1][1]["user_id"] == "u"

    sent.clear()
    task.status = TaskStatus.RUNNING
    job = asyncio.ensure_future(m._confirm_if_needed(task, asyncio.Event()))
    await asyncio.sleep(0.02)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert [(k, d.get("outcome")) for k, d in sent][-1] == ("task.confirmation_resolved", "denied")
