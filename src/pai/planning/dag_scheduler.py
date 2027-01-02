"""DAG scheduler: runs a plan's tasks respecting `depends_on`, resolves `$ref` parameters, tracks run snapshots/history and emits DAG events."""

from __future__ import annotations

import asyncio
import collections
import contextlib
import dataclasses
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, ClassVar

from loguru import logger
from pydantic import ValidationError

from pai.core.lifecycle import Lifecycle
from pai.event_bus.events import EventType
from pai.observability.views import error_view, passed_values_view, task_result_view, task_spec_view
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.artifacts import (
    ALL_ENTRIES,
    FILE_LIST_REFS_KEY,
    FILE_REFS_KEY,
    LIST_PRODUCERS,
    SELECTORS,
    FileHandle,
    file_from_output,
    is_array_file_param,
    is_file_param,
    is_file_ref_target,
    is_path_like_param,
    listing_entry_handle,
    listing_entry_handles,
    selected_entry_handle,
    selected_entry_handles,
)
from pai.planning.dag_models import (
    CancelOutcome,
    DagCounts,
    DagEdge,
    DagEvent,
    DagFailedEvent,
    DagFinishedEvent,
    DagNodeSnapshot,
    DagPlanStep,
    DagResult,
    DagRunStatus,
    DagSnapshot,
    DagStartedEvent,
    DagStatus,
    DagTaskFinishedEvent,
    DagTaskStartedEvent,
    KillRunResult,
    NodeStatus,
    SkippedTask,
)
from pai.planning.foreach import (
    FOREACH_CHILD_KEY,
    ForeachErrorCode,
    ForeachItemResult,
    ForeachLimits,
    ForeachResult,
    child_id,
    child_spec,
    failure_entry,
    preview,
    spec_problem,
)
from pai.planning.llm_tasks import is_llm_task
from pai.planning.models import ScriptCallForm, TaskSpec
from pai.planning.references import (
    EXPECTED_TYPES_KEY,
    RefError,
    find_items,
    find_refs,
    hide_referenced,
    item_pointer,
    ref_denied,
    resolve_in_output,
    resolve_parameters,
    server_file_to_transfer,
)
from pai.planning.resources import add_resource_edges
from pai.planning.script.prepared import (
    SCRIPT_ROUND_KEY,
    Blocked,
    KnowsCalls,
    NotNeeded,
    NotYet,
    PreparesSteps,
    Ready,
    Round,
    Rounds,
    RunsSteps,
    ScriptRunLimits,
    ScriptStepError,
    StepOutcome,
    outcomes_of,
)
from pai.planning.step_repair import RepairsSteps
from pai.planning.step_summary import DONE_BEFORE, summarize_output
from pai.planning.taint import TAINTED_INPUTS_KEY, mark_inputs, output_tainted, output_untrusted, tainted_inputs
from pai.security.risk.effects import CapabilityEffect, effect_of
from pai.tasks.approval_groups import PlanSteps, asks_alone
from pai.tasks.failure import FailureClass, classify_failure
from pai.tasks.lifecycle import TaskControlError
from pai.tasks.manager import TaskManager
from pai.tasks.models import TASK_CANCELLED, TaskResult
from pai.tasks.step_turn import StepTurn
from pai_bus import EventBus
from pai_trace.tracer import NoOpSpan, Span, get_tracer


class _UserSlot:
    """One user's step slots, shared by all their runs. An async context manager; it removes itself from the scheduler
    when nobody holds or waits for it, so the map does not grow with every user that ever ran something."""

    def __init__(self, limit: int, forget: Callable[[], Any]) -> None:
        self._sem = asyncio.Semaphore(limit)
        self._forget = forget
        self._users = 0  # holding + waiting

    async def __aenter__(self) -> _UserSlot:
        self._users += 1
        try:
            await self._sem.acquire()
        except BaseException:  # cancelled while waiting for a turn
            self._leave()
            raise
        return self

    async def __aexit__(self, *exc: Any) -> None:
        self._sem.release()
        self._leave()

    def _leave(self) -> None:
        self._users -= 1
        if self._users == 0:
            self._forget()


@dataclass
class _DagRun:
    """Live bookkeeping for one execute() call, so single tasks can be killed."""

    context: ExecutionContext
    task_map: dict[str, TaskSpec]
    started: set[str] = field(default_factory=set)
    finished: set[str] = field(default_factory=set)
    skipped: dict[str, str] = field(default_factory=dict)
    results: list[TaskResult | SkippedTask] = field(default_factory=list)
    user_cancelled: set[str] = field(default_factory=set)
    futures: dict[str, asyncio.Task[Any]] = field(default_factory=dict)  # spec id -> its run_one future
    # --- live view (read by the admin DAG panel) ---
    nodes: dict[str, DagNodeSnapshot] = field(default_factory=dict)
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
    killed: bool = False
    interrupted: bool = False  # the server is shutting down: the run is archived for recovery, not as killed
    paused: set[str] = field(
        default_factory=set
    )  # spec ids whose task a user has paused (refreshed with the runtime ids)
    # Another execute() of the SAME request id started while this one was live and took the registry slot: this run
    # stays reachable behind it (see _register_run / _unregister_run).
    shadowed: _DagRun | None = None
    done: bool = False
    # spec id -> time.perf_counter() when its DAG_TASK_STARTED went out (the step's duration on its finished event)
    perf_started: dict[str, float] = field(default_factory=dict)

    def init_nodes(self) -> None:
        for tid, spec in self.task_map.items():
            self.nodes[tid] = DagNodeSnapshot(
                spec_id=tid,
                capability=spec.capability,
                task_type=getattr(spec.type, "value", str(spec.type)),
                depends_on=_waits_for(spec),
            )

    def mark_running(self, tid: str) -> None:
        n = self.nodes.get(tid)
        if n is not None:
            n.status, n.started_at = NodeStatus.RUNNING, datetime.now(UTC)

    def mark_done(
        self, tid: str, status: NodeStatus, *, error: str | None = None, runtime_task_id: str | None = None
    ) -> None:
        n = self.nodes.get(tid)
        if n is None:
            return
        n.status, n.error = status, error
        n.finished_at = datetime.now(UTC)
        if runtime_task_id and runtime_task_id != tid:
            n.runtime_task_id = runtime_task_id
        if n.started_at is not None:
            n.duration_ms = round((n.finished_at - n.started_at).total_seconds() * 1000, 1)

    def ran_ms(self, tid: str) -> int | None:
        """Milliseconds since ``tid``'s start event, or None when it never started in this run."""
        t0 = self.perf_started.get(tid)
        return None if t0 is None else round((time.perf_counter() - t0) * 1000)

    def run_status(self) -> DagRunStatus:
        if self.finished_at is None:
            return DagRunStatus.RUNNING
        if self.killed:
            return DagRunStatus.CANCELLED
        bad = {NodeStatus.FAILED, NodeStatus.SKIPPED, NodeStatus.CANCELLED}
        broken = any(n.status in bad and not _is_handled(self.task_map.get(n.spec_id)) for n in self.nodes.values())
        return DagRunStatus.FAILED if broken else DagRunStatus.COMPLETED

    def to_snapshot(self, runtime_ids: dict[str, str] | None = None) -> DagSnapshot:
        paused = self.paused
        nodes = [n.model_copy(deep=True) for n in self.nodes.values()]
        for n in nodes:
            n.paused = bool(paused and n.spec_id in paused and n.status == NodeStatus.RUNNING)
            if runtime_ids and not n.runtime_task_id:
                n.runtime_task_id = runtime_ids.get(n.spec_id)
        counts = DagCounts(**{k: sum(1 for n in nodes if n.status.value == k) for k in DagCounts.model_fields})
        end = self.finished_at
        return DagSnapshot(
            request_id=self.context.request_id,
            user_id=self.context.user_id,
            session_id=getattr(self.context, "session_id", None),
            status=self.run_status(),
            started_at=self.started_at,
            finished_at=end,
            duration_ms=round(((end or datetime.now(UTC)) - self.started_at).total_seconds() * 1000, 1),
            nodes=nodes,
            edges=[DagEdge(source=d, target=n.spec_id) for n in nodes for d in n.depends_on if d in self.nodes],
            counts=counts,
        )


_STORED_CACHE_SECONDS = 10.0
#: The failure class a fan-out item that was cancelled is recorded with.
_CANCELLED = "cancelled"


