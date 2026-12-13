"""
Task scheduler for executors.
"""

from __future__ import annotations

from typing import Any

from loguru import logger

from pai.executors.base import BaseExecutor
from pai.executors.device import DeviceExecutor
from pai.executors.manager import ExecutorManager
from pai.executors.server import ServerExecutor
from pai.observability.tracer import get_tracer
from pai.tasks.models import Task, TaskResult


class SchedulerError(Exception):
    """The scheduler could not hand a task to an executor. ``retryable`` is False for wiring errors (no executor id,
    unknown executor) that the same call cannot fix, True for conditions that can pass (the executor is restarting)."""

    def __init__(self, message: str = "", *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class ExecutorScheduler:
    """
    Routes tasks to registered executors.

    The scheduler does not know how an executor performs a task.
    It only selects the executor and invokes its common interface.
    """

    def __init__(
        self,
        llm_service: Any,
        plugin_manager: Any,
        *,
        manager: ExecutorManager,
        device_manager: Any,
        register_defaults: bool = True,
    ) -> None:
        self.llm_service = llm_service
        self.plugin_manager = plugin_manager
        self.manager = manager
        self.device_manager = device_manager
        self._initialized = False
        self._running = False

        if register_defaults:
            self._register_default_executors()
            self._apply_executor_limits()

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    def _apply_executor_limits(self) -> None:
        """``executor.max_concurrent_tasks`` is how many one-shot calls ONE device may hold at once;
        ``executor.allow_parallel_execution: false`` makes it one."""
        cfg = getattr(self.manager, "config", None)
        device = self.manager.get("device_executor") if hasattr(self.manager, "get") else None
        if cfg is None or device is None or not hasattr(device, "max_in_flight_per_device"):
            return
        cap = int(getattr(cfg, "max_concurrent_tasks", 0) or 0)
        device.max_in_flight_per_device = 1 if getattr(cfg, "allow_parallel_execution", True) is False else max(cap, 0)

    def _register_default_executors(self) -> None:
        self._safe_register(ServerExecutor(self.device_manager, llm_service=self.llm_service))
        self._safe_register(DeviceExecutor(device_manager=self.device_manager))

    def _safe_register(self, executor: BaseExecutor) -> None:
        if executor.name in self.manager:
            return
        self.manager.register(executor)

    async def unregister_executor(self, executor_id: str) -> None:
        tracer = get_tracer()
        async with tracer.span(
            "executor_scheduler.unregister",
            executor_id=executor_id,
        ):
            executor = self.manager.unregister(executor_id)
            if executor:
                await executor.shutdown()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self) -> None:
        if self._initialized:
            return
        tracer = get_tracer()
        async with tracer.span("executor_scheduler.initialize") as span:
            await self.manager.initialize()
            self._initialized = True
            span.set_attribute("executors", self.manager.names())
            logger.info(
                "ExecutorScheduler initialized. Executors: {}",
                self.manager.names(),
            )
        await self.start()  # Start the scheduler after initialization

    def is_initialized(self) -> bool:
        return self._initialized

    async def start(self) -> None:
        if not self.is_initialized():
            raise RuntimeError("ExecutorScheduler must be initialized before starting")
        if self._running:
            return
        tracer = get_tracer()
        async with tracer.span("executor_scheduler.start"):
            await self.manager.start_all()
            self._running = True
            logger.info("ExecutorScheduler started")

    # ------------------------------------------------------------------
    # Scheduling — primary entry point
    # ------------------------------------------------------------------

    async def schedule_task(
        self,
        task: Task,
        executor_id: str,
    ) -> TaskResult:
        tracer = get_tracer()

        task_id = task.id
        task_type = task.type
        capability = task.capability

        async with tracer.span(
            "executor_scheduler.schedule_task",
            task_id=task_id,
            runtime_task_id=task_id,
            task_type=task_type,
            capability=capability,
            executor_id=executor_id,
        ) as span:
            if not self._running:
                span.set_error("scheduler_not_running")
                raise RuntimeError("ExecutorScheduler is not running")

            if not executor_id:
                span.set_error("missing_executor_id")
                raise SchedulerError(f"Missing executor_id for task {task_id} ({task_type})")

            executor = self.manager.get(executor_id)
            if executor is None:
                span.set_error(f"executor_not_found:{executor_id}")
                raise SchedulerError(f"Executor not found: {executor_id}")

            if not executor.running:
                span.set_error(f"executor_not_running:{executor_id}")
                raise SchedulerError(f"Executor is not running: {executor_id}", retryable=True)

            if not executor.is_available():
                raise RuntimeError(f"Executor is busy: {executor_id}")

            logger.info(
                "Scheduling task {} ({}) -> {}",
                task_id,
                task_type,
                executor_id,
            )

            # This awaits the actual execution, not just dispatch.
            result = await executor.execute_task(task)

            return self._as_task_result(task, executor_id, result)

    @staticmethod
    def _as_task_result(task: Task, executor_id: str, result: Any) -> TaskResult:
        """Executors historically return either a TaskResult or a status dict
        ({"status": "success"|"completed"|"failed", "output"/"result", "error"}).
        TaskManager only understands TaskResult, so normalize at this boundary."""
        if isinstance(result, TaskResult):
            return result
        data = result if isinstance(result, dict) else {"output": result, "status": "success"}
        ok = str(data.get("status", "success")).lower() in {"success", "completed"}
        return TaskResult(
            task_id=task.id,
            success=ok,
            output=data.get("output", data.get("result")),
            error=None if ok else str(data.get("error") or "Execution failed"),
            retryable=bool(data.get("retryable", True)),
            executor_id=executor_id,
            device_id=task.device_id,
        )

    def get_executor(self, executor_name: str) -> BaseExecutor | None:
        return self.manager.get(executor_name)

    def list_executors(self) -> list[dict[str, Any]]:
        return [
            {
                "name": executor.name,
                "id": executor.executor_id,
                "running": executor.running,
                "initialized": executor.initialized,
                "type": executor.__class__.__name__,
            }
            for executor in self.manager.list()
        ]

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------

    async def stop(self) -> None:
        if not self._running:
            return

        # TODO: Consider whether we should wait for in-flight tasks to complete or cancel them.
        tracer = get_tracer()
        async with tracer.span("executor_scheduler.stop"):
            await self.manager.stop_all()
            self._running = False
            logger.info("ExecutorScheduler stopped")

    async def shutdown(self) -> None:
        tracer = get_tracer()
        async with tracer.span("executor_scheduler.shutdown"):
            await self.manager.shutdown_all()
            self._running = False
            self._initialized = False
            logger.info("ExecutorScheduler shutdown complete")

    @property
    def running(self) -> bool:
        return self._running
