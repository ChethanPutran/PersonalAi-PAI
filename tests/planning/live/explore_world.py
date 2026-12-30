"""A simulated desktop for the exploring tests (PAI-ORCH-038): the real planner stack and the real orchestrator phases,
with a scheduler that answers file and search calls from a dictionary instead of a device.

Used with a scripted model (tests/orchestration/test_explore.py) and with the real one (test_explore_live.py).
"""

from __future__ import annotations

import json
import posixpath
import re
from types import SimpleNamespace
from typing import Any

from pai.common.enums.permission import Origin
from pai.llm.models import LLMResponse
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.planning.dag_models import DagResult, DagStatus, SkippedTask
from pai.planning.explore import ExploreLimits
from pai.planning.models import Plan, TaskSpec
from pai.tasks.models import TASK_CANCELLED, TaskResult
from tests.planning.live import harness

SDK = "/home/chethan/Desktop/flutter_sdk/flutter"
FILES = {
    f"{SDK}/README.md": "# Flutter\nFlutter is Google's SDK for crafting beautiful, fast user experiences.",
    f"{SDK}/bin/flutter": "#!/usr/bin/env bash",
    f"{SDK}/bin/cache/flutter.version.json": '{"frameworkVersion": "3.38.2", "channel": "stable"}',
    f"{SDK}/packages/flutter/pubspec.yaml": "name: flutter",
}
SEARCH = {
    "results": [
        {
            "title": "Flutter 3.41.0 release notes",
            "url": "https://docs.flutter.dev/release/release-notes/release-notes-3.41.0",
            "snippet": "Flutter 3.41.0 is the latest stable release (December 2026).",
        }
    ]
}


class World:
    """Plays ``DAGScheduler``: runs steps against ``files`` and keeps what ran, in order."""

    def __init__(self, files: dict[str, str] | None = None, *, asks: bool = True, deny: tuple[str, ...] = ()) -> None:
        self.files = dict(FILES if files is None else files)
        self.asks, self.deny = asks, deny
        self.printed: str | None = None
        self.runs: list[tuple[TaskSpec, ExecutionContext]] = []
        self.dialogs: list[str] = []  # the approval texts a person would have seen
        self.tasks: dict[str, SimpleNamespace] = {}
        self.store = SimpleNamespace(get=self._task)

    async def _task(self, task_id: str) -> SimpleNamespace | None:
        return self.tasks.get(task_id)

    @property
    def ran(self) -> list[str]:
        return [str(spec.capability) for spec, _ in self.runs]

    async def execute(self, tasks: list[TaskSpec], context: ExecutionContext, **_: Any) -> DagResult:
        out = DagResult(status=DagStatus.COMPLETED)
        for spec in tasks:
            if set(spec.depends_on) & {*out.failed, *out.skipped}:
                out.skipped.append(spec.id)
                out.results.append(SkippedTask(task_id=spec.id, error="dependency failed", capability=spec.capability))
                continue
            result = self._run(spec, context)
            result.capability, result.spec_id = spec.capability, spec.id
            (out.completed if result.success else out.failed).append(spec.id)
            out.results.append(result)
        if out.failed or out.skipped:
            out.status = DagStatus.FAILED
        return out

    def _run(self, spec: TaskSpec, context: ExecutionContext) -> TaskResult:
        self.runs.append((spec, context))
        cap, p = str(spec.capability), spec.parameters
        task_id = f"rt-{len(self.runs)}"
        waits = self.asks and cap.startswith("files.") and cap != "files.stat" and not context.pre_approved
        self.tasks[task_id] = SimpleNamespace(requires_confirmation=waits)
        if waits:
            self.dialogs.append(spec.confirmation_reason or f"{cap} {p.get('path')}")
        if cap in self.deny:
            return TaskResult(task_id=spec.id, success=False, error=TASK_CANCELLED)
        device = harness.LAPTOP if cap.startswith(("files.", "shell.")) else "self"
        if cap == "shell.exec":
            return TaskResult(task_id=task_id, device_id=device, retryable=False, **self._shell(str(p.get("command"))))
        try:
            return TaskResult(task_id=task_id, success=True, output=self._answer(cap, p), device_id=device)
        except LookupError as exc:
            code = str(exc.args[0])
            kind = "missing_dependency" if code == "file_not_found" else "invalid_input"
            return TaskResult(
                task_id=task_id, success=False, error=code, device_id=device, failure_class=kind, retryable=False
            )

    def _shell(self, command: str) -> dict[str, Any]:
        """``self.printed`` is what every command prints before it fails; None = commands work."""
        if self.printed is None:
            return {"success": True, "output": {"ok": True, "exit_code": 0, "stdout": "Flutter 3.38.2", "stderr": ""}}
        output = {"ok": False, "error": "command_failed", "exit_code": 127, "stdout": "", "stderr": self.printed}
        return {"success": False, "error": "The command exited with code 127", "output": output}

    def _answer(self, cap: str, p: dict[str, Any]) -> Any:
        if cap.startswith(("web.", "research.")):
            return SEARCH
        path = posixpath.normpath(str(p.get("path") or "/"))
        inside = [f for f in self.files if f.startswith(f"{path}/")]
        if cap == "files.grep":  # a file or a folder, like the real one
            found = [path] if path in self.files else inside
            if not found:
                raise LookupError("file_not_found")
            word = re.compile(str(p.get("pattern") or ""), re.IGNORECASE if p.get("ignore_case") else 0)
            hits = [
                f"{f}:{n}: {t}" for f in found for n, t in enumerate(self.files[f].split("\n"), 1) if word.search(t)
            ]
            return {"matches": hits, "count": len(hits)}
        if cap in ("files.list", "files.du"):
            if not inside:
                raise LookupError("not_a_directory" if path in self.files else "file_not_found")
            if p.get("recursive") or cap != "files.list":
                return {"path": path, "entries": sorted(inside), "count": len(inside)}
            names = sorted({f[len(path) + 1 :].split("/")[0] for f in inside})
            return {"path": path, "entries": names, "count": len(names)}
        if cap in ("files.read", "files.stat", "files.hash"):
            if path in self.files:
                return {"path": path, "content": self.files[path]}
            raise LookupError("not_a_file" if inside else "file_not_found")
        if cap == "files.write":
            self.files[path] = str(p.get("content"))
            return {"path": path, "bytes_written": len(str(p.get("content")))}
        return {"ok": True}


