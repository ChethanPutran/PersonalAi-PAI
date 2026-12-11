"""Device selection — picks the best target for a capability."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from loguru import logger

from pai.core.lifecycle import Lifecycle
from pai.observability.tracer import get_tracer
from pai.orchestration.capability_router import (
    CapabilityRouter,
    CapabilityTarget,
)
from pai.orchestration.resource_scoring import ShadowLog, score_candidates


class DeviceSelector(Lifecycle):

    def __init__(
        self,
        device_manager,
        executor_manager,
        capability_router: CapabilityRouter,
        resource_routing: str = "off",
    ):
        self.device_manager = device_manager
        self.executor_manager = executor_manager
        self.capability_router = capability_router
        # Shadow-mode resource scorer (PAI-ORCH-016): records what the reported resources would pick; never changes
        # the choice. ``resources`` (a DeviceResourceService) is attached by app_context once it exists.
        self.resource_routing = resource_routing
        self.resources: Any = None
        self.shadow = ShadowLog()

    async def get_status(self, *, user_id: Optional[str] = None) -> Dict[str, Any]:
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
        preferred_device: Optional[str] = None,
        targets: List[CapabilityTarget] = [],
        requester_device: Optional[str] = None,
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
                raise RuntimeError(
                    f"No device targets available for capability "
                    f"'{capability}' (user={user_id})"
                )

            # Candidates already ranked by the router; pick the best
            chosen = targets[0]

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
            self._shadow(span, task_spec, capability, targets, chosen, preferred_device, requester_device)

            logger.debug(
                "DeviceSelector: {} → device={} executor={} (plugin={}, "
                "score={:.1f}, preferred={})",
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
            return int(executor.in_flight_count(device_id)) if executor is not None else 0
        except Exception:
            return 0

    def _shadow(self, span: Any, task_spec: Any, capability: str, targets: List[CapabilityTarget],
                chosen: CapabilityTarget, preferred_device: Optional[str], requester_device: Optional[str]) -> None:
        """Score the candidates and record the scorer's pick beside the router's. Pure bookkeeping: any failure is
        swallowed, and the caller's choice is already made and is never touched."""
        if self.resource_routing != "shadow":
            return
        try:
            self.shadow.count("total")
            device_ids = [t.device_id for t in targets if getattr(t, "requires_device", True)]
            if len(set(device_ids)) < 2:
                self.shadow.count("single_target")
                span.set_attribute("shadow", {"skipped": "single_target"})
                return
            if preferred_device:
                self.shadow.count("pinned")                    # a pinned device is not a free choice
                span.set_attribute("shadow", {"skipped": "pinned"})
                return
            svc = self.resources
            samples = {d: (svc.latest(d) if svc is not None else None) for d in set(device_ids)}
            scored = score_candidates(device_ids, samples, {d: self._in_flight(d) for d in set(device_ids)},
                                      requester_device)
            rec = self.shadow.record(str(getattr(task_spec, "id", "") or id(task_spec)), capability, scored,
                                     chosen.device_id)
            span.set_attribute("shadow", {k: rec[k] for k in
                                          ("router_pick", "shadow_pick", "agrees", "stressed_choice", "candidates")})
        except Exception as exc:                               # never let bookkeeping touch routing
            logger.debug("DeviceSelector shadow scoring failed: {}", exc)

    def note_outcome(self, task_spec_id: str, result: Any, duration_ms: Optional[float] = None) -> None:
        """Attach how a scored task ended to its shadow record (best effort, silent)."""
        if self.resource_routing != "shadow":
            return
        try:
            if isinstance(result, dict):
                ok = result.get("status") in ("completed", "success") or result.get("success") is True
                err = result.get("error")
            else:
                ok = bool(getattr(result, "success", True))
                err = getattr(result, "error", None)
            self.shadow.note_outcome(str(task_spec_id), ok, None if err is None else str(err), duration_ms)
        except Exception:
            pass
