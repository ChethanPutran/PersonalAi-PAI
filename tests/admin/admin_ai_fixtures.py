"""A stored trace built the way the runtime writes one, and a store that serves it (shared by the admin AI tests)."""

from types import SimpleNamespace

from pai.observability.events import TraceEvent


def ev(kind, name, t, **attrs):
    error = attrs.pop("error", None)
    return TraceEvent(
        trace_id="tr1",
        span_id=f"{name}-{t}",
        parent_span_id="root",
        kind=kind,
        name=name,
        timestamp=1000.0 + t,
        duration_ms=attrs.pop("duration_ms", 5.0),
        attributes=attrs,
        error=error,
    )


PLAN = {
    "tasks": [
        {
            "id": "task_1",
            "capability": "browser.navigate",
            "parameters": {"url": "https://x.y"},
            "depends_on": [],
            "preferred_device": "dev-cat",
        },
        {
            "id": "task_2",
            "capability": "files.write",
            "parameters": {"path": "/home/pai/a.txt", "content": "***hidden***"},
            "depends_on": ["task_1"],
            "preferred_device": "dev-cat",
        },
        {"id": "task_3", "capability": "chat.reply", "parameters": {"raw": True}, "depends_on": ["task_2"]},
    ]
}
EVENTS = [
    ev("trace.start", "orchestrator.run", 0, goal="save the page"),
    ev("span.end", "orchestrator.route", 1, route="act", how="rule"),
    ev("span.end", "decomposer.decompose", 2, task_count=3, llm_ms=1200, history_message_count=1, finish_reason="stop"),
    ev("span.end", "orchestrator.planner", 3, plan=PLAN),
    ev(
        "span.end",
        "dag.task:browser.navigate",
        4,
        task={"id": "task_1"},
        result={
            "success": True,
            "device_id": "dev-cat",
            "output": {"ok": True, "data": {"status": 429, "text": "x" * 4000}},
        },
    ),
    ev(
        "span.end",
        "task_runner.authorize",
        5,
        capability="files.write",
        effect="deny",
        reason="Path is outside allowed roots",
    ),
    ev(
        "span.end",
        "dag.task:files.write",
        6,
        task={"id": "task_2"},
        result={"success": False, "error": "Path is outside allowed roots"},
        error="PermissionError: outside",
    ),
    ev("span.end", "orchestrator.chat_reply", 7, reply="I could not save the file."),
    ev("trace.end", "orchestrator.run", 8, status="failed"),
]
SUMMARY = SimpleNamespace(
    trace_id="tr1",
    status="failed",
    goal="save the page",
    user_id="u1",
    error_count=2,
    duration_ms=8000,
    started_at=1000.0,
)


class FakeStore:
    def get_summary(self, tid):
        return SUMMARY if tid == "tr1" else None

    def get_trace(self, tid):
        return EVENTS if tid == "tr1" else []

    def list_traces(self, **kw):
        return [SUMMARY] if kw.get("status") in (None, "failed") else []
