"""TaskManager: creates, authorizes, runs, retries and cancels tasks, and records their results."""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import dataclasses
import hashlib
import json
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Any

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from pai.common.enums.permission import ConsentScope, Origin, RiskLevel
from pai.common.manager import Manager
from pai.common.task_controls import CancelOutcomeKind, TaskControls
from pai.devices.models import DeviceFrame
from pai.event_bus.events import EventType
from pai.executors.manager import ExecutorManager
from pai.executors.scheduler import ExecutorScheduler
from pai.files import DeviceCandidate, DeviceChoice, NeedsDeviceChoice, choose_device, has_path_parameter
from pai.observability.views import error_view, task_result_view, task_view
from pai.orchestration.capability_resolver import CapabilityResolution, CapabilityResolver
from pai.orchestration.capability_router import CapabilityTarget, needs_authorization
from pai.orchestration.device_selector import DeviceSelector
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.foreach import CHILD_SEPARATOR, FOREACH_CHILD_KEY, ForeachErrorCode
from pai.planning.models import TaskSpec
from pai.planning.script.prepared import SCRIPT_ROUND_KEY
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.plugins.policies import ADMIN_ASKS_KEY, ASK_EACH_USE_REASON, PluginPolicyService
from pai.security.authorization.context import ScopeContext
from pai.security.authorization.decision import AuthorizationDecision, DecisionEffect
from pai.security.consent.models import ConfirmationInfo, ParamPreview, PlacePreview
from pai.security.manager import SecurityManager
from pai.security.risk.effects import safe_to_repeat
from pai.security.risk.pre_approval import admin_pre_approval_covers
from pai.tasks.approval_groups import TOO_MANY_QUESTIONS, ApprovalGroups, may_share_a_question
from pai.tasks.approval_use import APPROVAL_USED_UP_NOTE, approval_is_used_up
from pai.tasks.attempts import attempt_number, attempt_values
from pai.tasks.failure import RecoveryAction, classify_failure, plugin_error_code, plugin_says_retryable
from pai.tasks.kept_values import KeptValues
from pai.tasks.lifecycle import InvalidTaskTransition, TaskControlError, TaskLifecycle
from pai.tasks.models import (
    CONFIRMATION_DENIED,
    TASK_CANCELLED,
    Task,
    TaskAuthorization,
    TaskPhase,
    TaskPriority,
    TaskResult,
    TaskRetryPolicy,
    TaskSource,
    TaskStatus,
    TaskStreamEvent,
    get_task_timeout,
    utc_now,
)
from pai.tasks.private_data import search_reason
from pai.tasks.reading import Reading, ReadingApprovals
from pai.tasks.store import DuplicateIdempotencyKey, StaleTaskWrite, TaskStoreProtocol
from pai.tasks.user_errors import error_fields
from pai.tasks.verification import verify_output
from pai_bus import EventBus
from pai_trace.sensitive import mask_parameters
from pai_trace.tracer import NoOpSpan, Span, get_tracer

#: Task metadata key holding the fingerprint of the spec a runtime task was created from (ISS-0146).
CONTENT_HASH_KEY = "content_hash"
#: Set by the server on a step nobody is there to approve (a script on a schedule): it fails instead of waiting.
NEVER_ASKS_KEY = "never_asks"
_FINGERPRINT_LENGTH = 16


