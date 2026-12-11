"""`tracing.tool_results`: how much of a tool's output a trace may hold (hidden | declared | full)."""
import pytest

from pai.config.models.tracing import TracingConfig
from pai.devices.models import DeviceFrame
from pai.executors.device import DeviceExecutor
from pai.observability import sensitive
from pai.observability.sensitive import HIDDEN_RESULT, MASK, configure_result_capture, mask_result
from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, set_tracer
from pai.observability.views import task_result_view
from pai.tasks.models import TaskResult

SECRET = {"content": "my private notes", "n": 3}


@pytest.fixture(autouse=True)
def _clean():
    before = get_tracer()
    sensitive.reset()
    yield
    sensitive.reset()
    set_tracer(before)


def test_config_default_is_the_strict_mode():
    assert TracingConfig().tool_results == "hidden"            # the schema default, not what a local overrides.yaml sets


def test_hidden_records_no_output_content_for_any_capability():
    configure_result_capture("hidden")
    assert mask_result("web.search", SECRET) == HIDDEN_RESULT
    assert mask_result("files.read", SECRET) == HIDDEN_RESULT
    assert mask_result("web.search", {}) == {} and mask_result("web.search", None) is None       # nothing to hide


def test_declared_hides_only_what_a_manifest_declares():
    configure_result_capture("declared")
    assert mask_result("web.search", SECRET) == SECRET
    assert mask_result("files.read", SECRET) == MASK


def test_full_records_everything_even_declared_private_output():
    configure_result_capture("full")
    assert mask_result("files.read", SECRET) == SECRET
    assert task_result_view(TaskResult(task_id="t", success=True, output=SECRET), "files.read")["output"] == SECRET


def test_full_is_refused_in_production_and_an_unknown_mode_is_an_error():
    assert configure_result_capture("full", environment="production") == "hidden"
    assert mask_result("web.search", SECRET) == HIDDEN_RESULT
    with pytest.raises(ValueError):
        configure_result_capture("everything")


def test_secrets_are_still_scrubbed_in_full_mode():
    configure_result_capture("full")
    store = TraceStore(persist_dir=None)
    tracer = Tracer(store); set_tracer(tracer)
    with tracer.start_trace("run", trace_id="tr"):
        tracer.log_tool_call(capability="web.search", plugin="x", device_id="d",
                             result={"text": "ok", "api_key": "sk-abcdefghijklmnopqrstuvwxyz"})
    text = str([e.attributes for e in store.get_trace("tr")])
    assert "sk-abcdefghijkl" not in text and "ok" in text


async def test_a_device_result_is_traced_as_the_plugins_output_not_the_send_ack():
    from types import SimpleNamespace
    store = TraceStore(persist_dir=None)
    tracer = Tracer(store); set_tracer(tracer)
    for mode, visible in (("hidden", False), ("full", True)):
        configure_result_capture(mode)

        class DM:
            async def send(self, device_id, payload):
                ex.deliver_result(payload.request_id, DeviceFrame(
                    type="result", request_id=payload.request_id,
                    result={"ok": True, "data": {"entries": ["a.log"]}}))

            def note_activity(self, *_):
                pass

        ex = DeviceExecutor(DM())
        await ex.start()
        task = SimpleNamespace(id=f"t-{mode}", capability="files.list", device_id="dev", parameters={"path": "/x"},
                               plugin="files_server", type="one_shot", retry_count=0, recovery_count=0,
                               idempotency_key=None, timeout=5, metadata={}, authorization=None)
        with tracer.start_trace(f"run-{mode}", trace_id=f"tr-{mode}"):
            res = await ex.execute_task(task)
        events = [e for e in store.get_trace(f"tr-{mode}") if e.kind == "tool.result"]
        assert len(events) == 1 and events[0].attributes["plugin"] == "files_server"
        assert ("a.log" in str(events[0].attributes["result"])) is visible
        assert res.output["data"]["entries"] == ["a.log"]            # the task itself always gets the real value
