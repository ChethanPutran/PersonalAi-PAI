"""SSE twin of the task-status WebSocket: stream framing, access rules, auth scoping."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException, Request

from pai.api.middleware.auth import AuthMiddleware
from pai.api.routes import tasks as tasks_routes
from pai.api.routes.task_stream import SessionEventStream, sse_events
from pai.common.constants import API_PREFIX
from pai.security.tokens.auth import create_access_token
from pai_bus import EventBus, EventBusConfig


@pytest_asyncio.fixture
async def bus():
    b = EventBus(config=EventBusConfig())
    await b.initialize()
    await b.start()
    yield b
    await b.shutdown()


def parse(frame: str) -> dict:
    """'id: 1\\nevent: x\\ndata: {...}\\n\\n' -> {'id': '1', 'event': 'x', 'data': {...}}"""
    out = {}
    for line in frame.strip().splitlines():
        k, _, v = line.partition(": ")
        out[k] = json.loads(v) if k == "data" else v
    return out


async def gone_after(n: int):
    """is_disconnected(): False for n calls, then True."""
    calls = {"n": 0}

    async def is_disconnected():
        calls["n"] += 1
        return calls["n"] > n

    return is_disconnected


async def test_stream_frames_ids_filtering_and_cleanup(bus):
    stream = SessionEventStream(bus, "s1", user_id="u1")
    async with stream:
        await bus.publish("task.started", {"session_id": "s1", "user_id": "u1", "task_id": "t1"})
        await bus.publish("task.started", {"session_id": "OTHER", "user_id": "u1", "task_id": "x"})  # other session
        await bus.publish("dag.task_finished", {"session_id": "s1", "user_id": "u1", "task_id": "a", "status": "completed"})
        await bus.publish("approval.group", {"session_id": "s1", "user_id": "u1", "id": "g1", "status": "open"})
        await bus.publish("approval.group", {"session_id": "s1", "user_id": "u2", "id": "OTHER", "status": "open"})
        await bus.publish("chat.status", {"session_id": "s1"})  # not task./dag.: ignored
        await asyncio.sleep(0.1)

        chunks = []
        is_disc = await gone_after(3)
        async for c in sse_events(stream, session_id="s1", is_disconnected=is_disc, heartbeat_seconds=0.05):
            chunks.append(c)

    assert chunks[0].startswith("retry: ") and chunks[1].startswith(": connected session=s1")
    frames = [parse(c) for c in chunks if c.startswith("id:")]
    assert [(f["id"], f["event"]) for f in frames] == [
        ("1", "task.started"),
        ("2", "dag.task_finished"),
        ("3", "approval.group"),
    ]
    assert frames[0]["data"]["task_id"] == "t1" and frames[1]["data"]["status"] == "completed"
    assert all("OTHER" not in json.dumps(f) for f in frames)
    # unsubscribed on exit
    assert not any(bus._subscriptions.get(p) for p in ("task.*", "dag.*"))


async def test_heartbeat_comments_when_idle(bus):
    stream = SessionEventStream(bus, "s1", user_id="u1")
    async with stream:
        is_disc = await gone_after(3)
        chunks = [c async for c in sse_events(stream, session_id="s1", is_disconnected=is_disc, heartbeat_seconds=0.03)]
    assert chunks.count(": keep-alive\n\n") >= 2
    assert not any(c.startswith("id:") for c in chunks)


async def test_stream_ends_when_client_disconnects(bus):
    stream = SessionEventStream(bus, "s1", user_id="u1")
    async with stream:
        it = sse_events(stream, session_id="s1", is_disconnected=await gone_after(0), heartbeat_seconds=0.02)
        got = [c async for c in it]
    assert got[:2] and all(not c.startswith("id:") for c in got)  # ended promptly, no events


async def test_slow_consumer_drops_oldest_not_blocks(bus):
    stream = SessionEventStream(bus, "s1", user_id="u1", maxsize=3)
    async with stream:
        for i in range(10):
            await bus.publish("task.updated", {"session_id": "s1", "user_id": "u1", "n": i})
        await asyncio.sleep(0.2)
        seen = []
        while (ev := await stream.next_or_none(0.05)) is not None:
            seen.append(ev.data["n"])
    assert seen == [7, 8, 9]


# ───────────────────────── the route ─────────────────────────


class _FakeDB:
    def __init__(self, owner):
        self.owner = owner

    def session(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a): ...
    async def execute(self, stmt):
        return self

    def scalar_one_or_none(self):
        return self.owner  # the owner's user id (the query selects only that column)


def ctx(bus, owner=None):
    return SimpleNamespace(orchestrator=SimpleNamespace(event_bus=bus), database=_FakeDB(owner))


class FakeRequest:
    async def is_disconnected(self):
        return False


async def test_route_streams_events_with_sse_headers(bus):
    resp = await tasks_routes.task_events_sse("s1", FakeRequest(), user_id="u1", context=ctx(bus, owner="u1"))
    assert resp.media_type == "text/event-stream"
    assert resp.headers["cache-control"] == "no-cache" and resp.headers["x-accel-buffering"] == "no"
    it = resp.body_iterator
    assert (await it.__anext__()).startswith("retry:")
    assert (await it.__anext__()).startswith(": connected")
    await bus.publish("task.completed", {"session_id": "s1", "user_id": "u1", "task_id": "t9"})
    frame = parse(await asyncio.wait_for(it.__anext__(), 5))
    assert frame["event"] == "task.completed" and frame["data"]["task_id"] == "t9" and frame["id"] == "1"
    await it.aclose()
    assert not any(bus._subscriptions.get(p) for p in ("task.*", "dag.*"))


async def test_route_new_session_allowed_other_users_session_forbidden_no_bus_unavailable(bus):
    await tasks_routes.task_events_sse("brand-new", FakeRequest(), user_id="u1", context=ctx(bus, owner=None))
    with pytest.raises(HTTPException) as e:
        await tasks_routes.task_events_sse("s1", FakeRequest(), user_id="u2", context=ctx(bus, owner="u1"))
    assert e.value.status_code == 403
    with pytest.raises(HTTPException) as e:
        await tasks_routes.task_events_sse("s1", FakeRequest(), user_id="u1", context=ctx(None, owner="u1"))
    assert e.value.status_code == 503


# ───────────────────────── auth middleware scoping ─────────────────────────


@pytest_asyncio.fixture
async def authed_client():
    app = FastAPI()
    app.add_middleware(AuthMiddleware)

    @app.get(f"{API_PREFIX}/tasks/{{sid}}/events")
    async def events(sid: str, request: Request):
        return {"user": request.state.user_id}

    @app.get(f"{API_PREFIX}/tasks")
    async def listing(request: Request):
        return {"user": request.state.user_id}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def test_the_login_token_is_never_taken_from_the_sse_url(authed_client):
    """ISS-0442: the SSE stream used to take ``?token=<jwt>``; the login token in a URL ends up in logs."""
    tok = create_access_token("u1")
    ev = f"{API_PREFIX}/tasks/s1/events"
    assert (await authed_client.get(ev)).status_code == 401  # no token
    assert (await authed_client.get(ev, params={"token": tok})).status_code == 401  # never from the URL any more
    r = await authed_client.get(ev, headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200 and r.json() == {"user": "u1"}
    assert (await authed_client.get(f"{API_PREFIX}/tasks", params={"token": tok})).status_code == 401
    assert (
        await authed_client.get(f"{API_PREFIX}/tasks", headers={"Authorization": f"Bearer {tok}"})
    ).status_code == 200


class _AlwaysCurrent:
    async def is_current(self, user_id, issued_at):
        return True


async def test_a_stream_ticket_opens_the_sse_stream_once_and_only_there():
    from pai.security.tokens.stream_ticket import issue_stream_ticket

    app = FastAPI()
    app.add_middleware(AuthMiddleware)
    app.state.context = SimpleNamespace(login_guard=_AlwaysCurrent())

    @app.get(f"{API_PREFIX}/tasks/{{sid}}/events")
    async def events(sid: str, request: Request):
        return {"user": request.state.user_id}

    @app.get(f"{API_PREFIX}/tasks")
    async def listing(request: Request):
        return {"user": request.state.user_id}

    ev = f"{API_PREFIX}/tasks/s1/events"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        ticket = issue_stream_ticket(app.state.context, "u1", create_access_token("u1"))
        r = await c.get(ev, params={"ticket": ticket})
        assert r.status_code == 200 and r.json() == {"user": "u1"}
        used = await c.get(ev, params={"ticket": ticket})  # single use
        assert used.status_code == 401 and used.json()["code"] == "invalid_ticket"
        other = issue_stream_ticket(app.state.context, "u1", create_access_token("u1"))
        assert (await c.get(f"{API_PREFIX}/tasks", params={"ticket": other})).status_code == 401  # SSE path only


# ───────────────────────── one user never sees another's events (ISS-0435) ─────────────────────────


@pytest.mark.parametrize("session_id", ["tester:u1", "schedule:sch_1", "s1"])
async def test_other_users_events_under_the_same_session_id_are_never_streamed(bus, session_id):
    """Session ids without a chat row (plugin tester, schedules) pass the ownership check, so the
    stream itself must drop every event that is not the caller's, and events with no owner."""
    mine = SessionEventStream(bus, session_id, user_id="u1")
    theirs = SessionEventStream(bus, session_id, user_id="u2")
    async with mine, theirs:
        await bus.publish("task.completed", {"session_id": session_id, "user_id": "u1", "result": "secret"})
        await bus.publish("dag.completed", {"session_id": session_id, "user_id": "u1"})
        await bus.publish("task.started", {"session_id": session_id, "task_id": "no-owner"})
        await bus._event_queue.join()
        got_mine = [ev.event for ev in [await mine.next_or_none(0.05) for _ in range(3)] if ev]
        got_theirs = await theirs.next_or_none(0.05)
    assert got_mine == ["task.completed", "dag.completed"]
    assert got_theirs is None


