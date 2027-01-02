"""Text a plan saves as the user's own data (note, document, file) must be grounded (live tiers b_search_and_save_links,
d_web_hours_note: the note body was written at plan time, before the search ran, so it was neither checked nor tainted).

`_ungrounded_content` covers every saving capability; text that an earlier step should produce is re-planned once with
a correction, then asked about; a `$ref` written as a quoted string is refused at plan time."""

import json
from types import SimpleNamespace

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401
import pai.planning.goal_decomposer as gd
from pai.common.enums.task import TaskType
from pai.config.models.prompts import PromptRegistryConfig
from pai.planning.goal_decomposer import CHAT_ASK_CAPABILITY_ID, GoalDecomposer
from pai.planning.large_values import CONTENT_PARAMETERS
from pai.planning.models import TaskSpec
from pai.planning.references import quoted_reference_parameters
from pai.prompts.registry import PromptRegistry

_S = {"type": "string"}
SEARCH_GOAL = "Search the web for the three best tutorials on asyncio and save the links in a note called Asyncio."
INVENTED_LINKS = "1. https://realpython.com/async-io-python/\n2. https://docs.python.org/3/library/asyncio.html"
CAPS = {
    "web.search": {
        "description": "search",
        "parameters": {"type": "object", "properties": {"query": _S}, "required": ["query"]},
        "output": {"type": "object", "properties": {"results": {"type": "array", "items": {"type": "object"}}}},
    },
    "notes.create": {
        "description": "note",
        "parameters": {"type": "object", "properties": {"title": _S, "body": _S}, "required": ["title"]},
    },
    "text.render_list": {
        "description": "list to text",
        "parameters": {"type": "object", "properties": {"items": {"type": "array"}, "template": _S}},
        "output": {"type": "object", "properties": {"text": _S}},
    },
    "chat.reply": {"description": "reply", "parameters": {"type": "object", "properties": {}}},
}


def _search_then_note(body):
    return [
        TaskSpec(id="s", capability="web.search", parameters={"query": "asyncio tutorials"}),
        TaskSpec(id="n", capability="notes.create", parameters={"title": "Asyncio", "body": body}, depends_on=["s"]),
    ]


def test_every_capability_that_keeps_text_for_the_user_is_checked():
    assert CONTENT_PARAMETERS["notes.create"] == "body" and CONTENT_PARAMETERS["notes.update"] == "body"
    assert CONTENT_PARAMETERS["document.create"] == "content" and CONTENT_PARAMETERS["document.write"] == "content"
    for cap, param in (("document.create", "content"), ("notes.update", "body")):
        task = TaskSpec(id="x", capability=cap, parameters={param: "invented"})
        assert len(GoalDecomposer._ungrounded_content([task], "folder name is received", "")) == 1


def test_links_written_into_a_note_before_the_search_ran_are_ungrounded_and_fixable():
    [issue] = GoalDecomposer._ungrounded_content(_search_then_note(INVENTED_LINKS), SEARCH_GOAL, "")
    assert (issue.capability, issue.parameter, issue.from_results) == ("notes.create", "body", True)
    # a reference to the search (through text.render_list / text.format) is grounded
    ref = {"$ref": {"task": "r", "path": "/text"}}
    assert GoalDecomposer._ungrounded_content(_search_then_note(ref), SEARCH_GOAL, "") == []


def test_a_note_whose_body_the_goal_states_still_passes():
    note = TaskSpec(id="n", capability="notes.create", parameters={"title": "groceries", "body": "milk, eggs"})
    assert GoalDecomposer._ungrounded_content([note], "make a note called groceries: milk, eggs", "") == []
    poem = TaskSpec(id="n", capability="notes.create", parameters={"title": "Poem", "body": "Roses are red"})
    assert GoalDecomposer._ungrounded_content([poem], "write a short poem into a note called Poem", "") == []


def test_a_reference_written_as_a_string_is_found():
    quoted = json.dumps({"$ref": {"task": "task_1", "path": "/results"}})
    assert quoted_reference_parameters({"title": "Asyncio", "body": quoted}) == ["body"]
    assert quoted_reference_parameters({"body": "use {$ref} in text", "x": {"$ref": {"task": "t"}}}) == []


def test_a_quoted_reference_is_refused_at_plan_time_with_the_fix():
    raw = [
        {"id": "task_1", "capability": "web.search", "parameters": {"query": "asyncio"}},
        {
            "id": "task_2",
            "capability": "notes.create",
            "parameters": {"title": "Asyncio", "body": json.dumps({"$ref": {"task": "task_1", "path": "/results"}})},
            "depends_on": ["task_1"],
        },
    ]
    with pytest.raises(ValueError, match=r"'body' is a reference written as TEXT.*text\.render_list"):
        GoalDecomposer._normalize_tasks(raw, CAPS, allow_references=True)


def _decomposer(monkeypatch, replies):
    class LLM:
        async def generate_request(self, req, route=None):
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
    d = GoalDecomposer(
        LLM(),
        Router(),
        None,
        None,
        PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)),
        Tracker(),
        Guard(),
    )
    d.task_references = True
    return d


def _plan_with_body(body):
    return json.dumps(
        [
            {"id": "task_1", "name": "s", "capability": "web.search", "parameters": {"query": "asyncio"}},
            {
                "id": "task_2",
                "name": "n",
                "capability": "notes.create",
                "parameters": {"title": "Asyncio", "body": body},
                "depends_on": ["task_1"],
            },
        ]
    )


async def test_invented_note_text_is_replanned_once_then_asked(monkeypatch):
    d = _decomposer(monkeypatch, [_plan_with_body(INVENTED_LINKS), _plan_with_body(INVENTED_LINKS)])
    with pytest.raises(gd.PlanValidationError, match="earlier step is meant to produce") as first:
        await d.decompose(SEARCH_GOAL, {"user_id": "u"})
    assert "text.render_list" in str(first.value)
    # the same invention after the correction: a question, never a note of made-up links
    [ask] = await d.decompose(SEARCH_GOAL, {"user_id": "u", "plan_feedback": [str(first.value)]})
    assert ask.capability == CHAT_ASK_CAPABILITY_ID and ask.type == TaskType.ONE_SHOT


async def test_the_replan_that_references_the_search_through_text_render_list_is_kept(monkeypatch):
    fixed = json.dumps(
        [
            {"id": "task_1", "name": "s", "capability": "web.search", "parameters": {"query": "asyncio"}},
            {
                "id": "task_2",
                "name": "r",
                "capability": "text.render_list",
                "parameters": {"items": {"$ref": {"task": "task_1", "path": "/results"}}, "template": "{url}"},
                "depends_on": ["task_1"],
            },
            {
                "id": "task_3",
                "name": "n",
                "capability": "notes.create",
                "parameters": {"title": "Asyncio", "body": {"$ref": {"task": "task_2", "path": "/text"}}},
                "depends_on": ["task_2"],
            },
        ]
    )
    d = _decomposer(monkeypatch, [_plan_with_body(INVENTED_LINKS), fixed])
    with pytest.raises(gd.PlanValidationError) as first:
        await d.decompose(SEARCH_GOAL, {"user_id": "u"})
    tasks = await d.decompose(SEARCH_GOAL, {"user_id": "u", "plan_feedback": [str(first.value)]})
    assert [t.capability for t in tasks][:3] == ["web.search", "text.render_list", "notes.create"]
