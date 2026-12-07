"""Runs ``runtime.kind: server`` plugins in the backend process.

A server plugin ships a Python artifact exposing ``create_plugin(config)`` that returns an object
with ``async invoke(capability, parameters)`` and an optional ``async shutdown()`` (the contract in
``plugin_registry/interface``). One instance per plugin id+version is created lazily and reused.
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from loguru import logger


class ServerPluginError(RuntimeError):
    """The plugin could not be found, loaded or run (message is safe to show the user)."""


class ServerPluginHost:
    def __init__(self, plugin_manager: Any, platform: str = "linux") -> None:
        self._pm = plugin_manager
        self._platform = platform
        self._instances: Dict[Tuple[str, str], Any] = {}
        self._lock = asyncio.Lock()

    def _artifact_path(self, plugin_id: str, version: Optional[str]) -> Tuple[Path, str, str]:
        registry = self._pm.registry
        manifest = registry.get_manifest(plugin_id, version)
        if manifest is None:
            raise ServerPluginError(f"Plugin '{plugin_id}' is not in the registry")
        entry = registry._versions.get(plugin_id, {}).get(manifest.version)
        if entry is None:
            raise ServerPluginError(f"Plugin '{plugin_id}@{manifest.version}' has no files on the server")
        spec = (manifest.platforms or {}).get(self._platform)
        if spec is None:
            raise ServerPluginError(f"Plugin '{plugin_id}' has no '{self._platform}' build")
        rel = Path(spec.artifact)
        candidates = [
            entry.path / rel,
            entry.path / rel.parent / "artifact" / rel.name,
        ]
        for path in candidates:
            if path.is_file():
                return path, spec.entrypoint or "create_plugin", manifest.version
        raise ServerPluginError(f"Plugin '{plugin_id}' artifact not found ({rel})")

    async def _instance(self, plugin_id: str, version: Optional[str]) -> Any:
        path, entrypoint, resolved = self._artifact_path(plugin_id, version)
        key = (plugin_id, resolved)
        async with self._lock:
            inst = self._instances.get(key)
            if inst is not None:
                return inst
            mod_name = f"_pai_server_plugin_{plugin_id}_{resolved.replace('.', '_')}"
            spec = importlib.util.spec_from_file_location(mod_name, path)
            if spec is None or spec.loader is None:
                raise ServerPluginError(f"Cannot load plugin '{plugin_id}' from {path}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = module
            try:
                spec.loader.exec_module(module)
                factory = getattr(module, entrypoint)
                inst = factory({})
            except Exception as exc:
                sys.modules.pop(mod_name, None)
                logger.exception("Server plugin {} failed to load", plugin_id)
                raise ServerPluginError(f"Plugin '{plugin_id}' failed to load: {exc}") from exc
            self._instances[key] = inst
            return inst

    async def invoke(
        self, plugin_id: str, capability: str, parameters: Dict[str, Any],
        *, user_id: Optional[str] = None, version: Optional[str] = None,
    ) -> Any:
        inst = await self._instance(plugin_id, version)
        params = dict(parameters or {})
        if user_id:
            params.setdefault("user_id", user_id)   # plugins keep per-user state (cookies) by this
        return await inst.invoke(capability, params)

    async def shutdown(self) -> None:
        for inst in list(self._instances.values()):
            fn = getattr(inst, "shutdown", None)
            if fn is None:
                continue
            try:
                await fn()
            except Exception:
                logger.exception("Server plugin shutdown failed")
        self._instances.clear()
