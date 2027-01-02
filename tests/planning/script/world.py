"""Simulated devices for scripts that run: a few files, containers and notifications, and what was done to them.

The results have the fields of the newest plugins. ``World`` stands in for the task manager, so a plan goes through the
real scheduler and only the last step, the device, is made up.
"""

from __future__ import annotations

import asyncio
import fnmatch
import inspect
import posixpath
import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_models import DagResult
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.planning.script.calls import CallLog
from pai.planning.script.compile import CompiledScript
from pai.planning.script.models import Printed, ScriptFailure
from pai.planning.script.runner import ScriptRunner
from pai.security.consent.models import ConfirmationInfo
from pai.tasks.approval_groups import ApprovalGroup, ApprovalGroups, ApprovalGroupStatus
from pai.tasks.failure import classify_failure, plugin_error_code
from pai.tasks.models import Task, TaskResult
from tests.planning.live import fleet

LOGS = "/data/pai/logs"
assert ALL_BUILTIN_PLUGINS, "importing them registers which results are trusted"


#: Bytes of a file the Files plugins return when they are not told how much is wanted.
REFUSED_FROM = 1024 * 1024


class ToolFailed(Exception):
    """A tool that reports an error. ``answer``: what a device said, as it said it."""

    def __init__(self, text: str, answer: dict[str, Any] | None = None) -> None:
        super().__init__(text)
        self.answer = answer


