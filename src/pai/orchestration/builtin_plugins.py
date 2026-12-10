"""One standard shape for the capabilities the backend provides itself.

A family of built-in capabilities (`schedule.*`, `text.*`, ...) is declared once as a `BuiltinPlugin`: its id (the
prefix of every capability it owns), what it needs from the application (`requires`, names in the deps mapping) and
a `build(deps)` that returns its `BuiltinCapability` objects. `BuiltinPluginSet.install` is the ONE place that
registers them: it skips a plugin whose services are missing (with one log line), refuses a capability whose id does
not start with the plugin's prefixes, and returns the ids it registered so a startup log or a test can compare them.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from loguru import logger

from pai.orchestration.builtin_capabilities import BuiltinCapability, BuiltinCapabilityRegistry
from pai.orchestration.builtin_metadata import register_keywords, register_trusted_output


class BuiltinPluginError(ValueError):
    pass


@dataclass(frozen=True)
class BuiltinPlugin:
    id: str                                              # the family name, e.g. "schedule"
    title: str
    build: Callable[[Mapping[str, Any]], Sequence[BuiltinCapability]]
    requires: Tuple[str, ...] = ()                       # deps that must be present (not None) or the plugin is skipped
    prefixes: Tuple[str, ...] = ()                       # capability id prefixes it may own (default: "<id>.")
    trusted_output: Tuple[str, ...] = ()                 # ids / "prefix." whose RESULT is the user's own data (taint allow-list)
    keywords: str = ""                                   # extra words that point the capability selector at this family
    info: Optional[Callable[[], Any]] = None             # PluginInfo factory: a USER-SWITCHED family (off until the user enables it)

    def __post_init__(self) -> None:
        register_trusted_output(self.trusted_output)
        if self.keywords:
            register_keywords(self.id, self.keywords)

    @property
    def user_switched(self) -> bool:
        return self.info is not None

    def stamped(self, caps: Sequence[BuiltinCapability]) -> List[BuiltinCapability]:
        """A user-switched family's capabilities belong to its plugin and are offered only once the user enables it."""
        if self.info is None:
            return list(caps)
        plugin_id = self.info().id
        return [replace(c, plugin_id=plugin_id, requires_user_enable=True) for c in caps]

    def owns(self, capability_id: str) -> bool:
        prefixes = self.prefixes or (f"{self.id}.",)
        return capability_id.startswith(tuple(prefixes))


class BuiltinPluginSet:
    def __init__(self, plugins: Sequence[BuiltinPlugin] = ()) -> None:
        self._plugins: List[BuiltinPlugin] = []
        for p in plugins:
            self.add(p)

    def add(self, plugin: BuiltinPlugin) -> None:
        if any(p.id == plugin.id for p in self._plugins):
            raise BuiltinPluginError(f"built-in plugin {plugin.id!r} is declared twice")
        self._plugins.append(plugin)

    @property
    def plugins(self) -> List[BuiltinPlugin]:
        return list(self._plugins)

    def register_user_switches(self, plugin_manager: Any) -> List[str]:
        """Tell the plugin manager about every user-switched family (it lists them and keeps each user's on/off).
        Done whether or not the family's services exist: the switch is the user's, not the service's."""
        ids: List[str] = []
        for plugin in self._plugins:
            if plugin.info is not None:
                info = plugin.info()
                plugin_manager.register_builtin_plugin(info)
                ids.append(info.id)
        return ids

    def build(self, deps: Mapping[str, Any]) -> Dict[str, List[BuiltinCapability]]:
        """plugin id -> its capabilities (a plugin whose required deps are missing is left out)."""
        out: Dict[str, List[BuiltinCapability]] = {}
        for plugin in self._plugins:
            missing = [name for name in plugin.requires if deps.get(name) is None]
            if missing:
                logger.info("built-in plugin {} not offered: missing {}", plugin.id, ", ".join(missing))
                continue
            caps = plugin.stamped(plugin.build(deps))
            for cap in caps:
                if not plugin.owns(cap.id):
                    raise BuiltinPluginError(
                        f"{cap.id!r} is declared by built-in plugin {plugin.id!r}, whose ids start with "
                        f"{', '.join(plugin.prefixes or (plugin.id + '.',))}")
            out[plugin.id] = caps
        return out

    def install(self, deps: Mapping[str, Any], registry: BuiltinCapabilityRegistry) -> Dict[str, List[str]]:
        """Register everything; returns plugin id -> registered capability ids."""
        report: Dict[str, List[str]] = {}
        for pid, caps in self.build(deps).items():
            for cap in caps:
                registry.register(cap)
            report[pid] = [c.id for c in caps]
            logger.debug("built-in plugin {}: {}", pid, ", ".join(report[pid]) or "(no capabilities)")
        return report


__all__ = ["BuiltinPlugin", "BuiltinPluginSet", "BuiltinPluginError"]
