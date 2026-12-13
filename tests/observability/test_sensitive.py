import pytest

from pai.observability import sensitive
from pai.observability.sensitive import MASK, mask_parameters, mask_result
from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, set_tracer
from pai.observability.views import result_entries_view, task_result_view, task_spec_view
from pai.planning.models import TaskSpec
from pai.plugins.manifest import PluginManifest
from pai.tasks.models import TaskResult


@pytest.fixture(autouse=True)
def _clean():
    before = get_tracer()
    sensitive.reset()
    yield
    sensitive.reset()
    set_tracer(before)


def test_built_in_rules_hide_typed_text_and_file_content_but_not_other_parameters():
    p = mask_parameters("keyboard.type", {"text": "my secret", "delayMs": 5})
    assert p == {"text": MASK, "delayMs": 5}
    assert mask_parameters("files.write", {"path": "/tmp/a", "content": "x"}) == {"path": "/tmp/a", "content": MASK}
    assert mask_parameters("camera.capture", {"text": "visible"}) == {"text": "visible"}
    assert mask_result("files.read", {"content": "private"}) == MASK
    assert mask_result("files.read", None) is None and mask_result("camera.capture", {"a": 1}) == {"a": 1}


def test_views_and_result_entries_apply_the_rules():
    assert task_spec_view(TaskSpec(id="t", capability="keyboard.type", parameters={"text": "hi"}))["parameters"] == {
        "text": MASK
    }
    assert (
        task_result_view(TaskResult(task_id="t", success=True, output={"content": "c"}), "files.read")["output"] == MASK
    )
    out = result_entries_view([{"task_id": "t1", "output": {"x": 1}}], {"t1": "files.read"})
    assert out[0]["output"] == MASK


def test_manifest_declared_rules_are_loaded():
    import json
    from pathlib import Path

    raw = json.loads(Path("plugin_registry/plugins/contacts").glob("*/*/manifest.json").__next__().read_text())
    cap = raw["capabilities"][0]
    cap["id"] = "demo.secret"
    cap["sensitiveResult"] = True
    cap.setdefault("parameters", {"type": "object", "properties": {}})["properties"]["pin"] = {
        "type": "string",
        "sensitive": True,
    }
    cap["parameters"]["properties"]["n"] = {"type": "integer"}
    manifest = PluginManifest.model_validate(raw)
    sensitive.reset()
    assert sensitive.load_manifest(manifest) >= 1
    assert mask_parameters("demo.secret", {"pin": "1234", "n": 2}) == {"pin": MASK, "n": 2}
    assert mask_result("demo.secret", {"x": 1}) == MASK


async def test_tool_call_events_hide_sensitive_values():
    store = TraceStore(persist_dir=None)
    tracer = Tracer(store)
    set_tracer(tracer)
    with tracer.start_trace("run", trace_id="tr"):
        tracer.log_tool_call(capability="keyboard.type", plugin="input", device_id="d", parameters={"text": "hunter2"})
        tracer.log_tool_call(capability="files.read", plugin="files", device_id="d", result={"content": "private"})
    text = str([e.attributes for e in store.get_trace("tr")])
    assert "hunter2" not in text and "private" not in text and MASK in text
