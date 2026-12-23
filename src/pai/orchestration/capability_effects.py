"""What repeating a capability would do: asked before a plan is resumed or run again without the user watching."""

from __future__ import annotations

from typing import Any

from loguru import logger


def irreversible_capabilities(plugin_manager: Any) -> set[str]:
    """Capability ids any known manifest declares ``sideEffects: irreversible`` (a send, a delete, a purchase)."""
    out: set[str] = set()
    for info in plugin_manager.get_catalog() if plugin_manager is not None else []:
        try:
            manifest = plugin_manager.get_manifest(info.id)
            for cap in getattr(manifest, "capabilities", None) or []:
                if getattr(cap, "sideEffects", None) == "irreversible":
                    out.add(cap.id)
        except Exception as exc:  # noqa: BLE001
            logger.debug("capabilities: manifest of {} unreadable: {}", getattr(info, "id", "?"), exc)
    for service in getattr(plugin_manager, "services", {}).values():
        out |= {cap.id for cap in service.capabilities if cap.sideEffects == "irreversible"}
    return out


def manual_builtins(builtin_registry: Any) -> set[str]:
    """Built-in capabilities that ask the user first (`requires_confirmation`: they reach an outside service, move a
    file, spend money). A built-in declares no `sideEffects`, so these are treated like irreversible ones."""
    try:
        return (
            {c.id for c in builtin_registry.list_all() if c.requires_confirmation}
            if builtin_registry is not None
            else set()
        )
    except Exception:  # noqa: BLE001
        return set()


async def unavailable_capabilities(router: Any, plugin_manager: Any, user_id: str, capabilities: list[str]) -> set[str]:
    """Capabilities of a plan that can no longer be offered to this user: known to nothing (the plugin was removed)
    or a built-in plugin the user switched off. A DEVICE having the plugin enabled is not checked here (devices
    are still reconnecting at startup): such a step fails through the normal path."""
    reg = getattr(router, "builtin_registry", None)
    gone: set[str] = set()
    try:
        builtin = reg.describe_with_schema() if reg is not None else {}
        enabled = await router._user_enabled_plugin_ids(user_id) if router is not None else set()
        services = getattr(router, "services", None)
        in_services = set(await services.entries(user_id)) if services is not None else set()
        in_manifests = in_services | {
            c.id
            for info in plugin_manager.get_catalog()
            for c in (getattr(plugin_manager.get_manifest(info.id), "capabilities", None) or [])
        }
        for cap in capabilities:
            entry = builtin.get(cap)
            if entry is not None:
                if entry.get("requires_user_enable") and not any(
                    t.get("plugin_id") in enabled for t in entry.get("targets", [])
                ):
                    gone.add(cap)
            elif cap not in in_manifests:
                gone.add(cap)
    except Exception as exc:  # noqa: BLE001
        logger.debug("capabilities: availability check failed ({}), treating the plan as manual", exc)
        return set(capabilities)
    return gone


def repeat_needs_user(host: Any) -> set[str]:
    """Capabilities never repeated without the user: irreversible ones, and built-ins that ask first. ``host``: the
    orchestrator (or a stand-in in a test) with its ``plugin_manager`` and built-in registry."""
    registry = getattr(host, "builtin_registry", None) or getattr(
        getattr(host, "capability_router", None), "builtin_registry", None
    )
    return irreversible_capabilities(host.plugin_manager) | manual_builtins(registry)