@dataclass
class World:
    """The devices, and everything that was done."""

    files: dict[str, dict[str, str]] = field(
        default_factory=lambda: {
            fleet.SERVER: {
                f"{LOGS}/app.log": "ok\nERROR one\nERROR two\n",
                f"{LOGS}/web.log": "ERROR x\n" + "ok\n" * 40,
                f"{LOGS}/old.txt": "",
                "/data/pai/notes.txt": "remember the milk",
            },
            fleet.LAPTOP: {"/home/amy/Downloads/a.pdf": "A"},
            fleet.PHONE: {},
        }
    )
    fails: set[str] = field(default_factory=set)  # capabilities or ids of steps
    specs: dict[str, TaskSpec] = field(default_factory=dict)  # what reached the devices, in order
    notified: list[tuple[str, str]] = field(default_factory=list)
    notes: list[tuple[str, str]] = field(default_factory=list)
    schedules: list[dict[str, Any]] = field(default_factory=list)
    restarted: list[str] = field(default_factory=list)
    sent: list[tuple[str, str, str]] = field(default_factory=list)  # from, path, to
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    slow: Callable[[], int] = lambda: 0  # how many turns of the event loop a step takes

    # ---- the task manager, as the scheduler sees it

    def is_initialized(self) -> bool:
        return True

    async def run(self, task_spec: TaskSpec, context: ExecutionContext, wait: bool = True) -> TaskResult:
        self.specs[task_spec.id] = task_spec
        device = task_spec.preferred_device
        for _ in range(self.slow()):
            await asyncio.sleep(0)
        try:
            if self.fails & {task_spec.id, task_spec.id.partition("#")[0], task_spec.capability}:
                raise ToolFailed("it did not work")
            output = self.tool(str(task_spec.capability))(device, **task_spec.parameters)
            if inspect.isawaitable(output):
                output = await output
        except ToolFailed as failed:
            result = TaskResult(task_id=str(uuid.uuid4()), success=False, error=str(failed), output=failed.answer)
            why = classify_failure(str(failed), code=plugin_error_code(result))
            return result.model_copy(update={"failure_class": why.failure_class.value})  # as the task manager notes it
        # A device answers in an envelope, a tool of PAI itself does not.
        answer = {"ok": True, "data": output} if device else output
        return TaskResult(task_id=str(uuid.uuid4()), success=True, output=answer, device_id=device)

    def tool(self, capability: str) -> Callable[..., Any]:
        """What plays ``capability``."""
        played: Callable[..., Any] = getattr(self, capability.replace(".", "_"))
        return played

    async def publish(self, event_type: Any, data: Any = None, **_: Any) -> None:
        self.events.append((getattr(event_type, "value", event_type), data or {}))

    # ---- the tools

    def _read(self, device: str, path: str) -> str:
        if path not in self.files[device]:
            raise ToolFailed("file_not_found")
        return self.files[device][path]

    def files_list(self, device: str, path: str, pattern: str = "*", **options: Any) -> dict[str, Any]:
        found = [
            {"name": name[len(path) + 1 :], "kind": "file", "size": len(text), "modified": "2026-12-30T08:00:00Z"}
            for name, text in sorted(self.files[device].items())
            if posixpath.dirname(name) == path and fnmatch.fnmatch(posixpath.basename(name), pattern)
        ]
        if options.get("sort") == "size":
            found.sort(key=lambda row: -row["size"])
        found = found[: options.get("limit")]
        return {"path": path, "entries": [row["name"] for row in found], "items": found, "truncated": False}

    def files_read(
        self, device: str, path: str, tail: int | None = None, length: int | None = None
    ) -> dict[str, Any]:
        """Like the Files plugin: it refuses a file it cannot return whole, and says how much of it a part is."""
        text = self._read(device, path)
        if tail is None and length is None and len(text) > REFUSED_FROM:
            raise ToolFailed("file_too_large")
        part = "\n".join(text.splitlines()[-tail:]) if tail else text[:length]
        return {"content": part, "size": len(text), "returned_bytes": len(part), "truncated": False}

    def files_grep(self, device: str, pattern: str, path: str, max_matches: int = 0) -> dict[str, Any]:
        lines = [line for line in self._read(device, path).splitlines() if pattern in line]
        return {"matches": len(lines), "text": "\n".join(lines), "truncated": False}

    def files_write(self, device: str, path: str, content: str, append: bool = False) -> dict[str, Any]:
        self.files[device][path] = (self.files[device].get(path, "") if append else "") + content
        return {"path": path, "bytes_written": len(content)}

    def files_copy(self, device: str, source: str, destination: str) -> dict[str, Any]:
        self.files[device][destination] = self._read(device, source)
        return {"source": source, "destination": destination}

    def files_delete(self, device: str, path: str) -> dict[str, Any]:
        self._read(device, path)
        del self.files[device][path]
        return {"deleted": True}

    def files_mkdir(self, _device: str, path: str) -> dict[str, Any]:
        return {"path": path}

    def docker_ps(self, _device: str, all: bool = False) -> dict[str, Any]:
        rows = [{"name": "web", "state": "running"}, {"name": "db", "state": "exited"}]
        return {"containers": rows if all else rows[:1]}

    def docker_restart(self, _device: str, container: str) -> dict[str, Any]:
        self.restarted.append(container)
        return {"ok": True}

    def docker_logs(self, _device: str, container: str, tail: int = 100) -> dict[str, Any]:
        return {"text": f"log of {container}", "truncated": False}

    def app_list(self, _device: str, query: str) -> dict[str, Any]:
        return {"apps": [], "count": 0}

    def notifications_send(self, _device: str, title: str, message: str) -> dict[str, Any]:
        self.notified.append((title, message))
        return {"sent": True}

    def schedule_create(self, _device: None, **schedule: Any) -> dict[str, Any]:
        """A reminder runs; an action waits until the user approves it."""
        self.schedules.append(schedule)
        return {"id": "s1", "title": schedule["title"], "requires_consent": "capability" in schedule}

    def notes_create(self, _device: None, title: str, body: str) -> dict[str, Any]:
        self.notes.append((title, body))
        return {"id": "n1", "title": title, "body": body}

    def document_create(self, _device: None, name: str, content: str = "", if_exists: str = "refuse") -> dict[str, Any]:
        self.notes.append((name, content))
        return {"id": "d1", "name": name}

    def text_summarize(
        self, _device: None, text: str, instruction: str = "", is_part: bool = False
    ) -> dict[str, Any]:
        return {"text": f"<{text}>"}

    def image_describe(self, _device: None, image: str) -> dict[str, Any]:
        return {"text": f"a picture at {image}"}

    def camera_capture(self, _device: str, lens: str) -> dict[str, Any]:
        return {"path": "/home/amy/Pictures/1.jpg", "lens": lens}

    def artifact_create(self, _device: None, name: str, content: str) -> dict[str, Any]:
        self.notes.append((name, content))
        return {"file": "art_0123456789abcdef", "name": name}

    def transfer_send(self, _device: None, path: str, to_device: str, from_device: str) -> dict[str, Any]:
        self.sent.append((from_device, path, to_device))
        return {"id": "t1", "status": "done"}


