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


def test_star_follows_items_and_reports_an_array_of_the_field_type():
    assert resolve_shape(LIST, "/results/*/iso") == (True, {"type": "array", "items": {"type": "string"}})
    assert resolve_shape(LIST, "/results/*")[1] == {"type": "array", "items": TIME}
    assert not resolve_shape(LIST, "/results/*/nope")[0]
    assert not resolve_shape(TIME, "/iso/*")[0]  # `*` on a string cannot exist
    assert resolve_shape({"type": "object", "properties": {"r": {"type": "array"}}}, "/r/*/x") == (
        True,
        None,
    )  # items undeclared
    assert output_reference_problem(LIST, "/results/*/iso", "array") is None
    assert "string" not in (output_reference_problem(LIST, "/results/*/iso", "array") or "")
    assert output_reference_problem(LIST, "/results/*/iso", "string")  # an array does not fit a string parameter
    assert output_reference_problem(LIST, "/results/*/nope", "array")  # the field is not declared


def test_an_undeclared_shape_or_an_open_object_accepts_any_path():
    assert output_reference_problem(None, "/anything") is None
    assert output_reference_problem({"type": "object"}, "/anything") is None  # no properties declared
    assert (
        output_reference_problem(
            {"type": "object", "properties": {"a": {"type": "string"}}, "additionalProperties": True}, "/b"
        )
        is None
    )


def test_the_type_at_the_path_must_fit_the_parameter():
    assert output_reference_problem(TIME, "/iso", "string") is None
    assert output_reference_problem(TIME, "/offset", "number") is None  # an integer is a number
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
    "calc.eval": {
        "parameters": {"type": "object", "properties": {"expression": {"type": "string"}}}
    },  # declares nothing
    "files.write": {
        "parameters": {
            "type": "object",
            "required": ["path", "content"],
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
        }
    },
}


def _plan(path, producer="time.now"):
    return GoalDecomposer._normalize_tasks(
        [
            {"id": "t1", "capability": producer, "parameters": {}},
            {"id": "t2", "capability": "files.write", "parameters": {"path": "/p", "content": ref("t1", path)}},
        ],
        AVAILABLE,
        allow_references=True,
    )


def test_a_path_in_the_declared_shape_is_accepted():
    assert _plan("/iso")


def test_a_path_that_does_not_exist_is_rejected_while_planning():
    with pytest.raises(ValueError, match=r"no '/timezone'.*{iso: string, offset: integer}"):
        _plan("/timezone")


def test_a_field_of_the_wrong_type_is_rejected_while_planning():
    with pytest.raises(ValueError, match="/offset is integer but the parameter needs string"):
        _plan("/offset")


def test_a_producer_that_declares_nothing_is_not_checked():
    assert _plan("/whatever", producer="calc.eval")


def test_the_capability_list_shows_the_result_line():
    text = GoalDecomposer._render_capabilities(AVAILABLE)
    assert "result: {iso: string, offset: integer}" in text
    assert text.count("result:") == 1  # only the capability that declares one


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


# ---------------------------------------------------------------- the shipped plugins


def _shape(plugin_dir, capability):
    paths = sorted(
        Path("plugin_registry/plugins", plugin_dir).glob("*/*/manifest.json"),
        key=lambda p: tuple(int(x) for x in p.parent.parent.name.split(".")),
    )
    # the newest version of the first platform listed is the one that declares the shapes
    manifests = [
        PluginManifest.model_validate(json.loads(p.read_text()))
        for p in paths
        if p.parent.parent.name == paths[-1].parent.parent.name
    ]
    return [m.capability_schemas[capability].get("output") for m in manifests if capability in m.capability_schemas]


@pytest.mark.parametrize(
    "plugin,capability,good,bad",
    [
        ("files_server", "files.read", "/content", "/text"),
        ("files_server", "files.list", "/entries", "/files"),
        ("files_server", "files.stat", "/size", "/length"),
        ("device_info", "device.info", "/battery/percent", "/battery/level"),
        ("location", "location.get", "/latitude", "/lat"),
        ("browser", "browser.navigate", "/text", "/body"),
        ("camera", "camera.capture", "/path", "/file"),
        ("camera", "camera.record", "/duration_ms", "/duration"),
        ("contacts", "contacts.search", "/contacts/0/name", "/contacts/0/phone"),
        ("contacts", "contacts.get", "/emails/0", "/email"),
        ("phone", "clipboard.read", "/text", "/content"),
        ("phone", "app.list", "/apps/0/name", "/apps/0/title"),
        ("phone", "app.launch", "/launched/id", "/launched/package"),
    ],
)
def test_the_shipped_plugins_declare_shapes_that_the_planner_can_check(plugin, capability, good, bad):
    shapes = _shape(plugin, capability)
    assert shapes and all(shapes)
    for shape in shapes:
        assert output_reference_problem(shape, good) is None
        assert output_reference_problem(shape, bad) is not None


