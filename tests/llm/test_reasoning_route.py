"""Per-role reasoning effort: sent only for configured roles, to providers known to take it, for models that list it."""

from pai.config.model_registry import check_configured, parse_registry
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
    chat, other, nomodel, badvalue = _req(), _req(), _req(model="m/fixed"), _req()
    r._apply_reasoning(chat, "chat", "airouter")
    r._apply_reasoning(other, "planner", "anthropic")
    r._apply_reasoning(nomodel, "planner", "airouter")  # model does not list any effort
    _router({"planner": "high"})._apply_reasoning(badvalue, "planner", "airouter")  # value it does not take
    assert chat.extra == other.extra == nomodel.extra == badvalue.extra == {}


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
