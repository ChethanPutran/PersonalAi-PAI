"""Plugin Lab filter (PAI-PLG-014): context["only_capabilities"] narrows what the planner is shown AND what a plan may use."""

import json
from types import SimpleNamespace

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401
import pai.planning.goal_decomposer as gd
from pai.config.models.prompts import PromptRegistryConfig
from pai.planning.goal_decomposer import GoalDecomposer
from pai.prompts.registry import PromptRegistry

P = {"type": "object", "properties": {}}
CAPS = {
    k: {"description": d, "parameters": P}
    for k, d in {
        "camera.capture": "Take a photo with the camera",
        "camera.record": "Record a video",
        "flashlight.set": "Turn the flashlight on or off",
        "location.get": "Where the device is",
        "files.list": "List directory contents",
    }.items()
}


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


def _decomposer(monkeypatch, replies, prompts):
    class LLM:
        async def generate_request(self, req, route=None):
            prompts.append(req.messages[0].content)
            return SimpleNamespace(content=replies.pop(0), finish_reason="stop")

    class Router:
        async def describe_capabilities_with_schema(self, user_id):
            return dict(CAPS)

    class Guard:
        def inspect_request(self, **kw):
            return SimpleNamespace(user_text=kw.get("user_text", ""), memory_block="", history_block="")

        def sanitize_response(self, raw_text, **kw):
            return SimpleNamespace(clean_text=raw_text)

    class Tracker:
        async def record(self, **kw): ...

    monkeypatch.setattr(gd, "get_tracer", lambda: _Tracer())
    return GoalDecomposer(
        LLM(),
        Router(),
        None,
        None,
        PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)),
        Tracker(),
        Guard(),
    )


def _plan(capability):
    return json.dumps([{"id": "task_1", "name": "x", "capability": capability, "type": "one_shot", "parameters": {}}])


async def test_only_capabilities_hides_everything_else_from_the_planner(monkeypatch):
    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("camera.capture")], prompts)
    tasks = await d.decompose(
        "take my photo", {"user_id": "u", "only_capabilities": ["camera.capture", "camera.record"]}
    )
    assert [t.capability for t in tasks] == ["camera.capture"]
    assert "camera.capture" in prompts[0] and "flashlight.set" not in prompts[0] and "- location.get\n" not in prompts[0]


async def test_a_plan_naming_a_hidden_capability_is_not_accepted(monkeypatch):
    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("flashlight.set")] * 4, prompts)
    with pytest.raises(gd.PlanValidationError):
        tasks = await d.decompose("turn on the torch", {"user_id": "u", "only_capabilities": ["camera.capture"]})
        assert all(t.capability != "flashlight.set" for t in tasks)  # never planned, whatever else happens
    assert all("flashlight.set" not in p for p in prompts)  # and never even shown


async def test_without_the_filter_everything_is_shown(monkeypatch):
    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("camera.capture")], prompts)
    await d.decompose("take my photo", {"user_id": "u"})
    assert "flashlight.set" in prompts[0]
