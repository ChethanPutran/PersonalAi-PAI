"""Invented capability ids (ISS-0313): did-you-mean feedback, schema-constrained ids, and never an auto-rewrite."""

import json
from types import SimpleNamespace

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401
import pai.planning.goal_decomposer as gd
from pai.config.models.orchestration import OrchestratorConfig
from pai.config.models.prompts import PromptRegistryConfig
from pai.planning.capability_select import named_in
from pai.planning.did_you_mean import MAX_SUGGESTIONS, did_you_mean, nearest_capability_ids
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.plan_schema import capability_enum_schema
from pai.prompts.registry import PromptRegistry

P = {"type": "object", "properties": {}}
IDS = [
    "maps.search_places",
    "maps.search_nearby",
    "maps.geocode",
    "maps.get_directions",
    "notes.create",
    "notes.list",
    "web.search",
    "web.search_news",
    "files.read",
    "files.write",
    "files.list",
    "text.render_list",
    "text.summarize",
    "calc.eval",
    "chat.reply",
]
CAPS = {i: {"description": i, "parameters": P} for i in IDS}


# ---------------------------------------------------------------- (a) did you mean


def test_the_same_family_comes_first_and_the_list_is_bounded():
    got = nearest_capability_ids("maps.find", IDS)
    assert len(got) <= MAX_SUGGESTIONS and all(g.startswith("maps.") for g in got)
    assert got[0] in ("maps.search_places", "maps.search_nearby")  # find ~ search
    assert nearest_capability_ids("maps.find", IDS, limit=1) == [got[0]]
    assert nearest_capability_ids("maps.find", IDS, limit=0) == []


def test_a_wrong_family_name_still_finds_the_real_one():
    assert nearest_capability_ids("note.create", IDS)[0] == "notes.create"
    assert nearest_capability_ids("calc.calculate", IDS)[0] == "calc.eval"
    assert "text.render_list" in nearest_capability_ids("text.render", IDS)


def test_nothing_close_gives_no_sentence_and_an_exact_id_is_not_suggested():
    assert did_you_mean("zzz.qqq", IDS) == ""
    assert "maps.geocode" not in nearest_capability_ids("maps.geocode", IDS)
    text = did_you_mean("web.find", IDS)
    assert text.startswith("Did you mean 'web.search'") and "never invent" in text


def _decomposer(monkeypatch, replies, requests):
    class LLM:
        async def generate_request(self, req, route=None):
            requests.append(req)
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

    class Span:
        def set_attribute(self, *a): ...
        def set_error(self, *a): ...

    class Tracer:
        def span(self, *a, **k):
            class C:
                async def __aenter__(s):
                    return Span()

                async def __aexit__(s, *e):
                    return False

            return C()

    monkeypatch.setattr(gd, "get_tracer", lambda: Tracer())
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
    return json.dumps([{"id": "task_1", "name": "x", "capability": capability, "parameters": {}}])


def test_the_rejection_names_the_nearest_real_ids():
    with pytest.raises(ValueError, match=r"Did you mean 'maps\.search_\w+'"):
        GoalDecomposer._normalize_tasks([{"id": "t1", "capability": "maps.find", "parameters": {}}], CAPS)


def test_a_rejection_with_nothing_close_says_to_leave_the_step_out():
    with pytest.raises(ValueError, match="leave the step out") as refused:
        GoalDecomposer._normalize_tasks([{"id": "t1", "capability": "zzz.qqq", "parameters": {}}], CAPS)
    assert named_in([str(refused.value)], CAPS) == []  # no real id in it, so nothing is added to the next prompt


async def test_an_invented_id_is_never_rewritten_into_a_real_one(monkeypatch):
    """(c) no silent auto-rewrite: the plan with the guess is refused, whatever the suggestion says."""
    requests: list = []
    d = _decomposer(monkeypatch, [_plan("maps.find")] * 4, requests)
    with pytest.raises(gd.PlanValidationError, match="Did you mean"):
        tasks = await d.decompose("find coffee", {"user_id": "u"})
        assert all(t.capability in CAPS for t in tasks)


async def test_the_retry_after_a_bad_id_can_succeed_with_a_real_one(monkeypatch):
    requests: list = []
    d = _decomposer(monkeypatch, [_plan("maps.find"), _plan("maps.search_places")], requests)
    with pytest.raises(gd.PlanValidationError) as first:
        await d.decompose("find coffee", {"user_id": "u"})
    assert "maps.search_places" in str(first.value)
    ok = await d.decompose("find coffee", {"user_id": "u", "plan_feedback": [str(first.value)]})
    assert [t.capability for t in ok] == ["maps.search_places"]


# ---------------------------------------------------------------- (b) constrained ids


def test_the_schema_limits_capability_to_the_given_ids():
    schema = capability_enum_schema(["b.two", "a.one", "a.one"])
    cap = schema["items"]["properties"]["capability"]
    assert cap["enum"] == ["a.one", "b.two"] and schema["type"] == "array"
    assert schema["items"]["required"] == ["id", "capability"]
    assert "additionalProperties" not in schema["items"]  # optional keys (device, milestone) stay allowed


def test_the_flag_is_off_by_default():
    assert OrchestratorConfig().constrain_capability_ids is False


async def test_a_planner_request_carries_the_schema_only_when_the_flag_is_on(monkeypatch):
    requests: list = []
    d = _decomposer(monkeypatch, [_plan("maps.search_places")] * 2, requests)
    await d.decompose("find coffee", {"user_id": "u"})
    assert requests[0].json_schema is None
    d.constrain_capability_ids = True
    await d.decompose("find coffee", {"user_id": "u"})
    enum = requests[1].json_schema["items"]["properties"]["capability"]["enum"]
    assert set(enum) >= set(IDS) and "chat.ask" in enum and "plan.continue" not in enum and "maps.find" not in enum
