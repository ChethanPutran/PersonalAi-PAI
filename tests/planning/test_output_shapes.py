"""Declared output shapes (planning/output_shapes.py, GoalDecomposer, manifest `outputSchema`, built-in `output`)."""
import json
from pathlib import Path

import pytest

from pai.orchestration.builtins import assist
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.output_shapes import describe_shape, output_reference_problem, resolve_shape
from pai.plugins.manifest import PluginManifest

TIME = {"type": "object", "properties": {"iso": {"type": "string"}, "offset": {"type": "integer"}}}
LIST = {"type": "object", "properties": {"results": {"type": "array", "items": TIME}}}


def ref(task, path=""):
    return {"$ref": {"task": task, **({"path": path} if path else {})}}


# ---------------------------------------------------------------- the helpers

def test_a_path_must_exist_in_the_declared_shape():
    assert resolve_shape(TIME, "/iso") == (True, {"type": "string"})
    assert resolve_shape(TIME, "")[0] and resolve_shape(LIST, "/results/0/iso") == (True, {"type": "string"})
    for bad in ("/nope", "/iso/deeper", "/results/x", "/results/0/nope"):
        assert not resolve_shape(LIST if "results" in bad else TIME, bad)[0], bad


def test_an_undeclared_shape_or_an_open_object_accepts_any_path():
    assert output_reference_problem(None, "/anything") is None
    assert output_reference_problem({"type": "object"}, "/anything") is None                       # no properties declared
    assert output_reference_problem({"type": "object", "properties": {"a": {"type": "string"}}, "additionalProperties": True},
                                    "/b") is None


def test_the_type_at_the_path_must_fit_the_parameter():
    assert output_reference_problem(TIME, "/iso", "string") is None
    assert output_reference_problem(TIME, "/offset", "number") is None                             # an integer is a number
    assert "needs string" in output_reference_problem(TIME, "/offset", "string")
    assert "needs array" in output_reference_problem(TIME, "/iso", "array")
    assert "no '/nope'" in output_reference_problem(TIME, "/nope", "string")


def test_the_shape_is_shown_in_one_line():
    assert describe_shape(TIME) == "{iso: string, offset: integer}"
    assert describe_shape(LIST) == "{results: [{iso: string, offset: integer}]}"
    assert describe_shape({"type": "string"}) == "string" and describe_shape(None) == "any"


# ---------------------------------------------------------------- the planner

AVAILABLE = {
    "time.now": {"output": TIME, "parameters": {"type": "object", "properties": {}}},
    "calc.eval": {"parameters": {"type": "object", "properties": {"expression": {"type": "string"}}}},   # declares nothing
    "files.write": {"parameters": {"type": "object", "required": ["path", "content"], "properties": {
        "path": {"type": "string"}, "content": {"type": "string"}}}},
}


def _plan(path, producer="time.now"):
    return GoalDecomposer._normalize_tasks(
        [{"id": "t1", "capability": producer, "parameters": {}},
         {"id": "t2", "capability": "files.write", "parameters": {"path": "/p", "content": ref("t1", path)}}],
        AVAILABLE, allow_references=True)


def test_a_path_in_the_declared_shape_is_accepted():
    assert _plan("/iso")


def test_a_path_that_does_not_exist_is_rejected_while_planning():
    with pytest.raises(ValueError, match="no '/timezone'.*{iso: string, offset: integer}"):
        _plan("/timezone")


def test_a_field_of_the_wrong_type_is_rejected_while_planning():
    with pytest.raises(ValueError, match="/offset is integer but the parameter needs string"):
        _plan("/offset")


def test_a_producer_that_declares_nothing_is_not_checked():
    assert _plan("/whatever", producer="calc.eval")


def test_the_capability_list_shows_the_result_line():
    text = GoalDecomposer._render_capabilities(AVAILABLE)
    assert "result: {iso: string, offset: integer}" in text
    assert text.count("result:") == 1                                        # only the capability that declares one


# ---------------------------------------------------------------- manifests and built-ins

def _manifest(extra):
    path = next(Path("plugin_registry/plugins/files_server").glob("*/*/manifest.json"))
    data = json.loads(path.read_text())
    data["capabilities"] = [{"id": "demo.now", "description": "time", **extra}]
    return data


def test_a_manifest_can_declare_the_result_shape():
    shape = {"type": "object", "properties": {"iso": {"type": "string"}}}
    m = PluginManifest.model_validate(_manifest({"outputSchema": shape}))
    assert m.capability_schemas["demo.now"]["output"]["properties"]["iso"]["type"] == "string"
    assert "output" not in PluginManifest.model_validate(_manifest({})).capability_schemas["demo.now"]


def test_the_time_and_calc_builtins_declare_their_results():
    assert assist._MOMENT["properties"]["iso"]["type"] == "string"
    assert "result" in assist._CALC_RESULT["properties"]
