"""One standard shape for the capabilities the backend provides itself.

A family of built-in capabilities (`schedule.*`, `text.*`, ...) is declared once as a `BuiltinPlugin`: its id (the
prefix of every capability it owns), what it needs from the application (`requires`, names in the deps mapping) and
a `build(deps)` that returns its `BuiltinCapability` objects. `BuiltinPluginSet.install` is the ONE place that
registers them: it skips a plugin whose services are missing (with one log line), refuses a capability whose id does
not start with the plugin's prefixes, and returns the ids it registered so a startup log or a test can compare them.

`builtin_manifest` describes a family in the device-plugin manifest format (PAI-BIP-009): a view built at run time so
the same contract checks run over built-ins and device plugins. Nothing is written to `plugin_registry`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from loguru import logger
from pydantic import ValidationError

from pai.orchestration.builtin_capabilities import BuiltinCapability, BuiltinCapabilityRegistry
from pai.orchestration.builtin_metadata import (
    family_keywords,
    register_family_summary,
    register_keywords,
    register_trusted_output,
)
from pai.plugins.manifest import PluginManifest
from pai.plugins.manifest_enums import PluginLanguage, RuntimeKind
from pai.security.risk.registry import classify_risk
from pai.version import MANIFEST_SCHEMA_MAX, RUNTIME_VERSION


class BuiltinPluginError(ValueError):
    pass


class BuiltinManifestError(BuiltinPluginError):
    """A family's capabilities cannot be described in the device-plugin manifest format (the message says where)."""


@dataclass(frozen=True)
class BuiltinPlugin:
    id: str  # the family name, e.g. "schedule"
    title: str
    build: Callable[[Mapping[str, Any]], Sequence[BuiltinCapability]]
    requires: tuple[str, ...] = ()  # deps that must be present (not None) or the plugin is skipped
    prefixes: tuple[str, ...] = ()  # capability id prefixes it may own (default: "<id>.")
    trusted_output: tuple[str, ...] = ()  # ids / "prefix." whose RESULT is the user's own data (taint allow-list)
    keywords: str = ""  # extra words that point the capability selector at this family
    #: what each id prefix is for, in one line ("maps" -> "Find places, ..."): shown to the model that picks families
    summaries: Mapping[str, str] = field(default_factory=dict)
    info: Callable[[], Any] | None = None  # PluginInfo factory: a USER-SWITCHED family (off until the user enables it)

    def __post_init__(self) -> None:
        register_trusted_output(self.trusted_output)
        if self.keywords:
            register_keywords(self.id, self.keywords)
        for family, summary in self.summaries.items():
            register_family_summary(family, summary)

    @property
    def user_switched(self) -> bool:
        return self.info is not None

    def stamped(self, caps: Sequence[BuiltinCapability]) -> list[BuiltinCapability]:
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
        self._plugins: list[BuiltinPlugin] = []
        for p in plugins:
            self.add(p)

    def add(self, plugin: BuiltinPlugin) -> None:
        if any(p.id == plugin.id for p in self._plugins):
            raise BuiltinPluginError(f"built-in plugin {plugin.id!r} is declared twice")
        self._plugins.append(plugin)

    @property
    def plugins(self) -> list[BuiltinPlugin]:
        return list(self._plugins)

    def register_user_switches(self, plugin_manager: Any) -> list[str]:
        """Tell the plugin manager about every user-switched family (it lists them and keeps each user's on/off).
        Done whether or not the family's services exist: the switch is the user's, not the service's."""
        ids: list[str] = []
        for plugin in self._plugins:
            if plugin.info is not None:
                info = plugin.info()
                plugin_manager.register_builtin_plugin(info)
                ids.append(info.id)
        return ids

    def build(self, deps: Mapping[str, Any]) -> dict[str, list[BuiltinCapability]]:
        """plugin id -> its capabilities (a plugin whose required deps are missing is left out)."""
        out: dict[str, list[BuiltinCapability]] = {}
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
                        f"{', '.join(plugin.prefixes or (plugin.id + '.',))}"
                    )
            out[plugin.id] = caps
        return out

    def install(self, deps: Mapping[str, Any], registry: BuiltinCapabilityRegistry) -> dict[str, list[str]]:
        """Register everything; returns plugin id -> registered capability ids."""
        report: dict[str, list[str]] = {}
        for pid, caps in self.build(deps).items():
            for cap in caps:
                registry.register(cap)
            report[pid] = [c.id for c in caps]
            logger.debug("built-in plugin {}: {}", pid, ", ".join(report[pid]) or "(no capabilities)")
        return report


