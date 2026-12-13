from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer
from pai.observability.views import error_view, plan_view, task_result_view, task_spec_view
from pai.planning.models import Plan, TaskSpec
from pai.tasks.models import TaskResult


def _plan():
    a = TaskSpec(
        id="t1", capability="camera.capture", parameters={"facing": "back", "api_key": "sk-abcdefghijklmnopqrstuv"}
    )
    b = TaskSpec(id="t2", capability="chat.reply", depends_on=["t1"])
    return Plan(goal="take a photo", tasks=[a, b])


def test_plan_view_lists_every_task_with_parameters_and_edges():
    v = plan_view(_plan())
    assert v["goal"] == "take a photo"
    assert [t["id"] for t in v["tasks"]] == ["t1", "t2"]
    assert v["tasks"][0]["parameters"]["facing"] == "back"
    assert v["tasks"][1]["depends_on"] == ["t1"]


def test_task_spec_view_never_raises_on_odd_objects():
    assert task_spec_view(object())["id"] is None


def test_task_result_view_and_error_view():
    r = task_result_view(TaskResult(task_id="x", success=False, error="boom", output={"ok": False}))
    assert r["error"] == "boom" and r["output"] == {"ok": False}
    assert task_result_view(None) is None
    try:
        try:
            raise KeyError("inner")
        except KeyError as e:
            raise RuntimeError("outer") from e
    except RuntimeError as exc:
        d = error_view(exc)
    assert d["type"] == "RuntimeError" and d["caused_by"] == ["KeyError: 'inner'"]


async def test_span_attributes_are_redacted():
    store = TraceStore(persist_dir=None)
    tracer = Tracer(store)
    with tracer.start_trace("t", trace_id="abc"):
        with tracer.span("s", plan=plan_view(_plan())) as sp:
            sp.set_attribute("task", task_spec_view(_plan().tasks[0]))
    text = str([e.attributes for e in store.get_trace("abc")])
    assert "facing" in text and "sk-abcdefghijklmnopqrstuv" not in text
