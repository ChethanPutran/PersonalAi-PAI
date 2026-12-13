"""The read-only tools of the admin AI.

Every tool only READS what the system already recorded (traces, plans, graphs, diagnoses, device state) and returns a
bounded JSON-able value. None of them executes a capability, changes a setting, approves anything or talks to a device.
What they return (users' goals, page text, model replies, error strings) is untrusted DATA: the assistant wraps it in
boundaries before the model sees it. Traces are already redacted when stored; values are bounded again here.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

MAX_TEXT = 300  # one string inside a result
MAX_OUTPUT_PREVIEW = 500  # a step's output, shown as a preview
MAX_ROWS = 20
PREVIEW_DICT_HALVE_ABOVE = 4  # a dict with more keys than this gets half the text budget per value
PREVIEW_LIST_ITEMS = 5  # list items shown in a preview
MAX_EVENTS = 60


class ToolError(ValueError):
    """The call was wrong (unknown trace, missing argument). The message goes back to the model to fix it."""


@dataclass(frozen=True)
class AdminTool:
    name: str
    description: str
    args: dict[str, str]  # argument name -> what it is ("(optional)" marks optional ones)
    run: Callable[[dict[str, Any]], Awaitable[Any]]


def cut(value: Any, n: int = MAX_TEXT) -> Any:
    if isinstance(value, str):
        return value if len(value) <= n else value[:n] + f"… [{len(value) - n} more characters]"
    return value


def preview(value: Any, n: int = MAX_OUTPUT_PREVIEW) -> Any:
    """A short, JSON-safe look at an output: strings and nested values are cut, big lists are summarised."""
    if isinstance(value, dict):
        return {
            str(k): preview(v, n // 2 if len(value) > PREVIEW_DICT_HALVE_ABOVE else n)
            for k, v in list(value.items())[:12]
        }
    if isinstance(value, list):
        return [preview(v, n // 2) for v in value[:PREVIEW_LIST_ITEMS]] + (
            [f"… {len(value) - PREVIEW_LIST_ITEMS} more items"] if len(value) > PREVIEW_LIST_ITEMS else []
        )
    return cut(value, n)


def _spans(events: list[Any]) -> list[Any]:
    return [e for e in events if e.kind in ("span.end", "trace.end", "error")]


def _step_view(events: list[Any]) -> dict[str, Any]:
    """The plan and what each step did, from the spans the runtime writes (orchestrator.planner, dag.task:*, ...)."""
    plan: list[dict[str, Any]] = []
    decompose: dict[str, Any] = {}
    outcomes: dict[str, dict[str, Any]] = {}
    authz: dict[str, dict[str, Any]] = {}
    route: dict[str, Any] = {}
    replies: list[str] = []
    for e in events:
        a = e.attributes or {}
        if e.kind == "span.end" and e.name == "orchestrator.planner":
            plan = [
                {
                    "id": t.get("id"),
                    "capability": t.get("capability"),
                    "device": t.get("preferred_device"),
                    "depends_on": t.get("depends_on"),
                    "parameters": preview(t.get("parameters"), 160),
                }
                for t in (a.get("plan") or {}).get("tasks", [])
            ]
        elif e.kind == "span.end" and e.name == "decomposer.decompose":
            decompose = {
                k: a.get(k) for k in ("task_count", "llm_ms", "history_message_count", "finish_reason") if k in a
            }
        elif e.kind == "span.end" and e.name == "orchestrator.route":
            route = {k: a.get(k) for k in ("route", "how")}
        elif e.kind == "span.end" and e.name.startswith("dag.task:"):
            task = a.get("task") or {}
            res = a.get("result") or {}
            tid = task.get("id") or a.get("task_id") or e.name
            outcomes[tid] = {
                "success": res.get("success") if res else (False if e.error else None),
                "error": cut(res.get("error") or e.error),
                "device_id": res.get("device_id"),
                "retryable": res.get("retryable"),
                "output_preview": preview(res.get("output")),
                "reference_error": a.get("reference_error"),
                "duration_ms": round(e.duration_ms or 0),
            }
        elif e.kind == "span.end" and e.name == "task_runner.authorize":
            authz[a.get("capability") or "?"] = {"effect": a.get("effect"), "reason": cut(a.get("reason"))}
        elif e.kind == "span.end" and e.name == "orchestrator.chat_reply" and a.get("reply"):
            replies.append(cut(a.get("reply"), 600))
    for step in plan:
        step["outcome"] = outcomes.get(step["id"]) or (
            "did not run" if step["capability"] not in ("chat.reply", "chat.ask") else None
        )
        if step["capability"] in authz:
            step["authorization"] = authz[step["capability"]]
    return {
        "route": route,
        "planner": decompose,
        "steps": plan,
        "reply_to_user": replies[-1] if replies else None,
        "other_outcomes": {k: v for k, v in outcomes.items() if k not in {s["id"] for s in plan}} or None,
    }


def build_tools(
    *, store: Any, device_state: Callable[[str], Awaitable[Any]] | None = None, source: Any = None
) -> dict[str, AdminTool]:
    """`store`: the TraceStore. `device_state(user_id)`: devices and their plugins for one user (optional).
    `source`: a `SourceReader` over the repository (optional); it adds `search_code`, `read_source` and the navigation tools `list_files`, `file_outline`,
    `read_symbol`, `find_references`, `tests_for`."""

    def trace_events(args: dict[str, Any]) -> list[Any]:
        tid = str(args.get("trace_id") or "").strip()
        if not tid:
            raise ToolError("trace_id is required (call list_traces to find one)")
        if store is None or store.get_summary(tid) is None:
            raise ToolError(f"no trace with id {tid!r}")
        events: list[Any] = store.get_trace(tid)
        return events

    async def list_traces(args: dict[str, Any]) -> Any:
        limit = max(1, min(int(args.get("limit") or 10), MAX_ROWS))
        rows = (
            store.list_traces(
                status=args.get("status") or None,
                has_error=True if args.get("has_error") else None,
                user_id=args.get("user_id") or None,
                limit=limit,
            )
            if store is not None
            else []
        )
        return [
            {
                "trace_id": s.trace_id,
                "status": s.status,
                "goal": cut(s.goal, 160),
                "user_id": s.user_id,
                "errors": s.error_count,
                "duration_ms": round(s.duration_ms or 0),
                "started_at": s.started_at,
            }
            for s in rows
        ]

    async def trace_steps(args: dict[str, Any]) -> Any:
        events = trace_events(args)
        s = store.get_summary(str(args["trace_id"]).strip())
        return {
            "trace_id": s.trace_id,
            "status": s.status,
            "goal": cut(s.goal, 400),
            "user_id": s.user_id,
            **_step_view(events),
        }

    def refs_of(attrs: Any) -> list[dict[str, Any]]:
        """Where in PAI's source an error was raised (`code_refs`, innermost first), from a span's attributes."""
        a = attrs if isinstance(attrs, dict) else {}
        detail = a.get("error_detail") if isinstance(a.get("error_detail"), dict) else {}
        refs = a.get("code_refs") or detail.get("code_refs") or []
        return [r for r in refs if isinstance(r, dict) and r.get("file")][:3]

    async def trace_errors(args: dict[str, Any]) -> Any:
        events = trace_events(args)
        out = []
        for e in events:
            if not e.error:
                continue
            row = {
                "span": e.name,
                "error": cut(e.error, 400),
                "at_ms": round((e.timestamp - events[0].timestamp) * 1000),
            }
            refs = refs_of(e.attributes)
            if refs:
                row["origin"] = f"{refs[0]['file']}:{refs[0]['line']} in {refs[0]['function']}"
                row["code_refs"] = refs
            out.append(row)
        return {"count": len(out[:MAX_EVENTS]), "errors": out[:MAX_EVENTS]}

    async def trace_graph(args: dict[str, Any]) -> Any:
        from pai.causal import build_graph
        from pai.causal.view import graph_view

        events = trace_events(args)
        g = graph_view(build_graph(events))
        keep = {n["id"] for n in g["nodes"] if n["kind"] in ("goal", "task", "decision")}
        return {
            "failures": g["failures"],
            "truncated": g["truncated"],
            "nodes": [
                {"id": n["id"], "kind": n["kind"], "status": n["status"], "error": cut(n.get("error"), 200)}
                for n in g["nodes"]
                if n["id"] in keep
            ][:80],
            "edges": [
                f"{e['source']} -> {e['target']} ({e['type']})"
                for e in g["edges"]
                if e["source"] in keep and e["target"] in keep
            ][:120],
        }

    async def diagnose(args: dict[str, Any]) -> Any:
        from pai.causal import build_graph, propose
        from pai.causal import diagnose as run
        from pai.causal.view import diagnosis_view

        graph = build_graph(trace_events(args))
        d = run(graph, args.get("failure_id") or None)
        node = graph.node(d.root_cause.node_id) if d.root_cause is not None else None
        refs = refs_of(node.attributes) if node is not None else []
        return {
            **diagnosis_view(d),
            **({"code_refs": refs} if refs else {}),
            "proposals": [cut(json.dumps(p.to_dict(), default=str), 400) for p in propose(graph, d)][:5],
        }

    async def devices(args: dict[str, Any]) -> Any:
        if device_state is None:
            raise ToolError("device state is not available")
        uid = str(args.get("user_id") or "").strip()
        if not uid and args.get("trace_id"):
            s = store.get_summary(str(args["trace_id"]).strip()) if store is not None else None
            uid = (s.user_id if s else "") or ""
        if not uid:
            raise ToolError("give user_id, or a trace_id whose owner's devices you want")
        return await device_state(uid)

    tools = [
        AdminTool(
            "list_traces",
            "Recent requests, newest first: id, status, goal, errors.",
            {
                "status": "(optional) running | completed | failed",
                "has_error": "(optional) true = only those with errors",
                "user_id": "(optional)",
                "limit": f"(optional) at most {MAX_ROWS}",
            },
            list_traces,
        ),
        AdminTool(
            "trace_steps",
            "The plan of one request and what each step did: capability, device, parameters, outcome "
            "(success, error, output preview), authorization, the planner's timing, and the reply the user got. Start here.",
            {"trace_id": "the request id"},
            trace_steps,
        ),
        AdminTool(
            "trace_errors",
            "Every error recorded in one request, in time order. An error raised by PAI code also has `origin` "
            "(file:line in function, relative to the repo root) and `code_refs`: read_source that file around that line "
            "before you explain or fix it.",
            {"trace_id": "the request id"},
            trace_errors,
        ),
        AdminTool(
            "trace_graph",
            "The causal graph of one request, reduced to the request, its steps and decisions: status and "
            "error per node, and the edges (cause -> effect).",
            {"trace_id": "the request id"},
            trace_graph,
        ),
        AdminTool(
            "diagnose",
            "The system's deterministic root-cause analysis of a failed request: cause, confidence, evidence, "
            "alternatives and proposed fixes (text only). When the root cause is an error raised by PAI code it also has `code_refs` "
            "(file, line, function): read_source them.",
            {"trace_id": "the request id", "failure_id": "(optional) a node id from trace_graph"},
            diagnose,
        ),
        AdminTool(
            "devices",
            "A user's devices: status, connected, and per device the plugins installed/enabled with their "
            "version and folder settings.",
            {"trace_id": "(optional) the owner of this trace", "user_id": "(optional)"},
            devices,
        ),
    ]
    if source is not None:
        from .source import SourceError

        async def search_code(args: dict[str, Any]) -> Any:
            try:
                return source.search(args)
            except SourceError as exc:
                raise ToolError(str(exc)) from exc

        async def read_source(args: dict[str, Any]) -> Any:
            try:
                return source.read(args)
            except (SourceError, ValueError) as exc:
                raise ToolError(str(exc)) from exc

        def wrap(method: Callable[[dict[str, Any]], Any]) -> Callable[[dict[str, Any]], Awaitable[Any]]:
            async def run(args: dict[str, Any]) -> Any:
                try:
                    return method(args)
                except (SourceError, ValueError) as exc:
                    raise ToolError(str(exc)) from exc

            return run

        tools += [
            AdminTool(
                "list_files",
                "List the readable files (with line counts) and subfolders of a source folder.",
                {
                    "path": "folder relative to the repo root, e.g. src/pai/planning",
                    "pattern": "(optional) only names containing this",
                    "recursive": "(optional) true to include everything below it",
                },
                wrap(source.list_files),
            ),
            AdminTool(
                "file_outline",
                "The classes, functions and methods of one file (.py, .js, .dart) with their line ranges: "
                "find the part you need before reading it.",
                {"path": "file relative to the repo root"},
                wrap(source.outline),
            ),
            AdminTool(
                "read_symbol",
                "Read one WHOLE function, method or class of a Python file by name (up to 300 lines), numbered. "
                "Better than read_source when you know the name.",
                {"path": "a .py file relative to the repo root", "symbol": "function, Class or Class.method"},
                wrap(source.read_symbol),
            ),
            AdminTool(
                "find_references",
                "Where a name is defined, imported, used and tested (whole word), counted by kind. "
                "Use it before claiming something is unused, or to see who calls a function.",
                {
                    "symbol": "a function, class or constant name (3+ characters)",
                    "path": "(optional) a folder or file to look in",
                },
                wrap(source.references),
            ),
            AdminTool(
                "tests_for",
                "Which tests mention a source file's module (and which test files are named after it). "
                "Use it before saying a test is missing.",
                {"path": "a source file relative to the repo root"},
                wrap(source.tests_for),
            ),
            AdminTool(
                "search_code",
                "Find where something is in PAI's source (a function, an error message, a capability id): "
                "up to 20 matching lines with file and line number.",
                {
                    "query": "text to find (3+ characters, case-insensitive)",
                    "path": "(optional) a folder or file to look in, e.g. src/pai/planning",
                },
                search_code,
            ),
            AdminTool(
                "read_source",
                "Read lines of one source file (numbered). Read the real code before proposing a change to it.",
                {
                    "path": "file relative to the repo root",
                    "start": "(optional) first line",
                    "end": "(optional) last line; at most 160 lines per call",
                },
                read_source,
            ),
        ]
    return {t.name: t for t in tools}


def render_catalog(tools: dict[str, AdminTool]) -> str:
    lines = []
    for t in tools.values():
        args = ", ".join(f'"{k}": {v}' for k, v in t.args.items())
        lines.append(f"- {t.name}({{{args}}}): {t.description}")
    lines.append(
        '- answer({"text": "<markdown>"}): give your final answer to the administrator. Ends the conversation turn.'
    )
    return "\n".join(lines)