#: Who the generated manifest names as author / under which license (the backend's own code, not a third party's).
BUILTIN_MANIFEST_AUTHOR = "PAI"
BUILTIN_MANIFEST_LICENSE = "MIT"  # the repository's LICENSE, as in every registry manifest


def _builtin_capability_spec(cap: BuiltinCapability) -> dict[str, Any]:
    """One capability in manifest form. The risk is READ from the security registry (the same lookup the planner uses);
    a family never declares it, so a missing import or entry can never make a built-in look safer than it is."""
    spec: dict[str, Any] = {
        "id": cap.id,
        "description": cap.description,
        "risk": classify_risk(cap.id).value,
        "requireConfirmation": cap.requires_confirmation,
        "controls": cap.controls.model_dump(mode="json"),
        "taskType": cap.task_type.value,
        "parameters": cap.parameters,
    }
    if cap.confirmation_reason:
        spec["confirmationReason"] = cap.confirmation_reason
    if cap.timeout_seconds is not None:
        spec["timeoutSeconds"] = cap.timeout_seconds
    if cap.output is not None:
        spec["outputSchema"] = cap.output
    return spec


def builtin_manifest_data(plugin: BuiltinPlugin, capabilities: Sequence[BuiltinCapability]) -> dict[str, Any]:
    """The family as a device-plugin manifest document (plain JSON data, not validated).

    Args:
        plugin: the family's declaration.
        capabilities: what the family registered (``BuiltinPluginSet.build``), so a user-switched family's stamping and
            a family whose services are missing are described as they really are.
    """
    info = plugin.info() if plugin.info is not None else None
    package = plugin.build.__module__.rpartition(".")[0] or plugin.build.__module__
    return {
        "schemaVersion": MANIFEST_SCHEMA_MAX,
        "id": plugin.id,
        "name": info.name if info is not None else plugin.title,
        "version": RUNTIME_VERSION,
        "description": info.description if info is not None else plugin.title,
        "author": BUILTIN_MANIFEST_AUTHOR,
        "license": BUILTIN_MANIFEST_LICENSE,
        "type": PluginLanguage.PYTHON.value,
        # A built-in runs inside the backend; "server" is the closest kind the format has (the manifest model requires
        # the matching device type). It is never offered as a downloadable plugin: `metadata.builtin` says so.
        "runtime": {"kind": RuntimeKind.SERVER.value, "nativeModule": package, "minPaiVersion": RUNTIME_VERSION},
        "deviceTypes": ["server"],
        "metadata": {
            "builtin": True,
            "family": plugin.id,
            "userSwitch": info.id if info is not None else None,
            "keywords": family_keywords().get(plugin.id, ""),
        },
        "capabilities": [_builtin_capability_spec(c) for c in capabilities],
    }


def builtin_manifest(plugin: BuiltinPlugin, capabilities: Sequence[BuiltinCapability]) -> PluginManifest:
    """The family described in the device-plugin manifest model, so device-plugin contract checks apply to it.

    Raises:
        BuiltinManifestError: a parameter or result schema the manifest format cannot express (for example a field
            without a ``type``); the message names the capability and field.
    """
    try:
        return PluginManifest.model_validate(builtin_manifest_data(plugin, capabilities))
    except ValidationError as err:
        raise BuiltinManifestError(f"built-in plugin {plugin.id!r} does not fit the manifest format: {err}") from err


__all__ = [
    "BuiltinManifestError",
    "BuiltinPlugin",
    "BuiltinPluginError",
    "BuiltinPluginSet",
    "builtin_manifest",
    "builtin_manifest_data",
]
