"""Runs a connected service's tools (PAI-PLG-019). The service itself is reached by ``IntegrationService``."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any, NoReturn

from pai.common.enums.integrations import MCP_EXECUTOR
from pai.executors.base import BaseExecutor
from pai.integrations.service import IntegrationService
from pai.planning.foreach import FOREACH_CHILD_KEY
from pai.tasks.models import Task, TaskResult, TaskSource

#: Puts a service's question about a running task to the user: (task, service, question).
AskAboutTask = Callable[[Task, str, str], Awaitable[None]]


class McpExecutor(BaseExecutor):
    """Hands a task to the user's own connection. A failure is raised: it carries its own failure class."""

    def __init__(self, integrations: IntegrationService, ask: AskAboutTask) -> None:
        super().__init__(name=MCP_EXECUTOR, executor_id=str(uuid.uuid4()))
        self._integrations = integrations
        self._ask = ask

    async def execute_task(self, task: Task) -> TaskResult:
        """Call the tool named by the capability ``<connector>.<tool>``."""
        connector_id, _, tool = str(task.capability).partition(".")
        service = self._integrations.spec(connector_id).name

        async def ask(question: str) -> None:
            await self._ask(task, service, question)

        # A schedule has nobody to ask, and a step that runs once per item never does.
        alone = task.source is TaskSource.SCHEDULED or FOREACH_CHILD_KEY in (task.metadata or {})
        output = await self._integrations.call(
            task.user_id or "", connector_id, tool, dict(task.parameters or {}), None if alone else ask
        )
        return TaskResult(
            task_id=task.id, success=True, output=output, executor_id=self.executor_id, device_id=task.device_id
        )

    async def invoke(
        self, device_id: str, capability: str, parameters: dict[str, Any], timeout: float = 60.0
    ) -> NoReturn:
        """Never used: a service is not a device."""
        raise NotImplementedError(f"{capability} is a service's tool; it runs through execute_task")
