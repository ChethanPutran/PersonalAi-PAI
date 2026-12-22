"""Server-side executor."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from loguru import logger

from pai.common.enums.llm import LLMRouteName
from pai.devices.manager import DeviceManager
from pai.executors.base import BaseExecutor
from pai.observability.views import error_view
from pai_trace.sensitive import mask_parameters, mask_result
from pai_trace.tracer import get_tracer


class NonRetryableTaskError(Exception):
    """A server task failed in a way no retry can fix (missing input, nothing wired to do it)."""


# Errors that mean "this exact call can never work". Anything else (a provider timeout, a dropped connection) may
# well succeed on the next try and keeps the default of retrying.
NON_RETRYABLE_ERRORS = (NonRetryableTaskError, ValueError, TypeError, KeyError, PermissionError)


class ServerExecutor(BaseExecutor):
    """
    Executor for server-side operations, chosen by the task's CAPABILITY id:
      - LLM reasoning (`llm_reason`)
      - Semantic search (`search`; no backend wired, fails with a pointer to `web_search`)
      - Anything else FAILS with `no_handler_for_capability` (never a fake success)
    """

    def __init__(self, device_manager: DeviceManager, llm_service: Any = None) -> None:
        super().__init__(
            name="server_executor",
            executor_id=str(uuid.uuid4()),
        )
        self.llm_service = llm_service
        self.device_manager = device_manager
        self._pending: dict[str, asyncio.Future[Any]] = {}

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _as_dict(task: Any) -> dict[str, Any]:
        if task is None:
            return {}
        if isinstance(task, dict):
            return task
        if hasattr(task, "model_dump"):
            return task.model_dump()
        if hasattr(task, "to_dict"):
            return task.to_dict()
        if hasattr(task, "__dict__"):
            return dict(task.__dict__)
        return {}

    @staticmethod
    def _device_identifier() -> str:
        return "server"

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self) -> None:
        tracer = get_tracer()
        async with tracer.span("executor.server.initialize") as span:
            self._initialized = True
            span.set_attribute("has_llm_service", self.llm_service is not None)
            logger.info("ServerExecutor initialized")

    async def start(self) -> None:
        if not self._initialized:
            await self.initialize()
        self._running = True
        logger.info("ServerExecutor started")

    async def invoke(
        self,
        device_id: str,
        capability: str,
        parameters: dict[str, Any],
        timeout: float = 60.0,
    ) -> Any:
        """
        Send a capability call to `device_id` over the WS and wait for
        the matching result message. Raises asyncio.TimeoutError if the
        device doesn't reply in `timeout` seconds.
        """
        request_id = str(uuid.uuid4())
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = fut
        try:
            await self.device_manager.send(
                device_id,
                {
                    "type": "task",
                    "request_id": request_id,
                    "capability": capability,
                    "parameters": parameters,
                },
            )
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(request_id, None)

    def deliver_result(self, request_id: str, result: Any) -> None:
        fut = self._pending.get(request_id)
        if fut is not None and not fut.done():
            fut.set_result(result)

    # ------------------------------------------------------------------
    # Task dispatch
    # ------------------------------------------------------------------

    async def execute_task(self, task: Any) -> dict[str, Any]:
        task_dict = self._as_dict(task)
        task_type = task_dict.get("type")
        capability = task_dict.get("capability") or task_type

        tracer = get_tracer()
        async with tracer.span(
            "executor.server.execute_task",
            task_type=task_type,
            capability=capability,
            parameters=mask_parameters(capability, task_dict.get("parameters")),
            task_id=task_dict.get("id"),
            runtime_task_id=task_dict.get("id"),
        ) as span:
            if not self.running:
                span.set_error("executor_not_running")
                return {
                    "status": "failed",
                    "executor": self.name,
                    "task_type": task_type,
                    "error": "ServerExecutor is not running",
                }

            if not task_type and not capability:
                span.set_error("missing_task_type")
                return {
                    "status": "failed",
                    "executor": self.name,
                    "error": "Task capability is required",
                    "retryable": False,
                }

            handlers = {
                "llm_reason": self._llm_reason,
                "search": self._search,
            }

            # Dispatch on the CAPABILITY: `task.type` is a TaskType ("one_shot", "stream"...) saying how the task runs,
            # so keying on it left both handlers unreachable from TaskManager (ISS-0109). The type is only the fallback
            # for an ad-hoc call that names the handler there.
            handler = handlers.get(str(capability)) or handlers.get(str(task_type))
            if handler is None:
                # Anything without a handler fails through `_generic_task` (no_handler_for_capability, not retryable).
                return await self._generic_task(task_dict)

            params = task_dict.get("parameters") or task_dict
            tracer.log_tool_call(
                capability=capability or task_type,
                plugin=f"executor:{self.name}",
                device_id=self._device_identifier(),
                parameters=params,
            )

            t0 = time.perf_counter()
            try:
                result = await handler(task_dict)
                duration_ms = (time.perf_counter() - t0) * 1000

                tracer.log_tool_call(
                    capability=capability or task_type,
                    plugin=f"executor:{self.name}",
                    device_id=self._device_identifier(),
                    result=result,
                    duration_ms=duration_ms,
                )
                span.set_attribute("duration_ms", round(duration_ms, 1))
                span.set_attribute("result", mask_result(capability, result))

                return {
                    "status": "success",
                    "executor": self.name,
                    "task_type": task_type,
                    "result": result,
                }

            except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
                duration_ms = (time.perf_counter() - t0) * 1000
                logger.exception("Server task failed: {}", task_type)

                tracer.log_tool_call(
                    capability=capability or task_type,
                    plugin=f"executor:{self.name}",
                    device_id=self._device_identifier(),
                    error=str(exc),
                    duration_ms=duration_ms,
                )
                span.set_error(f"{type(exc).__name__}: {exc}")
                span.set_attribute("error_detail", error_view(exc))

                return {
                    "status": "failed",
                    "executor": self.name,
                    "task_type": task_type,
                    "error": str(exc),
                    # a call that can never work is not retried; a transient one (provider timeout...) still is
                    "retryable": not isinstance(exc, NON_RETRYABLE_ERRORS),
                }

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------

    async def _llm_reason(self, task: dict[str, Any]) -> dict[str, Any]:
        if self.llm_service is None:
            raise NonRetryableTaskError("LLM service is not available")

        # Accept either `parameters.prompt` (from the DAG) or a top-level
        # `prompt`/`goal` (from ad-hoc invocation).
        params = task.get("parameters") or {}
        prompt = params.get("prompt") or params.get("goal") or task.get("prompt") or task.get("goal") or ""
        if not prompt:
            raise ValueError("llm_reason requires 'prompt' or 'goal'")

        response = await self.llm_service.complete(
            prompt,
            route=LLMRouteName.TOOL_REASON,
            model=params.get("model") or task.get("model"),
            temperature=params.get("temperature", task.get("temperature", 0.7)),
            max_tokens=params.get("max_tokens", task.get("max_tokens", 1000)),
        )

        return {"response": response}

    async def _search(self, task: dict[str, Any]) -> dict[str, Any]:
        params = task.get("parameters") or {}
        query = params.get("query") or task.get("query", "")
        if not query:
            raise ValueError("search requires 'query'")

        # No search backend is wired into this executor. It used to answer {"results": []} as a success, which
        # the planner and the reply then treated as "searched, found nothing". Say what is true instead.
        raise NonRetryableTaskError(
            "search is not available on the server executor (no backend is wired); "
            "the web_search plugin (web.search) does real searches"
        )

    async def _generic_task(self, task: dict[str, Any]) -> dict[str, Any]:
        capability = task.get("capability") or task.get("type")
        logger.warning("ServerExecutor has no handler for capability={} type={}", capability, task.get("type"))
        return {
            "status": "failed",
            "executor": self.name,
            "task_type": task.get("type"),
            "error": f"no_handler_for_capability: the server cannot run '{capability}'",
            "retryable": False,
        }

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------

    async def shutdown(self) -> None:
        logger.info("ServerExecutor shutting down")
        for fut in list(self._pending.values()):  # nobody is going to answer them now
            if not fut.done():
                fut.cancel()
        self._pending.clear()
        await super().shutdown()
