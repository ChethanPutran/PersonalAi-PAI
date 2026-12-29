"""Whole-plan constrained decoding (`orchestrator.constrain_plan_output`, PAI-ORCH-034 4.6): the schema accepts the plans
the checker accepts and refuses the shapes it would send back, and it never forces a value the user should be asked for."""

import json
from types import SimpleNamespace

import jsonschema
import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401
import pai.planning.goal_decomposer as gd
from pai.config.models.orchestration import OrchestratorConfig
from pai.config.models.prompts import PromptRegistryConfig
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.plan_schema import (
    REF_VALUE_SCHEMA,
    parameters_schema,
    plan_shape_schema,
)
from pai.prompts.registry import PromptRegistry

LAPTOP = {"id": "d1", "name": "laptop"}
PHONE = {"id": "d2", "name": "phone"}
CAPS = {
    "time.now": {"parameters": {"type": "object", "properties": {}}, "targets": [{"device_id": "self"}]},
    "notes.create": {
        "parameters": {
            "type": "object",
            "properties": {"title": {"type": "string"}, "body": {"type": "string"}},
            "required": ["title", "body"],
        },
        "targets": [{"device_id": "self"}],
    },
    "camera.capture": {
        "parameters": {
            "type": "object",
            "properties": {"lens": {"type": "string", "enum": ["front", "back"]}, "outputPath": {"type": "string"}},
        },
        "targets": [{"device_id": "d2"}],
    },
    "files.list": {
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "limit": {"type": "integer"}}},
        "targets": [{"device_id": "d1"}, {"device_id": "d2"}],
    },
    "shell.exec": {
        "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        "targets": [{"device_id": "d1"}],
    },
    "transfer.send": {
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "to_device": {"type": "string"}},
            "additionalProperties": True,
        },
        "targets": [{"device_id": "self"}],
    },
    "text.format": {
        "parameters": {"type": "object", "properties": {"template": {"type": "string"}}},
        "targets": [{"device_id": "self"}],
    },
    "chat.reply": {"parameters": {"type": "object", "properties": {"answer": {"type": "string"}}}},
}
IDS = [*CAPS, "chat.ask"]


def _schema(**kw):
    return plan_shape_schema(CAPS, IDS, allow_references=True, devices=[LAPTOP, PHONE], **kw)


def _ok(plan, schema=None):
    jsonschema.validate(plan, schema or _schema())


def _bad(plan, schema=None):
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(plan, schema or _schema())


def _task(n, cap, params=None, deps=(), **extra):
    return {
        "id": f"task_{n}",
        "name": "x",
        "capability": cap,
        "parameters": params or {},
        "depends_on": list(deps),
        **extra,
    }


def test_a_normal_plan_with_a_reference_and_a_reply_fits():
    _ok(
        [
            _task(1, "time.now"),
            _task(2, "notes.create", {"title": "t", "body": {"$ref": {"task": "task_1", "path": "/iso"}}}, ["task_1"]),
            _task(3, "chat.reply", {}, ["task_2"]),
        ]
    )
    # a whole-result reference (no path), a stage label, a milestone, an empty path
    _ok([_task(1, "notes.create", {"title": "t", "body": {"$ref": {"task": "s1_task_2"}}}, milestone="save it")])
    _ok([_task(1, "notes.create", {"title": "t", "body": {"$ref": {"task": "task_1", "path": ""}}})])


def test_an_unshown_capability_an_unlisted_parameter_or_a_value_outside_one_of_is_refused():
    _bad([_task(1, "maps.find")])
    _bad([_task(1, "notes.create", {"title": "t", "text": "x"})])
    _bad([_task(1, "camera.capture", {"lens": "side"})])
    _bad([_task(1, "files.list", {"limit": "three"})])  # a number field takes a number
    _bad([])  # never an empty plan


def test_required_values_are_left_to_the_code_so_a_missing_one_becomes_a_question():
    _ok([_task(1, "notes.create", {"title": "t"})])  # body missing: _resolve_parameter_issues asks, not the grammar
    _ok([_task(1, "camera.capture", {})])  # askIfUnspecified lens left out: the code asks


def test_a_reference_has_one_shape_and_never_goes_where_the_code_refuses_it():
    _bad([_task(1, "notes.create", {"title": "t", "body": {"$ref": "task_1"}})])
    _bad([_task(1, "notes.create", {"title": "t", "body": {"$ref": {"task": "task_1", "path": "iso"}}})])
    _bad([_task(1, "notes.create", {"title": "t", "body": {"$ref": {"task": "task_1"}, "extra": 1}})])
    _bad([_task(1, "shell.exec", {"command": {"$ref": {"task": "task_1", "path": "/text"}}})])  # no-reference family
    _bad([_task(1, "transfer.send", {"path": "/a", "to_device": {"$ref": {"task": "task_1"}}})])  # chooses a device
    _ok([_task(1, "transfer.send", {"path": {"$ref": {"task": "task_1"}}, "to_device": "phone"})])  # server file: code
    _bad([_task(1, "chat.reply", {"answer": {"$ref": {"task": "task_1"}}})])


def test_without_task_references_no_reference_fits():
    schema = plan_shape_schema(CAPS, IDS, allow_references=False, devices=[LAPTOP, PHONE])
    _bad([_task(1, "notes.create", {"title": "t", "body": {"$ref": {"task": "task_1"}}})], schema)


