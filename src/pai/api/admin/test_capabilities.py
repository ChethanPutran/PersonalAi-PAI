"""Device-free capabilities for exercising the whole task pipeline from the admin panel.

They go through the NORMAL path (planner/DAG -> TaskManager -> ExecutorScheduler ->
BuiltinExecutor), so every task is a real task row with real events, and kill works for
real: a killed task is cancelled while it is awaiting inside these handlers.

Registered only when ``admin.test_capabilities`` is enabled (see AdminConfig).
All inputs are clamped: even an admin cannot park a task for a day.
"""

from __future__ import annotations

import asyncio
from typing import Any

from pydantic import BaseModel, Field

from pai.common.enums.task import TaskType
from pai.common.task_controls import CancelMode, TaskControls
from pai.devices.models import DeviceFrame
from pai.orchestration.builtin_capabilities import BuiltinCapability

MAX_SLEEP_SECONDS = 600.0
# These really check the pause gate, so the demo can show a REAL pause/resume.
PAUSABLE = TaskControls(pause=True, cancel=CancelMode.COOPERATIVE)
MAX_STREAM_FRAMES = 200


class SleepParams(BaseModel):
    seconds: float = Field(
        default=5.0, ge=0.0, le=MAX_SLEEP_SECONDS, description="How long to sleep, in seconds (0 to 600, default 5)."
    )
    label: str = Field(default="", max_length=80, description="Free text returned with the result (at most 80 chars).")


class EchoParams(BaseModel):
    message: str = Field(
        default="hello", max_length=2000, description="Text returned unchanged as `echo` (at most 2000 characters)."
    )


class FailParams(BaseModel):
    after_seconds: float = Field(
        default=1.0, ge=0.0, le=MAX_SLEEP_SECONDS, description="Seconds to wait before failing (0 to 600, default 1)."
    )
    message: str = Field(
        default="admin.test.fail: failing on purpose",
        max_length=500,
        description="The error message the task fails with (at most 500 characters).",
    )


class StreamParams(BaseModel):
    frames: int = Field(
        default=10, ge=1, le=MAX_STREAM_FRAMES, description="How many stream frames to emit (1 to 200, default 10)."
    )
    interval_ms: int = Field(
        default=300,
        ge=10,
        le=10_000,
        description="Pause before each frame, in milliseconds (10 to 10000, default 300).",
    )


class SleepResult(BaseModel):
    slept_seconds: float
    label: str = ""


class EchoResult(BaseModel):
    echo: str


class StreamResult(BaseModel):
    frames: int


def _schema(model: type[BaseModel]) -> dict:
    schema = model.model_json_schema()
    schema.pop("title", None)
    return schema


def build_admin_test_capabilities(task_manager: Any) -> list[BuiltinCapability]:
    async def _sleep(params: dict, *, user_id: str | None = None, pause: Any = None, **_: Any) -> dict:
        p = SleepParams.model_validate(params or {})
        remaining = p.seconds
        while remaining > 0:
            if pause is not None:
                await pause.checkpoint()  # holds here while the user has it paused
            step = min(0.2, remaining)
            await asyncio.sleep(step)  # cancellable: this is what "kill" interrupts
            remaining -= step  # paused time is not counted
        return SleepResult(slept_seconds=p.seconds, label=p.label).model_dump()

    async def _echo(params: dict, *, user_id: str | None = None, **_: Any) -> dict:
        return EchoResult(echo=EchoParams.model_validate(params or {}).message).model_dump()

    async def _fail(params: dict, *, user_id: str | None = None, **_: Any) -> dict:
        p = FailParams.model_validate(params or {})
        await asyncio.sleep(p.after_seconds)
        raise RuntimeError(p.message)

    async def _stream(
        params: dict, *, user_id: str | None = None, task: Any = None, pause: Any = None, **_: Any
    ) -> dict:
        p = StreamParams.model_validate(params or {})
        task_id = getattr(task, "id", None)
        if task_id:
            await task_manager.on_stream_frame(DeviceFrame(type="stream.start", task_id=task_id))
        for i in range(p.frames):
            if pause is not None:
                await pause.checkpoint()  # paused: no frames are produced
            await asyncio.sleep(p.interval_ms / 1000)
            if task_id:
                await task_manager.on_stream_frame(
                    DeviceFrame(type="stream.frame", task_id=task_id, sequence=i, data=f"frame-{i}")
                )
        if task_id:
            await task_manager.on_stream_frame(DeviceFrame(type="stream.end", task_id=task_id))
        return StreamResult(frames=p.frames).model_dump()

    return [
        BuiltinCapability(
            "admin.test.sleep",
            "TEST: sleep for N seconds (cancellable — use it to try kill).",
            _schema(SleepParams),
            _sleep,
            PAUSABLE,
            output=_schema(SleepResult),
            task_type=TaskType.LONG_RUNNING,
        ),  # runs for N seconds: no deadline
        BuiltinCapability(
            "admin.test.echo",
            "TEST: return the given message immediately as `echo`, with no device and no delay (admin test helper).",
            _schema(EchoParams),
            _echo,
            output=_schema(EchoResult),
        ),
        BuiltinCapability(
            "admin.test.fail",
            "TEST: wait `after_seconds`, then fail with `message` as the error, to try failure handling (admin only).",
            _schema(FailParams),
            _fail,
            output={"type": "object"},
        ),  # always fails: there is no result
        BuiltinCapability(
            "admin.test.stream",
            "TEST: emit N stream frames (task.stream events), then finish.",
            _schema(StreamParams),
            _stream,
            PAUSABLE,
            output=_schema(StreamResult),
            task_type=TaskType.STREAM,
        ),
    ]


from pai.orchestration.builtin_plugins import BuiltinPlugin  # noqa: E402  (declared last: the factory is above)

PLUGIN = BuiltinPlugin(
    id="admin_test",
    title="Admin test helpers",
    prefixes=("admin.test.",),
    requires=("admin_test_task_manager",),
    build=lambda deps: build_admin_test_capabilities(deps["admin_test_task_manager"]),
)