def test_the_android_files_plugin_reads_content_like_the_others():
    # files 1.2.8 android follows the shared files contract (PAI-ORCH-034 4.7): `content`, as on the server and the
    # desktop (it still returns `text` for one version, undeclared, so a plan cannot pick the old name).
    android = Path("plugin_registry/plugins/files")
    versions = [
        p for p in android.iterdir() if (p / "android" / "manifest.json").exists()
    ]  # a version may be Linux-only
    newest = sorted(versions, key=lambda p: tuple(int(x) for x in p.name.split(".")))[-1]
    droid = PluginManifest.model_validate(json.loads((newest / "android" / "manifest.json").read_text()))
    shape = droid.capability_schemas["files.read"]["output"]
    assert output_reference_problem(shape, "/content", "string") is None
    assert output_reference_problem(shape, "/text") is not None


@pytest.mark.parametrize(
    "plugin,capability,field",
    [
        ("desktop", "clipboard.read", "/text"),
        ("shell", "shell.exec", "/stdout"),
        ("screen", "screen.capture", "/path"),
        ("computer_control", "computer.observe", "/observation_id"),
        ("computer_control", "computer.apps.foreground", "/title"),
    ],
)
def test_a_native_plugin_that_returns_text_declares_its_text_fields_and_stays_open(plugin, capability, field):
    shapes = _shape(plugin, capability)  # one per platform
    assert shapes
    for shape in shapes:
        assert shape["additionalProperties"] is True
        assert output_reference_problem(shape, field, "string") is None
        assert output_reference_problem(shape, field, "array") is not None  # the text is not a list
        assert output_reference_problem(shape, field + "/0") is not None  # and has nothing inside
        assert output_reference_problem(shape, "/exit_code") is None  # a field it returns but does not list


def test_the_builtins_declare_their_results():
    from types import SimpleNamespace

    from pai.orchestration.builtins.devices import build_device_capabilities

    caps = {c.id: c for c in build_device_capabilities(SimpleNamespace())}
    assert output_reference_problem(caps["device.list"].output, "/devices/0/name", "string") is None
    assert output_reference_problem(caps["device.list"].output, "/devices/0/model") is not None
    assert output_reference_problem(caps["device.list"].output, "/online", "integer") is None
    declared = {
        "plugin.list": "/plugins/0/id",
        "capability.list": "/count",
        "account.activity": "/operations/0/status",
        "usage.get": "/anything",
        "memory.search": "/results/0/text",
    }
    shapes = {
        "plugin.list": assist._PLUGIN_LIST,
        "capability.list": assist._CAPABILITY_LIST,
        "account.activity": assist._ACTIVITY,
        "usage.get": assist._USAGE,
        "memory.search": assist._MEMORY,
    }
    for cap, path in declared.items():
        assert output_reference_problem(shapes[cap], path) is None, cap
    assert output_reference_problem(assist._MEMORY, "/results/0/text", "string") is None
    assert output_reference_problem(assist._MEMORY, "/hits") is not None


def test_request_diagnose_declares_its_result():
    shape = assist._DIAGNOSIS
    assert output_reference_problem(shape, "/cause/code", "string") is None
    assert output_reference_problem(shape, "/proposals/0/steps/0", "string") is None
    assert output_reference_problem(shape, "/found", "boolean") is None
    assert output_reference_problem(shape, "/proposals/0/needs", "string") is None
    assert output_reference_problem(shape, "/root_cause") is not None


def test_task_schedule_agent_and_watch_builtins_declare_their_results():
    from pai.agent.handlers import build_agent_capabilities
    from pai.orchestration.builtins.schedule import build_schedule_capabilities
    from pai.orchestration.builtins.tasks import build_task_capabilities
    from pai.watch.handlers import build_watch_capabilities

    caps = {}
    for built in (
        build_task_capabilities(None),
        build_schedule_capabilities(None, None),
        build_agent_capabilities(None),
        build_watch_capabilities(None),
    ):
        caps.update({c.id: c for c in built})
    ok = {
        "task.list": "/tasks/0/status",
        "task.get": "/status",
        "schedule.create": "/next_fire_at",
        "schedule.list": "/schedules/0/id",
        "schedule.delete": "/deleted",
        "agent.start": "/agent_id",
        "agent.status": "/result",
        "agent.cancel": "/state",
        "agent.list": "/agents/0/goal",
        "agent.message": "/delivered",
        "watch.create": "/id",
        "watch.status": "/watches/0/summary",
        "watch.list": "/watches/0/status",
        "watch.stop": "/status",
    }
    for cap, path in ok.items():
        assert caps[cap].output is not None, cap
        assert output_reference_problem(caps[cap].output, path) is None, (cap, path)
    assert output_reference_problem(caps["task.list"].output, "/tasks/0/owner") is not None  # closed rows
    assert output_reference_problem(caps["schedule.list"].output, "/schedules/0/body") is not None
    assert output_reference_problem(caps["agent.start"].output, "/steps") is not None
    assert output_reference_problem(caps["task.get"].output, "/parameters/x") is None  # open: a task record
    assert output_reference_problem(caps["watch.status"].output, "/progress/loss") is None


