"""Device and plugin state of one user, for the admin AI's `devices` tool (read-only)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from pai.admin_ai.tools import cut

# The only plugin settings shown: where it may read/write. Nothing else in a plugin's config is exposed to the model.
SAFE_CONFIG_KEYS = ("allowedPaths", "deniedPaths", "readOnly")


def make_device_state(
    *, device_manager: Any, session_factory: Callable[[], Any]
) -> Callable[[str], Awaitable[list[dict[str, Any]]]]:
    async def device_state(user_id: str) -> list[dict[str, Any]]:
        from pai.storage.repositories.device_plugin import DevicePluginRepository

        out: list[dict[str, Any]] = []
        for d in await device_manager.list_devices(user_id):
            session = session_factory()
            try:
                rows = await DevicePluginRepository(session).list_for_device(d.id)
            finally:
                await session.close()
            out.append(
                {
                    "id": d.id,
                    "name": cut(d.name, 80),
                    "type": getattr(d.device_type, "value", str(d.device_type)),
                    "status": getattr(getattr(d, "status", None), "value", str(getattr(d, "status", ""))),
                    "connected": bool(await device_manager.is_connected(d.id)),
                    "plugins": [
                        {
                            "plugin_id": r.plugin_id,
                            "version": r.version,
                            "installed": bool(r.is_installed),
                            "enabled": bool(r.enabled_on_device),
                            "last_error": cut(r.last_error, 200),
                            "settings": {k: (r.config or {}).get(k) for k in SAFE_CONFIG_KEYS if k in (r.config or {})},
                        }
                        for r in rows
                    ],
                }
            )
        return out

    return device_state
