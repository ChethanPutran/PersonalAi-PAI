"""Per-role reasoning effort: sent only for configured roles, to providers known to take it, for models that list it."""

import json
from types import SimpleNamespace

import httpx
import pytest

from pai.api.routes.system import provider_settings_warnings
from pai.config.model_registry import check_configured, parse_registry
from pai.config.models.llm import LLMProviderConfig
from pai.llm.provider import LLMMessage, LLMRequest
from pai.llm.router import LLMRouter

SUPPORT = {"m/controllable": ("none", "low")}


def _router(effort, support=SUPPORT):
    r = object.__new__(LLMRouter)  # the helpers need no provider or API key
    r._reasoning, r._reasoning_support = {}, {}
    r.set_reasoning(effort, support)
    return r


def _req(model="m/controllable", **extra):
    return LLMRequest(messages=[LLMMessage(role="user", content="hi")], model=model, extra=extra)


def test_configured_role_gets_reasoning_effort():
    req = _req()
    _router({"planner": "none"})._apply_reasoning(req, "planner", "airouter")
    assert req.extra == {"reasoning_effort": "none"}


def test_other_roles_providers_and_unsupported_models_are_untouched():
    r = _router({"planner": "none"})
    chat, other, nomodel = _req(), _req(), _req(model="m/fixed")
    r._apply_reasoning(chat, "chat", "airouter")
    r._apply_reasoning(other, "planner", "anthropic")
    r._apply_reasoning(nomodel, "planner", "airouter")  # model does not list any effort
    assert chat.extra == other.extra == nomodel.extra == {}


@pytest.mark.parametrize(
    ("wanted", "accepted", "sent"),
    [
        ("minimal", ("none", "low"), "none"),  # production, 2026-12-30: dropped, so the model thought for 4,000 tokens
        ("high", ("none", "low"), "low"),
        ("medium", ("none", "low", "high"), "low"),
        ("none", ("low",), "low"),  # cannot be switched off: the shortest think, not the model's own default
        ("low", ("none", "low"), "low"),
    ],
)
def test_a_level_the_model_does_not_take_becomes_the_closest_one_it_does(wanted, accepted, sent):
    req = _req()
    router = _router({"planner_correction": wanted}, {"m/controllable": accepted})
    router._apply_reasoning(req, "planner_correction", "airouter")
    assert req.extra == {"reasoning_effort": sent}


def test_settings_say_which_level_is_sent_instead():
    reg = parse_registry(
        {
            "llm": [
                {"name": "g/fast", "provider": "airouter", "reasoning_efforts": ["none", "low"]},
                {"name": "q/local", "provider": "local"},
            ]
        }
    )
    settings = {
        "llm_providers": {"gateway": {"kind": "airouter"}, "local": {"kind": "local"}},
        "llm_routes": {
            "planner": {"provider": "gateway", "model": "g/fast"},
            "planner_correction": {"provider": "gateway", "model": "g/fast"},
            "agent": {"provider": "local", "model": "q/local"},
        },
        "llm_reasoning": {"planner": "none", "planner_correction": "minimal", "agent": "medium", "chat": None},
    }
    warnings = provider_settings_warnings(SimpleNamespace(model_registry=reg), settings)
    assert [w["path"] for w in warnings] == ["llm_reasoning.planner_correction"]
    assert "'none' is used instead of 'minimal'" in warnings[0]["message"]


def test_an_explicit_per_request_value_wins():
    req = _req(reasoning_effort="low")
    _router({"planner": "none"})._apply_reasoning(req, "planner", "airouter")
    assert req.extra == {"reasoning_effort": "low"}