class DAGScheduler(Lifecycle):
    def __init__(
        self,
        *,
        event_bus: EventBus,
        task_manager: TaskManager,
        max_concurrency: int = 4,
        history_size: int = 200,
        history_store: Any = None,
        max_steps_per_user: int = 0,
    ) -> None:
        self.task_manager = task_manager
        self._event_bus = event_bus
        self.max_concurrency = max_concurrency
        # Steps one USER may have running at once across ALL their runs (chat, schedules, agents). 0 = no limit.
        # ``max_concurrency`` caps one run; several runs of one user could still pile any number of steps onto the
        # devices and the model. A step over the cap waits its turn, first come first served.
        self.max_steps_per_user = max(0, int(max_steps_per_user))
        self._user_slots: dict[str, _UserSlot] = {}
        self._runs: dict[str, _DagRun] = {}  # request_id -> live run
        # Finished runs for the admin DAG view. Bounded: the oldest are dropped.
        self._history: deque[DagSnapshot] = deque(maxlen=max(1, history_size))
        # Optional persistent store (pai.api.admin.history.AdminHistory): finished runs survive a restart and
        # stay viewable for its retention window, beyond the bounded in-memory deque.
        self._store = history_store
        self._stored_cache: dict[Any, tuple[float, list[DagSnapshot]]] = {}
        self._recovered_final: dict[str, DagSnapshot] = {}  # interrupted runs whose recovered tasks have all finished
        # Set by the orchestrator from config (orchestrator.task_references). Off: a task that holds a reference
        # fails with `references_disabled` instead of running with a literal {"$ref": ...} object.
        self.file_staging = False  # copy files between devices when needed (orchestrator.task_reference_file_staging)
        self.task_references = False
        # Set by the orchestrator (orchestration.resource_locks): order steps of one plan that touch the same file.
        self.resource_locks = False
        self.taint_tracking = (
            True  # a value from untrusted content forces a fresh approval (orchestration.task_reference_taint)
        )
        # Set by the orchestrator (orchestration.task_foreach, needs task_references): a step may run once per item of
        # an earlier step's list (planning/foreach.py). Off: such a step fails with foreach_disabled.
        self.task_foreach = False
        self.foreach_limits = ForeachLimits()  # security.authorization.foreach_*, set by the app context
        self.script_limits = ScriptRunLimits()  # security.authorization.script_*, set by the app context
        logger.debug("DAGScheduler initialized max_concurrency={}", max_concurrency)

    async def initialize(self) -> None:
        logger.debug("DAGScheduler initialization complete")
        if not self.task_manager.is_initialized():
            await self.task_manager.initialize()

    def is_initialized(self) -> bool:
        return self.task_manager.is_initialized()

    async def shutdown(self) -> None:
        if self.task_manager.is_initialized():
            await self.task_manager.shutdown()
        logger.debug("DAGScheduler shutdown complete")

    async def execute(
        self,
        tasks: list[TaskSpec],
        context: ExecutionContext,
        wait: bool = True,
        prior_outputs: dict[str, dict[str, Any]] | None = None,
        context_outputs: dict[str, dict[str, Any]] | None = None,
        script: PreparesSteps | None = None,
        approvals: PlanSteps | None = None,
        calls: KnowsCalls | None = None,
        runs: RunsSteps | None = None,
        repair: RepairsSteps | None = None,
    ) -> DagResult:
        """Run the plan. ``prior_outputs`` maps a step id to what that step already produced
        (``{"output": ..., "task_id": <runtime task>, "device_id": ...}``): such a step is NOT run again, it counts as
        completed and its dependents read its stored output (``$ref`` included). Used to resume a plan and to keep valid
        work when a plan is replaced. Only ids that are in ``tasks`` are used; the caller is responsible for the
        outputs being the ones this run should trust (they are the user's own earlier attempt, never model text).

        ``context_outputs`` are steps of EARLIER STAGES (staged planning), keyed ``s<stage>_<id>`` (planning/stage_refs.py):
        not part of this run (never run, never in the results), only readable through ``$ref``. A step that references
        one has that dependency satisfied; its output is untrusted when the capability that made it is, as inside a plan.

        ``script`` works out the open parameters of the tasks that were compiled from a script (PAI-ORCH-044, section 6);
        without it such a task fails. It may name results in ``context_outputs`` as steps of its own (``script.given``).

        ``approvals``: the steps may be asked about together (PAI-ORCH-045, 4.2). What changes something then asks as
        soon as its values are known, all rounds of a loop at once, and still acts in the order of the script.

        ``calls``: what the scripts of this request called so far (PAI-ORCH-044, section 7). A call that is in there and
        need not be made again is not made; its result is used.

        ``runs``: runs the steps instead of the task manager. A schedule shows its notifications as reminders, which also
        reach a phone that is not connected."""

        tracer = get_tracer()

        async with tracer.span(
            "dag.execute",
            task_count=len(tasks),
            max_concurrency=self.max_concurrency,
            request_id=context.request_id,
            tasks=[task_spec_view(t) for t in tasks],
            **({"script": script.for_trace()} if script is not None else {}),
        ) as dag_span:
            tasks = [self._with_implied_dependencies(t) for t in tasks]
            if self.resource_locks and script is None:  # the steps of a script are in order already
                tasks, edges, skipped_edges = add_resource_edges(tasks)
                if edges or skipped_edges:
                    dag_span.set_attribute("resource_edges", edges)
                    dag_span.set_attribute("resource_edges_skipped", skipped_edges)
                    logger.info("DAG resource ordering: {} edge(s) added, {} skipped", len(edges), len(skipped_edges))
            total = len(tasks)
            logger.info(
                "DAG execution starting: tasks={} max_concurrency={}",
                total,
                self.max_concurrency,
            )

            if total == 0:
                logger.warning("DAG execution called with empty task list")
                dag_span.set_attribute("status", "empty")
                return DagResult(status=DagStatus.COMPLETED)

            # ------------------------------------------------------------------
            # Build id → task map
            # ------------------------------------------------------------------
            task_map: dict[str, TaskSpec] = {}
            duplicates: list[str] = []
            for task in tasks:
                if task.id in task_map and task.id not in duplicates:
                    duplicates.append(task.id)
                task_map[task.id] = task
            if duplicates:
                # Letting the later task overwrite the earlier one meant a step silently never ran (and its
                # dependents read the wrong task). Refuse the whole run, the way a cycle is refused.
                dup_str = ", ".join(duplicates)
                logger.error("DAG has duplicate task id(s), refusing to execute: {}", dup_str)
                dag_span.set_error(f"Duplicate task ids: {dup_str}")
                dag_span.set_attribute("duplicate_ids", len(duplicates))
                self._emit_model(
                    EventType.DAG_FAILED,
                    DagFailedEvent(error=f"Duplicate task ids: {dup_str}", **self._routing(context)),
                )
                raise RuntimeError(f"DAG has duplicate task id(s): {dup_str}")

            # ------------------------------------------------------------------
            # Cycle detection
            # ------------------------------------------------------------------
            cycle = self._detect_cycle(task_map)
            if cycle:
                cycle_str = " → ".join(cycle)
                logger.error("DAG contains a cycle, refusing to execute: {}", cycle_str)
                dag_span.set_error(f"Cycle detected: {cycle_str}")
                self._emit_model(
                    EventType.DAG_FAILED, DagFailedEvent(error=f"Cycle detected: {cycle_str}", **self._routing(context))
                )
                raise RuntimeError(f"DAG contains a cycle: {cycle_str}")

            routing = self._routing(context)
            # Steps that run once per item (planning/foreach.py): never launched as one task, read only by `aggregate`.
            fanouts = frozenset(tid for tid, t in task_map.items() if t.foreach is not None)

            # Dependencies only mean something if we wait for results.
            if not wait and any(_waits_for(t) for t in task_map.values()):
                logger.warning("DAG has dependencies; ignoring wait=False")
                wait = True

            self._emit_model(
                EventType.DAG_STARTED,
                DagStartedEvent(
                    task_count=len(task_map),
                    max_concurrency=self.max_concurrency,
                    task_ids=list(task_map),
                    steps=[
                        DagPlanStep(
                            task_id=tid,
                            capability=t.capability,
                            title=t.title,
                            device_id=t.preferred_device,
                            depends_on=_waits_for(t),
                        )
                        for tid, t in task_map.items()
                    ],
                    stage=getattr(context, "stage", None),
                    goes_on=calls is not None and calls.goes_on,
                    **routing,
                ),
            )

            # All bookkeeping is by *spec* id (what depends_on refers to).
            # TaskResult.task_id is the runtime task's id and differs.
            completed: set[str] = set()
            failed: set[str] = set()
            not_needed: set[str] = set()  # steps the script did not come to: they count as done
            ended: dict[str, StepOutcome] = {}  # steps of a script that ended with a result or without one
            outputs: dict[str, Any] = {}  # spec id -> output of a task that completed (what references read)
            handles: dict[str, FileHandle] = {}  # spec id -> the file a completed task produced (Phase 2)
            tainted: set[str] = set()  # spec ids whose output may hold text an outsider wrote (planning/taint.py)
            selections: dict[str, str] = {}  # spec id of a data.select over a listing -> spec id of that listing
            loop_calls = 0  # made by the loops of a script, all together
            fanout_tainted: set[str] = set()  # fan-out steps at least one of whose items read or made untrusted data
            early: dict[str, list[asyncio.Event]] = {}  # steps that may ask already -> what is over before they act
            put_back: set[str] = set()  # steps that could not ask early
            over: dict[str, asyncio.Event] = collections.defaultdict(asyncio.Event)  # spec id -> the step ended
            run = _DagRun(context=context, task_map=task_map)
            skipped, started, results = run.skipped, run.started, run.results
            self._register_run(run)
            run.init_nodes()
            semaphore = asyncio.Semaphore(self.max_concurrency)
            started_at = time.perf_counter()

            async def run_scripted(task_spec: TaskSpec) -> TaskResult | NotNeeded | Blocked | NotYet | None:
                """Ask the script for the values of a step, then run it like any other."""
                async with tracer.span(
                    f"script.prepare:{task_spec.id}", task_id=task_spec.id, capability=task_spec.capability
                ) as span:
                    try:
                        if script is None or task_spec.script is None:
                            raise ScriptStepError("script_missing", 1, "the plan came without its script")
                        prepared = await script.prepare(task_spec, {**given, **ended})
                    except ScriptStepError as exc:
                        if task_spec.id in early:  # asked again when everything before it is over
                            return NotYet("", exc)
                        span.set_attribute("code", exc.code)
                        span.set_error(str(exc))
                        return _script_problem(task_spec.id, exc)
                    span.set_attribute("outcome", type(prepared).__name__)
                    if isinstance(prepared, Rounds):
                        shown = [_round_view(task_spec.capability, one.start) for one in prepared.rounds]
                        span.set_attribute("rounds", shown)
                    if isinstance(prepared, Blocked):
                        span.set_attribute("needs", prepared.step)
                    if not isinstance(prepared, Ready | Rounds):
                        return prepared
                    if isinstance(prepared, Ready):
                        for key, kept in _round_view(task_spec.capability, prepared).items():
                            span.set_attribute(key, kept)
                        span.set_attribute("tainted_inputs", prepared.metadata.get(TAINTED_INPUTS_KEY) or [])
                if isinstance(prepared, Rounds):
                    return await run_rounds(task_spec, prepared.rounds)
                return await run_one(task_spec, prepared)

            @contextlib.asynccontextmanager
            async def turn_of(
                step: str, gate: asyncio.Semaphore | None, after: Sequence[asyncio.Event]
            ) -> AsyncIterator[None]:
                """The places a step holds while it runs. A step that waits for the user gives them back meanwhile."""
                limits = (semaphore,) if gate is None else (gate, semaphore)
                turn = StepTurn(lambda: (*limits, self._user_slot(context.user_id)), after=after)
                with contextlib.nullcontext() if approvals is None else approvals.turn(step, turn):
                    async with turn:
                        if gate is not None:
                            run.mark_running(step)
                        yield

            async def run_one(
                task_spec: TaskSpec,
                prepared: Ready | None = None,
                *,
                gate: asyncio.Semaphore | None = None,
                after: Sequence[asyncio.Event] | None = None,
            ) -> TaskResult | None:
                """Run one step, or one item or round of a step: ``gate`` is the limit of its step, ``after`` what has to
                be over before this one acts."""
                task_id = task_spec.id
                async with turn_of(task_id, gate, early.get(task_id, ()) if after is None else after):
                    async with tracer.span(
                        f"dag.task:{task_spec.capability}",
                        task_id=task_id,
                        capability=task_spec.capability,
                        user_id=context.user_id,
                        task=task_spec_view(task_spec),
                    ) as task_span:
                        t0 = time.perf_counter()
                        for child_key in (FOREACH_CHILD_KEY, SCRIPT_ROUND_KEY):
                            if child_of := (task_spec.metadata or {}).get(child_key):
                                task_span.set_attribute("foreach", child_of)
                        run.perf_started[task_id] = t0
                        said = False

                        def say_started(spec: TaskSpec) -> None:
                            nonlocal said
                            if said:
                                return
                            said = True
                            self._emit_model(
                                EventType.DAG_TASK_STARTED,
                                DagTaskStartedEvent(
                                    task_id=spec.id,
                                    capability=spec.capability,
                                    title=spec.title,
                                    device_id=spec.preferred_device,
                                    **routing,
                                ),
                            )

                        try:
                            ref_params: list[str] = []
                            try:
                                task_spec, inputs = self._resolve_task_references(
                                    task_spec, outputs, handles, selections, fanouts
                                )
                            except RefError as exc:
                                task_span.set_attribute("reference_error", exc.code)
                                raise
                            if inputs and self.taint_tracking:
                                bad = tainted_inputs(inputs, tainted)
                                inputs = mark_inputs(inputs, tainted)
                                if bad:
                                    task_spec = dataclasses.replace(
                                        task_spec,
                                        metadata={
                                            **(task_spec.metadata or {}),
                                            TAINTED_INPUTS_KEY: sorted(
                                                {*((task_spec.metadata or {}).get(TAINTED_INPUTS_KEY) or []), *bad}
                                            ),
                                        },
                                    )
                                    task_span.set_attribute("tainted_inputs", bad)
                            if inputs:
                                # Where each value came from and what it is (kind, size, sha256): never the value.
                                task_span.set_attribute("inputs", inputs)
                                ref_params = [i["param"] for i in inputs]
                            if prepared is not None:
                                task_spec = _with_values(task_spec, prepared, taint=self.taint_tracking)
                                ref_params += prepared.parameters
                            if calls is not None and (known := calls.take(task_spec)) is not None:
                                task_span.set_attribute("reused", True)
                                return known
                            say_started(task_spec)
                            with hide_referenced(ref_params):
                                result = await (runs or self.task_manager).run(
                                    task_spec,
                                    context=context,
                                    wait=wait,
                                )
                            if repair is not None and runs is None and wait and isinstance(result, TaskResult) and not result.success:
                                # Before the result is kept or reported: dependents wait, and see the corrected one.
                                with hide_referenced(ref_params):
                                    mended = await repair.repair(
                                        task_spec,
                                        result,
                                        context,
                                        depends={d: outputs.get(d) for d in task_spec.depends_on},
                                        unfinished=[t for i, t in task_map.items() if i != task_id and i not in outputs],
                                    )
                                result = mended or result
                            if calls is not None and isinstance(result, TaskResult):
                                calls.keep(task_spec, result)
                            task_span.set_attribute("duration_ms", round((time.perf_counter() - t0) * 1000, 1))
                            if isinstance(result, TaskResult):
                                # Which attempt of which runtime task produced this step's result (PAI-ORCH-008).
                                task_span.set_attribute("runtime_task_id", result.task_id)
                                if (attempt := result.metadata.get("attempt")) is not None:
                                    task_span.set_attribute("attempt", attempt)
                            task_span.set_attribute(
                                "result",
                                task_result_view(result, task_spec.capability)
                                if hasattr(result, "success")
                                else result,
                            )
                            return result
                        except asyncio.CancelledError:
                            task_span.set_error("cancelled")
                            raise
                        except Exception as exc:
                            say_started(task_spec)  # it ends as a failed step, so it has to have begun
                            if calls is not None:
                                calls.keep_error(task_spec, exc)
                            task_span.set_error(f"{type(exc).__name__}: {exc}")
                            task_span.set_attribute("error_detail", error_view(exc))
                            raise

            async def run_fanout(parent: TaskSpec) -> TaskResult:
                """Run ``parent`` once per item of its ``foreach`` list (design PAI-ORCH-006 phase A).

                Refusals (flag off, a capability that may not fan out, not a list, longer than the cap) fail the step
                before any item starts. Otherwise every item runs as an ordinary child step through ``run_one``, at
                most ``foreach_limits.concurrency_for`` at once; a failed item is a gap in the result, never dropped;
                the step fails only when every item failed."""
                source = parent.foreach
                if source is None:  # pragma: no cover - only fan-out steps are passed here
                    raise ValueError(f"step {parent.id!r} does not fan out")
                async with tracer.span(
                    f"dag.foreach:{parent.id}",
                    task_id=parent.id,
                    capability=parent.capability,
                    source=source.task,
                    path=source.path,
                ) as fan_span:

                    def refuse(code: ForeachErrorCode, message: str) -> TaskResult:
                        fan_span.set_attribute("refused", code.value)
                        fan_span.set_error(f"{code.value}: {message}")
                        return TaskResult(
                            task_id=parent.id, success=False, error=f"{code.value}: {message}", retryable=False
                        )

                    if not self.task_foreach:
                        return refuse(ForeachErrorCode.DISABLED, "running a step once per item is turned off")
                    why = spec_problem(parent)
                    if why:
                        return refuse(ForeachErrorCode.NOT_ALLOWED, why)
                    try:
                        listed = resolve_in_output(outputs.get(source.task), source.path)
                    except RefError as exc:
                        return refuse(ForeachErrorCode.NOT_A_LIST, str(exc))
                    if not isinstance(listed, list):
                        return refuse(
                            ForeachErrorCode.NOT_A_LIST,
                            f"{source.task}{source.path or ''} is {type(listed).__name__}, not a list",
                        )
                    cap = self.foreach_limits.items_for(source)
                    if len(listed) > cap:
                        # Never cut silently: a hostile page cannot make the fan-out longer, and a short one is not
                        # passed off as the whole list.
                        return refuse(
                            ForeachErrorCode.TOO_MANY, f"the list has {len(listed)} items; at most {cap} may run"
                        )
                    count = len(listed)
                    concurrency = self.foreach_limits.concurrency_for(source)
                    fan_span.set_attribute("items", count)
                    fan_span.set_attribute("cap", cap)
                    fan_span.set_attribute("concurrency", concurrency)
                    item_params = find_items(parent.parameters)
                    items = [
                        {p: preview(_item_value(listed, i, ptr)) for p, ptr in item_params.items()}
                        for i in range(count)
                    ]
                    children = [
                        _Child(child_spec(parent, i, count), ForeachItemResult(index=i, ok=True, item=items[i]))
                        for i in range(count)
                    ]
                    return await run_children(parent, children, concurrency, fan_span)

            async def run_rounds(parent: TaskSpec, rounds: Sequence[Round]) -> TaskResult:
                """Run a step of a script once per round of the loops around it. A round that cannot start is a gap."""
                nonlocal loop_calls
                async with tracer.span(
                    f"dag.rounds:{parent.id}", task_id=parent.id, capability=parent.capability, items=len(rounds)
                ) as span:
                    loop_calls += len(rounds)
                    limits = self.script_limits
                    changes = effect_of(parent.capability or "", parent.parameters) is not CapabilityEffect.READS
                    too_many = ""  # never cut: a part is not passed off as the whole
                    if loop_calls > limits.max_calls:
                        too_many = f"the loops would make {loop_calls} calls; at most {limits.max_calls} may run"
                    elif changes and len(rounds) > limits.max_changing_rounds:
                        too_many = (
                            f"the loop would change {len(rounds)} things; at most {limits.max_changing_rounds} may be"
                        )
                    if too_many:
                        line = parent.script.line if parent.script is not None else 1
                        problem = ScriptStepError(ForeachErrorCode.TOO_MANY, line, too_many)
                        span.set_error(str(problem))
                        return _script_problem(parent.id, problem)
                    children = [_round_child(parent, index, one, len(rounds)) for index, one in enumerate(rounds)]
                    # What changes something happens in the order of the script, also when all rounds ask at once.
                    in_order = changes and approvals is not None and not asks_alone(parent.capability or "")
                    at_once = 1 if changes and not in_order else limits.max_concurrency
                    return await run_children(parent, children, at_once, span, in_order=in_order)

            async def run_children(
                parent: TaskSpec,
                children: Sequence[_Child],
                concurrency: int,
                fan_span: Span | NoOpSpan,
                *,
                in_order: bool = False,
            ) -> TaskResult:
                """Run the items or rounds of one step, at most ``concurrency`` at once, and put their results together.
                ``in_order``: they start together and act one after another."""
                for child in children:
                    run.nodes[child.spec.id] = DagNodeSnapshot(
                        spec_id=child.spec.id,
                        capability=child.spec.capability,
                        task_type=getattr(child.spec.type, "value", str(child.spec.type)),
                        depends_on=[parent.id],
                    )
                    started.add(child.spec.id)
                gate = asyncio.Semaphore(concurrency)

                async def run_child(child: _Child) -> ForeachItemResult:
                    """One item. An exception (a refused reference, a denial) propagates to the gather below,
                    which records it as this item's gap: it never aborts the other items."""
                    spec = child.spec
                    if not child.entry.ok:  # known before it started
                        finish_child(spec, child.entry, None)
                        return child.entry
                    after = list(early.get(parent.id, ()))
                    if in_order:  # every round before it: one that is declined is over at once
                        after += [over[one.spec.id] for one in children[: child.entry.index]]
                    res = await run_one(spec, child.prepared, gate=gate, after=after)
                    if res is not None and res.success:
                        if self.taint_tracking and output_tainted(
                            spec.capability, reads_tainted=any(r.task in tainted for r in _refs_of(spec))
                        ):
                            fanout_tainted.add(parent.id)
                        entry = child.entry.model_copy(update={"output": res.output})
                    else:
                        error = str(getattr(res, "error", None) or "failed")
                        known = getattr(res, "failure_class", None)
                        entry = _gap(child, error, str(known) if known else classify_failure(error).failure_class.value)
                    child.device_id = getattr(res, "device_id", None)
                    child.reused = bool(getattr(res, "reused", False))
                    finish_child(spec, entry, getattr(res, "task_id", None), reused=child.reused)
                    return entry

                def finish_child(
                    spec: TaskSpec, entry: ForeachItemResult, runtime_id: str | None, *, reused: bool = False
                ) -> None:
                    cancelled = entry.failure_class == _CANCELLED
                    run.mark_done(
                        spec.id,
                        NodeStatus.COMPLETED if entry.ok else NodeStatus.CANCELLED if cancelled else NodeStatus.FAILED,
                        error=entry.error,
                        runtime_task_id=runtime_id,
                    )
                    self._emit_model(
                        EventType.DAG_TASK_FINISHED,
                        DagTaskFinishedEvent(
                            task_id=spec.id,
                            capability=spec.capability,
                            status="completed" if entry.ok else "failed",
                            error=entry.error,
                            title=spec.title,
                            duration_ms=run.ran_ms(spec.id),
                            reused=reused,
                            **routing,
                        ),
                    )

                async def run_round(child: _Child) -> ForeachItemResult:
                    try:
                        return await run_child(child)
                    finally:
                        over[child.spec.id].set()
                        if approvals is not None:
                            approvals.end_round(parent.id, child.spec.id)

                if approvals is not None:
                    approvals.split(parent.id, [c.spec.id for c in children])
                futures = [asyncio.create_task(run_round(c), name=f"dag:{c.spec.id}") for c in children]
                run.futures.update({c.spec.id: f for c, f in zip(children, futures, strict=True)})
                try:
                    outcomes = await asyncio.gather(*futures, return_exceptions=True)
                except asyncio.CancelledError:
                    for fut in futures:
                        fut.cancel()
                    await asyncio.gather(*futures, return_exceptions=True)
                    raise
                finally:
                    for child in children:
                        run.futures.pop(child.spec.id, None)
                        run.finished.add(child.spec.id)
                entries: list[ForeachItemResult] = []
                for child, outcome in zip(children, outcomes, strict=True):
                    if isinstance(outcome, ForeachItemResult):
                        entries.append(outcome)
                        continue
                    # The item raised (or was cancelled): a gap with its reason, in its place.
                    if isinstance(outcome, asyncio.CancelledError):
                        entry = _gap(child, TASK_CANCELLED, _CANCELLED)
                    elif isinstance(outcome, RefError):
                        entry = _gap(child, str(outcome), outcome.code)
                    else:
                        logger.warning("DAG fan-out item {} raised: {}", child.spec.id, outcome)
                        entry = _gap(
                            child,
                            f"{type(outcome).__name__}: {outcome}",
                            classify_failure(exc=outcome).failure_class.value,
                        )
                    finish_child(child.spec, entry, None)
                    entries.append(entry)
                count = len(entries)
                done_ok = sum(1 for e in entries if e.ok)
                result = ForeachResult(count=count, ok=done_ok, failed=count - done_ok, results=entries)
                fan_span.set_attribute("ok", result.ok)
                fan_span.set_attribute("failed", result.failed)
                if result.failed:
                    fan_span.set_attribute(
                        "failed_items", {e.index: e.failure_class or "failed" for e in entries if not e.ok}
                    )
                error = None
                if count and not done_ok:
                    error = f"{ForeachErrorCode.ALL_FAILED.value}: every one of the {count} items failed"
                    fan_span.set_error(error)
                done = TaskResult(
                    task_id=parent.id, success=error is None, error=error, output=result.model_dump(mode="json")
                )
                why = {entry.failure_class for entry in entries}
                if error is not None and len(why) == 1 and (shared := why.pop()) is not None:
                    done = done.model_copy(update={"failure_class": shared})  # one cause: a new plan may mend it
                if parent.script is not None:  # its rounds all run on the device the script names
                    done.device_id = next((c.device_id for c in children if c.device_id), None)
                if children and all(c.reused for c in children):
                    done = done.model_copy(update={"reused": True})
                return done

            def _unknown_deps(t: TaskSpec) -> list[str]:
                return [d for d in t.depends_on if d not in task_map and d not in external]

            def _propagate_skips() -> None:
                """Skip (transitively) everything that can no longer run."""
                changed = True
                while changed:
                    changed = False
                    for tid, t in task_map.items():
                        if tid in started or tid in skipped:
                            continue
                        bad = [d for d in t.depends_on if d in failed or d in skipped or _has_lost(t, d, ended.get(d))]
                        unknown = _unknown_deps(t)
                        if bad or unknown:
                            reason = f"dependency failed: {bad}" if bad else f"unknown dependency: {unknown}"
                            _skip(tid, reason)
                            changed = True

            def _skip(tid: str, reason: str) -> None:
                t = task_map[tid]
                skipped[tid] = reason
                run.mark_done(tid, NodeStatus.SKIPPED, error=reason)
                results.append(SkippedTask(task_id=tid, error=reason, capability=t.capability))
                self._emit_model(
                    EventType.DAG_TASK_FINISHED,
                    DagTaskFinishedEvent(
                        task_id=tid,
                        capability=t.capability,
                        status="skipped",
                        error=reason,
                        title=t.title,
                        **routing,
                    ),
                )

            def _wait_for(tid: str, step: str) -> bool:
                """Put a step back until ``step`` has ended. False when it was waited for already, or waits for ``tid``."""
                waited = _waits_for(task_map[tid])  # one that ended while the script was asked was not
                if step not in task_map or step in waited or tid in {step, *_all_before(step, task_map)}:
                    return False
                logger.info("DAG: {} also has to wait for {}", tid, step)
                task_map[tid] = _with_source(task_map[tid], step)
                _not_started(tid)
                return True

            def _not_started(tid: str) -> None:
                started.discard(tid)
                run.finished.discard(tid)
                run.nodes[tid].status, run.nodes[tid].started_at = NodeStatus.PENDING, None

            def _is_over(tid: str) -> bool:
                return tid in completed or tid in failed or tid in skipped or tid in not_needed

            def _may_start(t: TaskSpec) -> bool:
                """Whether everything before ``t`` is over. What changes something may start earlier when only the order
                is missing: it asks the user, and waits before it acts."""
                if not all(d in completed or d in external or d in not_needed for d in t.depends_on):
                    return False
                # also what those steps come after: one that is declined is over before the ones in front of it
                before = [] if t.script is None else [s for s in _all_before(t.id, task_map) if not _is_over(s)]
                # A script that goes on has to see what its steps before changed, to know what is done already.
                may_ask = approvals is not None and t.id not in put_back and not (calls is not None and calls.goes_on)
                if before and not (may_ask and _only_in_order(t, before)):
                    return False
                if before:
                    early[t.id] = [over[step] for step in before]
                return True

            def _leave_out(tid: str) -> None:
                """The script does not come to this step: done, without having run."""
                not_needed.add(tid)
                run.mark_done(tid, NodeStatus.NOT_NEEDED)
                self._emit_model(
                    EventType.DAG_TASK_FINISHED,
                    DagTaskFinishedEvent(
                        task_id=tid,
                        capability=task_map[tid].capability,
                        status="not_needed",
                        title=task_map[tid].title,
                        **routing,
                    ),
                )

            def _note_taint(tid: str) -> None:
                """Mark a step whose result, or error, may hold text an outsider wrote."""
                task = task_map[tid]
                read_tainted = bool((task.metadata or {}).get(TAINTED_INPUTS_KEY)) or any(
                    step in tainted for step in _read_by(task)
                )
                if self.taint_tracking and (
                    tid in fanout_tainted or output_tainted(task.capability, reads_tainted=read_tainted)
                ):
                    tainted.add(tid)

            def _note_ended() -> None:
                """Keep how the steps of a script ended, for the steps after them."""
                for result in results[len(ended) :]:  # every step has one result
                    tid = str(getattr(result, "spec_id", None) or result.task_id)
                    done = result if isinstance(result, TaskResult) else None
                    worked = done is not None and done.success
                    output = done.output if done is not None else None
                    in_loop = output is not None and _runs_in_rounds(task_map[tid])
                    ended[tid] = StepOutcome(
                        capability=task_map[tid].capability or "",
                        rounds=ForeachResult.model_validate(output) if in_loop else None,
                        output=output if worked else None,
                        error=None if worked else result.error or "failed",
                        device_id=done.device_id if done is not None else None,
                        untrusted=tid in tainted,
                    )

            reused: list[str] = []
            for tid, prior in (prior_outputs or {}).items():
                spec = task_map.get(tid)
                if spec is None or not isinstance(prior, dict) or "output" not in prior:
                    continue
                reused.append(tid)
                started.add(tid)
                completed.add(tid)
                outputs[tid] = prior["output"]
                fh = file_from_output(spec.capability, prior["output"], prior.get("device_id"), tid)
                if fh is not None:
                    handles[tid] = fh
                done = TaskResult(
                    task_id=str(prior.get("task_id") or tid),
                    success=True,
                    output=prior["output"],
                    device_id=prior.get("device_id"),
                    capability=spec.capability,
                    spec_id=tid,
                )
                done.reused = True
                results.append(done)
                run.mark_done(tid, NodeStatus.COMPLETED, runtime_task_id=prior.get("task_id"))
                self._emit_model(
                    EventType.DAG_TASK_FINISHED,
                    DagTaskFinishedEvent(
                        task_id=tid,
                        capability=spec.capability,
                        status="completed",
                        title=spec.title,
                        device_id=str(prior["device_id"]) if prior.get("device_id") else None,
                        completed=len(completed),
                        failed=0,
                        skipped=0,
                        total=len(task_map),
                        **routing,
                    ),
                )
            if reused:
                dag_span.set_attribute("reused", reused)
            for tid in reused:  # after the loop above, so every reused listing's handle is already known
                if tid not in fanouts:
                    _note_selection(task_map[tid], handles, selections)
            if self.taint_tracking and reused:
                # Same rule as for a step that ran (output of an untrusted capability, or read from a tainted step),
                # applied in dependency order because a reused step may itself have read a reused one.
                pending = list(reused)
                for _ in range(len(pending) + 1):
                    for tid in pending:
                        spec = task_map[tid]
                        if tid not in tainted and output_tainted(
                            spec.capability,
                            reads_tainted=bool((spec.metadata or {}).get(TAINTED_INPUTS_KEY))
                            or any(step in tainted for step in _read_by(spec)),
                        ):
                            tainted.add(tid)
            given: dict[str, StepOutcome] = {}  # results of earlier plans a script uses, by its own step ids
            external = set(context_outputs or {})
            for label, prior in (context_outputs or {}).items():
                if isinstance(prior, dict) and "output" in prior:
                    outputs[label] = prior["output"]
                    fh = file_from_output(prior.get("capability"), prior["output"], prior.get("device_id"), label)
                    if fh is not None:
                        handles[label] = fh
                    if self.taint_tracking and output_untrusted(str(prior.get("capability") or "")):
                        tainted.add(label)
                else:
                    external.discard(label)
            if script is not None and script.given:
                before = outcomes_of(context_outputs or {}, tainted)
                given = {step: before[label] for step, label in script.given.items() if label in before}
                tainted.update(step for step, outcome in given.items() if outcome.untrusted)
            running: dict[asyncio.Task[Any], str] = {}
            failed_errors: dict[str, str] = {}  # task id -> why it failed (for the trace: the span of a task that
            try:  # never ran, or died before its own span, has no other record)
                while True:
                    if script is not None:
                        _note_ended()
                    _propagate_skips()
                    if script is not None:  # also what was just skipped
                        _note_ended()
                    for tid in task_map:
                        if _is_over(tid):
                            over[tid].set()
                    # Launch everything whose dependencies are ALL complete — right
                    # now, regardless of unrelated tasks still running.
                    for tid, t in task_map.items():
                        if tid in started or tid in skipped:
                            continue
                        if _may_start(t):
                            started.add(tid)
                            run.mark_running(tid)
                            fut = asyncio.create_task(
                                run_fanout(t) if tid in fanouts else run_scripted(t) if _is_open(t) else run_one(t),
                                name=f"dag:{tid}",
                            )
                            running[fut] = tid
                            run.futures[tid] = fut
                            if approvals is not None:
                                approvals.begin(tid)
                            logger.debug("DAG launching {} (deps={})", tid, t.depends_on)

                    if not running:
                        break
                    if approvals is not None:
                        approvals.settle()

                    done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                    new_failure: str | None = None
                    for fut in done:
                        tid = running.pop(fut)
                        if approvals is not None:
                            approvals.end(tid)
                        run.futures.pop(tid, None)
                        run.finished.add(tid)
                        error: str | None = None
                        try:
                            res = fut.result()
                        except asyncio.CancelledError:
                            # A *child* was cancelled (e.g. the user cancelled that task).
                            # If the DAG itself were cancelled we'd have raised from
                            # asyncio.wait() above, not here.
                            error = TASK_CANCELLED
                            res = TaskResult(task_id=tid, success=False, error=error)
                        except Exception as exc:  # noqa: BLE001 - one task must not abort the DAG; failed and logged
                            # One task blowing up (e.g. authorization denied) must not
                            # abort the DAG: fail it, skip its dependents, keep going.
                            logger.error("DAG task {} raised: {}", tid, exc)
                            error = f"{type(exc).__name__}: {exc}"
                            res = TaskResult(task_id=tid, success=False, error=error)
                        if early.pop(tid, None) is not None and isinstance(res, NotNeeded | NotYet | Blocked):
                            put_back.add(tid)
                            _not_started(tid)
                            continue
                        if isinstance(res, NotNeeded):
                            _leave_out(tid)
                            continue
                        if isinstance(res, NotYet):
                            if _wait_for(tid, res.step):
                                continue
                            res = _script_problem(tid, res.problem)
                        if isinstance(res, Blocked):
                            _skip(tid, f"dependency failed: {[res.step]}")
                            continue
                        if tid in run.user_cancelled and (res is None or not res.success):
                            # The user killed this node; however the unwinding surfaced (a cancelled
                            # DB call can raise instead of CancelledError), it is a cancellation.
                            error = TASK_CANCELLED
                            res = TaskResult(task_id=getattr(res, "task_id", None) or tid, success=False, error=error)
                        if res is None:
                            # wait=False: submitted, outcome not tracked.
                            completed.add(tid)
                            status = "submitted"
                        else:
                            # Say which plan step this result belongs to: TaskResult.task_id is the runtime task's id,
                            # so nothing downstream (the reply, "what actually ran") could otherwise name the capability.
                            res.capability = task_map[tid].capability
                            res.spec_id = tid
                            results.append(res)
                            error = error or getattr(res, "error", None)
                            if res.success:
                                completed.add(tid)
                                outputs[tid] = res.output
                                _note_taint(tid)
                                if tid not in fanouts:  # a fan-out's output is its items' results, never a file
                                    fh = file_from_output(
                                        task_map[tid].capability, res.output, getattr(res, "device_id", None), tid
                                    )
                                    if fh is not None:
                                        handles[tid] = fh
                                    _note_selection(task_map[tid], handles, selections)
                                status = "completed"
                            else:
                                failed.add(tid)
                                if script is not None:  # `except ToolError as e` reads the text of the error
                                    _note_taint(tid)
                                failed_errors[tid] = str(getattr(res, "error", None) or "failed")[:300]
                                status = "failed"
                        run.mark_done(
                            tid,
                            (
                                NodeStatus.CANCELLED
                                if status == "failed" and error == TASK_CANCELLED
                                else NodeStatus.FAILED
                                if status == "failed"
                                else NodeStatus.COMPLETED
                            ),
                            error=error if status == "failed" else None,
                            runtime_task_id=getattr(res, "task_id", None),
                        )
                        # The activity feed's result line ("12 entries"): from the output's shape, never its text.
                        summary = summarize_output(res.output) if status == "completed" and res is not None else None
                        if summary is not None and getattr(res, "reused", False):
                            summary = DONE_BEFORE
                        self._emit_model(
                            EventType.DAG_TASK_FINISHED,
                            DagTaskFinishedEvent(
                                task_id=tid,
                                capability=task_map[tid].capability,
                                status=status,
                                error=error,
                                title=task_map[tid].title,
                                device_id=getattr(res, "device_id", None),
                                duration_ms=run.ran_ms(tid),
                                reused=bool(getattr(res, "reused", False)),
                                summary=summary,
                                completed=len(completed),
                                failed=len(failed),
                                skipped=len(skipped),
                                total=len(task_map),
                                **routing,
                            ),
                        )
                        if status == "failed" and error != TASK_CANCELLED:
                            new_failure = tid
                    if new_failure is not None and self.cancel_llm_on_failure and script is None:
                        # A step failed: the plan has already lost. Stop the model calls still running (they would only
                        # spend time and tokens for a result nothing can use) and let the plan end as failed.
                        for other_fut, other in list(running.items()):
                            if other_fut.done() or not is_llm_task(task_map[other].capability):
                                continue
                            logger.info("DAG: {} failed; cancelling the running model call {}", new_failure, other)
                            await self.cancel(
                                context.request_id, other, reason=f"cancelled because {new_failure} failed"
                            )
            except asyncio.CancelledError:
                run.interrupted = True
                logger.warning("DAGScheduler cancelled; cancelling {} running task(s)", len(running))
                for fut in running:
                    fut.cancel()
                await asyncio.gather(*running, return_exceptions=True)
                raise
            finally:
                run.finished_at = datetime.now(UTC)
                if run.run_status() == DagRunStatus.RUNNING:  # (defensive) never archive as running
                    run.killed = True
                finished = run.to_snapshot()
                if run.interrupted and not run.killed:
                    finished.interrupted, finished.status = True, DagRunStatus.CANCELLED
                self._history.append(finished)
                self._unregister_run(run)
                self._persist(finished)

            elapsed_total_s = time.perf_counter() - started_at
            lost = {*failed, *skipped}
            gaps = {tid for tid, outcome in ended.items() if outcome.has_gaps}  # a step in a loop that worked in part
            handled = [tid for tid in task_map if tid in lost | gaps and _is_handled(task_map[tid])]
            status = DagStatus.FAILED if lost.difference(handled) else DagStatus.COMPLETED

            logger.info(
                "DAG execution {} in {:.1f}ms: completed={} failed={} skipped={} total={}",
                status.value,
                elapsed_total_s * 1000,
                len(completed),
                len(failed),
                len(skipped),
                len(task_map),
            )
            dag_span.set_attribute("status", status.value)
            dag_span.set_attribute("completed", len(completed))
            dag_span.set_attribute("failed", len(failed))
            dag_span.set_attribute("skipped", len(skipped))
            if failed_errors:
                dag_span.set_attribute("failed_errors", failed_errors)
            if skipped:
                dag_span.set_attribute("skipped_reasons", dict(skipped))
            if not_needed:
                dag_span.set_attribute("not_needed", sorted(not_needed))
            dag_span.set_attribute("duration_ms", round(elapsed_total_s * 1000, 1))

            self._emit_model(
                EventType.DAG_COMPLETED if status == DagStatus.COMPLETED else EventType.DAG_FAILED,
                DagFinishedEvent(
                    status=status,
                    completed=len(completed),
                    failed=len(failed),
                    skipped=len(skipped),
                    duration_ms=round(elapsed_total_s * 1000, 1),
                    **routing,
                ),
            )

            return DagResult(
                status=status,
                results=results,
                completed=list(completed),
                failed=list(failed),
                skipped=list(skipped),
                reused=reused,
                not_needed=sorted(not_needed),
                handled=sorted(handled),
                outcomes={**given, **ended},
            )

    # ------------------------------------------------------------------
    # Task references
    # ------------------------------------------------------------------

    def _with_implied_dependencies(self, spec: TaskSpec) -> TaskSpec:
        """A task that reads another task's output waits for it, even if the plan forgot to say so."""
        if not self.task_references:
            return spec
        try:
            targets = [r.task for r in find_refs(spec.parameters).values()]
        except RefError:
            return spec  # reported when the task is about to run
        if spec.foreach is not None:
            targets.append(spec.foreach.task)  # the list it runs over
        missing = [t for t in dict.fromkeys(targets) if t not in spec.depends_on and t != spec.id]
        return dataclasses.replace(spec, depends_on=[*spec.depends_on, *missing]) if missing else spec

    def _resolve_task_references(
        self,
        spec: TaskSpec,
        outputs: dict[str, Any],
        handles: dict[str, FileHandle] | None = None,
        selections: dict[str, str] | None = None,
        fanouts: frozenset[str] = frozenset(),
    ) -> tuple[TaskSpec, list[dict[str, Any]]]:
        """(spec with real values, input records). A spec without references is returned as it is.

        `selections`: spec id of a completed data.select over a listing -> spec id of that listing. A selected name is a
        file on the listing's device for a FILE parameter only, and only once it is checked to be one of the listing's
        own names (artifacts.selected_entry_handle); for any other parameter it is plain text.

        `fanouts`: spec ids of fan-out steps; a reference to one reads every item's result through its aggregator."""
        handles = handles or {}
        selections = selections or {}
        refs = find_refs(spec.parameters)
        if not refs:
            return spec, []
        if not self.task_references and spec.script is None:  # a script's own are written by the compiler (ISS-0541)
            raise RefError("references_disabled", "task references are turned off (orchestrator.task_references)")
        for param, ref in refs.items():
            h = handles.get(ref.task)
            why = ref_denied(spec.capability, param, producer=h.capability if h else None, pointer=ref.pointer)
            if why:
                raise RefError("reference_not_allowed", why)
            if ref.task not in spec.depends_on:
                raise RefError(
                    "reference_unresolved", f"{param!r} reads {ref.task!r}, which this task does not depend on"
                )
        files: dict[str, FileHandle] = {}
        file_lists: dict[str, list[Any]] = {}  # param -> the files of a whole listing (`/entries/*`)
        server_send: FileHandle | None = None
        for param, ref in refs.items():
            handle = handles.get(ref.task)
            if (
                handle is not None
                and handle.capability in LIST_PRODUCERS
                and ALL_ENTRIES.match(ref.pointer or "")
                and is_array_file_param(spec.capability, param)
            ):
                entries = listing_entry_handles(handle, outputs.get(ref.task))
                if entries is None:
                    raise RefError(
                        "reference_unresolved",
                        f"{param!r}: the listing of {ref.task!r} is empty, too long or has an entry that is not a file name",
                    )
                file_lists[param] = entries
                continue
            listing_id = selections.get(ref.task)
            listing = handles.get(listing_id) if listing_id else None
            listing_output = outputs.get(listing_id) if listing_id else None
            if listing is not None and is_array_file_param(spec.capability, param):
                many = selected_entry_handles(listing, listing_output, outputs.get(ref.task), ref.pointer)
                if many is None:
                    raise RefError(
                        "reference_unresolved",
                        f"{param!r}: the selection {ref.task!r} is empty, too long or holds something that is not a "
                        "name its listing returned",
                    )
                file_lists[param] = many
                continue
            if listing is not None and is_file_param(spec.capability, param):
                one = selected_entry_handle(listing, listing_output, outputs.get(ref.task), ref.pointer)
                if one is None:
                    raise RefError(
                        "reference_unresolved",
                        f"{param!r}: the selection {ref.task!r} has no file at {ref.pointer!r} (nothing matched, or "
                        "the value is not a name its listing returned)",
                    )
                files[param] = one
                continue
            if handle is not None and server_file_to_transfer(spec.capability, param, handle.capability, ref.pointer):
                server_send = handle  # a file the server holds, sent on by transfer.send (see below)
                continue
            entry = listing_entry_handle(handle, outputs.get(ref.task), ref.pointer) if handle is not None else None
            if entry is not None and not is_file_param(spec.capability, param):
                entry = None  # not a file parameter: the entry is plain text (path-like ones refuse below)
                handle = None
            elif entry is not None:
                handle = entry  # one entry of a listing: a file on the device that listed it
            elif handle is not None and handle.capability in LIST_PRODUCERS:
                handle = None  # the listing itself (or text out of it) is not a file
            if handle is not None and (entry is not None or is_file_ref_target(handle, ref.pointer)):
                if not is_file_param(spec.capability, param):
                    raise RefError(
                        "reference_kind_unsupported",
                        f"{param!r} of {spec.capability} does not take a file; {ref.task!r} produced one",
                    )
                files[param] = handle
            elif is_path_like_param(spec.capability, param):
                raise RefError(
                    "reference_not_allowed",
                    f"{param!r} names a file, so it takes a file from an earlier task, not text",
                )
        rest = {
            k: v
            for k, v in spec.parameters.items()
            if k not in files and k not in file_lists and not (server_send and k == "path")
        }
        resolved, records = resolve_parameters(
            rest,
            outputs,
            expected_types=(spec.metadata or {}).get(EXPECTED_TYPES_KEY),
            fanouts=fanouts,
            capability=spec.capability,
        )
        metadata = dict(spec.metadata or {})
        if server_send is not None:
            # transfer.send of a file the server holds: the source is the server, and the transfer ALWAYS asks the user
            # again, once only (tainted_inputs: no remembered approval or pre-approval covers it).
            resolved["path"] = server_send.path
            resolved["from_device"] = "server"
            records.append(server_send.describe("path"))
            metadata[TAINTED_INPUTS_KEY] = sorted({*(metadata.get(TAINTED_INPUTS_KEY) or []), "path"})
        preferred = spec.preferred_device
        if file_lists:
            # Every file of a listing is on the device that listed it and is never copied: the task runs there.
            list_devices = {h.device_id for hs in file_lists.values() for h in hs}
            devices_all = list_devices | {h.device_id for h in files.values()}
            if len(devices_all) > 1 or (preferred and preferred not in devices_all):
                raise RefError(
                    "reference_needs_transfer",
                    "a list of files from a listing can only be used on the device that listed them",
                )
            preferred = preferred or next(iter(list_devices))
            metadata[FILE_LIST_REFS_KEY] = {p: hs[0].device_id for p, hs in file_lists.items()}
            for param, hs in file_lists.items():
                resolved[param] = [h.path for h in hs]
                records.append({"param": param, "from_task": hs[0].task, "kind": "file_list", "count": len(hs)})
        if files:
            devices = [h.device_id for h in files.values()]
            if not self.file_staging and (len(set(devices)) > 1 or (preferred and preferred not in devices)):
                raise RefError(
                    "reference_needs_transfer",
                    "the files come from a different device than this task runs on; copying between devices is not supported yet",
                )
            # Staging on: the router may still put the task elsewhere and the file is copied there first.
            preferred = preferred or max(set(devices), key=devices.count)
            metadata[FILE_REFS_KEY] = {p: h.device_id for p, h in files.items()}
            for param, handle in files.items():
                resolved[param] = handle.path
                records.append(handle.describe(param))
        return dataclasses.replace(spec, parameters=resolved, preferred_device=preferred, metadata=metadata), records

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Read-only views (admin panel)
    # ------------------------------------------------------------------

    async def _runtime_ids(self, run: _DagRun) -> dict[str, str]:
        """spec id -> runtime task id for a live run (via the stable idempotency key). Also records which of the
        run's tasks a user has paused (`run.paused`), from the same listing."""
        try:
            tasks = await self.task_manager.store.list(
                user_id=run.context.user_id, session_id=getattr(run.context, "session_id", None)
            )
        except Exception as exc:  # noqa: BLE001 - a view must never break the scheduler
            logger.debug("runtime id lookup failed: {}", exc)
            return {}
        prefix = run.context.task_key_prefix
        mine = [t for t in tasks if t.idempotency_key and t.idempotency_key.startswith(prefix)]
        run.paused = {
            t.idempotency_key[len(prefix) :]
            for t in mine
            if getattr(getattr(t, "status", None), "value", getattr(t, "status", None)) == "paused"
        }
        return {t.idempotency_key[len(prefix) :]: t.id for t in mine}

    def _persist(self, snap: DagSnapshot) -> None:
        if self._store is None:
            return
        try:
            self._store.append_dag(snap.model_dump(mode="json"))
            # A list cached a moment ago does not have this run: without this, a run that has just aged out of the
            # in-memory history would be missing from the DAG list for up to 10 s.
            self._stored_cache = {}
        except Exception as exc:  # noqa: BLE001 - history must never break a run
            logger.warning("could not persist DAG run {}: {}", snap.request_id, exc)

    def _stored(self, *, days: float | None, limit: int) -> list[DagSnapshot]:
        """Finished runs from the persistent history. Cached for a few seconds: the admin DAG list polls
        every 2 s and anything that just finished is already in the in-memory history."""
        if self._store is None:
            return []
        key = (days, limit)
        hit = self._stored_cache.get(key)
        if hit is not None and time.monotonic() - hit[0] < _STORED_CACHE_SECONDS:
            return hit[1]
        out = self._read_stored(days=days, limit=limit)
        self._stored_cache = {key: (time.monotonic(), out)}
        return out

    def _read_stored(self, *, days: float | None, limit: int) -> list[DagSnapshot]:
        out: list[DagSnapshot] = []
        try:
            latest: dict[str, DagSnapshot] = {}
            for rec in self._store.read_dags(days=days, limit=limit):
                try:
                    snap = DagSnapshot.model_validate(rec)
                except ValidationError as exc:
                    logger.debug("skipping a DAG history record that does not validate: {}", exc)
                    continue  # a record from an older schema is skipped, not fatal
                old = latest.get(snap.request_id)  # an interrupted run is written twice: keep the later record
                if old is None or (snap.finished_at or snap.started_at) >= (old.finished_at or old.started_at):
                    latest[snap.request_id] = snap
            out = list(latest.values())
        except Exception as exc:  # noqa: BLE001 - history must never break the scheduler
            logger.warning("could not read DAG history: {}", exc)
        return out

    # ---------------------------------------------------- runs interrupted by a restart
    _TASK_NODE: ClassVar[dict[str, NodeStatus]] = {
        "completed": NodeStatus.COMPLETED,
        "failed": NodeStatus.FAILED,
        "cancelled": NodeStatus.CANCELLED,
    }

    async def _overlay_interrupted(self, snap: DagSnapshot) -> DagSnapshot:
        """A run the server stopped under is archived as interrupted. Its tasks are re-queued on the next start, so the real
        state is in the task store: show each recovered task as it is now (running, paused, finished). Nodes that never
        started can no longer start (the graph is gone) and are shown as skipped. Once nothing is left in flight the result
        is final: it is cached and written to the history."""
        if not snap.interrupted:
            return snap
        done = self._recovered_final.get(snap.request_id)
        if done is not None:
            return done
        try:
            tasks = await self.task_manager.store.list(user_id=snap.user_id, session_id=snap.session_id)
        except Exception as exc:  # noqa: BLE001 - a view must never break the scheduler
            logger.debug("recovered-run lookup failed: {}", exc)
            return snap
        prefix = f"{snap.request_id}:"
        by_spec = {
            t.idempotency_key[len(prefix) :]: t
            for t in tasks
            if t.idempotency_key and t.idempotency_key.startswith(prefix)
        }
        if any(
            getattr(getattr(t, "status", None), "value", getattr(t, "status", None)) is None for t in by_spec.values()
        ):
            return snap  # a task without a known state: show the archived run as it was
        out, inflight = snap.model_copy(deep=True), False
        for n in out.nodes:
            t = by_spec.get(n.spec_id)
            if t is None:
                if n.status in (NodeStatus.PENDING, NodeStatus.RUNNING):
                    n.status, n.error = (
                        NodeStatus.SKIPPED,
                        "The server restarted before this task started; the run cannot continue.",
                    )
                continue
            word = getattr(getattr(t, "status", None), "value", getattr(t, "status", None))
            n.runtime_task_id, n.recovered = t.id, bool(getattr(t, "recovery_count", 0))
            if word in self._TASK_NODE:
                n.status = self._TASK_NODE[word]
                n.error = getattr(t, "last_error", None) or getattr(t, "error", None) if word != "completed" else None
            else:
                n.status, n.paused, inflight = NodeStatus.RUNNING, word == "paused", True
            if n.status != NodeStatus.RUNNING and n.finished_at is None:
                n.finished_at = getattr(t, "completed_at", None) or out.finished_at
        out.counts = DagCounts(**{k: sum(1 for n in out.nodes if n.status.value == k) for k in DagCounts.model_fields})
        out.recovered = any(n.recovered for n in out.nodes)
        if inflight:
            out.status, out.finished_at = DagRunStatus.RUNNING, None
            return out
        bad = {NodeStatus.FAILED, NodeStatus.SKIPPED, NodeStatus.CANCELLED}
        out.status = DagRunStatus.FAILED if any(n.status in bad for n in out.nodes) else DagRunStatus.COMPLETED
        out.interrupted = False
        out.finished_at = max(
            [n.finished_at for n in out.nodes if n.finished_at] or [snap.finished_at or snap.started_at]
        )
        out.duration_ms = round((out.finished_at - out.started_at).total_seconds() * 1000, 1)
        self._recovered_final[snap.request_id] = out
        self._persist(out)
        return out

    async def _kill_recovered(self, request_id: str, spec_id: str | None = None) -> KillRunResult | None:
        """Cancel the re-queued tasks of an interrupted run (one node, or all). None if this is not a recovered run."""
        snap = await self.snapshot(request_id)
        if snap is None or not snap.recovered or snap.status != DagRunStatus.RUNNING:
            return None
        out = KillRunResult(request_id=request_id)
        for n in snap.nodes:
            if n.status != NodeStatus.RUNNING or not n.runtime_task_id or spec_id not in (None, n.spec_id):
                continue
            try:
                await self.task_manager.cancel(n.runtime_task_id, reason="Killed from the DAG view (recovered run)")
                out.cancelled_running += 1
            except Exception as exc:  # noqa: BLE001 - counted as not cancellable and logged
                logger.debug("cancel of recovered task {} failed: {}", n.runtime_task_id, exc)
                out.not_cancellable += 1
        self._recovered_final.pop(request_id, None)
        return out

    async def snapshot(self, request_id: str) -> DagSnapshot | None:
        """A live run, else a finished one (in memory, else from the persistent history), else None."""
        run = self._runs.get(request_id)
        if run is not None:
            return run.to_snapshot(await self._runtime_ids(run))
        mem = next((s for s in reversed(self._history) if s.request_id == request_id), None)
        if mem is not None or self._store is None:
            return await self._overlay_interrupted(mem) if mem is not None else None
        try:
            rec = self._store.get_dag(request_id)
            return await self._overlay_interrupted(DagSnapshot.model_validate(rec)) if rec else None
        except Exception as exc:  # noqa: BLE001 - a view must never break the scheduler
            logger.debug("could not read DAG run {}: {}", request_id, exc)
            return None

    async def list_runs(
        self, *, active_only: bool = False, days: float | None = None, limit: int = 500
    ) -> list[DagSnapshot]:
        """Live runs first (oldest first), then finished runs newest first: the in-memory history, then
        older ones from the persistent history (within `days`, at most the store's retention)."""
        # Iterate a COPY: we await inside the loop, and a run that finishes meanwhile removes
        # itself from _runs ("dictionary changed size during iteration").
        live = [r.to_snapshot(await self._runtime_ids(r)) for r in list(self._runs.values())]
        live.sort(key=lambda s: s.started_at)
        finished = list(reversed(self._history))
        if self._store is not None:
            have = {s.request_id for s in finished} | {s.request_id for s in live}
            finished += [s for s in self._stored(days=days, limit=limit) if s.request_id not in have]
        # Runs the server stopped under: show their re-queued tasks as they are now; one still in flight is listed as live.
        finished = [await self._overlay_interrupted(s) if s.interrupted else s for s in finished]
        recovered = sorted((s for s in finished if s.status == DagRunStatus.RUNNING), key=lambda s: s.started_at)
        live += [s for s in recovered if s.request_id not in {x.request_id for x in live}]
        if active_only:
            return live
        finished = [s for s in finished if s.status != DagRunStatus.RUNNING]
        finished.sort(key=lambda s: s.finished_at or s.started_at, reverse=True)
        return live + finished[: max(0, limit)]

    def _user_slot(self, user_id: str | None) -> _UserSlot | contextlib.AbstractAsyncContextManager[Any]:
        """The per-user step slot (a no-op when no cap is set or the run has no user: system work is never limited)."""
        if not self.max_steps_per_user or not user_id:
            return contextlib.nullcontext()
        slot = self._user_slots.get(user_id)
        if slot is None:
            slot = self._user_slots[user_id] = _UserSlot(
                self.max_steps_per_user, lambda: self._user_slots.pop(user_id, None)
            )
        return slot

    def active_run_count(self) -> int:
        return len(self._runs)

    async def kill_run(self, request_id: str) -> KillRunResult | None:
        """Kill every unfinished node of a run. Pending nodes first, so killing a running
        node can't let a dependent slip in; None if the run is not live."""
        run = self._runs.get(request_id)
        if run is None:
            return await self._kill_recovered(request_id)
        run.killed = True
        out = KillRunResult(request_id=request_id)
        for status in (NodeStatus.PENDING, NodeStatus.RUNNING):
            for tid in [t for t, n in run.nodes.items() if n.status == status]:
                outcome = await self.cancel(request_id, tid)
                if outcome == CancelOutcome.CANCELLED_PENDING:
                    out.cancelled_pending += 1
                elif outcome == CancelOutcome.CANCELLED_RUNNING:
                    out.cancelled_running += 1
                elif outcome == CancelOutcome.NOT_CANCELLABLE:
                    out.not_cancellable += 1
                else:
                    out.already_finished += 1
        return out

    def live_requests(self, user_id: str, session_id: str) -> list[str]:
        """Request ids of the runs this chat has going."""
        return [
            rid
            for rid, run in self._runs.items()
            if run.context.user_id == user_id and getattr(run.context, "session_id", None) == session_id
        ]

    def forget_runs(self, request_ids: set[str]) -> int:
        """Drop finished runs from the in-memory history (their chat was deleted)."""
        kept = [s for s in self._history if s.request_id not in request_ids]
        removed = len(self._history) - len(kept)
        self._history.clear()
        self._history.extend(kept)
        self._stored_cache.clear()
        for request_id in request_ids:
            self._recovered_final.pop(request_id, None)
        return removed

    def owner_of(self, request_id: str) -> str | None:
        """user_id that started this live DAG (for ownership checks), else None."""
        run = self._runs.get(request_id)
        return run.context.user_id if run else None

    #: stop running model calls (text.summarize, llm_reason ...) as soon as another step has failed
    cancel_llm_on_failure: bool = True

    async def cancel(self, request_id: str, spec_id: str, *, reason: str = "cancelled by user") -> CancelOutcome:
        """Kill ONE task of a running DAG without touching independent tasks.

        running  -> that task's runtime task is cancelled (device told to stop);
                    its dependents are skipped, siblings keep running.
        pending  -> it never starts; its dependents are skipped too.
        """
        run = self._runs.get(request_id)
        if run is None:
            res = await self._kill_recovered(request_id, spec_id)
            if res is None:
                return CancelOutcome.NOT_FOUND
            return CancelOutcome.CANCELLED_RUNNING if res.cancelled_running else CancelOutcome.NOT_CANCELLABLE
        if spec_id not in run.task_map and spec_id not in run.nodes:  # (a fan-out's items are nodes, not plan steps)
            return CancelOutcome.NOT_FOUND
        if spec_id in run.finished or spec_id in run.skipped:
            return CancelOutcome.ALREADY_FINISHED

        routing = self._routing(run.context)
        if spec_id not in run.started:
            run.skipped[spec_id] = reason
            run.mark_done(spec_id, NodeStatus.CANCELLED, error=reason)
            run.results.append(
                SkippedTask(
                    task_id=spec_id, error=reason, capability=getattr(run.task_map.get(spec_id), "capability", None)
                )
            )
            self._emit_model(
                EventType.DAG_TASK_FINISHED,
                DagTaskFinishedEvent(
                    task_id=spec_id,
                    capability=getattr(run.task_map.get(spec_id), "capability", None),
                    status="skipped",
                    error=reason,
                    title=getattr(run.task_map.get(spec_id), "title", None),
                    **routing,
                ),
            )
            return CancelOutcome.CANCELLED_PENDING

        # Running: find its runtime task by spec id within this request's session.
        candidates = await self.task_manager.store.list(user_id=run.context.user_id, session_id=run.context.session_id)
        # Match this run's task exactly (request_id:spec_id), not just the spec id: two live
        # runs may reuse spec ids ("a", "b") in one session and must not kill each other.
        key = run.context.task_key(spec_id)
        live = [t for t in candidates if t.idempotency_key == key and not t.terminal]
        fut = run.futures.get(spec_id)
        if not live and (fut is None or fut.done()):
            return CancelOutcome.NOT_FOUND
        for task in live:
            try:
                await self.task_manager.cancel(task.id, reason=reason[:1].upper() + reason[1:])
            except TaskControlError as exc:
                if exc.code == "control_not_supported":
                    # Same rule as everywhere else: this action can't be cancelled once started.
                    # Leave the node (and its future) alone; it will run to completion.
                    return CancelOutcome.NOT_CANCELLABLE
                raise
        # Belt and braces: the runtime task may not be registered with the TaskManager yet (the node is
        # "running" as soon as it is launched), in which case cancel() above could not stop its wrapper.
        # Cancelling this node's own future unwinds whatever is awaiting inside it.
        if fut is not None and not fut.done():
            run.user_cancelled.add(spec_id)
            fut.cancel()
        return CancelOutcome.CANCELLED_RUNNING

    @staticmethod
    def _routing(context: ExecutionContext) -> dict[str, Any]:
        """Kwargs for the DagEvent base model (splatted into its constructor)."""
        return {
            "request_id": context.request_id,
            "user_id": context.user_id,
            "session_id": getattr(context, "session_id", None),
        }

    def _emit_model(self, event_type: EventType, payload: DagEvent) -> None:
        # The bus carries plain JSON; serialize only here, at the boundary.
        self._emit(event_type, payload.model_dump(mode="json"))

    @staticmethod
    def _dict(task: Any) -> dict[str, Any]:
        if isinstance(task, dict):
            return task
        if hasattr(task, "to_dict"):
            return dict(task.to_dict())
        return dict(task.__dict__)

    @classmethod
    def _id(cls, task: Any) -> str:
        data = cls._dict(task)
        task_id = data.get("id")
        if task_id is None:
            raise ValueError(f"Task has no 'id' field: {data}")
        return str(task_id)

    def _register_run(self, run: _DagRun) -> None:
        """Make ``run`` the live run of its request id; a live one already there stays reachable behind it."""
        rid = run.context.request_id
        previous = self._runs.get(rid)
        run.shadowed = previous if previous is not None and not previous.done else None
        self._runs[rid] = run

    def _unregister_run(self, run: _DagRun) -> None:
        """Remove ``run`` from the registry without touching another live run of the same request id.

        ``_runs`` used to be a plain assignment and ``pop``: with two overlapping execute() calls the first to
        finish removed the other's entry, and cancelling the still-running one answered NOT_FOUND."""
        run.done = True
        rid = run.context.request_id
        current = self._runs.get(rid)
        if current is run:
            behind = run.shadowed
            while behind is not None and behind.done:
                behind = behind.shadowed
            if behind is not None:
                self._runs[rid] = behind
            else:
                self._runs.pop(rid, None)
            return
        node = current  # a newer run owns the slot: unlink this one behind it
        while node is not None and node.shadowed is not run:
            node = node.shadowed
        if node is not None:
            node.shadowed = run.shadowed

    @staticmethod
    def _detect_cycle(task_map: dict[str, Any]) -> list[str]:
        WHITE, GRAY, BLACK = 0, 1, 2
        colour: dict[str, int] = {tid: WHITE for tid in task_map}
        stack: list[str] = []

        def _deps(tid: str) -> list[str]:
            data = DAGScheduler._dict(task_map[tid])
            return [str(d) for d in (*(data.get("depends_on") or []), *(data.get("after") or []))]

        def dfs(tid: str) -> list[str]:
            colour[tid] = GRAY
            stack.append(tid)
            for dep in _deps(tid):
                if dep not in task_map:
                    continue
                if colour[dep] == GRAY:
                    idx = stack.index(dep)
                    return [*stack[idx:], dep]
                if colour[dep] == WHITE:
                    res = dfs(dep)
                    if res:
                        return res
            stack.pop()
            colour[tid] = BLACK
            return []

        for tid in task_map:
            if colour[tid] == WHITE:
                res = dfs(tid)
                if res:
                    return res
        return []


