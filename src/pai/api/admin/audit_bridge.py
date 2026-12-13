"""Audit events -> the event bus (``audit.<type>``), so the admin Events tab shows them next to task and device events.

Only what an admin wants to see go by: plugin enabled/disabled, device switches, cloud servers, terminals, channels,
remote installs, limits, trust changes, denials, schedule problems. The per-task noise (execution_*, allowed
authorizations, policy matches) is already visible as task.* / dag.* events, so it is left out. Payloads carry ids and
the reason, never content.
"""

from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger

SKIP = frozenset(
    {
        "execution_started",
        "execution_completed",
        "execution_failed",
        "policy_matched",
        "authorization_allowed",
        "authorization",
        "approval_requested",
    }
)
_SCALARS = (str, int, float, bool, type(None))


def audit_payload(event: Any) -> dict[str, Any]:
    meta = {k: v for k, v in dict(getattr(event, "metadata", None) or {}).items() if isinstance(v, _SCALARS)}
    return {
        k: v
        for k, v in {
            "user_id": event.user_id,
            "plugin_id": event.plugin_id,
            "capability": event.capability,
            "device_id": event.device_id,
            "task_id": event.task_id,
            "allowed": event.effect,
            "reason": event.reason,
            "metadata": meta or None,
        }.items()
        if v is not None
    }


def attach_audit_bridge(audit_logger: Any, bus: Any) -> None:
    """Publish interesting audit events on ``bus``. Best effort: never raises into the audited code."""

    def on_event(event: Any) -> None:
        kind = getattr(event.event_type, "value", str(event.event_type))
        if kind in SKIP:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # recorded outside the server's loop: nothing to publish to
        task = loop.create_task(_publish(bus, f"audit.{kind}", audit_payload(event)))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())

    audit_logger.add_listener(on_event)


async def _publish(bus: Any, name: str, data: dict[str, Any]) -> None:
    try:
        await bus.publish(name, data, distributed=False)
    except Exception as exc:  # noqa: BLE001 - audit publish is best-effort
        logger.debug("audit event {} not published: {}", name, exc)
