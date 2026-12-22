"""Stage a file for a task that runs on another device (task references, Phase 3; design_docs/01_orchestration/dag_planner/task_references_design.md).

A task took a file produced on device A, but the router put the task on device B. Before the task is created, each such
file is copied A -> B by running a real `transfer.send` task through the TaskManager, so the user is asked first (the
dialog shows the real path and devices), authorization and the audit log apply as for any explicit transfer, and both
devices apply their own folder rules. Then the task gets the path where the file arrived on B.

The model never sees or chooses any of this: the path comes from a producer's output, the devices from the router.
"""

from __future__ import annotations

import asyncio
import dataclasses
import time
from typing import Any

from loguru import logger

from pai.planning.artifacts import FILE_LIST_REFS_KEY, FILE_REFS_KEY
from pai.transfer.service import DONE, TransferError, TransferService

BUILTIN_DEVICE = "self"  # target id the router gives built-in (server-side) capabilities


class StagingError(ValueError):
    """The file could not be brought to the device the task runs on."""

    def __init__(self, message: str) -> None:
        super().__init__(f"reference_needs_transfer: {message}")


class FileStager:
    def __init__(
        self, *, service: TransferService, run_task: Any, poll_seconds: float = 0.5, max_wait_seconds: float = 1800.0
    ) -> None:
        self._service = service
        self._run_task = run_task  # async (TaskSpec, context=..., wait=True) -> TaskResult (TaskManager.run)
        self._poll = poll_seconds
        self._max_wait = max_wait_seconds

    async def stage(self, spec: Any, target_device_id: str, context: Any) -> Any:
        """`spec` with every file that is on another device replaced by its copy on `target_device_id`."""
        from pai.planning.models import TaskSpec

        for param, source in ((spec.metadata or {}).get(FILE_LIST_REFS_KEY) or {}).items():
            if source != target_device_id:  # a whole listing is never copied: it stays on the device that listed it
                raise StagingError(f"the files of {param!r} come from a listing on another device and cannot be copied")
        refs: dict[str, str] = dict((spec.metadata or {}).get(FILE_REFS_KEY) or {})
        params = dict(spec.parameters)
        for param, source in refs.items():
            if source == target_device_id:
                continue
            params[param] = await self._copy(spec, param, params[param], source, target_device_id, context, TaskSpec)
        metadata = dict(spec.metadata or {})
        metadata[FILE_REFS_KEY] = {p: target_device_id for p in refs}
        return dataclasses.replace(spec, parameters=params, metadata=metadata)

    async def _copy(
        self, spec: Any, param: str, path: str, source: str, target: str, context: Any, TaskSpec: Any
    ) -> str:
        if (
            source == BUILTIN_DEVICE
        ):  # the server holds it (artifact.create): copy server -> the device the task runs on
            send = TaskSpec(
                id=f"{spec.id}:stage:{param}",
                name="Copy a file from the server to your device",
                capability="transfer.send",
                parameters={"path": path, "from_device": "server", "to_device": target},
            )
        elif target == BUILTIN_DEVICE:  # a server-side task: the file is held by the server (ArtifactStore)
            send = TaskSpec(
                id=f"{spec.id}:stage:{param}",
                name="Copy a file to the server",
                capability="transfer.stage",
                parameters={"path": path, "from_device": source},
            )
        else:
            send = TaskSpec(
                id=f"{spec.id}:stage:{param}",
                name="Copy a file between your devices",
                capability="transfer.send",
                parameters={"path": path, "from_device": source, "to_device": target},
            )
        result = await self._run_task(send, context=context, wait=True)
        if result is None or not getattr(result, "success", False):
            raise StagingError(getattr(result, "error", None) or "the transfer was not started (declined or refused)")
        view = result.output if isinstance(result.output, dict) else {}
        tid = view.get("id")
        if not tid:
            raise StagingError("the transfer has no id")
        deadline = time.monotonic() + self._max_wait
        while True:
            try:
                view = self._service.get(context.user_id, tid)
            except TransferError as exc:
                raise StagingError(str(exc)) from exc
            if view["status"] in DONE:
                break
            if time.monotonic() > deadline:
                await self._service.cancel(context.user_id, tid)
                raise StagingError("the copy took too long and was cancelled")
            await asyncio.sleep(self._poll)
        if view["status"] != "done" or not view.get("saved_as"):
            raise StagingError(view.get("error") or f"the copy {view['status']}")
        logger.debug("staged {} for {} on {}", param, spec.id, target)
        return str(view["saved_as"])
