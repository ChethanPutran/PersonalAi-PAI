"""The admin "LLM test" window: GET /admin/test/llm/info and POST /admin/test/llm/run."""

from __future__ import annotations

from types import SimpleNamespace

from pai.common.enums.llm import LLMRouteName
from pai.llm.cost import current_user
from pai.llm.models import LLMResponse, LLMUsage
from pai.llm.provider import wire_capture


class FakeRouter:
    """Just the router surface the endpoint uses; records what it was called with."""

    def __init__(self, fail=False):
        self.fail, self.calls = fail, []
        self.cfg = SimpleNamespace(thinking=False)

    def resolve_route(self, route=None):
        if route == "agent":
            return SimpleNamespace(provider="airouter", model="x/agent")
        return SimpleNamespace(provider="local", model="Qwen/Qwen3-32B-AWQ")

    def get_provider(self, name):
        return SimpleNamespace(config=self.cfg)

    def kind_of(self, provider_id):
        return provider_id  # provider ids are their kinds here

    async def generate_request(self, request, *, route=None):
        self.calls.append((request, route, current_user.get()))
        cap = wire_capture.get()
        if cap is not None:
            cap["request"] = {
                "url": "http://llm/v1/chat/completions",
                "body": {"model": "m", "messages": [], "secret_free": True},
            }
        if self.fail:
            raise RuntimeError("provider exploded")
        if cap is not None:
            cap["response"] = {
                "status": 200,
                "body": {"choices": [{"message": {"content": "hello", "reasoning_content": "hmm"}}]},
            }
        return LLMResponse(
            content="hello",
            provider="local",
            model="Qwen/Qwen3-32B-AWQ",
            finish_reason="stop",
            usage=LLMUsage(prompt_tokens=3, completion_tokens=1, total_tokens=4),
        )


def with_router(harness, router):
    planner = harness.ctx.orchestrator.planner
    real = planner.llm
    planner.llm = router
    return planner, real


def test_info_lists_each_role_with_provider_model_and_the_thinking_switch(harness):
    planner, real = with_router(harness, FakeRouter())
    try:
        roles = {r["role"]: r for r in harness.get("/test/llm/info").json()["roles"]}
    finally:
        planner.llm = real
    assert set(roles) == {str(r) for r in LLMRouteName}  # every route of the catalogue can be tried
    assert roles["planner"] == {
        "role": "planner",
        "provider": "local",
        "provider_kind": "local",
        "model": "Qwen/Qwen3-32B-AWQ",
        "thinking": False,
    }
    assert roles["agent"]["provider"] == "airouter" and roles["agent"]["thinking"] is None  # only local has the switch


def test_run_returns_request_response_wire_and_timing_and_runs_as_the_admin(harness):
    router = FakeRouter()
    planner, real = with_router(harness, router)
    try:
        r = harness.post(
            "/test/llm/run",
            json={
                "role": "planner",
                "system": "be brief",
                "prompt": "hi",
                "temperature": 0,
                "max_tokens": 64,
                "thinking": True,
            },
        )
    finally:
        planner.llm = real
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] and d["error"] is None and d["provider"] == "local" and d["model"] == "Qwen/Qwen3-32B-AWQ"
    assert d["request"]["messages"] == [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
    assert d["request"]["extra"] == {"chat_template_kwargs": {"enable_thinking": True}}
    assert d["response"]["content"] == "hello" and d["response"]["usage"]["total_tokens"] == 4
    assert d["wire"]["request"]["body"]["secret_free"] is True and d["wire"]["response"]["status"] == 200
    assert d["elapsed_ms"] >= 0
    request, route, user = router.calls[0]
    assert route == "planner" and request.temperature == 0 and request.max_tokens == 64
    assert user  # the call is attributed to the admin (usage and limits)
    assert current_user.get() is None and wire_capture.get() is None  # nothing leaks out of the request
    assert any(e.metadata.get("action") == "test_llm_run" for e in harness.audit_events())


def test_thinking_is_only_sent_to_the_local_provider_and_only_when_chosen(harness):
    router = FakeRouter()
    planner, real = with_router(harness, router)
    try:
        harness.post("/test/llm/run", json={"role": "agent", "prompt": "x", "thinking": True})  # airouter: not sent
        harness.post("/test/llm/run", json={"prompt": "x"})  # local, not chosen: the setting decides
    finally:
        planner.llm = real
    assert router.calls[0][0].extra == {} and router.calls[1][0].extra == {}


def test_a_provider_failure_is_a_200_with_the_message_and_what_was_sent(harness):
    planner, real = with_router(harness, FakeRouter(fail=True))
    try:
        r = harness.post("/test/llm/run", json={"prompt": "x"})
    finally:
        planner.llm = real
    d = r.json()
    assert r.status_code == 200 and d["ok"] is False and "provider exploded" in d["error"]
    assert d["response"] is None and d["request"]["messages"][0]["content"] == "x" and d["wire"]["request"]


def test_bad_input_is_refused_and_the_prompt_text_is_not_audited(harness):
    assert harness.post("/test/llm/run", json={"prompt": ""}).status_code == 422
    assert harness.post("/test/llm/run", json={"prompt": "x" * 8001}).status_code == 422
    assert harness.post("/test/llm/run", json={"prompt": "x", "role": "nope"}).status_code == 422
    assert harness.post("/test/llm/run", json={"prompt": "x", "max_tokens": 100000}).status_code == 422
    planner, real = with_router(harness, FakeRouter())
    try:
        harness.post("/test/llm/run", json={"prompt": "TOP-SECRET-PROMPT-TEXT"})
    finally:
        planner.llm = real
    assert "TOP-SECRET-PROMPT-TEXT" not in repr(harness.audit_events())


def test_only_an_admin_may_use_it(harness):
    assert harness.client.post("/api/v1/admin/test/llm/run", json={"prompt": "x"}).status_code in (401, 403)
    assert harness.client.get("/api/v1/admin/test/llm/info").status_code in (401, 403)
