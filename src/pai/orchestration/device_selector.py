"""Device selection — picks the best target for a capability."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from loguru import logger

from pai.core.lifecycle import Lifecycle
from pai.observability.tracer import get_tracer
from pai.orchestration.capability_router import (
    CapabilityRouter,
    CapabilityTarget,
)
from pai.orchestration.resource_scoring import ACT_MARGIN, ShadowLog, score_candidates

if TYPE_CHECKING:
    from pai.devices.manager import DeviceManager
    from pai.executors.manager import ExecutorManager

_MIN_TARGETS_TO_COMPARE = 2  # scoring only matters when there is a choice between devices


class DeviceSelector(Lifecycle):
    def __init__(
        self,
        device_manager: DeviceManager,
        executor_manager: ExecutorManager,
        capability_router: CapabilityRouter,
        resource_routing: str = "off",
    ) -> None:
        self.device_manager = device_manager
        self.executor_manager = executor_manager
        self.capability_router = capability_router
        # Shadow-mode resource scorer (PAI-ORCH-016): records what the reported resources would pick; never changes
        # the choice. ``resources`` (a DeviceResourceService) is attached by app_context once it exists.
        self.resource_routing = resource_routing
        self.resources: Any = None
        self.shadow = ShadowLog()

    async def get_status(self, *, user_id: str | None = None) -> dict[str, Any]:
        return {
            "capability_router": await self.capability_router.get_status(user_id=user_id),
        }

    def is_initialized(self) -> bool:
        return self.capability_router.is_initialized()

    async def initialize(self) -> None:
        await self.capability_router.initialize()
        logger.info("DeviceSelector: initialized")

    async def shutdown(self) -> None:
        await self.capability_router.shutdown()
        logger.info("DeviceSelector: shutdown complete")

    async def select(
        self,
        *,
        user_id: str,
        capability: str,
        task_spec: Any,
        preferred_device: str | None = None,
        targets: Sequence[CapabilityTarget] | None = None,
        requester_device: str | None = None,
        needs_gpu: bool = False,
        min_memory_mb: int | None = None,
    ) -> CapabilityTarget:
        """Choose a target for capability.

        If [targets] is provided, uses them directly (avoids a redundant
        router call when the caller already resolved). Otherwise, queries
        the router.
        """
        tracer = get_tracer()

        async with tracer.span(
            "selector.select",
            user_id=user_id,
            capability=capability,
            preferred_device_id=preferred_device,
            pre_resolved=targets is not None,
        ) as span:
            if targets is None:
                targets = await self.capability_router.resolve(
                    capability=capability,
                    user_id=user_id,
                    preferred_device_id=preferred_device,
                )

            if not targets:
                span.set_error("no_targets")
                raise RuntimeError(f"No device targets available for capability '{capability}' (user={user_id})")

            # Candidates already ranked by the router; pick the best
            chosen = targets[0]
            # Among devices the router could not tell apart, the one the request came from wins, not the alphabetical
            # device id (design PAI-PLG-015, 5.9.2). A pinned device and a better score are never overridden.
            if requester_device and not preferred_device and not chosen.is_preferred:
                mine = next(
                    (
                        t
                        for t in targets
                        if t.device_id == requester_device and t.score == chosen.score and t.requires_device
                    ),
                    None,
                )
                if mine is not None and mine is not chosen:
                    span.set_attribute("tie_break", "requester")
                    chosen = mine

            span.set_attribute(
                "chosen",
                {
                    "device_id": chosen.device_id,
                    "executor_id": chosen.executor_id,
                    "plugin_id": chosen.plugin_id,
                    "device_type": chosen.device_type,
                    "score": chosen.score,
                    "is_preferred": chosen.is_preferred,
                },
            )
            span.set_attribute("candidate_count", len(targets))
            better = self._shadow(
                span,
                task_spec,
                capability,
                targets,
                chosen,
                preferred_device,
                requester_device,
                needs_gpu,
                min_memory_mb,
            )
            if better is not None:  # resource_routing: on, and the figures clearly favour another target
                chosen = better

            logger.debug(
                "DeviceSelector: {} → device={} executor={} (plugin={}, score={:.1f}, preferred={})",
                capability,
                chosen.device_id,
                chosen.executor_id,
                chosen.plugin_id,
                chosen.score,
                chosen.is_preferred,
            )

            return chosen

    # ------------------------------------------------------------------
    # Shadow mode: what would the reported resources pick? (recorded only)
    # ------------------------------------------------------------------

    def _in_flight(self, device_id: str) -> int:
        try:
            executor = self.executor_manager.get("device_executor")
            count = getattr(executor, "in_flight_count", None)  # only the device executor tracks it
            return int(count(device_id)) if count is not None else 0
        except Exception as exc:  # noqa: BLE001 - a missing count must not touch routing
            logger.debug("DeviceSelector: in-flight count for {} unavailable: {}", device_id, exc)
            return 0

    def _shadow(
        self,
        span: Any,
        task_spec: Any,
        capability: str,
        targets: Sequence[CapabilityTarget],
        chosen: CapabilityTarget,
        preferred_device: str | None,
        requester_device: str | None,
        needs_gpu: bool = False,
        min_memory_mb: int | None = None,
    ) -> CapabilityTarget | None:
        """Score the candidates and record the scorer's pick beside the router's. Pure bookkeeping in ``shadow`` mode:
        any failure is swallowed and the caller's choice is never touched.

        In ``on`` mode it may return ANOTHER of the offered targets: only on a free choice (two or more devices, none
        pinned), only when the scorer's best has fresh data and scores at least ``ACT_MARGIN`` better than the router's
        pick. It never returns a target that was not offered and never excludes one."""
        if self.resource_routing not in ("shadow", "on"):
            return None
        try:
            self.shadow.count("total")
            device_ids = [t.device_id for t in targets if getattr(t, "requires_device", True)]
            if len(set(device_ids)) < _MIN_TARGETS_TO_COMPARE:
                self.shadow.count("single_target")
                span.set_attribute("shadow", {"skipped": "single_target"})
                return None
            if preferred_device:
                self.shadow.count("pinned")  # a pinned device is not a free choice
                span.set_attribute("shadow", {"skipped": "pinned"})
                return None
            svc = self.resources
            samples = {d: (svc.latest(d) if svc is not None else None) for d in set(device_ids)}
            scored = score_candidates(
                device_ids,
                samples,
                {d: self._in_flight(d) for d in set(device_ids)},
                requester_device,
                needs_gpu=needs_gpu,
                min_memory_mb=min_memory_mb,
            )
            rec = self.shadow.record(
                str(getattr(task_spec, "id", "") or id(task_spec)), capability, scored, chosen.device_id
            )
            replacement = None
            if self.resource_routing == "on":
                by_id = {x.device_id: x for x in scored}
                best, mine = scored[0], by_id.get(chosen.device_id)
                # both need fresh data: a device that reported nothing is unknown, not worse
                if (
                    mine is not None
                    and best.device_id != chosen.device_id
                    and not best.no_data
                    and not mine.no_data
                    and best.score - mine.score >= ACT_MARGIN
                ):
                    replacement = next((t for t in targets if t.device_id == best.device_id), None)
                    if replacement is not None:
                        rec["acted"] = True
                        self.shadow.count("acted")
            span.set_attribute(
                "shadow",
                {k: rec[k] for k in ("router_pick", "shadow_pick", "agrees", "stressed_choice", "acted", "candidates")},
            )
            return replacement
        except Exception as exc:  # noqa: BLE001 - never let bookkeeping touch routing
            logger.debug("DeviceSelector shadow scoring failed: {}", exc)
            return None

    def note_outcome(self, task_spec_id: str, result: Any, duration_ms: float | None = None) -> None:
        """Attach how a scored task ended to its shadow record (best effort, silent)."""
        if self.resource_routing not in ("shadow", "on"):
            return
        try:
            if isinstance(result, dict):
                ok = result.get("status") in ("completed", "success") or result.get("success") is True
                err = result.get("error")
            else:
                ok = bool(getattr(result, "success", True))
                err = getattr(result, "error", None)
            self.shadow.note_outcome(str(task_spec_id), ok, None if err is None else str(err), duration_ms)
        except Exception as exc:  # noqa: BLE001 - bookkeeping only, best effort
            logger.debug("DeviceSelector: could not record outcome of {}: {}", task_spec_id, exc)
