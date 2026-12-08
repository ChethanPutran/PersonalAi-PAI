"""What the system looked like when a request was planned, for the trace (read later by pai.causal).

A failure often has its cause in state that has changed since: a device that was online, a remote-use switch that was
turned off, a prompt version that was bumped. This records that state ONCE per request, at planning time.

Trace-only and never raises: a snapshot that cannot be taken is left out, it must not fail the request. Values that
a device record does not carry are reported as None (unknown), never guessed.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from loguru import logger

from pai.version import RUNTIME_VERSION

PROMPT_IDS = ("planning.goal_decomposition", "chat.reply")
MAX_DEVICES = 20


def _plain(value: Any) -> Any:
    return getattr(value, "value", value)


async def capture_state_snapshot(
    *,
    device_manager: Any,
    user_id: str,
    source_device_id: Optional[str] = None,
    prompt_registry: Any = None,
    prompt_ids: Iterable[str] = PROMPT_IDS,
) -> Dict[str, Any]:
    snapshot: Dict[str, Any] = {"runtime_version": RUNTIME_VERSION, "source_device_id": source_device_id}

    try:
        devices = await device_manager.list_devices(user_id) if device_manager is not None else []
        rows: List[Dict[str, Any]] = []
        for d in list(devices)[:MAX_DEVICES]:
            rows.append({
                "id": getattr(d, "id", None),
                "name": getattr(d, "name", None),
                "status": _plain(getattr(d, "status", None)),
                "platform": _plain(getattr(d, "platform", None)),
                "app_version": getattr(d, "app_version", None),
                "allow_remote_install": getattr(d, "allow_remote_install", None),
                "allow_remote_invoke": getattr(d, "allow_remote_invoke", None),
            })
        snapshot["devices"] = rows
    except Exception as exc:                                   # a snapshot must never break a request
        logger.debug("state snapshot: devices unavailable: {}", exc)
        snapshot["devices_error"] = f"{type(exc).__name__}: {exc}"

    prompts: Dict[str, Optional[str]] = {}
    if prompt_registry is not None:
        for pid in prompt_ids:
            try:
                prompts[pid] = prompt_registry.current_version(pid)
            except Exception:
                prompts[pid] = None
    snapshot["prompts"] = prompts
    return snapshot