@dataclass
class AskedWorld(World):
    """Every step asks a user first, who answers in any order, some together and some by themselves."""

    rng: random.Random = field(default_factory=random.Random)
    declines: float = 0.0
    groups: ApprovalGroups = field(init=False)
    shown: list[ApprovalGroup] = field(default_factory=list)
    declined: set[str] = field(default_factory=set)
    answers: dict[str, asyncio.Event] = field(default_factory=dict)  # what waits for the user

    def __post_init__(self) -> None:
        self.groups = ApprovalGroups(self._tell)

    def _tell(self, _event: str, data: dict[str, Any]) -> None:
        group = ApprovalGroup.model_validate(data)
        if group.status is ApprovalGroupStatus.OPEN:
            self.shown.append(group)

    async def user(self) -> None:
        """Somebody who takes a while and then answers one of the questions that are there."""
        while True:
            for _ in range(self.rng.randint(1, 12)):
                await asyncio.sleep(0)
            if self.answers:
                self.answers.pop(self.rng.choice(sorted(self.answers))).set()

    async def run(self, task_spec: TaskSpec, context: ExecutionContext, wait: bool = True) -> TaskResult:
        capability = task_spec.capability or ""
        task = Task(
            id=task_spec.id,
            spec_id=task_spec.id,
            name=task_spec.name,
            user_id=context.user_id,
            session_id="s",
            capability=capability,
            parameters=task_spec.parameters,
            metadata=task_spec.metadata or {},
            confirmation=ConfirmationInfo(capability=capability, plugin_id="p", device_id="d", risk="low"),
        )
        answer = self.answers[task.id] = asyncio.Event()
        async with self.groups.asking(task, shared=True):
            await answer.wait()
        if self.rng.random() < self.declines:
            self.declined.add(task.id)
            return TaskResult(task_id=task.id, success=False, error="declined")
        await self.groups.go_on(task)
        return await super().run(task_spec, context, wait)


@dataclass
class Ran:
    """What came of a plan."""

    world: World
    result: DagResult
    printed: Printed | ScriptFailure


async def run(
    compiled: CompiledScript,
    world: World | None = None,
    prior: dict[str, dict[str, Any]] | None = None,
    calls: CallLog | None = None,
    **settings: Any,
) -> Ran:
    """Run the tasks of a script the way PAI does. The script is read back from its stored record first."""
    world = world or World()
    record = type(compiled.record).model_validate_json(compiled.record.model_dump_json())
    runner = ScriptRunner.from_record(record)
    scheduler = DAGScheduler(event_bus=world, task_manager=world)
    scheduler.task_references = True
    for name, value in settings.items():
        setattr(scheduler, name, value)
    context = ExecutionContext(user_id="u", session_id="s")
    if not isinstance(world, AskedWorld):
        result = await scheduler.execute(compiled.tasks, context, prior_outputs=prior, script=runner, calls=calls)
        return Ran(world, result, await runner.printed(result.outcomes))
    user = asyncio.create_task(world.user())
    with world.groups.of_plan("u", "r", compiled.tasks) as steps:
        result = await scheduler.execute(
            compiled.tasks, context, prior_outputs=prior, script=runner, approvals=steps, calls=calls
        )
    user.cancel()
    return Ran(world, result, await runner.printed(result.outcomes))