def test_ids_and_dependencies_have_the_prompt_shape():
    _bad([{**_task(1, "time.now"), "id": "first"}])
    _bad([_task(1, "time.now", deps=["step one"])])
    _bad([{k: v for k, v in _task(1, "time.now").items() if k != "depends_on"}])
    _bad([{**_task(1, "time.now"), "type": "one_shot"}])  # no field outside the task shape


def _keywords(schema):
    """Every key used anywhere in a schema."""
    if isinstance(schema, dict):
        return set(schema).union(*(_keywords(v) for v in schema.values()))
    if isinstance(schema, list):
        return set().union(*(_keywords(v) for v in schema))
    return set()


def test_no_keyword_the_vllm_grammar_backend_refuses_ISS_0451():
    # One such keyword and the server refuses the whole schema (HTTP 400), so nothing is constrained at all.
    assert "uniqueItems" not in _keywords(_schema(allow_foreach=True))


def test_a_dependency_written_twice_is_kept_once_by_the_code():
    plan = [
        _task(1, "time.now"),
        _task(2, "files.list", {"path": "/tmp"}),
        _task(3, "chat.reply", deps=["task_2", "task_1", "task_2"]),
    ]
    _ok(plan)
    tasks = GoalDecomposer._normalize_tasks(plan, CAPS)
    assert tasks[-1].depends_on == ["task_2", "task_1"]


def test_device_is_one_online_device_that_offers_the_capability():
    _ok([_task(1, "camera.capture", device="phone")])
    _bad([_task(1, "camera.capture", device="laptop")])  # the laptop has no camera capability
    _ok([_task(1, "files.list", {"path": "downloads"}, device="laptop")])
    _bad([_task(1, "files.list", device="tablet")])
    _bad([_task(1, "time.now", device="laptop")])  # a built-in runs on the server: no device field


def test_capabilities_that_take_extra_names_stay_open():
    _ok([_task(1, "text.format", {"template": "{a}", "a": {"$ref": {"task": "task_1", "path": "/text"}}})])
    _ok([_task(1, "transfer.send", {"path": "/a", "to_device": "phone", "note": "x"})])
    assert parameters_schema("x.y", None, True) == {"type": "object"}
    assert parameters_schema("x.y", {"type": "object", "properties": {}}, True) == {"type": "object"}


def test_a_large_parameter_schema_or_a_large_plan_schema_falls_back_to_open_parameters():
    small = _schema(max_parameter_schema_chars=10)
    _ok([_task(1, "notes.create", {"anything": 1})], small)
    _bad([_task(1, "maps.find")], small)  # the capability is still constrained
    tiny = _schema(max_schema_chars=100)
    _ok([_task(1, "camera.capture", {"lens": "side"})], tiny)
    assert all(v["properties"]["parameters"] == {"type": "object"} for v in tiny["items"]["anyOf"])


def test_the_reference_shape_matches_what_the_parser_accepts():
    from pai.planning.references import parse_ref

    for value in ({"$ref": {"task": "task_1"}}, {"$ref": {"task": "s1_task_1", "path": "/items/0/name"}}):
        jsonschema.validate(value, REF_VALUE_SCHEMA)
        parse_ref(value)


# ---------------------------------------------------------------- wiring


def test_the_flag_is_off_by_default():
    assert OrchestratorConfig().constrain_plan_output is False


def _decomposer(monkeypatch, replies, requests):
    class LLM:
        async def generate_request(self, req, route=None):
            requests.append(req)
            return SimpleNamespace(content=replies.pop(0), finish_reason="stop")

    class Router:
        async def describe_capabilities_with_schema(self, user_id):
            return {k: v for k, v in CAPS.items() if not k.startswith("chat.")}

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


async def test_the_planner_request_carries_the_whole_plan_schema_only_with_the_flag(monkeypatch):
    plan = json.dumps([_task(1, "time.now")])
    requests: list = []
    d = _decomposer(monkeypatch, [plan] * 3, requests)
    d.task_references = True
    await d.decompose("what time is it", {"user_id": "u"})
    assert requests[0].json_schema is None
    d.constrain_plan_output = True
    await d.decompose("what time is it", {"user_id": "u"})
    variants = requests[1].json_schema["items"]["anyOf"]
    caps = {v["properties"]["capability"]["const"] for v in variants}
    assert {"time.now", "notes.create", "chat.reply", "chat.ask"} <= caps and "plan.continue" not in caps
    jsonschema.validate(json.loads(plan), requests[1].json_schema)
    d.constrain_plan_output, d.constrain_capability_ids = False, True  # the older, id-only constraint still works
    await d.decompose("what time is it", {"user_id": "u"})
    assert "enum" in requests[2].json_schema["items"]["properties"]["capability"]


def test_foreach_fields_fit_only_when_foreach_is_on_and_only_on_a_step_that_may_fan_out():
    on = plan_shape_schema(CAPS, IDS, allow_references=True, allow_foreach=True, devices=[LAPTOP, PHONE])
    fan = _task(2, "files.list", {"path": {"$item": "/name"}}, ["task_1"], foreach={"task": "task_1", "path": "/items"})
    _ok([fan], on)
    _bad([fan])  # foreach off: neither the field nor the item value fits
    _bad([_task(2, "notes.create", {"title": {"$item": "/name"}}, foreach={"task": "task_1"})], on)  # not a reader
    collect = {"$ref": {"task": "task_2", "path": "/content", "aggregate": "collect"}}
    _ok([_task(3, "notes.create", {"title": "t", "body": collect})], on)
    _bad([_task(3, "notes.create", {"title": "t", "body": collect})])
    _bad([_task(3, "notes.create", {"title": "t", "body": {"$ref": {"task": "task_2", "aggregate": "sum"}}})], on)