class ScriptedModel:
    """Answers with the given replies in order; keeps every request and its route."""

    def __init__(self, *replies: Any) -> None:
        self.replies, self.calls = list(replies), []

    async def generate_request(self, request: Any, route: Any = None, **_: Any) -> LLMResponse:
        self.calls.append((str(route), request))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return LLMResponse(content=text, provider="test", model="test", finish_reason="stop")


def orchestrator(planner: Any, world: World, limits: ExploreLimits | None = None) -> TaskOrchestrator:
    """The real plan phases over the simulated desktop; only the final wording of the reply is stood in."""
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o.planner, o.dag_scheduler, o.plan_repo = planner, world, None
    o.task_manager = SimpleNamespace(store=world.store)
    o.replan_on_failure, o.replan_max_attempts, o.staged_max_stages, o.staged_planning = False, 1, 2, False
    o.explore_limits = limits or ExploreLimits()
    o.statuses = []
    o._emit = lambda event, data=None, **k: o.statuses.append((data or {}).get("stage"))

    async def quiet(*_: Any, **__: Any) -> None:
        return None

    async def reply(**kw: Any) -> str:
        return "composed"

    async def ask(*, task: TaskSpec, **_: Any) -> str:
        return str(task.parameters.get("question"))

    o._publish, o._chat_reply, o._ask_user = quiet, reply, ask
    o._pending = lambda: SimpleNamespace(remember=lambda *_, **__: None)
    return o


def context(goal: str, origin: Origin = Origin.USER_DIRECT) -> ExecutionContext:
    return ExecutionContext(
        user_id=harness.USER_ID, session_id=harness.SESSION_ID, request_id="req-1", goal=goal, origin=origin
    )


def plan(goal: str, *steps: TaskSpec) -> Plan:
    ctx = {
        "user_id": harness.USER_ID,
        "session_id": harness.SESSION_ID,
        "source_device_id": harness.LAPTOP,
        "timezone": "Asia/Kolkata",
    }
    return Plan(goal=goal, tasks=[*steps, TaskSpec(id="reply", capability="chat.reply")], context=ctx)


def step(id_: str, capability: str, after: tuple[str, ...] = (), **params: Any) -> TaskSpec:
    device = harness.LAPTOP if capability.startswith(("files.", "shell.")) else None
    return TaskSpec(id=id_, capability=capability, parameters=params, depends_on=list(after), preferred_device=device)