def test_transfer_builtins_declare_their_results():
    from pai.transfer.handlers import build_transfer_capabilities

    caps = {c.id: c for c in build_transfer_capabilities(None, None)}
    for cap in ("transfer.send", "transfer.stage", "transfer.cancel", "transfer.status"):
        assert output_reference_problem(caps[cap].output, "/status", "string") is None, cap
        assert output_reference_problem(caps[cap].output, "/saved_as") is None, cap
        assert output_reference_problem(caps[cap].output, "/size", "string") is not None, cap
    assert output_reference_problem(caps["transfer.status"].output, "/transfers/0/summary", "string") is None
    assert output_reference_problem(caps["transfer.send"].output, "/transfers") is None  # open view


# ---------------------------------------------------------------- the retry message says what fits (ISS-0315)

PS = {  # docker.ps: `entries` is TEXT (one line per container), not a list
    "type": "object",
    "properties": {"ok": {"type": "boolean"}, "count": {"type": "integer"}, "entries": {"type": "string"}},
}
PLACES = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "results": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}}}},
    },
}


def test_a_missing_path_names_the_paths_that_exist_and_what_a_text_field_is():
    msg = output_reference_problem(PS, "/entries/0/name", "string") or ""
    assert "/ok" in msg and "/count" in msg and "/entries" in msg  # the real paths, not only the shape
    assert "text" in msg and "cannot be indexed" in msg  # `entries` is one string: no /entries/0
    assert "write the value in the plan" in msg  # the way out when no field has it


def test_a_list_into_text_points_at_render_list_and_one_item_field():
    msg = output_reference_problem(PLACES, "/results", "string") or ""
    assert "text.render_list" in msg and "/results/0/name" in msg
    assert "nothing is converted automatically" in msg  # the rule itself is unchanged


def test_an_object_into_text_lists_the_text_fields_it_has():
    msg = output_reference_problem(TIME, "", "string") or ""
    assert "/iso" in msg and "nothing is converted automatically" in msg
    assert "/offset" not in msg  # an integer is not a text field


def test_a_flag_into_text_says_to_write_the_text():
    msg = output_reference_problem(PLACES, "/ok", "string") or ""
    assert "boolean" in msg and "write the text" in msg


def test_a_path_that_joins_several_fields_is_told_to_use_one_ISS_0315():
    """Live tier C `nearest_pharmacy_route`: path '/distance\\n\\nduration\\n\\nsteps' to build one note body."""
    msg = output_reference_problem(TIME, "/iso\n\noffset", "string") or ""
    assert "ONE field" in msg and "one step per field" in msg


def test_the_whole_result_of_a_capture_may_fill_a_file_parameter_ISS_0315():
    """`image` = the whole screen.capture result is a FILE handle the scheduler resolves; its object shape is not
    compared with the parameter's text type (live tier C screenshot_describe_note_send). A text field still is."""
    capture = {"type": "object", "properties": {"ok": {"type": "boolean"}, "path": {"type": "string"}}}
    avail = {
        "screen.capture": {"output": capture, "parameters": {"type": "object", "properties": {}}},
        "image.describe": {
            "parameters": {"type": "object", "required": ["image"], "properties": {"image": {"type": "string"}}}
        },
        "files.write": AVAILABLE["files.write"],
    }

    def plan(consumer, params):
        return GoalDecomposer._normalize_tasks(
            [
                {"id": "t1", "capability": "screen.capture", "parameters": {}},
                {"id": "t2", "capability": consumer, "parameters": params},
            ],
            avail,
            allow_references=True,
        )

    assert plan("image.describe", {"image": ref("t1")})
    assert plan("image.describe", {"image": ref("t1", "/path")})
    with pytest.raises(ValueError, match="does not take a file"):  # a text parameter is still refused
        plan("files.write", {"path": "/p", "content": ref("t1")})


def test_common_shape_keeps_what_every_shape_agrees_on():
    from pai.planning.output_shapes import common_shape, output_reference_problem

    a = {"type": "object", "properties": {"x": {"type": "string", "enum": ["p"]}, "y": {"type": "integer"}}, "required": ["x", "y"]}
    b = {"type": "object", "properties": {"x": {"type": "string", "enum": ["q"]}, "y": {"type": "string"}}, "required": ["x"]}
    merged = common_shape([a, b])
    assert merged == {"type": "object", "properties": {"x": {"type": "string"}}, "additionalProperties": True, "required": ["x"]}
    assert output_reference_problem(merged, "/y") is None  # left open: checked at run time, never refused here
    assert output_reference_problem(merged, "/x", "integer")  # agreed: still checked
    assert common_shape([a, None]) is None and common_shape([{"type": "string"}, {"type": "array"}]) is None
    assert common_shape([{"type": "array", "items": {"type": "string"}}] * 2) == {"type": "array", "items": {"type": "string"}}
