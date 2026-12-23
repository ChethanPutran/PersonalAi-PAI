"""What a finished request leaves in memory, and clearing what is no longer true (moved here by PAI-ORCH-037 step 5)."""

from __future__ import annotations

from typing import Any

from loguru import logger

from pai.memory.manager import MemoryManager
from pai.orchestration.capability_router import CapabilityRouter
from pai_trace.tracer import get_tracer


async def store_interaction(
    memory_manager: MemoryManager | None,
    *,
    goal: str,
    result: dict[str, Any],
    user_id: str,
    session_id: str | None = None,
    request_id: str | None = None,
    success: bool = True,
    capabilities: set[str] | None = None,
    pitfalls: list[str] | None = None,
) -> None:
    """Keep the finished request in memory. A failure to store is logged, never raised."""
    if memory_manager is None:
        raise RuntimeError("Memory manager is not configured")

    tracer = get_tracer()
    async with tracer.span(
        "orchestrator.store_interaction",
        side_effect=True,
        user_id=user_id,
        success=success,
    ):
        try:
            await memory_manager.store_interaction(
                goal,
                result,
                user_id=user_id,
                session_id=session_id,
                request_id=request_id,
                success=success,
                capabilities=capabilities,
                pitfalls=pitfalls,
            )
        except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
            logger.warning("Failed to store interaction: {}", exc)


async def sweep_stale_capability_memories(
    memory_manager: MemoryManager | None,
    capability_router: CapabilityRouter | None,
    user_id: str | None = None,
) -> int:
    """
    Remove memories that made negative claims about capabilities
    that are now available.

    Called after `CapabilityRouter.invalidate()` — i.e. any time
    a plugin is enabled/disabled, installed, or a device comes
    online. The read-time filter in the reply already handles
    correctness; this is housekeeping so the vector store doesn't
    accumulate dead entries over time.

    Returns the total number of stale documents deleted.
    """
    if memory_manager is None or capability_router is None:
        return 0

    sweep = getattr(
        memory_manager,
        "sweep_stale_capability_memories",
        None,
    )
    if sweep is None:
        return 0

    # A global invalidation names no user (every plugin install does one): sweeping every user each time would be wasteful,
    # and the read-time filter covers those cases.
    if not user_id:
        logger.debug("sweep_stale: no user_id — skipping")
        return 0

    try:
        capabilities = set(await capability_router.list_capabilities(user_id))
    except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
        logger.warning(
            "sweep_stale: could not list capabilities for {}: {}",
            user_id,
            exc,
        )
        return 0

    if not capabilities:
        return 0

    total = 0
    for cap_id in capabilities:
        try:
            removed = await sweep(cap_id, user_id=user_id)
            total += removed or 0
        except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
            logger.debug(
                "sweep_stale for {} failed: {}",
                cap_id,
                exc,
            )

    if total:
        logger.info(
            "sweep_stale: removed {} stale memory doc(s) for user={} (now-available capabilities={})",
            total,
            user_id,
            sorted(capabilities),
        )
    return total
