"""Large texts of steps: the task carries the beginning, the tool gets all of it (PAI-ORCH-047, step 3)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pai.orchestration.builtin_capabilities import BuiltinCapability, BuiltinCapabilityRegistry
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.large_values import MAX_INLINE_BYTES, MAX_KEPT_BYTES
from pai.planning.models import TaskSpec
from pai.tasks.kept_values import KEPT_VALUES_KEY, KeptValues
from pai.tasks.manager import TaskManager
from pai.tasks.models import Task
from pai.transfer.artifacts import MAX_PER_USER, MAX_WORKING_PER_USER, ArtifactError, ArtifactStore

TEXT = "one line of a log with ünïcode\n" * 5_000
TOOL = "document.create"


class Tool:
    """Stands for ``document.create`` and remembers what it was given."""

    def __init__(self) -> None:
        self.given: list[dict[str, Any]] = []
        self.works = True

    async def __call__(self, params: dict[str, Any], **_: Any) -> dict[str, Any]:
        self.given.append(params)
        if not self.works:
            raise ValueError("bad_parameter: no")
        return {"name": params["name"]}


@pytest.fixture
def tool() -> Tool:
    return Tool()


@pytest.fixture
def builtin_registry(tool: Tool) -> BuiltinCapabilityRegistry:
    registry = BuiltinCapabilityRegistry()
    parameters = {"type": "object", "properties": {"name": {"type": "string"}, "content": {"type": "string"}}}
    registry.register(BuiltinCapability(id=TOOL, description="x", parameters=parameters, handler=tool))
    return registry


@pytest.fixture
def clock() -> list[float]:
    return [1_000.0]


@pytest.fixture
def files(tmp_path: Path, clock: list[float]) -> ArtifactStore:
    store = ArtifactStore(tmp_path / "artifacts", clock=lambda: clock[0])
    store.start()
    return store


def _step(content: str = TEXT, **metadata: Any) -> TaskSpec:
    return TaskSpec(
        id="c2", name="Save", capability=TOOL, parameters={"name": "a.txt", "content": content}, metadata=metadata
    )


async def _stored(manager: TaskManager, user_id: str) -> Task:
    (task,) = await manager.list(user_id=user_id)
    return task


async def test_the_task_has_the_beginning_and_the_tool_all_of_it(
    task_manager: TaskManager, app_context: ExecutionContext, files: ArtifactStore, tool: Tool
) -> None:
    task_manager.kept_values = KeptValues(files)
    result = await task_manager.run(_step(), app_context)
    assert result is not None and result.success
    assert tool.given == [{"name": "a.txt", "content": TEXT}]
    task = await _stored(task_manager, app_context.user_id)
    assert task.parameters["content"].startswith(TEXT[:2_000])
    assert task.parameters["content"].endswith(f"({len(TEXT):,} characters in all)")
    assert len(json.dumps(task.to_dict(), default=str)) < 10_000
    assert files.snapshot() == [], "nothing is left behind"


async def test_a_step_that_failed_can_run_again(
    task_manager: TaskManager, app_context: ExecutionContext, files: ArtifactStore, tool: Tool
) -> None:
    task_manager.kept_values = KeptValues(files)
    tool.works = False
    result = await task_manager.run(_step(), app_context)
    assert result is not None and not result.success
    task = await _stored(task_manager, app_context.user_id)
    assert KeptValues(files).put_back(task).parameters["content"] == TEXT


async def test_a_text_that_is_gone_is_never_replaced_by_its_beginning(
    task_manager: TaskManager, app_context: ExecutionContext, files: ArtifactStore, tool: Tool, clock: list[float]
) -> None:
    class Slow(KeptValues):
        """The user answers the question after the text has expired."""

        def put_back(self, task: Task) -> Task:
            clock[0] += 4_000
            return super().put_back(task)

    task_manager.kept_values = Slow(files)
    result = await task_manager.run(_step(), app_context)
    assert result is not None and not result.success
    assert "value_expired" in (result.error or "")
    assert tool.given == []


async def test_short_texts_and_a_full_store_change_nothing(
    task_manager: TaskManager,
    app_context: ExecutionContext,
    files: ArtifactStore,
    tool: Tool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kept = KeptValues(files)
    short = _step("x" * MAX_INLINE_BYTES)
    assert kept.put_away(short, app_context) is short

    def full(*_: Any, **__: Any) -> None:
        raise ArtifactError("too many files")

    monkeypatch.setattr(files, "create", full)
    task_manager.kept_values = kept
    result = await task_manager.run(_step(), app_context)
    assert result is not None and result.success and tool.given[0]["content"] == TEXT


def test_only_this_module_says_what_is_kept(files: ArtifactStore, app_context: ExecutionContext) -> None:
    """A plan cannot point a step at a file of the store."""
    other = files.create(app_context.user_id, b"secret", name="x")
    spec = KeptValues(files).put_away(_step("short", **{KEPT_VALUES_KEY: {"content": other.id}}), app_context)
    assert KEPT_VALUES_KEY not in (spec.metadata or {}) and spec.parameters["content"] == "short"


def test_working_texts_are_counted_apart_from_the_users_files(files: ArtifactStore) -> None:
    for _ in range(MAX_PER_USER):
        files.create("u", b"x", name="photo")
    with pytest.raises(ArtifactError):
        files.create("u", b"x", name="photo")
    for _ in range(MAX_WORKING_PER_USER):
        files.create("u", b"x", name="text", working=True)
    with pytest.raises(ArtifactError):
        files.create("u", b"x", name="text", working=True)
    files.create("v", b"x" * MAX_KEPT_BYTES, name="text", working=True)


def test_a_text_outlives_a_restart_and_goes_with_its_chat(
    files: ArtifactStore, tmp_path: Path, clock: list[float], app_context: ExecutionContext
) -> None:
    spec = KeptValues(files).put_away(_step(), app_context)
    task = Task(
        name="Save", type=spec.type, user_id=app_context.user_id, parameters=spec.parameters, metadata=spec.metadata
    )
    again = ArtifactStore(tmp_path / "artifacts", clock=lambda: clock[0])
    again.start()
    assert KeptValues(again).put_back(task).parameters["content"] == TEXT
    assert again.forget_requests(app_context.user_id, {app_context.request_id}) == 1