def _item_value(listed: list[Any], index: int, pointer: str) -> Any:
    """The value ``pointer`` names inside item ``index`` (None when it has none: the child's reference then fails)."""
    try:
        return resolve_in_output(listed, item_pointer("", index, pointer))
    except RefError:
        return None


def _note_selection(spec: TaskSpec, handles: dict[str, FileHandle], selections: dict[str, str]) -> None:
    """Remember that a completed data.select read a listing (its `items` is a `$ref` to a listing with a handle)."""
    if spec.capability not in SELECTORS:
        return
    ref = next((r for p, r in _refs_items(spec) if p == "items"), None)
    if ref is not None and ref.task in handles and handles[ref.task].capability in LIST_PRODUCERS:
        selections[spec.id] = ref.task


def _refs_items(spec: TaskSpec) -> Iterable[tuple[str, Any]]:
    try:
        return find_refs(spec.parameters).items()
    except RefError:
        return ()


def _refs_of(spec: TaskSpec) -> Iterable[Any]:
    """The references a spec holds (none when they are malformed: that is reported when the task runs)."""
    try:
        return find_refs(spec.parameters).values()
    except RefError:
        return ()


def _read_by(spec: TaskSpec) -> set[str]:
    """The steps whose results a step is given: by reference, or by the script it belongs to."""
    return {ref.task for ref in _refs_of(spec)} | set(spec.script.reads if spec.script is not None else ())


