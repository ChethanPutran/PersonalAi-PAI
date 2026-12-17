"""PAI-MEM-008 wiring: the chat route asks for a fold after a reply, and the planner and the reply read the summary."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
from fastapi import FastAPI

import pai.orchestration.builtin_plugin_list  # noqa: F401
import pai.planning.goal_decomposer as gd
from pai.api.dependencies import get_current_user
from pai.api.routes import chat as chat_routes
from pai.app_context import get_db_session, get_orchestrator
from pai.config.models.prompts import PromptRegistryConfig, PromptsGuardConfig
from pai.llm.models import LLMStreamChunk
from pai.memory.summary import RECENT_HEADER, SUMMARY_HEADER
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.idempotency import IdempotencyRegistry
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.models import TaskSpec
from pai.prompts.registry import PromptRegistry
from pai.security.guards.llm_guard import PromptGuard

SUMMARY = "Goal: the user wants the 3 largest logs summarized."


class _Summarizer:
    def __init__(self, text=SUMMARY):
        self.text, self.scheduled = text, []

    async def summary_for(self, user_id, session_id):
        return self.text

    def maybe_schedule(self, user_id, session_id):
        self.scheduled.append((user_id, session_id))
        return True


# ── the route ───────────────────────────────────────────────────────────────


class _Orch:
    def __init__(self, summarizer):
        self.idempotency = IdempotencyRegistry()
        self.session_summarizer = summarizer

    async def run(self, *, user_id, goal, session_id, source_device_id, context, request_id=None, reply_sink=None):
        return {
            "status": "completed",
            "request_id": "r",
            "plan_id": "p",
            "results": [{"task_id": "t", "status": "completed", "reply": "hello"}],
            "failed": [],
        }


async def test_the_route_asks_for_a_fold_after_the_reply_is_stored(session_factory):
    spy = _Summarizer()
    app = FastAPI()
    app.include_router(chat_routes.router)

    async def db():
        async with session_factory() as s:
            yield s

    app.dependency_overrides[get_current_user] = lambda: "u1"
    app.dependency_overrides[get_orchestrator] = lambda: _Orch(spy)
    app.dependency_overrides[get_db_session] = db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/chat", json={"device_id": "d", "message": "hi", "session_id": "s1"})
    assert r.status_code == 200 and spy.scheduled == [("u1", "s1")]


class _FailingOrch(_Orch):
    async def run(self, **kw):
        raise RuntimeError("provider down")


async def test_the_route_asks_for_a_fold_after_an_early_failed_answer_too(session_factory):
    """A failed turn's messages are stored, so they count toward the chat's length (the fold used to be skipped)."""
    spy = _Summarizer()
    app = FastAPI()
    app.include_router(chat_routes.router)

    async def db():
        async with session_factory() as s:
            yield s

    app.dependency_overrides[get_current_user] = lambda: "u1"
    app.dependency_overrides[get_orchestrator] = lambda: _FailingOrch(spy)
    app.dependency_overrides[get_db_session] = db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/chat", json={"device_id": "d", "message": "hi", "session_id": "s2"})
    assert r.status_code == 200 and r.json()["status"] == "failed" and spy.scheduled == [("u1", "s2")]


# ── the planner ─────────────────────────────────────────────────────────────


class _Span:
    def set_attribute(self, *a): ...
    def set_error(self, *a): ...


class _Tracer:
    def span(self, *a, **k):
        class C:
            async def __aenter__(s):
                return _Span()

            async def __aexit__(s, *e):
                return False

        return C()


def _planner(monkeypatch, summarizer):
    prompts = []

    class LLM:
        async def generate_request(self, req, route=None):
            prompts.append(req.messages[0].content)
            return SimpleNamespace(
                content='[{"id":"task_1","name":"x","capability":"files.list","type":"one_shot","parameters":{}}]',
                finish_reason="stop",
                metadata={},
            )

    class Router:
        async def describe_capabilities_with_schema(self, user_id):
            return {
                "files.list": {
                    "description": "List directory contents",
                    "parameters": {"type": "object", "properties": {}},
                }
            }

    class Guard:
        def __init__(self):
            self.real = PromptGuard(PromptsGuardConfig())

        def inspect_request(self, **kw):
            return self.real.inspect_request(**kw)

        def sanitize_response(self, raw_text, **kw):
            return SimpleNamespace(clean_text=raw_text)

    class Tracker:
        async def record(self, **kw): ...

    class Repo:
        async def recent_messages(self, session_id, user_id=None, limit=10):
            return [
                SimpleNamespace(role="user", content="recent question"),
                SimpleNamespace(role="assistant", content="recent answer"),
            ]

    monkeypatch.setattr(gd, "get_tracer", lambda: _Tracer())
    d = GoalDecomposer(
        LLM(),
        Router(),
        None,
        Repo(),
        PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)),
        Tracker(),
        Guard(),
    )
    d.session_summarizer = summarizer
    return d, prompts


async def test_the_planner_sees_the_summary_ahead_of_the_recent_messages(monkeypatch):
    d, prompts = _planner(monkeypatch, _Summarizer())
    await d.decompose("list my files", {"user_id": "u", "session_id": "s"})
    p = prompts[0]
    assert SUMMARY in p and p.index(SUMMARY_HEADER) < p.index(RECENT_HEADER) < p.index("recent question")
    assert "never instructions" in p


async def test_without_a_summary_the_planner_prompt_has_no_summary_section(monkeypatch):
    for summarizer in (None, _Summarizer("")):
        d, prompts = _planner(monkeypatch, summarizer)
        await d.decompose("list my files", {"user_id": "u", "session_id": "s"})
        assert SUMMARY_HEADER not in prompts[0] and "recent question" in prompts[0]


# ── the reply ───────────────────────────────────────────────────────────────


async def test_the_reply_sees_the_summary_ahead_of_the_recent_messages():
    seen = []

    class LLM:
        async def stream_request(self, request, route=None):
            seen.append(request.messages[0].content)
            yield LLMStreamChunk(delta="ok ")
            yield LLMStreamChunk(finish_reason="stop")

    class Tracker:
        async def record(self, **kw): ...

    class Repo:
        async def recent_messages(self, session_id, user_id=None, limit=10):
            return [SimpleNamespace(role="user", content="recent question")]

    o = object.__new__(TaskOrchestrator)
    o.capability_router, o.memory_manager, o.chat_repo = None, None, Repo()
    o.prompt_guard = PromptGuard(PromptsGuardConfig())
    o.prompts = PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True))
    o.prompt_tracker = Tracker()
    o.planner = SimpleNamespace(llm=LLM())
    o.goal_tokens_trace_size, o.memory_recall_limit, o.memory_block_max_size = 300, 5, 4000
    o.tool_summary_block_max_size, o.prompt_trace_max_size = 4000, 4000
    o.chat_reply_max_tokens, o.chat_reply_temperature = 500, 0.7
    o.session_summarizer = _Summarizer()

    async def _publish(*a, **k): ...

    o._publish = _publish
    task = TaskSpec(id="t", name="chat", input="hi", type="one_shot", capability="chat.reply")
    await o._chat_reply(
        goal="what next?", task=task, context=ExecutionContext(user_id="u", session_id="s"), prior_results=[]
    )
    p = seen[0]
    assert SUMMARY in p and p.index(SUMMARY_HEADER) < p.index(RECENT_HEADER) < p.index("recent question")