def content_fingerprint(spec: TaskSpec) -> str:
    """A short stable hash of what a planned step asks for (capability + parameters)."""
    body = json.dumps({"capability": spec.capability, "parameters": spec.parameters}, sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()[:_FINGERPRINT_LENGTH]


#: Reading at any other risk is never covered by the one question for a whole script.
_GROUPED_RISKS = frozenset({RiskLevel.LOW.value, RiskLevel.MEDIUM.value})
_MIN_DEVICES_TO_CHOOSE = 2  # the device ladder only matters when more than one device could run the step


class TaskManager(Manager):
    name = "task_manager"

    def __init__(
        self,
        *,
        store: TaskStoreProtocol,
        scheduler: ExecutorScheduler,
        executor_manager: ExecutorManager,
        capability_resolver: CapabilityResolver,
        device_selector: DeviceSelector,
        security_manager: SecurityManager,
        event_bus: EventBus,
        session_factory: Callable[[], AsyncSession] | None,
        retry_policy: TaskRetryPolicy | None = None,
    ) -> None:
        super().__init__(session_factory=session_factory, event_bus=event_bus)
        self.retry_policy = retry_policy or TaskRetryPolicy()
        self.attempt_repo: Any | None = (
            None  # storage.repositories.task_attempt.TaskAttemptRepository (set by the app context)
        )
        self._shutting_down = False
        self.cancel_ack_timeout: float = 3.0  # how long a cancel waits for the device to confirm
        self._recovery_tasks: set[asyncio.Task[Any]] = set()
        # A recovered task that needs a device waits for that device to be connected (it is not re-sent into a dead
        # connection, which would only burn its retries); after this many seconds it is sent anyway, as before.
        self.recovery_device_wait_seconds: float = 300.0
        self._awaiting_device: dict[str, dict[str, asyncio.Event]] = {}
        self.store = store
        self.scheduler = scheduler
        self.executor_manager = executor_manager
        self.session_factory = session_factory
        self.capability_resolver = capability_resolver
        self.device_selector = device_selector
        self.authorizer = security_manager
        self._running_tasks: dict[str, asyncio.Task[Any]] = {}
        self._creating: dict[str, asyncio.Event] = {}  # idempotency keys whose runtime task is being created
        self._being_cancelled: set[str] = set()  # ids whose end cancel() is storing right now
        self._paused: set[str] = set()  # ids of tasks the user has paused (deadlines stop counting)
        self._pre_approved_ids: set[str] = set()  # tasks the SERVER pre-approved (flag is never persisted)
        # Built-in capabilities that must be approved by the user before they run: id -> why (shown in the dialog).
        self.confirming_builtins: dict[str, str] = {}
        # Admin "Ask before each use" policies (pai.plugins.policies); None = no policies (tests, tools).
        self.plugin_policies: PluginPolicyService | None = None
        # Copies a file taken from an earlier task onto the chosen device (transfer.staging.FileStager); None = off.
        self.file_stager: Any = None
        # Keeps large texts apart from their tasks (PAI-ORCH-047, step 3); None = they stay with the task (tests, tools).
        self.kept_values: KeptValues | None = None
        self._pause_events: dict[str, asyncio.Event] = {}
        # What the user allowed the scripts that run now to read (PAI-ORCH-045, 4.1). Empty while the setting is off.
        self.reading = ReadingApprovals(self._asks_to_read)
        # The steps of the scripts that run now, asked about together when they all wait (PAI-ORCH-045, 4.2).
        self.groups = ApprovalGroups(self._emit)

    async def _on_initialize(self) -> None:
        if self.scheduler is None:
            raise RuntimeError("TaskManager has no ExecutorScheduler")

        await self.scheduler.initialize()

        if not self.capability_resolver.is_initialized():
            raise RuntimeError("TaskManager: capability_resolver not initialized")
        if not self.device_selector.is_initialized():
            raise RuntimeError("TaskManager: device_selector not initialized")
        if not self.authorizer.is_initialized():
            raise RuntimeError("TaskManager: authorization_manager not initialized")
        if not self.executor_manager.is_initialized():
            raise RuntimeError("TaskManager: executor_manager not initialized")

        if self._event_bus and not getattr(self._event_bus, "is_initialized", lambda: True)():
            raise RuntimeError("TaskManager: event_bus not initialized")

        await self.recover_unfinished()

    async def _on_shutdown(self) -> None:
        # Tasks cancelled by shutdown must stay recoverable, not become CANCELLED.
        self._shutting_down = True
        for t in list(self._recovery_tasks):
            t.cancel()
        running = list(self._running_tasks.values())
        for task in running:
            if not task.done():
                task.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)
        self._running_tasks.clear()

    async def get_status(self, *, user_id: str | None = None) -> dict[str, Any]:
        return {
            **await super().get_status(user_id=user_id),
            "running_tasks": list(self._running_tasks.keys()),
            "task_count": len(self._running_tasks),
        }

    # ------------------------------------------------------------------
    # Task creation
    # ------------------------------------------------------------------

    async def create_task(
        self,
        task_spec: TaskSpec,
        user_id: str,
        session_id: str,
        executor_id: str,
        device_id: str,
        plugin: str | None = None,
        source: TaskSource = TaskSource.USER,
        priority: TaskPriority = TaskPriority.NORMAL,
        metadata: dict[str, Any] | None = None,
        parent_task_id: str | None = None,
        idempotency_key: str | None = None,
        controls: TaskControls | None = None,
        contract: dict[str, Any] | None = None,
    ) -> Task:

        tracer = get_tracer()
        async with tracer.span(
            "task.create",
            task_id=task_spec.id,
            runtime_task_id=task_spec.id,
            task_type=task_spec.type,
            user_id=user_id,
            session_id=session_id,
            device_id=device_id,
            executor_id=executor_id,
            plugin_id=plugin,
            capability=task_spec.capability,
            parameters=mask_parameters(task_spec.capability, task_spec.parameters),
            timeout=task_spec.timeout,
            max_retries=task_spec.retry_count,
            idempotency_key=idempotency_key,
        ) as span:
            task = Task(
                name=task_spec.name,
                type=task_spec.type,
                parameters=task_spec.parameters,
                user_id=user_id,
                session_id=session_id,
                source=source,
                priority=priority,
                timeout=task_spec.timeout,
                max_retries=task_spec.retry_count or self.retry_policy.default_max_retries,
                idempotency_key=idempotency_key,
                metadata=dict(metadata or {}),  # never share one dict between tasks
                parent_task_id=parent_task_id,
                device_id=device_id,
                executor_id=executor_id,
                plugin=plugin,
                requires_confirmation=task_spec.requires_confirmation,
                confirmation_reason=task_spec.confirmation_reason,
                capability=task_spec.capability,
                spec_id=task_spec.id,
                retryable=task_spec.retryable,
                # From the manifest / built-in definition, never from the plan or the LLM.
                controls=controls or self.controls_for(task_spec.capability),
                postconditions=list((contract or {}).get("postconditions") or []),
                side_effects=(contract or {}).get("side_effects"),
            )

            await self.store.create(task)
            await self._publish("task.created", task.to_dict())

            span.set_attribute("task_id", task.id)
            span.set_attribute("runtime_task_id", task.id)

            logger.info("Task created: {} ({})", task.id, task.type)
            return task

    def controls_for(self, capability: str | None, manifest: Any = None) -> TaskControls:
        """What the user may do to a running instance of ``capability``.

        Plugin capability -> its manifest's ``controls``; built-in -> the built-in's own
        declaration; anything unknown -> the safe default (no pause, best-effort cancel).
        """
        if capability:
            if manifest is not None:
                spec = manifest.get_capability(capability)
                if spec is not None:
                    return getattr(spec, "controls", None) or TaskControls()
            builtin = (
                getattr(self.executor_manager, "get", lambda _n: None)("builtin_executor")
                if self.executor_manager is not None
                else None
            )
            cap = builtin.registry.get(capability) if builtin is not None and hasattr(builtin, "registry") else None
            if cap is not None:
                return getattr(cap, "controls", None) or TaskControls()
        return TaskControls()

    async def _pin_data_bound_device(self, task_spec: Any, resolution: Any, context: Any) -> Any:
        """Apply the device ladder to a step nobody pinned (schedules, agents, hand-built plans).

        Only a step with a path parameter, more than one device that could run it and no pinned device is touched: the
        request's own device if it can run it, else the user is asked (the step fails with a plain "which device?").
        A planned step already carries its pin and its reason; this never overrides one."""
        if task_spec.preferred_device:
            return task_spec
        spec = resolution.plugin_manifest.get_capability(resolution.capability) if resolution.plugin_manifest else None
        properties = getattr(getattr(spec, "parameters", None), "properties", None) or {}
        if not has_path_parameter(properties):
            return task_spec
        ids = list(dict.fromkeys(t.device_id for t in resolution.targets if getattr(t, "requires_device", True)))
        if len(ids) < _MIN_DEVICES_TO_CHOOSE:
            return task_spec
        outcome = choose_device(
            [DeviceCandidate(id=i, name=await self._device_name(i)) for i in ids], requester=context.source_device_id
        )
        if isinstance(outcome, DeviceChoice):
            return dataclasses.replace(
                task_spec,
                preferred_device=outcome.device_id,
                metadata={**dict(task_spec.metadata or {}), "device_chosen_by": outcome.by.value},
            )
        names = ", ".join(outcome.options) if isinstance(outcome, NeedsDeviceChoice) else ", ".join(ids)
        raise ValueError(f"device_choice_needed: more than one device could run {resolution.capability} ({names})")

    async def _device_name(self, device_id: str) -> str:
        """A device's name for a question to the user; its id when the name cannot be read."""
        try:
            device = await self.device_selector.device_manager.get(device_id)
            return str(getattr(device, "name", None) or device_id)
        except Exception as exc:  # noqa: BLE001 - a name is cosmetic; the question is still asked with the id
            logger.debug("TaskManager: no name for device {}: {}", device_id, exc)
            return device_id

    @staticmethod
    def _gpu_hint(capability: str | None, manifest: Any) -> dict[str, Any]:
        """The resource hints a capability's manifest declares, as selector arguments: ``needs_gpu`` for ``needsGpu`` and
        ``min_memory_mb`` for ``minMemoryMb``. Only what is declared is returned, so a selector that does not know an
        argument is never handed it."""
        spec = manifest.get_capability(capability) if manifest is not None and capability else None
        hints: dict[str, Any] = {}
        if spec is not None and getattr(spec, "needsGpu", False) is True:
            hints["needs_gpu"] = True
        mem = getattr(spec, "minMemoryMb", None) if spec is not None else None
        if isinstance(mem, int) and not isinstance(mem, bool) and mem > 0:
            hints["min_memory_mb"] = mem
        return hints

    @staticmethod
    def contract_for(capability: str | None, manifest: Any = None) -> dict[str, Any]:
        """What the manifest promises about ``capability``'s result: ``{"postconditions": [...], "side_effects": ...}``.
        Empty for a capability without a manifest entry (built-ins, unknown)."""
        spec = manifest.get_capability(capability) if manifest is not None and capability else None
        if spec is None:
            return {}
        posts = [
            p.model_dump(exclude_none=True) if hasattr(p, "model_dump") else dict(p)
            for p in (getattr(spec, "postconditions", None) or [])
        ]
        return {"postconditions": posts, "side_effects": getattr(spec, "sideEffects", None)}

    async def create_initialized(
        self,
        task_spec: TaskSpec,
        context: ExecutionContext,
        target: CapabilityTarget,
        resolution: CapabilityResolution,
        authorization: Any,
        source: TaskSource = TaskSource.USER,
        priority: TaskPriority = TaskPriority.NORMAL,
        metadata: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> Task:
        # TODO:: Add authorization to the task metadata and/or
        # Task object so that the executor can use it to authorize the execution of the task.

        tracer = get_tracer()
        async with tracer.span(
            "task.create_initialized",
            task_type=task_spec.type,
            capability=resolution.capability,
            plugin_id=resolution.plugin_id,  # (task.create below only has the seed: the plugin is stamped later)
            device_id=target.device_id,
            executor_id=target.executor_id,
            user_id=context.user_id,
        ) as span:
            task = await self.create_task(
                task_spec=task_spec,
                user_id=context.user_id,
                session_id=context.session_id,
                source=source,
                priority=priority,
                metadata=metadata,
                device_id=target.device_id,
                executor_id=target.executor_id,
                plugin=task_spec.metadata.get("plugin"),
                parent_task_id=task_spec.metadata.get("parent_task_id"),
                idempotency_key=idempotency_key,
                controls=self.controls_for(resolution.capability, resolution.plugin_manifest),
                contract=self.contract_for(resolution.capability, resolution.plugin_manifest),
            )
            span.set_attribute("task_id", task.id)
            span.set_attribute("runtime_task_id", task.id)
            return task

    async def find_by_idempotency_key(
        self,
        key: str,
        *,
        user_id: str,
        session_id: str | None,
    ) -> Task | None:
        lookup = getattr(self.store, "get_by_idempotency_key", None)
        if lookup is not None:
            return await lookup(key, user_id=user_id, session_id=session_id)
        for task in await self.store.list(user_id=user_id, session_id=session_id):
            if task.idempotency_key == key:
                return task
        return None

    async def accept_late_result(self, task_id: str, result: TaskResult) -> Task | None:
        """A device answered AFTER we gave up waiting (timeout, lost connection): record what really happened.

        Only a task that is FAILED with ``may_have_run`` (the failure said "unknown outcome") is touched, and only
        a SUCCESS changes it: FAILED -> COMPLETED, ``metadata.reconciled_late_result``. Nothing is rolled back or
        re-run: a task that was cancelled, is being retried, or finished another way keeps its state (the retry
        carries the same idempotency key, so the device does not repeat the work). Steps that depended on it are
        not restarted; the user sees the true outcome and can re-ask. Postconditions are not re-checked here.
        """
        tracer = get_tracer()
        async with tracer.span("task.late_result", task_id=task_id, success=result.success) as span:
            task = await self.store.get(task_id)
            if task is None:
                span.set_attribute("skipped", "unknown_task")
                return None
            if task.status != TaskStatus.FAILED or not task.metadata.get("may_have_run"):
                span.set_attribute("skipped", f"status_{task.status.value}")
                logger.info("Late result for task {} ignored (task is {})", task_id, task.status.value)
                return task
            if not result.success:
                span.set_attribute("skipped", "late_failure")
                await self._record_attempt(task, result, "failed_late")
                return task
            result = result.model_copy(
                update={"executor_id": task.executor_id, "started_at": task.started_at, "completed_at": utc_now()}
            )
            self._reconcile_complete(task, result)
            try:
                await self.store.save(task)
            except StaleTaskWrite:
                span.set_attribute("skipped", "stale")
                return await self.store.get(task_id)
            await self._record_attempt(task, result, "completed_late")
            await self._publish("task.completed", task.to_dict())
            await self._publish("task.reconciled", task.to_dict())
            hook = getattr(self, "on_reconciled", None)
            if hook is not None:
                try:
                    await hook(task)  # tell the user (late_result_notice); never fails the reconcile
                except Exception as exc:  # noqa: BLE001
                    logger.warning("on_reconciled hook failed for task {}: {}", task.id, exc)
            span.set_attribute("reconciled", True)
            logger.warning("Task {} had failed as 'may have run'; the device's late result shows it completed", task_id)
            return task

    @staticmethod
    def _reconcile_complete(task: Task, result: TaskResult) -> None:
        """FAILED -> COMPLETED, allowed only here (the lifecycle table keeps FAILED -> COMPLETED illegal)."""
        task.mark_completed(result)
        task.metadata["reconciled_late_result"] = True
        task.metadata.pop("may_have_run", None)

    async def _owned_by_earlier_run(self, spec: TaskSpec, context: ExecutionContext, fingerprint: str) -> Task | None:
        """The task an earlier run of the goal already has for this step.

        A round of a loop is known by what it asks for and not by its number, which moves when another step returns
        something else this time; each earlier task stands for one round only."""
        owned: dict[str, str] = getattr(context, "adopted_tasks", None) or {}
        round_ = (spec.metadata or {}).get(SCRIPT_ROUND_KEY)
        if round_ is None:
            return await self.store.get(owned[spec.id]) if spec.id in owned else None
        for step in [name for name in owned if name.startswith(f"{round_['parent']}{CHILD_SEPARATOR}")]:
            task = await self.store.get(owned[step])
            if task is not None and (task.metadata or {}).get(CONTENT_HASH_KEY) == fingerprint and step in owned:
                del owned[step]
                return task
        return None

    async def join_existing(self, task: Task, wait: bool) -> TaskResult | None:
        if not wait:
            return None
        while not task.terminal:
            live = self._running_tasks.get(task.id)
            if live is not None:
                try:
                    await asyncio.shield(live)
                except (asyncio.CancelledError, Exception):
                    current = asyncio.current_task()
                    if current is not None and current.cancelling() > 0:
                        raise
            else:
                await asyncio.sleep(0.05)  # queued/recovering: wait for its coroutine
            task = await self.store.require(task.id)
        return task.result or TaskResult(task_id=task.id, success=task.status == TaskStatus.COMPLETED, error=task.error)

    # ------------------------------------------------------------------
    # Recovery & manual retry
    # ------------------------------------------------------------------

    #: The error recovery gives a task it refused to re-send (not retryable, and it had reached a device).
    INTERRUPTED_NOT_RETRYABLE = "Interrupted by a restart (not retryable)"

    _UNFINISHED = (
        TaskStatus.CREATED,
        TaskStatus.INITIALIZED,
        TaskStatus.QUEUED,
        TaskStatus.RUNNING,
        TaskStatus.RETRYING,
        TaskStatus.PAUSED,
    )

    async def adoptable_tasks(
        self,
        request_ids: Sequence[str],
        spec_ids: Iterable[str],
        *,
        stage: int,
        user_id: str,
        session_id: str | None,
    ) -> dict[str, str]:
        """Plan step id -> the runtime task an earlier run of the goal already owns, so a RESUME joins it instead of
        sending the step a second time under a new idempotency key (the key holds the request id).

        Adopted: a task that is still unfinished (recovery re-queued it, or it is running), one that COMPLETED, and one
        recovery refused to re-send (``INTERRUPTED_NOT_RETRYABLE``: it may already have run, the user decides). Not
        adopted: a task that failed or was cancelled for any other reason (those steps run again, as before) and a step
        with no task. Only the NEWEST request that has a task for the step counts.
        """
        out: dict[str, str] = {}
        for sid in spec_ids:
            for rid in reversed(list(request_ids)):
                key = f"{rid}:" if stage <= 1 else f"{rid}:s{stage}:"
                task = await self.find_by_idempotency_key(f"{key}{sid}", user_id=user_id, session_id=session_id)
                if task is None:
                    continue
                if (
                    task.status in self._UNFINISHED
                    or task.status == TaskStatus.COMPLETED
                    or (
                        task.status == TaskStatus.FAILED
                        and (task.error or "").startswith(self.INTERRUPTED_NOT_RETRYABLE)
                    )
                ):
                    out[sid] = task.id
                break
        return out

    async def recover_unfinished(self) -> list[str]:
        """Re-queue tasks a previous process left unfinished. Returns their ids.

        Terminal tasks are never touched (no double execution). Interrupted work
        keeps its idempotency key, so a device that already finished it can
        de-duplicate the re-send. A task that was PAUSED comes back behind the
        confirmation gate: it waits for the user to resume instead of running.
        """
        recovered: list[str] = []
        for status in self._UNFINISHED:
            for task in await self.store.list(status=status):
                if task.id in self._running_tasks:
                    continue
                if (
                    not task.retryable
                    and task.dispatched_at is not None
                    and status in (TaskStatus.RUNNING, TaskStatus.PAUSED)
                ):
                    # It reached the device and may already have run; never auto re-send a
                    # non-retryable action. (One that never got that far is safe to queue again.)
                    await self._fail_interrupted(task, self.INTERRUPTED_NOT_RETRYABLE)
                    continue
                if status == TaskStatus.PAUSED:
                    task.requires_confirmation = True
                    task.confirmation_reason = "Paused before a restart. Resume to continue."
                if status == TaskStatus.CREATED:
                    TaskLifecycle.initialize(
                        task, capability=task.capability, device_id=task.device_id, executor_id=task.executor_id
                    )
                elif status != TaskStatus.INITIALIZED:
                    # Was in flight when the process died. (INITIALIZED means it was never
                    # started, or a graceful shutdown already marked it interrupted.)
                    task.mark_interrupted()
                await self.store.save(task)
                await self._publish("task.recovered", task.to_dict())
                recovered.append(task.id)
                self._spawn_recovery(task.id)
        if recovered:
            logger.warning("TaskManager: re-queued {} unfinished task(s): {}", len(recovered), recovered)
        return recovered

    async def _fail_interrupted(self, task: Task, reason: str) -> None:
        task.mark_failed(reason)
        await self.store.save(task)
        await self._publish("task.failed", task.to_dict())

    async def _publish(self, event_type: str, data: dict[str, Any] | None = None, **kw: Any) -> None:
        """Every ``task.*`` event carries the same plain-language ``error_info`` as the REST views."""
        if (
            isinstance(data, dict)
            and str(event_type).startswith("task.")
            and data.get("id")
            and "error_info" not in data
        ):
            status = str(data.get("status") or "")
            raw = data.get("error") or data.get("last_error")
            if status == "cancelled" and not raw:
                raw = "cancelled"
            if raw or status == "failed":
                data = {**data, "error_info": error_fields(raw, data.get("capability"))}
        await super()._publish(event_type, data, **kw)

    def device_connected(self, device_id: str) -> None:
        """Device manager hook: tasks recovered after a restart that were waiting for this device may go now."""
        for event in list(self._awaiting_device.get(device_id, {}).values()):
            event.set()

    async def _wait_for_task_device(self, task_id: str) -> None:
        """Hold a recovered device task until its device is connected (or ``recovery_device_wait_seconds`` passed)."""
        task = await self.store.get(task_id)
        device_manager = getattr(self.scheduler, "device_manager", None)
        if task is None or device_manager is None or not (task.plugin and task.device_id):
            return  # not a device task (built-ins run on the server)
        # Register BEFORE asking: a connection that lands between the question and the registration would otherwise
        # fire the hook with nobody listening and the task would sit out the whole wait.
        event = asyncio.Event()
        self._awaiting_device.setdefault(task.device_id, {})[task_id] = event
        try:
            if await device_manager.is_connected(task.device_id):
                return
            logger.info("Recovered task {} waits for device {} to reconnect", task_id, task.device_id)
            await asyncio.wait_for(event.wait(), self.recovery_device_wait_seconds)
        except TimeoutError:
            logger.warning(
                "Device {} did not come back within {:.0f}s: sending task {} anyway",
                task.device_id,
                self.recovery_device_wait_seconds,
                task_id,
            )
        finally:
            waiting = self._awaiting_device.get(task.device_id, {})
            waiting.pop(task_id, None)
            if not waiting:
                self._awaiting_device.pop(task.device_id, None)

    def _spawn_recovery(self, task_id: str) -> None:
        async def _go() -> None:
            try:
                await self._wait_for_task_device(task_id)
                current = await self.store.get(task_id)
                if current is None or current.terminal:  # cancelled (or finished) while it waited: do not send it
                    return
                await self.submit(task_id, wait=False)
            except Exception:  # noqa: BLE001 - recovery runs detached; log and carry on
                logger.exception("Recovery submit failed for task {}", task_id)

        t = asyncio.create_task(_go(), name=f"recover:{task_id}")
        self._recovery_tasks.add(t)
        t.add_done_callback(self._recovery_tasks.discard)

    async def retry(self, task_id: str) -> Task:
        """User-requested retry of a FAILED task (grants one more attempt)."""
        task = await self.store.require(task_id)
        if task.status != TaskStatus.FAILED:
            raise InvalidTaskTransition(f"Task {task_id} cannot be retried from state {task.status.value}")
        task.max_retries = max(task.max_retries, task.retry_count + 1)
        TaskLifecycle.retry(task)
        task.schedule_retry(0.0)  # a user retry starts right away
        await self.store.save(task)
        await self._publish("task.retrying", task.retrying_payload())
        await self.submit(task.id, wait=False)
        return task

    @staticmethod
    def manifest_retryable(resolution: Any, task_spec: TaskSpec) -> bool:
        """The capability's `retryable` flag from its manifest. Without a manifest (built-ins)
        fall back to the spec's value, which the decomposer also read from the manifest."""
        manifest = getattr(resolution, "plugin_manifest", None)
        cap = manifest.get_capability(resolution.capability) if manifest is not None else None
        return bool(cap.retryable) if cap is not None else bool(task_spec.retryable)

    @staticmethod
    def manifest_execution(resolution: Any) -> dict[str, Any]:
        """`type` / `timeout` overrides for a TaskSpec from the capability's manifest entry
        (empty for built-ins, which declare theirs on the spec the decomposer built)."""
        manifest = getattr(resolution, "plugin_manifest", None)
        cap = manifest.get_capability(resolution.capability) if manifest is not None else None
        if cap is None:
            return {}
        out: dict[str, Any] = {}
        task_type = getattr(cap, "taskType", None)
        if task_type is not None:
            out["type"] = task_type
        timeout = getattr(cap, "timeoutSeconds", None)
        if timeout:
            out["timeout"] = float(timeout)
        return out

    @staticmethod
    def _deadline(task: Task) -> float | None:
        """Seconds the task may run, or None for no deadline (long-running / stream)."""
        timeout = get_task_timeout(task)
        return None if timeout == float("inf") else timeout

    async def on_stream_frame(self, frame: DeviceFrame) -> None:
        """Publish a device stream.start / stream.frame / stream.end as a realtime event."""
        task = await self.store.get(frame.task_id) if frame.task_id else None
        if task is None:
            logger.debug("stream frame for unknown task {}", frame.task_id)
            return
        kind = frame.type.split(".", 1)[1]
        if kind == "frame" and task.status == TaskStatus.PAUSED:
            return  # paused: device may still flush a frame; don't surface it
        event = TaskStreamEvent(
            task_id=task.id,
            user_id=task.user_id,
            session_id=task.session_id,
            kind=kind,
            sequence=frame.sequence,
            data=frame.data,
        )
        await self._publish(EventType.TASK_STREAM, event.model_dump(mode="json"))

    @staticmethod
    def _limit_admin_pre_approval(
        context: ExecutionContext, resolution: CapabilityResolution, span: Span | NoOpSpan
    ) -> ExecutionContext:
        """An admin's convenience pre-approval never covers a HIGH/CRITICAL or parameter-bound action (ISS-0438).

        Decided here, once the capability and its manifest are known (the route that set the flag cannot know them):
        such an action runs with ``pre_approved`` off and so asks for approval like any other.
        """
        if not (context.pre_approved and context.admin_pre_approval):
            return context
        manifest = resolution.plugin_manifest
        cap_spec = manifest.get_capability(resolution.capability) if manifest else None
        if admin_pre_approval_covers(resolution.capability, getattr(cap_spec, "risk", None)):
            return context
        span.set_attribute("admin_pre_approval", "withheld")
        logger.info("Admin pre-approval withheld for {}: it always asks (high risk or bound)", resolution.capability)
        return dataclasses.replace(context, pre_approved=False)

    @staticmethod
    def _tainted(task: Task) -> builtins.list[str]:
        """Parameters holding values from untrusted content (set by the DAG scheduler, never by the planner)."""
        return list((task.metadata or {}).get(TAINTED_INPUTS_KEY) or [])

    @staticmethod
    def _admin_asks(task: Task) -> bool:
        """An admin policy makes this task ask each time (set by the server in run(), never by a plan)."""
        return bool((task.metadata or {}).get(ADMIN_ASKS_KEY))

    def _must_ask(self, task: Task) -> bool:
        """Nothing remembered or pre-approved may answer for this task: untrusted inputs or an admin policy."""
        return bool(self._tainted(task)) or self._admin_asks(task)

    async def _mark_admin_asks(self, task: Task, plugin_id: str | None) -> None:
        """Stamp the task when the plugin's admin policy says "Ask before each use" (fail-closed lookup)."""
        policies = getattr(self, "plugin_policies", None)  # absent on test doubles built without __init__
        if policies is None:
            return
        if await policies.asks_each_use(plugin_id or task.plugin, task.capability):
            task.metadata = {**dict(task.metadata or {}), ADMIN_ASKS_KEY: True}

    def _approval_was_skipped(self, task: Task, decision: Any, context: ExecutionContext) -> bool:
        """True when this action asks for approval but a remembered grant or a pre-approval answered for it."""
        if getattr(decision, "consent_grant_id", None):
            return True
        if context.pre_approved and hasattr(self.authorizer, "_cap_spec"):
            _, cap_spec = self.authorizer._cap_spec(task.plugin, task.capability)
            return bool(cap_spec is not None and getattr(cap_spec, "requireConfirmation", False))
        return False

    async def apply_authorization(
        self,
        task: Task,
        precheck: AuthorizationDecision,
        context: ExecutionContext,
    ) -> None:
        """Attach the authorization outcome to the task.

        APPROVAL_REQUIRED  -> pause behind the confirmation gate; tokens are
                              minted only after the user approves.
        ALLOW              -> mint tokens bound to this task.
        """
        tainted = self._must_ask(task)  # untrusted inputs or an admin policy: no pre-approval carries over
        task.authorization = TaskAuthorization(
            required=True,
            agent_id=context.agent_id,
            origin=context.origin or Origin.AGENT_AUTONOMOUS,
            source_device_id=context.source_device_id,
            scope=ScopeContext.from_execution_context(context).with_device(task.device_id),
            # A task that read untrusted data never inherits a pre-approval (it must ask again).
            pre_approved=context.pre_approved and not tainted,
        )
        if context.pre_approved and not tainted:
            # The flag is deliberately not stored; _execute reloads the task from the store, so remember it here.
            self._pre_approved_ids.add(task.id)
        decision = precheck
        if decision.effect == DecisionEffect.ALLOW:
            # Re-run bound to the *runtime* task id (the pre-check used the spec id).
            decision = await self.authorizer.authorize_task(task)
        if decision.effect == DecisionEffect.DENY:
            raise PermissionError(f"Authorization denied: {decision.reason}")
        if (
            self._tainted(task)
            and not self._admin_asks(task)
            and decision.effect == DecisionEffect.ALLOW
            and self._approval_was_skipped(task, decision, context)
        ):
            # A remembered approval or a pre-approval covered this action, but a value from untrusted content is now
            # in its parameters: ask the person again, for this run only (planning/taint.py).
            decision = dataclasses.replace(
                decision,
                effect=DecisionEffect.APPROVAL_REQUIRED,
                consent_grant_id=None,
                confirmation_reason="Part of this action comes from content written by someone else "
                f"({', '.join(self._tainted(task))}). Check it before you approve.",
            )
        if self._admin_asks(task) and decision.effect == DecisionEffect.ALLOW:
            # The admin asks for approval each time this plugin is used: whatever allowed it (no approval needed, a
            # remembered approval, a pre-approval), the person is asked for this run only (pai.plugins.policies).
            decision = dataclasses.replace(
                decision,
                effect=DecisionEffect.APPROVAL_REQUIRED,
                consent_grant_id=None,
                confirmation_reason=ASK_EACH_USE_REASON,
            )
        if decision.effect == DecisionEffect.APPROVAL_REQUIRED:
            task.authorization.pending = True
            task.requires_confirmation = True
            task.confirmation_reason = task.confirmation_reason or decision.confirmation_reason or decision.reason
            # The store hands back a fresh copy when the task runs (DB-backed), so what was just
            # decided must be persisted, or the confirmation gate never sees it and the action runs.
            await self.store.save(task)
            return
        grant_id = getattr(decision, "consent_grant_id", None)
        if grant_id and hasattr(self.authorizer, "record_grant_use"):
            task.authorization.grant_id = grant_id  # a standing grant approved this run
            await self.authorizer.record_grant_use(grant_id, task)
        elif (
            context.pre_approved
            and hasattr(self.authorizer, "_cap_spec")
            and hasattr(self.authorizer, "audit_auto_approved")
        ):
            # Trusted pre-approval (admin tester, valid schedule consent) resolved the prompt:
            # leave a trace that the confirmation was skipped, and why.
            _, cap_spec = self.authorizer._cap_spec(task.plugin, task.capability)
            if cap_spec is not None and getattr(cap_spec, "requireConfirmation", False):
                self.authorizer.audit_auto_approved(task, "pre-approved by trusted server code")
        task.authorization.tokens = list(decision.tokens)
        # Capabilities needing no permissions get no token; the decision itself gated them.
        task.authorization.required = bool(decision.tokens)
        await self.store.save(task)

    async def gate(
        self, task: Task, plugin_id: str, authorization: AuthorizationDecision | None, context: ExecutionContext
    ) -> None:
        """Decide whether a stored task waits for the user, before it is submitted. The one gate of planned steps
        and of single actions (agents, the plugin tester): an action asks the same way whoever started it.

        ``authorization``: the pre-check's decision, None for a built-in (nothing to authorize).
        """
        await self._mark_admin_asks(task, plugin_id)
        if authorization is not None:
            task.plugin = task.plugin or plugin_id
            await self.apply_authorization(task, authorization, context)
            return
        if self._admin_asks(task):  # also a built-in that never asks on its own
            reason = ASK_EACH_USE_REASON
        elif task.capability in self.confirming_builtins and (not context.pre_approved or self._must_ask(task)):
            reason = self.confirming_builtins[task.capability]  # a built-in that opted in to approval
        elif found := await search_reason(task, self.store, by_agent=context.agent_id is not None):
            reason = found
        else:
            return
        task.requires_confirmation = True
        task.confirmation_reason = reason
        await self.store.save(task)

    async def run(
        self,
        task_spec: TaskSpec,
        context: ExecutionContext,
        wait: bool = True,
        *,
        content_key: bool = False,
    ) -> TaskResult | None:
        """Run one planned task once per (request, stage, step) AND content.

        ``content_key`` is set by ``run`` itself when the key is already taken by a task with different
        content (ISS-0146): the key then carries the content fingerprint, so a changed step runs instead of
        joining, and reporting the result of, the old one.
        """
        task_id = task_spec.id
        logger.info(
            "Running planned task {} (capability={})",
            task_id,
            task_spec.capability,
        )

        # Idempotency: one (request, plan task) pair maps to exactly one runtime task.
        # A repeated run() (client retry, DAG re-drive, recovery) joins it instead of
        # creating — and executing — a duplicate.
        fingerprint = content_fingerprint(task_spec)
        if context.from_suggestion and not str(task_spec.capability or "").startswith("chat."):
            marks = dict(task_spec.metadata or {})
            marks[TAINTED_INPUTS_KEY] = sorted({*(marks.get(TAINTED_INPUTS_KEY) or []), "suggestion"})
            task_spec = dataclasses.replace(task_spec, metadata=marks)
        idempotency_key = context.task_key(task_id)
        if content_key:
            idempotency_key = f"{idempotency_key}#{fingerprint}"
        task_spec = dataclasses.replace(task_spec, metadata={**dict(task_spec.metadata or {}), CONTENT_HASH_KEY: fingerprint})
        # A resumed plan adopts the task an earlier run of the goal already owns (see ExecutionContext.adopted_tasks).
        adopted = await self._owned_by_earlier_run(task_spec, context, fingerprint)
        if adopted is not None:
            logger.info(
                "Task {} of step {} is already owned by an earlier run: joining, not sending again", adopted.id, task_id
            )
            return await self.join_existing(adopted, wait)
        # The check and the create are separated by awaits (capability resolution, authorization), so two
        # concurrent run()s of one key both passed the check and both executed. Claim the key BEFORE checking
        # (no await between seeing it free and taking it): the second caller waits for the first one's task to
        # exist, then finds and joins it.
        while (pending := self._creating.get(idempotency_key)) is not None:
            await pending.wait()
        claim = self._creating[idempotency_key] = asyncio.Event()

        def release() -> None:
            if self._creating.get(idempotency_key) is claim:
                del self._creating[idempotency_key]
            claim.set()

        try:
            existing = await self.find_by_idempotency_key(
                idempotency_key, user_id=context.user_id, session_id=context.session_id
            )
            if existing is not None:
                stored = (existing.metadata or {}).get(CONTENT_HASH_KEY)
                if stored is not None and stored != fingerprint and not content_key:
                    logger.warning(
                        "Task {} holds key {} with different content: running the changed step as its own task",
                        existing.id,
                        idempotency_key,
                    )
                    release()
                    return await self.run(task_spec, context, wait, content_key=True)
                logger.info("Task {} already exists for key {} — joining", existing.id, idempotency_key)
                release()
                return await self.join_existing(existing, wait)
            try:
                return await self._run_planned(task_spec, context, wait, idempotency_key, release)
            except DuplicateIdempotencyKey:
                # Another worker stored this step first (the unique column caught it): join that task.
                existing = await self.find_by_idempotency_key(
                    idempotency_key, user_id=context.user_id, session_id=context.session_id
                )
                if existing is None:
                    raise
                logger.info("Task {} stored first for key {} — joining", existing.id, idempotency_key)
                release()
                return await self.join_existing(existing, wait)
        finally:
            release()

    async def _run_planned(
        self,
        task_spec: TaskSpec,
        context: ExecutionContext,
        wait: bool,
        idempotency_key: str,
        release: Callable[[], None],
    ) -> TaskResult | None:
        """The body of ``run`` once this caller owns the key. ``release`` is called as soon as the runtime task is
        stored (waiting callers then find it); ``run`` calls it again on any exit, which is harmless."""
        if self.kept_values is not None:
            task_spec = self.kept_values.put_away(task_spec, context)
        task_id = task_spec.id
        capability = task_spec.capability

        tracer = get_tracer()

        async with tracer.span(
            f"task_runner.run:{capability}",
            task_id=task_id,
            capability=capability,
            user_id=context.user_id,
            parameters=mask_parameters(capability, task_spec.parameters),
            depends_on=list(task_spec.depends_on or []),
            request_id=context.request_id,
            idempotency_key=idempotency_key,
        ) as span:
            # ---- 1. Resolve capability -> plugin + targets ----
            async with tracer.span(
                "task_runner.resolve_capability",
                capability=capability,
            ) as res_span:
                #  Resolve trusted capability metadata
                resolution = await self.capability_resolver.resolve(
                    task_spec,
                    user_id=context.user_id,
                )
                res_span.set_attribute("plugin_id", resolution.plugin_id)
                res_span.set_attribute(
                    "target_count",
                    len(resolution.targets),
                )
                res_span.set_attribute(
                    "targets",
                    [
                        {
                            "device_id": getattr(t, "device_id", None),
                            "executor_id": getattr(t, "executor_id", None),
                            "requires_device": getattr(t, "requires_device", None),
                        }
                        for t in resolution.targets
                    ],
                )

            span.set_attribute("plugin_id", resolution.plugin_id)
            context = self._limit_admin_pre_approval(context, resolution, span)

            # Retry policy comes from the manifest, never from the plan / LLM.
            # Likewise the task type and timeout: whoever built the spec (planner, scheduler,
            # tester, API), the capability's manifest has the last word.
            task_spec = dataclasses.replace(
                task_spec,
                retryable=self.manifest_retryable(resolution, task_spec),
                **self.manifest_execution(resolution),
            )

            # ---- 2. Select device ----
            # A step about files runs where the data is: the device ladder (PAI-PLG-015, 5.9) pins the device the
            # request came from, or says "which device?", before the selector (which scores by capacity) sees it.
            task_spec = await self._pin_data_bound_device(task_spec, resolution, context)
            preferred = task_spec.preferred_device

            async with tracer.span(
                "task_runner.select_device",
                capability=resolution.capability,
                preferred_device_id=preferred,
            ) as sel_span:
                target = await self.device_selector.select(
                    user_id=context.user_id,
                    capability=resolution.capability,
                    task_spec=task_spec,
                    preferred_device=preferred,
                    targets=resolution.targets,
                    requester_device=context.source_device_id,
                    **self._gpu_hint(resolution.capability, resolution.plugin_manifest),
                )
                sel_span.set_attribute("device_id", target.device_id)
                sel_span.set_attribute("executor_id", target.executor_id)
                sel_span.set_attribute("requires_device", getattr(target, "requires_device", None))

            span.set_attribute("device_id", target.device_id)
            span.set_attribute("executor_id", target.executor_id)

            # A file taken from an earlier task exists only on the device that produced it (task references, Phase 2).
            file_refs = (task_spec.metadata or {}).get("file_refs")
            if file_refs and target.device_id not in set(file_refs.values()):
                if self.file_stager is None:
                    raise ValueError(
                        "reference_needs_transfer: the file from an earlier task is on another device "
                        "than the one chosen for this task; copying between devices is not supported yet"
                    )
                task_spec = await self.file_stager.stage(task_spec, target.device_id, context)

            # ---- 2b. Folder names -> absolute paths on the chosen device (PAI-PLG-015) ----
            # The device must receive the path the scope check judges, not the word "Downloads".
            resolve_paths = getattr(self.authorizer, "resolve_path_parameters", None)
            if target.requires_device and resolve_paths is not None:
                async with tracer.span("task_runner.resolve_paths", capability=resolution.capability) as path_span:
                    placed = await resolve_paths(
                        device_id=target.device_id,
                        plugin_id=resolution.plugin_id,
                        plugin_manifest=resolution.plugin_manifest,
                        capability=resolution.capability,
                        parameters=task_spec.parameters,
                        scope=ScopeContext.from_execution_context(context),
                    )
                    path_span.set_attribute(
                        "resolved", [{"text": r.text, "path": r.path, "source": r.source.value} for r in placed.resolved]
                    )
                    if placed.problem is not None:
                        path_span.set_attribute("problem", placed.problem.code.value)
                        raise PermissionError(f"Authorization denied: {placed.problem.message} {placed.problem.tag()}")
                    if placed.resolved:
                        task_spec = dataclasses.replace(task_spec, parameters=dict(placed.parameters))

            # ---- 3. Authorize ----
            async with tracer.span(
                "task_runner.authorize",
                capability=resolution.capability,
                device_id=target.device_id,
                plugin_id=resolution.plugin_id,
                parameters=mask_parameters(resolution.capability, task_spec.parameters),
                origin=str(getattr(context.origin, "value", context.origin)),
                source_device_id=context.source_device_id,
            ) as auth_span:
                authorization = None
                if needs_authorization(target):
                    authorization = await self.authorizer.authorize(
                        user_id=context.user_id,
                        capability=resolution.capability,
                        device_id=target.device_id,
                        plugin_id=resolution.plugin_id,
                        plugin_manifest=resolution.plugin_manifest,
                        parameters=task_spec.parameters,
                        scope=ScopeContext.from_execution_context(context).with_device(target.device_id),
                        task_id=task_spec.id,
                        agent_id=context.agent_id,
                        origin=context.origin or Origin.AGENT_AUTONOMOUS,
                        source_device_id=context.source_device_id,
                        session_id=context.session_id,
                        approved=context.pre_approved,
                    )
                    auth_span.set_attribute("effect", str(getattr(authorization.effect, "value", authorization.effect)))
                    auth_span.set_attribute("reason", getattr(authorization, "reason", None))
                    if authorization.effect == DecisionEffect.DENY:
                        raise PermissionError(f"Authorization denied: {authorization.reason}")
                else:
                    # Built-in — system-provided, no user-installable plugin, no
                    # device. Still log it so the trace shows the skip.
                    logger.debug(
                        "TaskRunner: skipping authorization for built-in %s (user=%s)",
                        resolution.capability,
                        context.user_id,
                    )

            # ---- 4. Create runtime task via TaskManager ----
            async with tracer.span(
                "task_runner.create_task",
                capability=resolution.capability,
                device_id=target.device_id,
            ) as create_span:
                runtime_task = await self.create_initialized(
                    task_spec=task_spec,
                    context=context,
                    target=target,
                    resolution=resolution,
                    authorization=authorization,
                    idempotency_key=idempotency_key,
                    source=(TaskSource.SCHEDULED if context.origin == Origin.SCHEDULED else TaskSource.USER),
                    # e.g. schedule_id, for history; `device_pinned`: the plan NAMED a device, so a retry never moves it
                    metadata={**dict(task_spec.metadata or {}), "device_pinned": bool(task_spec.preferred_device)},
                )
                release()  # the task is stored: a concurrent run() of this key now joins it
                create_span.set_attribute(
                    "runtime_task_id",
                    runtime_task.id,
                )
                create_span.set_attribute("task", task_view(runtime_task))

                await self.gate(runtime_task, resolution.plugin_id, authorization, context)

            # ---- 5. Submit through TaskManager ----
            async with tracer.span(
                "task_runner.submit_task",
                runtime_task_id=runtime_task.id,
                executor_id=target.executor_id,
            ) as submit_span:
                t0 = time.perf_counter()
                # Execute only through the secure execution gateway
                result = await self._submit_step(runtime_task.id, wait=wait)
                submit_span.set_attribute(
                    "duration_ms",
                    round((time.perf_counter() - t0) * 1000, 1),
                )
                note = getattr(self.device_selector, "note_outcome", None)
                if note is not None:
                    note(task_spec.id, result, round((time.perf_counter() - t0) * 1000, 1))
                submit_span.set_attribute(
                    "result", task_result_view(result, capability) if hasattr(result, "success") else task_view(result)
                )

            # ---- 6. Emit completion event ----
            self._emit(
                EventType.TASK_DISPATCHED,
                {
                    "task_id": runtime_task.id,
                    "task_spec_id": task_id,
                    "capability": resolution.capability,
                    "plugin_id": resolution.plugin_id,
                    "device_id": target.device_id,
                    "executor_id": target.executor_id,
                    "request_id": context.request_id,
                    "user_id": context.user_id,
                    "session_id": context.session_id,
                },
            )

            span.set_attribute("status", "completed")

            return result

    async def complete_via_push(
        self,
        task_id: str,
        *,
        payload: dict[str, Any],
    ) -> Task:
        """Mark a task completed because delivery happened out-of-band
        (push notification, SMS, etc.). Walks the lifecycle explicitly so
        the Task never gets stuck in CREATED."""
        task = await self.store.require(task_id)

        if task.terminal:
            logger.debug(
                "complete_via_push: task %s already %s",
                task_id,
                task.status.value,
            )
            return task

        # Walk forward one legal step at a time (CREATED -> INITIALIZED -> QUEUED -> RUNNING -> COMPLETED).
        # The scheduler hands over a task that is still CREATED; going straight to QUEUED is an invalid
        # transition, which made every delivered reminder end as "push delivered but local state update
        # failed". Each step is guarded by the current status, like fail_undelivered does.
        if task.status == TaskStatus.CREATED:
            TaskLifecycle.initialize(
                task, capability=task.capability, device_id=task.device_id, executor_id=task.executor_id
            )
            await self.store.save(task)
            await self._publish("task.initialized", task.to_dict())

        if task.status in {TaskStatus.INITIALIZED, TaskStatus.RETRYING}:
            TaskLifecycle.queue(task)
            await self.store.save(task)
            await self._publish("task.queued", task.to_dict())

        if task.status == TaskStatus.QUEUED:
            TaskLifecycle.start(task)
            await self.store.save(task)
            await self._publish("task.started", task.to_dict())

        result = TaskResult(
            success=True,
            task_id=task.id,
            output=payload,
            device_id=task.device_id,
        )
        TaskLifecycle.complete(task, result)
        await self.store.save(task)
        await self._publish("task.completed", task.to_dict())
        return task

    async def fail_undelivered(
        self,
        task_id: str,
        reason: str,
        *,
        extra: dict[str, Any] | None = None,
    ) -> Task:
        """Mark a task failed without ever executing it.

        Used when *no* delivery channel is available: push disabled / no
        push token / WS submit rejected / unexpected send error. The task
        still walks the normal lifecycle so state history stays coherent
        and every event a real failure would emit is emitted here too —
        TasksScreen and the admin dashboard see an ordinary failure, just
        with `metadata.undelivered = true`.

        Does NOT retry. Delivery failures are retried by the scheduler's
        `catch_up` policy, not by `TaskManager`. Retrying here would just
        re-hit the same unavailable channel on the next tick and burn
        through the task's retry budget.
        """
        tracer = get_tracer()
        async with tracer.span(
            "task.fail_undelivered",
            task_id=task_id,
            reason=reason,
        ) as span:
            task = await self.store.require(task_id)

            # Terminal or operator-held — respect that, don't override.
            if task.terminal:
                span.set_attribute("skipped", "already_terminal")
                span.set_attribute("status", task.status.value)
                logger.debug(
                    "fail_undelivered: task %s already %s",
                    task_id,
                    task.status.value,
                )
                return task

            if task.status == TaskStatus.PAUSED:
                span.set_attribute("skipped", "paused")
                logger.debug(
                    "fail_undelivered: task %s is paused, leaving as-is",
                    task_id,
                )
                return task

            # ----------------------------------------------------------
            # Walk forward so `fail()` is a legal transition.
            # Each step is guarded by the current status — no-op when
            # the task has already moved past that state.
            # ----------------------------------------------------------

            # CREATED → INITIALIZED
            if task.status == TaskStatus.CREATED:
                TaskLifecycle.initialize(
                    task,
                    capability=task.capability,
                    device_id=task.device_id,
                    executor_id=task.executor_id,
                )
                await self._publish("task.initialized", task.to_dict())

            # INITIALIZED or RETRYING → QUEUED
            # (submit() would do the same; we're mirroring that path.)
            if task.status in {TaskStatus.INITIALIZED, TaskStatus.RETRYING}:
                TaskLifecycle.queue(task)
                await self._publish("task.queued", task.to_dict())

            # QUEUED → RUNNING
            if task.status == TaskStatus.QUEUED:
                TaskLifecycle.start(task)
                await self._publish("task.started", task.to_dict())

            # ----------------------------------------------------------
            # Fail with a structured result.
            # ----------------------------------------------------------
            result = TaskResult(
                success=False,
                task_id=task.id,
                error=reason,
                executor_id=task.executor_id,
                device_id=task.device_id,
                started_at=task.started_at,
                completed_at=task.completed_at,
                metadata={
                    "undelivered": True,
                    "reason": reason,
                    **(extra or {}),
                },
            )

            TaskLifecycle.fail(task, reason, result)
            await self.store.save(task)
            await self._publish("task.failed", task.to_dict())

            span.set_attribute("status", "failed")
            span.set_attribute("final_state", task.status.value)

            logger.warning(
                "Task %s failed (undelivered): %s",
                task_id,
                reason,
            )
            return task

    # ------------------------------------------------------------------
    # Submit / execute
    # ------------------------------------------------------------------

    async def submit(
        self,
        task_id: str,
        *,
        wait: bool = True,
    ) -> TaskResult | None:

        tracer = get_tracer()
        async with tracer.span(
            "task.submit",
            task_id=task_id,
            runtime_task_id=task_id,
            wait=wait,
        ) as span:
            task = await self.store.require(task_id)

            # create_task() leaves tasks in CREATED; initialize here so every
            # entry path (run(), orchestrator actions, schedules) can submit.
            if task.status == TaskStatus.CREATED:
                TaskLifecycle.initialize(
                    task,
                    capability=task.capability,
                    device_id=task.device_id,
                    executor_id=task.executor_id,
                )
                await self.store.save(task)
                await self._publish("task.initialized", task.to_dict())

            if task.status not in {TaskStatus.INITIALIZED, TaskStatus.RETRYING}:
                raise InvalidTaskTransition(f"Task {task_id} cannot be submitted from state {task.status.value}")

            if not task.executor_id:
                raise ValueError(f"Task {task_id} has no executor_id")

            if self.scheduler is None:
                raise RuntimeError("TaskManager has no ExecutorScheduler")

            TaskLifecycle.queue(task)
            await self.store.save(task)
            await self._publish("task.queued", task.to_dict())

            span.set_attribute("executor_id", task.executor_id)
            span.set_attribute("device_id", task.device_id)

            execution = asyncio.create_task(self._execute(task.id))
            self._running_tasks[task.id] = execution
            execution.add_done_callback(lambda _: self._running_tasks.pop(task.id, None))

            if not wait:
                return None

            try:
                return await execution
            except asyncio.CancelledError:
                # The *task* was cancelled (user cancel) vs. the *caller* being
                # cancelled. Only the latter should propagate.
                current = asyncio.current_task()
                if execution.cancelled() and (current is None or current.cancelling() == 0):
                    return self._cancelled_result(task_id)
                raise

    async def _submit_step(self, task_id: str, *, wait: bool) -> TaskResult | None:
        """``submit`` for a plan's step. When the user stopped it, that is its outcome, however the stop surfaced: the
        step was not handed over yet (submitting a cancelled task is refused), or a database call it interrupted ended
        in an ordinary error (ISS-0440)."""
        try:
            result = await self.submit(task_id, wait=wait)
        except Exception:
            if await self._was_cancelled(task_id):
                return self._cancelled_result(task_id)
            raise
        if result is not None and not result.success and await self._was_cancelled(task_id):
            return self._cancelled_result(task_id)
        return result

    @staticmethod
    def _cancelled_result(task_id: str) -> TaskResult:
        return TaskResult(task_id=task_id, success=False, error=TASK_CANCELLED)

    async def _was_cancelled(self, task_id: str) -> bool:
        """Whether the user stopped this task; also while ``cancel()`` is still storing that."""
        if task_id in self._being_cancelled:
            return True
        task = await self.store.get(task_id)
        return task is not None and task.status is TaskStatus.CANCELLED

    async def _confirm_if_needed(self, task: Task, pause_event: asyncio.Event) -> None:
        """Traced as `task.confirm` when the task needs confirmation (see `_confirm_gate` for the rules)."""
        if not task.requires_confirmation:
            return
        async with get_tracer().span(
            "task.confirm",
            task_id=task.id,
            runtime_task_id=task.id,
            capability=task.capability,
            reason=task.confirmation_reason or "",
        ) as span:
            try:
                await self._confirm_gate(task, pause_event, span)
            except asyncio.CancelledError as stop:
                span.set_attribute("outcome", "cancelled")  # the user cancelled while the task waited
                self._trace_cancel_reason(span, stop)
                raise

    @staticmethod
    def _trace_cancel_reason(span: Span | NoOpSpan, stop: asyncio.CancelledError) -> None:
        """Keep why ``cancel()`` stopped the task in the task's OWN trace: the ``task.cancel`` span belongs to the
        request that asked for it, so "why did this fail?" could not see it (ISS-0457)."""
        if stop.args and stop.args[0]:
            span.set_attribute("cancel_reason", str(stop.args[0]))

    async def _confirm_gate(self, task: Task, pause_event: asyncio.Event, span: Span | NoOpSpan) -> None:
        """Confirmation gate. Called inside _execute between checkpoints.

        If the task requires confirmation, in this order:
          1. server-trusted pre-approval (admin tester, a scheduled action under valid consent)
             -> proceed, audited;
          2. a standing grant (this session / always, parameter-bound) covers exactly this call
             -> proceed, use counted + audited — the SAME ConsentManager.find_grant the
             authorization pipeline uses, so the two can never disagree;
          3. the user already said whether the script of this step may read this place
             (``tasks/reading.py``) -> proceed, audited, or end as declined;
          4. otherwise pause, tell the user what they are approving and which scopes the server
             allows (once / session / always), and block until they resume or cancel.
        Pre-approval and grants never override a DENY: authorization ran before this point.
        """
        if not task.requires_confirmation:
            return

        # 0. One item of a fan-out (planning/foreach.py, phase A): never one dialog per item. The plan was checked to
        #    fan out only steps that do not ask; if this one would ask anyway (a grant revoked, a policy changed), the
        #    item fails closed and the fan-out reports it as a gap. Nothing earlier can approve it on the item's behalf.
        if (task.metadata or {}).get(FOREACH_CHILD_KEY):
            span.set_attribute("outcome", ForeachErrorCode.NEEDS_CONFIRMATION.value)
            raise PermissionError(
                f"{ForeachErrorCode.NEEDS_CONFIRMATION.value}: {task.capability} needs your approval, and a step "
                "that runs once per item never asks; run it on its own instead"
            )

        sec = self.authorizer

        # 1. Trusted pre-approval (never for a task an admin policy makes ask each time).
        if task.authorization.pre_approved and not self._admin_asks(task) and hasattr(sec, "audit_auto_approved"):
            sec.audit_auto_approved(task, "pre-approved by trusted server code")
            span.set_attribute("outcome", "pre_approved")
            return

        # 2. A standing grant.
        if self._admin_asks(task):
            span.set_attribute("admin_asks_each_use", True)  # the admin asks each time: no remembered approval applies
        elif self._tainted(task):
            span.set_attribute("tainted_inputs", True)
            pass  # untrusted content in the parameters: no remembered approval applies
        elif task.authorization.grant_id is not None:
            span.set_attribute("outcome", "grant")
            span.set_attribute("grant_id", task.authorization.grant_id)
            return  # apply_authorization already counted this run's grant
        elif hasattr(sec, "find_grant_for_task"):
            grant = await sec.find_grant_for_task(task)
            if grant is not None:
                task.authorization.grant_id = grant.id
                await sec.record_grant_use(grant.id, task)
                await self.store.save(task)
                span.set_attribute("outcome", "grant")
                span.set_attribute("grant_id", grant.id)
                return

        if (task.metadata or {}).get(NEVER_ASKS_KEY):
            span.set_attribute("outcome", "nobody_to_ask")
            raise PermissionError(f"{task.capability} needs your approval, and nobody is there to give it")

        if hasattr(sec, "confirmation_info"):
            try:
                task.confirmation = await sec.confirmation_info(task)
            except Exception:  # noqa: BLE001 - confirmation text is optional; the gate still pauses
                logger.exception("could not build confirmation info for task {}", task.id)

        try:
            # 3. What the user said about everything this script reads.
            if task.confirmation is not None and await self._answered_for_its_place(task, task.confirmation, span):
                return
            # 4. Ask the user.
            if not self.groups.may_ask(task, admin_asks=self._admin_asks(task)):
                span.set_attribute("outcome", "too_many_questions")
                raise PermissionError(TOO_MANY_QUESTIONS)
            reason = task.confirmation_reason or task.metadata.get("confirmation_reason", "")
            shared = may_share_a_question(task, admin_asks=self._admin_asks(task))
            await self._wait_for_approval(task, pause_event, span, reason, shared=shared)
        finally:
            self.reading.close(task)  # however it ended: the other steps of the script wait for this

    async def _answered_for_its_place(self, task: Task, info: ConfirmationInfo, span: Span | NoOpSpan) -> bool:
        """Whether the user already allowed the script of this step to read what it reads.

        A declined place ends the step like a "no" to the step itself. When the step has to ask, and for more than
        itself, the places are added to its question. Waits while another step of the script is asking."""
        if self._admin_asks(task) or info.risk not in _GROUPED_RISKS:
            return False
        reading, places = await self.reading.check(task, lambda: self.groups.standing_by(task))
        if reading is Reading.ALLOWED:
            self.authorizer.audit_auto_approved(task, "the user allowed this script to read here")
            span.set_attribute("outcome", "read_place")
            task.confirmation = None
            await self.store.save(task)
            return True
        if reading is Reading.DECLINED:
            # The same end as a declined step. Shielded: the cancel stops this coroutine and has to outlive it.
            await asyncio.shield(asyncio.ensure_future(self.cancel(task.id, reason=CONFIRMATION_DENIED)))
            raise PermissionError(f"{CONFIRMATION_DENIED}: reading this place")  # it never goes on, whatever cancel did
        if places:
            span.set_attribute("places", len(places))
            views = [
                PlacePreview(
                    id=key, device_id=first.device_id, device_name=await self._device_name(first.device_id), text=first.text
                )
                for key, (first, *_) in places.items()
            ]
            task.confirmation = info.model_copy(
                update={"places": views, "allowed_scopes": [ConsentScope.ONCE], "can_bind_params": False}
            )
        return False

    async def _asks_to_read(self, user_id: str, capability: str, device_id: str) -> bool:
        """Whether a reading step would ask the user, and may be asked about together with others."""
        try:
            found = await self.capability_resolver.resolve(
                TaskSpec(capability=capability, preferred_device=device_id), user_id=user_id
            )
        except Exception as exc:  # noqa: BLE001 - it is not in the question, so it asks by itself or fails on its own
            logger.debug("TaskManager: {} is not in the reading question: {}", capability, exc)
            return False
        if self.plugin_policies is not None and await self.plugin_policies.asks_each_use(found.plugin_id, capability):
            return False  # the admin wants a question each time
        declared = found.plugin_manifest.get_capability(capability) if found.plugin_manifest else None
        if declared is None:
            return capability in self.confirming_builtins
        return bool(declared.requireConfirmation) and str(declared.risk) in _GROUPED_RISKS

    async def ask_while_running(self, task: Task, service: str, question: str) -> None:
        """A service asks something in the middle of its call (PAI-PLG-019): put its question to the user.

        Returns when they approve; a denial cancels the task like any other. The service has done nothing yet, so while
        it waits the task counts as not dispatched: a denial is ``not_started``, and the deadline stands still.
        """
        info = await self.authorizer.confirmation_info(task)
        reason = f"{service} asks you to confirm this as well."
        task.confirmation = info.model_copy(
            update={
                "facts": [*info.facts, ParamPreview(name=f"{service} says", value_preview=question)],
                "allowed_scopes": [ConsentScope.ONCE],
                "can_bind_params": False,
                "reason": reason,
            }
        )
        task.dispatched_at = None
        self._paused.add(task.id)
        async with get_tracer().span("task.confirm", task_id=task.id, capability=task.capability, asked_by=service) as span:
            await self._wait_for_approval(task, self._pause_events[task.id], span, reason)
        task.dispatched_at = utc_now()
        await self.store.save(task)

    async def _wait_for_approval(
        self,
        task: Task,
        pause_event: asyncio.Event,
        span: Span | NoOpSpan,
        reason: str,
        *,
        shared: bool = False,
    ) -> None:
        """Show ``task.confirmation`` to the user and hold the task until they approve; a denial cancels it.

        ``shared``: it may be asked about together with other steps."""
        # Pause the task — uses existing lifecycle
        TaskLifecycle.pause(task)  # RUNNING → PAUSED
        await self.store.save(task)
        await self._publish("task.awaiting_confirmation", task.to_dict())

        # Clear the checkpoint event; the user's resume() will set it
        pause_event.clear()

        # Emit the confirmation request on the event bus
        # (the notification service subscribes to this and pushes to the device)
        self._emit(
            EventType.TASK_CONFIRMATION_REQUESTED,
            {
                "task_id": task.id,
                "user_id": task.user_id,
                "session_id": task.session_id,
                "title": task.name,  # the step's name, for the notification feed's "... needs your approval"
                "capability": task.capability,
                "parameters": task.parameters,
                "reason": reason,
                # who asked: only that device's app/panel shows the prompt (None = no single device: show anywhere)
                "requested_by_device": (task.metadata or {}).get("source_device_id"),
                "confirmation": (task.confirmation.model_dump(mode="json") if task.confirmation is not None else None),
                "further_round": shared and self.groups.is_further_round(task),
            },
        )

        logger.info(
            "task.awaiting_confirmation: id=%s capability=%s user=%s",
            task.id,
            task.capability,
            task.user_id,
        )

        # Block until the user resumes or cancels. resume() sets the event;
        # cancel() cancels the asyncio task, which raises CancelledError here.
        asked_at = time.time()
        span.set_attribute("outcome", "waiting")  # stays this if the server stops before an answer
        resolved = {
            "task_id": task.id,
            "user_id": task.user_id,
            "session_id": task.session_id,
            "requested_by_device": (task.metadata or {}).get("source_device_id"),
        }
        try:
            async with self.groups.asking(task, shared=shared):
                await pause_event.wait()
        except asyncio.CancelledError:
            # deny (cancel) or the run was stopped: tell every client that still shows the prompt to close it
            self._emit(EventType.TASK_CONFIRMATION_RESOLVED, {**resolved, "outcome": "denied"})
            raise
        self._emit(EventType.TASK_CONFIRMATION_RESOLVED, {**resolved, "outcome": "approved"})
        span.set_attribute("wait_ms", round((time.time() - asked_at) * 1000, 1))
        span.set_attribute("outcome", "approved")

        # resume() changed the stored task. The database hands out copies, so this one still says PAUSED: saving it as it
        # is would show the approved step as paused while it runs (ISS-0423).
        if task.status == TaskStatus.PAUSED:
            TaskLifecycle.resume(task)
        task.confirmation = None
        await self.store.save(task)
        logger.info("task.confirmation_granted: id=%s", task.id)

    async def _execute(self, task_id: str) -> TaskResult | None:
        tracer = get_tracer()
        # This runs inside the context captured at create_task time,
        # so spans nest under task.submit in the parent trace.
        async with tracer.span(
            "task.execute",
            task_id=task_id,
            runtime_task_id=task_id,
        ) as span:
            task = await self.store.require(task_id)
            if task_id in self._pre_approved_ids:
                task.authorization.pre_approved = True  # server-decided (schedule consent, admin tester)

            # Pause event for this run. Set = running, cleared = paused.
            # Created *before* start() so a pause arriving the instant
            # we go RUNNING has an event to clear.
            pause_event = asyncio.Event()
            pause_event.set()
            self._pause_events[task_id] = pause_event

            span.set_attribute("executor_id", task.executor_id)
            span.set_attribute("device_id", task.device_id)
            span.set_attribute("capability", task.capability)
            span.set_attribute("attempt", attempt_number(task))
            span.set_attribute("task", task_view(task))

            try:
                if task.status == TaskStatus.PAUSED:
                    # Paused while still queued: nothing has started — really hold here.
                    pause_event.clear()
                    await pause_event.wait()
                    task = await self.store.require(task_id)
                TaskLifecycle.start(task)
                await self.store.save(task)
                await self._publish("task.started", task.to_dict())

                logger.info(
                    "Executing task {} using {}",
                    task.id,
                    task.executor_id,
                )

                # Checkpoint 1 — pause blocks the tool invocation entirely.
                await pause_event.wait()

                # Confirmation gate — no-op if not needed
                await self._confirm_if_needed(task, pause_event)
                # A round of a loop that changes something acts after the round before it (PAI-ORCH-045, 4.3)
                await self.groups.go_on(task)

                # Mint fresh tokens now (they are short-lived, and the user may have
                # sat on the confirmation prompt). Passing the confirmation gate is
                # the user's approval; without one, approved=False and an unmet
                # APPROVAL_REQUIRED fails closed.
                if task.authorization.required or task.authorization.pending:
                    decision = await self.authorizer.authorize_task(
                        task,
                        approved=task.requires_confirmation,
                    )
                    if decision.effect != DecisionEffect.ALLOW:
                        raise PermissionError(f"Authorization not granted: {decision.reason}")
                    task.authorization.tokens = list(decision.tokens)
                    task.authorization.pending = False
                    task.authorization.required = bool(decision.tokens)

                # Executors only run what carries valid, task-bound tokens.
                if task.authorization.required:
                    self.authorizer.verify_task_tokens(task)

                # Last point before the call reaches the device: a pause taken while we were
                # authorizing / waiting for confirmation really holds here (nothing has run).
                await pause_event.wait()

                # Re-read (a pause/resume/cancel may have saved a newer copy) and mark the
                # call as dispatched. From here on pause/cancel depend on the capability's
                # declared controls and on the device acknowledging.
                task = await self.store.require(task_id)
                task.dispatched_at = utc_now()
                await self.store.save(task)
                await self._publish("task.updated", task.to_dict())

                if task.plugin:
                    self.authorizer.audit_execution_started(
                        user_id=task.user_id,
                        plugin_id=task.plugin,
                        capability=task.capability,
                        device_id=task.device_id,
                        task_id=task.id,
                    )

                async with tracer.span(
                    "task.scheduler_call",
                    task_id=task.id,
                    runtime_task_id=task.id,
                    executor_id=task.executor_id,
                    capability=task.capability,
                    device_id=task.device_id,
                    parameters=mask_parameters(task.capability, task.parameters),
                    attempt=attempt_number(task),
                ) as sched_span:
                    try:
                        if task.executor_id is None:
                            raise ValueError("Task has no executor")
                        whole = self.kept_values.put_back(task) if self.kept_values is not None else task

                        task_result = await self._run_pausable(
                            task_id,
                            self.scheduler.schedule_task(
                                task=whole,
                                executor_id=task.executor_id,
                            ),
                            self._deadline(task),
                            on_timeout=lambda: self._cancel_on_executor(task, None),
                        )
                        task_result.metadata["attempt"] = attempt_number(task)
                        if task_result.success and task.postconditions:
                            verdict = verify_output(task.postconditions, task_result.output)
                            if not verdict.ok:
                                # The call went through but the result is not what the manifest promised: that is a
                                # failure of the TASK (never retried, see failure.VERIFICATION_FAILED), whatever the
                                # executor said. The output is kept (attempt record) to show what came back.
                                sched_span.set_attribute("verification_failures", verdict.failures)
                                task_result = task_result.model_copy(
                                    update={
                                        "success": False,
                                        "retryable": False,
                                        "error": f"Verification failed: {verdict.summary()}",
                                    }
                                )
                        if task.plugin:
                            if task_result.success:
                                self.authorizer.audit_execution_completed(
                                    user_id=task.user_id,
                                    plugin_id=task.plugin,
                                    capability=task.capability,
                                    device_id=task.device_id,
                                    task_id=task.id,
                                )
                            else:
                                self.authorizer.audit_execution_failed(
                                    user_id=task.user_id,
                                    plugin_id=task.plugin,
                                    capability=task.capability,
                                    device_id=task.device_id,
                                    task_id=task.id,
                                    reason=task_result.error or "Execution failed",
                                )
                        if task_result.success:
                            TaskLifecycle.complete(task, task_result)
                            try:
                                await self.store.save(task)
                            except StaleTaskWrite:
                                # cancel() finalized the task while the action ran: the user's decision stands
                                logger.info("Task {} finished after it was cancelled: keeping CANCELLED", task.id)
                                sched_span.set_attribute("late_result_discarded", True)
                                return task_result
                            if self.kept_values is not None:
                                self.kept_values.forget(task)
                            await self._record_attempt(task, task_result, "completed")
                            await self._publish("task.completed", task.to_dict())
                        else:
                            sched_span.set_attribute("result", task_result_view(task_result, task.capability))
                            sched_span.set_error(task_result.error or "Execution failed")
                            # Same path as exceptions/timeouts: retry with backoff if budget remains.
                            return await self._handle_failure(
                                task,
                                task_result.error or "Execution failed",
                                result=task_result,
                                retryable=task_result.retryable,
                            )

                        sched_span.set_attribute("result", task_result_view(task_result, task.capability))

                        return task_result

                    except TimeoutError:
                        sched_span.set_error(f"timeout after {task.timeout}s")
                        return await self._handle_failure(
                            task,
                            f"Task timed out after {task.timeout} seconds",
                            timed_out=True,
                        )

                    except Exception as exc:
                        sched_span.set_error(f"{type(exc).__name__}: {exc}")
                        sched_span.set_attribute("error_detail", error_view(exc))
                        raise

            except TimeoutError:
                span.set_attribute("status", "timeout")
                return await self._handle_failure(
                    task,
                    f"Task timed out after {task.timeout} seconds",
                    timed_out=True,
                )

            except asyncio.CancelledError as stop:
                self._trace_cancel_reason(span, stop)
                # Looked up before the read: cancel() may finish during it, and then the copy we get is outdated (ISS-0429).
                being_cancelled = task_id in self._being_cancelled
                # cancel()/pause() may have saved a newer copy than our local one: decide on that.
                task = await self.store.get(task_id) or task
                if self._shutting_down and not task.terminal:
                    # Server stopping, not the user cancelling: keep it recoverable...
                    if task.retryable or task.dispatched_at is None:
                        task.mark_interrupted()
                        await self.store.save(task)
                    else:
                        # ...unless it is non-retryable and may already have reached the device:
                        # re-sending could repeat the action, so fail it (manual retry stays possible).
                        await self._fail_interrupted(task, "Interrupted by server shutdown (not retryable)")
                    raise
                # cancel() has recorded it, or is doing so with the user's reason (ISS-0425)
                if not task.terminal and not being_cancelled:
                    TaskLifecycle.cancel(task, "Task execution cancelled")
                    await self.store.save(task)
                    await self._publish("task.cancelled", task.to_dict())
                raise

            except Exception as exc:  # noqa: BLE001 - task boundary: classified, recorded and retried or failed below
                logger.exception("Task execution failed: {}", task.id)
                span.set_error(f"{type(exc).__name__}: {exc}")
                span.set_attribute("error_detail", error_view(exc))
                # Authorization failures are decisions, not glitches: never retry them.
                return await self._handle_failure(
                    task,
                    str(exc) or f"{type(exc).__name__} (no details)",
                    retryable=not isinstance(exc, PermissionError) and getattr(exc, "retryable", True),
                    exc=exc,
                )

            finally:
                self._running_tasks.pop(task_id, None)
                self._pause_events.pop(task_id, None)
                self._pre_approved_ids.discard(task_id)

    async def _run_pausable(
        self, task_id: str, coro: Any, deadline: float | None, on_timeout: Callable[[], Awaitable[Any]] | None = None
    ) -> Any:
        """Await ``coro`` with a deadline that does NOT run while the user has the task paused.

        (A paused one-shot task must not "time out" because the user took a coffee break.)
        Completion is returned immediately; the 0.25 s slices only meter the deadline.
        ``on_timeout`` runs when the deadline passes, before the local wait is dropped: it is how the executor (the
        device) is told to stop, because cancelling only our own coroutine leaves the action running over there.
        """
        run = asyncio.ensure_future(coro)
        remaining = deadline
        last = time.monotonic()
        try:
            while True:
                done, _ = await asyncio.wait({run}, timeout=0.25)
                if run in done:
                    return run.result()
                now = time.monotonic()
                if remaining is not None and task_id not in self._paused:
                    remaining -= now - last
                    if remaining <= 0:
                        if on_timeout is not None:
                            with contextlib.suppress(Exception):  # best effort: the timeout is reported either way
                                await on_timeout()
                        raise TimeoutError
                last = now
        finally:
            if not run.done():
                run.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await run

    async def _reselect_device(self, task: Task) -> bool:
        """After a device was lost, try the same call on another device that offers the capability.

        Conservative on purpose: never for a task whose plan NAMED a device, never for a task carrying untrusted
        values (those ask each time anyway), and only when the NEW device is authorized exactly as the first one was
        (``authorize_task``, which replays the trusted facts kept on the task: origin, agent, source device, scope, and
        applies the remote-access switches of the NEW device) with a plain ALLOW. A decision that would ask the user
        again, or deny, keeps the task where it is: a retry must never go around a consent decision. Returns True when
        the task now points at another device."""
        if not task.plugin or task.metadata.get("device_pinned") or self._must_ask(task):
            return False
        tried = list(task.metadata.get("tried_devices") or [])
        if task.device_id and task.device_id not in tried:
            tried.append(task.device_id)
        spec = TaskSpec(
            id=task.spec_id or task.id,
            name=task.name,
            input="",
            type=task.type,
            capability=task.capability,
            parameters=dict(task.parameters or {}),
        )
        try:
            resolution = await self.capability_resolver.resolve(spec, user_id=task.user_id)
            targets = [
                t for t in resolution.targets if getattr(t, "requires_device", False) and t.device_id not in tried
            ]
            if not targets:
                return False
            target = await self.device_selector.select(
                user_id=task.user_id,
                capability=resolution.capability,
                task_spec=spec,
                preferred_device=None,
                targets=targets,
                requester_device=task.authorization.source_device_id,
            )
        except Exception as exc:  # noqa: BLE001  (no other device: keep the old one)
            logger.info("No other device for task {}: {}", task.id, exc)
            return False
        before = (task.device_id, task.executor_id, task.authorization.scope, list(task.authorization.tokens))
        task.device_id, task.executor_id = target.device_id, target.executor_id
        task.authorization.scope = task.authorization.scope.with_device(target.device_id)
        try:
            decision = await self.authorizer.authorize_task(task)
        except Exception as exc:  # noqa: BLE001
            logger.info("Task {} not moved to {}: {}", task.id, target.device_id, exc)
            decision = None
        if decision is None or decision.effect != DecisionEffect.ALLOW:
            task.device_id, task.executor_id, task.authorization.scope, task.authorization.tokens = (
                before[0],
                before[1],
                before[2],
                before[3],
            )
            return False
        task.authorization.tokens = list(decision.tokens)
        task.metadata["tried_devices"] = tried
        await self.store.save(task)
        logger.warning("Task {} moved from {} to {} after the device was lost", task.id, before[0], target.device_id)
        await self._publish(
            "task.device_changed", {**task.to_dict(), "from_device_id": before[0], "to_device_id": target.device_id}
        )
        return True

    async def _record_attempt(self, task: Task, result: TaskResult | None, status: str, analysis: Any = None) -> None:
        """Keep what this attempt produced (``task_attempts``). Best effort: never fails the task."""
        if self.attempt_repo is None:
            return
        try:
            values = attempt_values(task, result, status, analysis)
            if values is not None:
                await self.attempt_repo.record(values)
        except Exception as exc:  # noqa: BLE001 - attempt history is best-effort
            logger.warning("Could not record attempt of task {}: {}", task.id, exc)

    async def _handle_failure(
        self,
        task: Task,
        error: str,
        *,
        retryable: bool = True,
        result: TaskResult | None = None,
        exc: BaseException | None = None,
        timed_out: bool = False,
    ) -> TaskResult | None:
        """Fail the task; if budget remains and the error is transient, retry with backoff.

        What kind of failure it was (``pai.tasks.failure``) decides whether a retry can help and how long to wait:
        an input error is never retried, a rate limit waits longer. ``retryable=False`` (the executor's own
        verdict) always wins.
        """
        tracer = get_tracer()
        analysis = classify_failure(
            error,
            exc=exc,
            timed_out=timed_out,
            executor_retryable=False if not retryable else (plugin_says_retryable(result) or None),
            code=plugin_error_code(result),
        )
        will_retry = retryable and analysis.retryable and task.retryable and task.retry_count < task.max_retries
        once_only = task.side_effects == "irreversible" or (
            task.capability is not None and not safe_to_repeat(task.capability, task.parameters)
        )
        if will_retry and analysis.may_have_run and once_only:
            # The outcome is unknown (timeout, lost device) and the capability cannot be undone or repeated safely:
            # sending it again could do it twice. A person decides; manual retry stays possible.
            will_retry = False
            analysis = dataclasses.replace(analysis, action=RecoveryAction.ASK_USER, retryable=False)
            error = f"{error} (not retried automatically: it may already have happened)"
        if will_retry and await approval_is_used_up(
            task,
            self.authorizer,
            must_ask=self._must_ask(task),
            pre_approved=task.id in self._pre_approved_ids,  # not on the task: the store never keeps it
        ):
            will_retry = False
            analysis = dataclasses.replace(analysis, action=RecoveryAction.ASK_USER, retryable=False)
            error = f"{error} {APPROVAL_USED_UP_NOTE}"
        async with tracer.span(
            "task.handle_failure",
            task_id=task.id,
            can_retry=will_retry,
            failure_class=analysis.failure_class.value,
            recovery_action=analysis.action.value,
            may_have_run=analysis.may_have_run,
            error=error,
            retry_count=task.retry_count,
            max_retries=task.max_retries,
            retryable=retryable,
            capability=task.capability,
            device_id=task.device_id,
        ) as span:
            result = result or TaskResult(
                success=False,
                error=error,
                task_id=task.id,
                executor_id=task.executor_id,
                device_id=task.device_id,
                started_at=task.started_at,
                completed_at=task.completed_at,
            )
            result.metadata["attempt"] = attempt_number(task)

            if task.id in self._being_cancelled:
                # cancel() is storing the end right now: a failure written here would beat it, or start a retry
                span.set_attribute("action", "cancelled")
                return result

            # Move to FAILED (a legal step to RETRYING), but only announce "failed"
            # when we are really giving up — a retried attempt is not a failure to the user.
            if not task.terminal:
                TaskLifecycle.fail(task, error, result)
            task.failure_class = analysis.failure_class.value
            result.failure_class = task.failure_class  # the scheduler has only the result to judge a round by
            if analysis.may_have_run:
                task.metadata["may_have_run"] = True  # a late `result` from the device may still correct this
            try:
                await self.store.save(task)
            except StaleTaskWrite:
                # cancel() (or a completion) finalized the task while this attempt ran: nothing to fail or retry
                logger.info("Task {} already final in the store: not failing or retrying it", task.id)
                span.set_attribute("action", "stale_ignored")
                return result
            await self._record_attempt(task, result, "failed", analysis)

            if not will_retry:
                await self._publish("task.failed", task.to_dict())
                span.set_attribute("action", "give_up")
                return result

            attempt = task.retry_count + 1
            delay = self.retry_policy.delay_for(attempt, analysis.backoff_factor)
            logger.warning("Retrying task {} ({}/{}) in {:.1f}s: {}", task.id, attempt, task.max_retries, delay, error)
            span.set_attribute("action", "retry")
            # The task is RETRYING for the whole backoff (not FAILED): that is what it is, and it
            # is a phase where pause/cancel are real (nothing is in flight). The user sees it
            # at once: `task.retrying` carries the full task + `retry` (attempt, next_retry_at...).
            TaskLifecycle.retry(task)
            task.last_error = error
            task.schedule_retry(delay)
            await self.store.save(task)
            await self._publish("task.retrying", task.retrying_payload())
            await asyncio.sleep(delay)  # backoff; cancellable (user cancel / shutdown)
            event = self._pause_events.get(task.id)
            if event is not None:
                await event.wait()  # paused during the backoff: hold until resumed
            if analysis.action is RecoveryAction.RESELECT_DEVICE:
                span.set_attribute("device_changed", await self._reselect_device(task))
            return await self.submit(task.id, wait=True)

    # ------------------------------------------------------------------
    # Cancellation / pause / resume
    # ------------------------------------------------------------------

    @staticmethod
    def _refuse(decision: Any) -> TaskControlError:
        return TaskControlError(decision.code or "invalid_state", decision.reason or "Not allowed.")

    async def cancel(
        self,
        task_id: str,
        reason: str | None = None,
    ) -> Task:
        """Cancel a task.

        Before the call reaches the device (queued, starting, waiting to retry, waiting for
        confirmation) this really stops it: ``cancel_outcome = not_started``. After dispatch:
        refused (409) if the capability declares ``cancel: none``; otherwise the backend stops
        waiting at once and asks the executor/device to stop, and ``cancel_outcome`` records
        whether the device acknowledged (``acked``) or we gave up waiting (``abandoned`` — the
        device may have completed it).
        """
        tracer = get_tracer()
        async with tracer.span("task.cancel", task_id=task_id, reason=reason):
            task = await self.store.require(task_id)
            if task.status == TaskStatus.CANCELLED:
                return task  # already cancelled: cancelling again is a no-op, not an error
            decision = task.cancel_decision()
            if not decision.allowed:
                raise self._refuse(decision)

            dispatched = task.phase == TaskPhase.DISPATCHED
            running = self._running_tasks.get(task_id)

            # 1. Ask the executor/device to stop (concurrently: cancelling must not wait for it).
            ack_job: asyncio.Task[Any] | None = None
            if dispatched and task.executor_id and self.executor_manager is not None:
                ack_job = asyncio.create_task(self._cancel_on_executor(task, running))

            # 2. Stop waiting right now — this unwinds the wrapper coroutine, which leaves storing the end to us.
            self._being_cancelled.add(task_id)
            try:
                reason = reason or "Cancelled by user"
                if running and not running.done():
                    running.cancel(reason)  # the message reaches the task's own spans (_trace_cancel_reason)
                self._paused.discard(task_id)

                TaskLifecycle.cancel(task, reason)
                task.paused_from = None
                task.cancel_outcome = None if dispatched else CancelOutcomeKind.NOT_STARTED
                await self.store.save(task)
            finally:
                self._being_cancelled.discard(task_id)
            await self._publish("task.cancelled", task.to_dict())

            # 3. Record what the cancel achieved, then tell clients (task.updated).
            if ack_job is not None:
                try:
                    acked = await asyncio.wait_for(ack_job, timeout=self.cancel_ack_timeout + 1.0)
                except (TimeoutError, Exception) as exc:  # noqa: BLE001 - any failure to ack means not acked
                    logger.debug("cancel ack for task {} not received: {!r}", task_id, exc)
                    acked = False
                task = await self.store.get(task_id) or task
                task.cancel_outcome = CancelOutcomeKind.ACKED if acked else CancelOutcomeKind.ABANDONED
                await self.store.save(task)
                await self._publish("task.updated", task.to_dict())
            return task

    async def _cancel_on_executor(self, task: Task, running: asyncio.Task[Any] | None) -> bool:
        """True iff the executor/device confirmed the action stopped."""
        executor = self.executor_manager.get(task.executor_id) if task.executor_id else None
        if executor is not None and getattr(executor, "supports_control_ack", False):
            return bool(await self.executor_manager.cancel_task(task.executor_id, task.id))
        # In-process executors have no ack protocol: stopping IS cancelling the awaiting
        # coroutine. It counts as acked if that coroutine actually unwound in time.
        if executor is not None:
            await self.executor_manager.cancel_task(task.executor_id, task.id)
        if running is None:
            return True
        await asyncio.wait({running}, timeout=self.cancel_ack_timeout)
        return running.done()

    async def pause(self, task_id: str) -> Task:
        """Pause a task — honestly.

        Before dispatch it holds the task at a gate (nothing has run). After dispatch it only
        works if the capability declares ``controls.pause`` AND the device acknowledges; if
        not, HTTP 409 and the task state is NOT changed (no fake "paused").
        """
        tracer = get_tracer()
        async with tracer.span("task.pause", task_id=task_id):
            task = await self.store.require(task_id)
            decision = task.pause_decision()
            if not decision.allowed:
                raise self._refuse(decision)

            if task.phase == TaskPhase.DISPATCHED:
                acked = False
                if task.executor_id and self.executor_manager is not None:
                    acked = bool(await self.executor_manager.pause_task(task.executor_id, task_id))
                if not acked:
                    raise TaskControlError(
                        "control_not_acknowledged",
                        "The device did not confirm the pause, so the task was left running.",
                    )

            event = self._pause_events.get(task_id)
            if event is not None:
                event.clear()  # the next gate (pre-dispatch / backoff) holds
            self._paused.add(task_id)
            TaskLifecycle.pause(task)  # status -> PAUSED, remembers where to resume
            await self.store.save(task)
            await self._publish("task.paused", task.to_dict())
            return task

    async def resume(self, task_id: str) -> Task:
        tracer = get_tracer()
        async with tracer.span("task.resume", task_id=task_id):
            task = await self.store.require(task_id)
            decision = task.resume_decision()
            if not decision.allowed:
                raise self._refuse(decision)

            if task.phase == TaskPhase.DISPATCHED:
                acked = False
                if task.executor_id and self.executor_manager is not None:
                    acked = bool(await self.executor_manager.resume_task(task.executor_id, task_id))
                if not acked:
                    raise TaskControlError(
                        "control_not_acknowledged",
                        "The device did not confirm the resume; the task is still paused.",
                    )

            was_backoff = task.paused_from == TaskStatus.RETRYING
            TaskLifecycle.resume(task)
            if was_backoff:
                task.schedule_retry(0.0)
            await self.store.save(task)
            self._paused.discard(task_id)
            event = self._pause_events.get(task_id)
            if event is not None:
                event.set()  # wake the held coroutine
            await self._publish("task.resumed", task.to_dict())
            return task

    # ------------------------------------------------------------------
    # Query
    # ------------------------------------------------------------------

    async def get(self, task_id: str) -> Task:
        return await self.store.require(task_id)

    async def list(
        self,
        *,
        status: TaskStatus | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
        limit: int | None = None,
    ) -> builtins.list[Task]:
        return await self.store.list(
            status=status,
            user_id=user_id,
            session_id=session_id,
            limit=limit,
        )