def _waits_for(spec: TaskSpec) -> list[str]:
    """Every step that has to be over before this one starts."""
    return list(dict.fromkeys([*spec.depends_on, *spec.after]))


def _script_problem(tid: str, problem: ScriptStepError) -> TaskResult:
    """The result of a step whose script has no value for it. Trying again would change nothing."""
    return TaskResult(
        task_id=tid, success=False, error=str(problem), retryable=False, failure_class=problem.failure.value
    )


def _all_before(tid: str, tasks: Mapping[str, TaskSpec]) -> set[str]:
    """Every step that has to be over before this one starts, directly or through others."""
    found: set[str] = set()
    todo = [tid]
    while todo:
        new = {name for name in _waits_for(tasks[todo.pop()]) if name in tasks} - found
        found |= new
        todo += new
    return found


def _with_source(spec: TaskSpec, step: str) -> TaskSpec:
    """The same step of a script, which can also depend on ``step``: for the order, and for what is untrusted."""
    if spec.script is None:  # pragma: no cover - only a step of a script is asked for its values
        raise ValueError(f"step {spec.id!r} belongs to no script")
    call = spec.script
    wider = call.model_copy(update={"reads": (*call.reads, step), "decided_by": (*call.decided_by, step)})
    return dataclasses.replace(spec, after=[*spec.after, step], script=wider)