async def test_route_stream_for_an_id_without_a_row_shows_only_the_callers_events(bus):
    resp = await tasks_routes.task_events_sse("tester:u1", FakeRequest(), user_id="u2", context=ctx(bus, owner=None))
    it = resp.body_iterator
    assert (await it.__anext__()).startswith("retry:")
    assert (await it.__anext__()).startswith(": connected")
    await bus.publish("task.completed", {"session_id": "tester:u1", "user_id": "u1", "result": "secret"})
    await bus.publish("task.completed", {"session_id": "tester:u1", "user_id": "u2", "task_id": "own"})
    frame = parse(await asyncio.wait_for(it.__anext__(), 5))
    assert frame["data"]["task_id"] == "own" and "secret" not in json.dumps(frame)
    await it.aclose()


# ──────────────── shutdown wakes an idle stream at once (ISS-0445) ────────────────


async def test_wait_or_stop_returns_the_item_times_out_and_wakes_on_stop():
    from pai.api.stream_stop import wait_or_stop

    q: asyncio.Queue[int] = asyncio.Queue()
    q.put_nowait(7)
    assert await wait_or_stop(q.get(), timeout=1.0, stop=asyncio.Event()) == 7
    assert await wait_or_stop(q.get(), timeout=0.02, stop=None) is None  # timed out, nothing lost
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.call_later(0.05, stop.set)
    started = loop.time()
    assert await wait_or_stop(q.get(), timeout=30.0, stop=stop) is None
    assert loop.time() - started < 1.0  # woke on stop, not after the timeout
    q.put_nowait(8)  # the cancelled get took nothing: the next item is still delivered
    assert await wait_or_stop(q.get(), timeout=1.0, stop=None) == 8


async def test_an_idle_session_stream_ends_as_soon_as_shutdown_begins(bus):
    stop = asyncio.Event()

    async def never():
        return False

    async with SessionEventStream(bus, "idle", user_id="u1") as stream:
        loop = asyncio.get_running_loop()
        task = asyncio.create_task(
            _collect(sse_events(stream, session_id="idle", is_disconnected=never, heartbeat_seconds=30.0, stop=stop))
        )
        await asyncio.sleep(0.05)
        started = loop.time()
        stop.set()
        chunks = await asyncio.wait_for(task, 2)
        assert loop.time() - started < 0.5  # not after a slice or a heartbeat
    assert not any(c.startswith("id:") for c in chunks)


async def test_an_idle_admin_stream_ends_as_soon_as_shutdown_begins(bus):
    from pai.api.admin.events import AdminEventStream, admin_sse

    stop = asyncio.Event()

    async def never():
        return False

    stream = AdminEventStream(bus)
    async with stream:
        task = asyncio.create_task(_collect(admin_sse(stream, is_disconnected=never, heartbeat_seconds=30.0, stop=stop)))
        await asyncio.sleep(0.05)
        stop.set()
        await asyncio.wait_for(task, 0.5)


async def _collect(it):
    return [c async for c in it]