def test_registry_declares_efforts_and_the_check_explains_ignored_ones():
    reg = parse_registry(
        {
            "llm": [
                {"name": "m/controllable", "reasoning": "enabled", "reasoning_efforts": ["none", "low"]},
                {"name": "m/fixed", "reasoning": "enabled"},
            ]
        }
    )
    assert reg.reasoning_support() == {"m/controllable": ("none", "low")}
    roles = {"default": "m/fixed", "planner": "m/controllable", "chat": "m/fixed"}
    notes = check_configured(reg, roles, reasoning={"planner": "none", "chat": "none", "agent": "high"})
    assert not any("planner" in n and "llm_reasoning" in n for n in notes)
    assert any("llm_reasoning.chat" in n and "cannot be controlled" in n for n in notes)
    assert any("llm_reasoning.agent" in n for n in notes)


# --- local provider (on/off per role) and the planner/chat defaults (PAI-LLM-010) ---------------------------------------


def test_local_provider_thinks_for_any_level_but_none_per_role():
    r = _router({"planner": "low", "chat": "none"}, {})
    planner, chat, other = _req(model="Qwen/Qwen3-32B-AWQ"), _req(model="Qwen/Qwen3-32B-AWQ"), _req()
    r._apply_reasoning(planner, "planner", "local")
    r._apply_reasoning(chat, "chat", "local")
    r._apply_reasoning(other, "agent", "local")  # no entry: the global llm_provider.thinking stays in charge
    assert planner.extra == {"chat_template_kwargs": {"enable_thinking": True}}
    assert chat.extra == {"chat_template_kwargs": {"enable_thinking": False}}
    assert other.extra == {}


def test_every_graded_level_is_on_for_a_local_server():
    for level in ("minimal", "low", "medium", "high"):
        req = _req()
        _router({"planner": level}, {})._apply_reasoning(req, "planner", "local")
        assert req.extra["chat_template_kwargs"] == {"enable_thinking": True}, level


def test_a_caller_chosen_thinking_switch_wins_on_a_local_server():
    req = _req(chat_template_kwargs={"enable_thinking": False})
    _router({"planner": "high"}, {})._apply_reasoning(req, "planner", "local")
    assert req.extra == {"chat_template_kwargs": {"enable_thinking": False}}


def test_gateway_levels_are_passed_through_when_the_model_lists_them():
    sup = {"m/controllable": ("none", "minimal", "low", "medium", "high")}
    for level in ("none", "low", "medium", "high"):
        req = _req()
        _router({"planner": level}, sup)._apply_reasoning(req, "planner", "airouter")
        assert req.extra == {"reasoning_effort": level}


def test_check_accepts_any_level_for_a_local_model_but_still_flags_a_gateway_one():
    reg = parse_registry(
        {
            "llm": [
                {"name": "q/local", "provider": "local", "reasoning": "enabled"},
                {"name": "g/fixed", "provider": "airouter", "reasoning": "enabled", "reasoning_efforts": ["none"]},
            ]
        }
    )
    roles = {"default": "q/local", "planner": "q/local", "chat": "g/fixed"}
    notes = check_configured(reg, roles, reasoning={"planner": "high", "chat": "high"})
    assert not any("llm_reasoning.planner" in n for n in notes)
    assert any("llm_reasoning.chat" in n for n in notes)


@pytest.mark.asyncio
async def test_a_planner_request_thinks_and_a_chat_reply_does_not_on_the_wire():
    """End to end through the router: the planner route and the chat route end up with different switches."""
    router = LLMRouter(default_config=LLMProviderConfig(provider="local", model="Qwen/Qwen3-32B-AWQ", max_retries=1))
    router.register_route("planner", "local", "Qwen/Qwen3-32B-AWQ")
    router.register_route("chat", "local", "Qwen/Qwen3-32B-AWQ")
    router.set_reasoning({"planner": "low", "chat": "none"})
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "id": "c1",
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
            },
        )

    router.get_provider("local")._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    for route in ("planner", "chat"):
        await router.generate_request(LLMRequest(messages=[LLMMessage(role="user", content="hi")]), route=route)
    switches = [json.loads(r.content)["chat_template_kwargs"]["enable_thinking"] for r in seen]
    assert switches == [True, False]