def _is_handled(spec: TaskSpec | None) -> bool:
    """Whether its script says what to do when this step fails (``try``), so that its failure is not the plan's."""
    return spec is not None and spec.script is not None and spec.script.in_try


def _has_lost(spec: TaskSpec, step: str, before: StepOutcome | None) -> bool:
    """Whether ``step`` is a loop that ``spec`` needs to have worked, and it did not work in every round. In the same loop
    that is looked at round by round (``ScriptRunner``)."""
    return before is not None and before.has_gaps and spec.script is not None and step not in spec.script.beside


def _is_open(spec: TaskSpec) -> bool:
    """Whether its script still has to say something about a step."""
    return spec.script is not None and spec.script.is_open


def _only_in_order(spec: TaskSpec, steps: Iterable[str]) -> bool:
    """Whether ``spec`` changes something, may be asked about with others, and needs nothing that ``steps`` give or
    decide: it only has to act after them."""
    call, capability = spec.script, spec.capability or ""
    if call is None or asks_alone(capability) or effect_of(capability, spec.parameters) is CapabilityEffect.READS:
        return False
    return not {*call.reads, *call.decided_by, *call.beside}.intersection(steps)


def _runs_in_rounds(spec: TaskSpec) -> bool:
    return spec.script is not None and spec.script.form is ScriptCallForm.EACH


