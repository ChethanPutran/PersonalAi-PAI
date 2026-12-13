"""What the system looked like when a request was planned, for the trace (read later by pai.causal).

A failure often has its cause in state that has changed since: a device that was online, a remote-use switch that was
turned off, a prompt version that was bumped. This records that state ONCE per request, at planning time.

Trace-only and never raises: a snapshot that cannot be taken is left out, it must not fail the request. Values that
a device record does not carry are reported as None (unknown), never guessed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

from loguru import logger

from pai.version import RUNTIME_VERSION

PROMPT_IDS = ("planning.goal_decomposition", "chat.reply")
MAX_DEVICES = 20
MAX_PLUGINS_PER_DEVICE = 40


def _plain(value: Any) -> Any:
    return getattr(value, "value", value)


async def _plugins_of(plugin_manager: Any, device_id: str) -> dict[str, Any] | None:
    """The installed plugins of one device: version, enabled, and what the user allowed (None = could not be read)."""
    try:
        records = await plugin_manager.list_device_plugins(device_id)
    except Exception as exc:  # noqa: BLE001 - None means "could not be read"
        logger.debug("state snapshot: plugins of {} unavailable: {}", device_id, exc)
        return None
    out: dict[str, Any] = {}
    for rec in records:
        if not rec.get("is_installed") or len(out) >= MAX_PLUGINS_PER_DEVICE:
            continue
        out[str(rec.get("plugin_id"))] = {
            "version": rec.get("version"),
            "enabled": bool(rec.get("enabled_on_device")),
            "permissions": {str(k): str(_plain(v)) for k, v in (rec.get("permissions") or {}).items()},
        }
    return out


async def capture_state_snapshot(
    *,
    device_manager: Any,
    user_id: str,
    source_device_id: str | None = None,
    prompt_registry: Any = None,
    prompt_ids: Iterable[str] = PROMPT_IDS,
    plugin_manager: Any = None,
    include_plugins: bool = True,
) -> dict[str, Any]:
    snapshot: dict[str, Any] = {"runtime_version": RUNTIME_VERSION, "source_device_id": source_device_id}

    try:
        devices = await device_manager.list_devices(user_id) if device_manager is not None else []
        rows: list[dict[str, Any]] = []
        for d in list(devices)[:MAX_DEVICES]:
            rows.append(
                {
                    "id": getattr(d, "id", None),
                    "name": getattr(d, "name", None),
                    "status": _plain(getattr(d, "status", None)),
                    "platform": _plain(getattr(d, "platform", None)),
                    "app_version": getattr(d, "app_version", None),
                    "allow_remote_install": getattr(d, "allow_remote_install", None),
                    "allow_remote_invoke": getattr(d, "allow_remote_invoke", None),
                }
            )
        if plugin_manager is not None and include_plugins:
            # One small query per device, all at once. Skipped for a plain chat turn (no capability will run).
            results = await asyncio.gather(*(_plugins_of(plugin_manager, r["id"]) for r in rows if r["id"]))
            for row, plugins in zip([r for r in rows if r["id"]], results, strict=False):
                if plugins is not None:
                    row["plugins"] = plugins
        snapshot["devices"] = rows
    except Exception as exc:  # noqa: BLE001 - a snapshot must never break a request
        logger.debug("state snapshot: devices unavailable: {}", exc)
        snapshot["devices_error"] = f"{type(exc).__name__}: {exc}"

    prompts: dict[str, str | None] = {}
    if prompt_registry is not None:
        for pid in prompt_ids:
            try:
                prompts[pid] = prompt_registry.current_version(pid)
            except Exception as exc:  # noqa: BLE001 - an unreadable version is reported as None
                logger.debug("state snapshot: prompt {} version unavailable: {}", pid, exc)
                prompts[pid] = None
    snapshot["prompts"] = prompts
    return snapshot