@dataclass(slots=True)
class _Child:
    """One item of a fan-out, or one round of a step in a loop."""

    spec: TaskSpec
    entry: ForeachItemResult  # without its output; not ``ok`` when it cannot start at all
    prepared: Ready | None = None
    device_id: str | None = None
    reused: bool = False  # the script before had its result already


def _gap(child: _Child, error: str, failure_class: str | None) -> ForeachItemResult:
    """Its entry in the result when it gave nothing."""
    gap = failure_entry(child.entry.index, child.entry.item, error, failure_class)
    return gap.model_copy(update={"round": child.entry.round})


def _round_view(capability: str | None, start: Ready | Blocked | ScriptStepError) -> dict[str, Any]:
    """For the trace: what one call of a script got, or why it cannot be made."""
    if isinstance(start, Blocked):
        return {"needs": start.step}
    if isinstance(start, ScriptStepError):
        return {"problem": str(start)}
    values = passed_values_view(capability, start.parameters)
    return {"inputs": start.records, **({"values": values} if values is not None else {})}


def _round_child(parent: TaskSpec, index: int, one: Round, count: int) -> _Child:
    """Round ``index`` of a step in a loop as an ordinary step."""
    start = one.start
    marks = {**(parent.metadata or {}), SCRIPT_ROUND_KEY: {"parent": parent.id, "index": index, "of": count}}
    spec = dataclasses.replace(parent, id=child_id(parent.id, index), metadata=marks)
    item = {name: preview(value) for name, value in start.parameters.items()} if isinstance(start, Ready) else {}
    child = _Child(spec, ForeachItemResult(index=index, round=one.key, ok=True, item=item))
    if isinstance(start, Ready):
        child.prepared = start
    elif isinstance(start, Blocked):
        child.entry = _gap(child, f"dependency failed: {[start.step]}", FailureClass.MISSING_DEPENDENCY.value)
    else:
        child.entry = _gap(child, str(start), start.failure.value)
    return child


def _with_values(spec: TaskSpec, prepared: Ready, *, taint: bool) -> TaskSpec:
    """The step with what its script worked out in place of the placeholders."""
    open_names = spec.script.computed if spec.script is not None else {}
    known = {name: value for name, value in spec.parameters.items() if name not in open_names}
    marks = {name: value for name, value in prepared.metadata.items() if taint or name != TAINTED_INPUTS_KEY}
    if prepared.asks_again:
        marks[TAINTED_INPUTS_KEY] = sorted({*marks.get(TAINTED_INPUTS_KEY, ()), *prepared.asks_again})
    return dataclasses.replace(
        spec, parameters={**known, **prepared.parameters}, metadata={**(spec.metadata or {}), **marks}
    )
