"""Live capability index.

Routes every capability to one of two executors:

  - `device_executor` — plugins whose artifact runs on the device
    (installed via `device_plugins`, downloaded from `plugin_registry`).
    Dispatches an `invoke` frame over the device WebSocket.

  - `server_executor` — plugins that run as Python code on the backend
    (browser, planner). No device installation needed; the "device_id"
    in the target is the session's device, not a delivery address.

The router no longer dispatches to `mobile_executor`, `desktop_executor`,
or `android_executor`. Those were per-transport executors. Now there is
one transport per *kind* of plugin: WebSocket for device plugins, in-
process for server plugins.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any, Protocol

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from pai.common.enums.integrations import MCP_EXECUTOR, SERVER_TARGET
from pai.common.manager import Manager
from pai.devices.manager import DeviceManager
from pai.devices.models import DeviceStatus
from pai.orchestration.builtin_capabilities import BuiltinCapabilityRegistry
from pai.planning.output_shapes import common_shape
from pai.planning.parameter_contract import contract_parameters
from pai.plugins.manager import PluginManager
from pai.storage.repositories.device_plugin import NOT_ALLOWED, DevicePluginRepository
from pai.storage.repositories.plugin import UserPluginRepository
from pai_trace.tracer import get_tracer, set_attribute_once

# ============================================================================
# Executor ids
# ============================================================================
# Only two executors exist. Every capability routes to one of them based
# on the *plugin*, not the device. A camera plugin on a laptop uses
# `device_executor`; a browser plugin on the same laptop uses
# `server_executor`.
_EXECUTOR_DEVICE = "device_executor"
_EXECUTOR_SERVER = "server_executor"


# ============================================================================
# Platform aliases
# ============================================================================
_PLATFORM_ALIASES = {
    "android": {"android"},
    "ios": {"ios"},
    "linux": {"linux"},
    "windows": {"windows"},
    "macos": {"macos", "darwin", "osx"},
}

_CACHE_TTL_SECONDS = 30.0


# ============================================================================
# Target / error dataclasses
# ============================================================================


@dataclass(frozen=True)
class CapabilityTarget:
    capability: str
    plugin_id: str
    device_id: str
    executor_id: str
    device_type: str
    is_preferred: bool = False
    score: float = 0.0
    requires_device: bool = True
    # Version of the plugin THIS target runs. A device keeps the version it installed, so two
    # devices can offer different capability sets (and schemas) for the same plugin.
    plugin_version: str | None = None


def needs_authorization(target: CapabilityTarget) -> bool:
    """Plugins on devices and tools of connected services go through ``SecurityManager.authorize``; built-ins do not.
    The one rule for planned steps and single actions."""
    return target.requires_device or target.executor_id == MCP_EXECUTOR


class ServiceTools(Protocol):
    """Where the router asks which tools of connected services a user can use (``pai.integrations``)."""

    async def entries(self, user_id: str) -> dict[str, dict[str, Any]]:
        """Capability id -> its description, shaped like a built-in's."""
        ...


@dataclass(frozen=True)
class _DeviceInstall:
    """A plugin installed AND enabled on a device: its version, and what the user allowed there."""

    version: str
    #: device-reported {permission: "granted" | "denied" | "pending"}; empty = never reported (unknown)
    permissions: dict[str, str] = field(default_factory=dict)


def not_allowed_on_device(manifest: Any, reported: dict[str, str]) -> list[str]:
    """The permissions this plugin declares that the device says the user has NOT allowed.

    ADVISORY: the device re-checks before every invoke. A permission the device never reported is unknown
    and blocks nothing, so older apps and platforms that cannot report behave exactly as before.
    """
    declared = [str(getattr(p, "value", p)) for p in (getattr(manifest, "permissions", None) or [])]
    return [p for p in declared if reported.get(p) in NOT_ALLOWED]


@dataclass(frozen=True)
class CapabilityError:
    capability: str
    reason: str
    detail: dict[str, Any] = field(default_factory=dict)


class CapabilityNotAvailable(RuntimeError):
    def __init__(self, error: CapabilityError) -> None:
        super().__init__(f"{error.capability}: {error.reason}")
        self.error = error


@dataclass
class _CacheEntry:
    index: dict[str, list[CapabilityTarget]]
    built_at: float


# ============================================================================
# CapabilityRouter
# ============================================================================


class CapabilityRouter(Manager):
    name = "capability_router"
    services: ServiceTools | None = None  # set at startup when integrations are switched on

    _changes = 0  # counts invalidations, so that a list built across one is not kept

    def __init__(
        self,
        plugin_manager: PluginManager,
        device_manager: DeviceManager,
        session_factory: Callable[[], AsyncSession] | None = None,
        builtin_registry: BuiltinCapabilityRegistry | None = None,
    ) -> None:
        super().__init__(session_factory=session_factory)
        self.plugin_manager = plugin_manager
        self.device_manager = device_manager
        self.builtin_registry = builtin_registry
        self._cache: dict[str, _CacheEntry] = {}
        self._cache_lock = asyncio.Lock()
        # user_id -> capability -> device/plugin pairs the last index build left out, and why. Kept only so a
        # `router.resolve` span can say what was NOT chosen (causal trace); never used to decide anything.
        self._rejections: dict[str, dict[str, list[dict[str, str]]]] = {}
        # user_id → list of async callbacks fired on invalidate
        self._on_change: list[Callable[[str | None], Coroutine[Any, Any, object]]] = []
        self._callback_tasks: set[asyncio.Task[Any]] = set()

    def register_change_listener(self, callback: Callable[[str | None], Coroutine[Any, Any, object]]) -> None:
        """
        Register an async callback invoked after a cache invalidation.

        Signature: `async def callback(user_id: str | None) -> None`.
        Called synchronously from `invalidate()` via task scheduling so
        slow listeners cannot block the caller.
        """
        self._on_change.append(callback)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def _on_initialize(self) -> None:
        if not self.plugin_manager.is_initialized():
            raise RuntimeError("CapabilityRouter: plugin_manager not initialized")
        logger.info(
            "CapabilityRouter initialized ({} plugins in catalog)",
            len(self.plugin_manager.get_catalog()),
        )

    def is_initialized(self) -> bool:
        is_initialized = getattr(self.plugin_manager, "is_initialized", None)
        return bool(is_initialized()) if callable(is_initialized) else False

    async def _on_shutdown(self) -> None:
        pending = list(self._callback_tasks)
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._cache.clear()
        self._rejection_store().clear()
        logger.info("CapabilityRouter shutdown complete")

    async def get_status(self, *, user_id: str | None = None) -> dict[str, Any]:
        return {
            "cached_users": list(self._cache.keys()),
            "catalog_plugins": len(self.plugin_manager.get_catalog()),
        }

    # ------------------------------------------------------------------
    # Cache
    # ------------------------------------------------------------------

    def invalidate(self, user_id: str | None = None) -> None:
        """Unchanged behaviour, plus fire listeners asynchronously."""
        self._changes += 1
        if user_id is None:
            self._cache.clear()
            self._rejection_store().clear()
        else:
            self._cache.pop(user_id, None)
            self._rejection_store().pop(user_id, None)

        if not self._on_change:
            return

        import asyncio

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no running loop (e.g. during shutdown): nothing to notify
        for cb in self._on_change:
            task = loop.create_task(cb(user_id))
            # keep a strong reference until done (an unreferenced task can be garbage-collected
            # mid-run) and let shutdown find it
            self._callback_tasks.add(task)
            task.add_done_callback(self._callback_tasks.discard)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def resolve(
        self,
        *,
        capability: str,
        user_id: str,
        preferred_device_id: str | None = None,
    ) -> list[CapabilityTarget]:
        tracer = get_tracer()
        async with tracer.span(
            "router.resolve",
            capability=capability,
            user_id=user_id,
            preferred_device_id=preferred_device_id,
        ) as span:
            index = await self._get_index(user_id)
            targets = list(index.get(capability, []))
            span.set_attribute("candidate_count", len(targets))

            if not targets:
                diag = await self._diagnose(capability, user_id)
                span.set_error(f"unavailable: {diag.detail.get('stage')}")
                raise CapabilityNotAvailable(diag)

            targets.sort(
                key=lambda t: (
                    0 if t.device_id == preferred_device_id else 1,
                    -t.score,
                    t.device_id,
                )
            )

            if preferred_device_id and targets[0].device_id == preferred_device_id:
                targets[0] = CapabilityTarget(
                    **{**targets[0].__dict__, "is_preferred": True},
                )

            span.set_attribute(
                "chosen",
                {
                    "device_id": targets[0].device_id,
                    "executor_id": targets[0].executor_id,
                    "plugin_id": targets[0].plugin_id,
                    "score": targets[0].score,
                },
            )
            span.set_attribute("decision", self._decision_record(user_id, capability, targets, preferred_device_id))

            logger.debug(
                "Router: capability={} user={} → {} target(s): {}",
                capability,
                user_id,
                len(targets),
                [f"{t.device_id}@{t.executor_id}" for t in targets],
            )
            return targets

    def _rejection_store(self) -> dict[str, dict[str, list[dict[str, str]]]]:
        """The trace-only rejection notes. Created on first use so a router built without `__init__` (several tests
        do that) still works; this store never affects routing."""
        return self.__dict__.setdefault("_rejections", {})

    def _decision_record(
        self,
        user_id: str,
        capability: str,
        ranked: list[CapabilityTarget],
        preferred_device_id: str | None,
    ) -> dict[str, Any]:
        """Why this target: every candidate in rank order and every device/plugin pair that was left out, with the
        reason. Written to the trace so a failure can be traced back to the choice (see pai.causal)."""
        return {
            "ranked_by": ["preferred_device", "score", "device_id"],
            "preferred_device_id": preferred_device_id,
            "candidates": [
                {
                    "rank": i + 1,
                    "device_id": t.device_id,
                    "plugin_id": t.plugin_id,
                    "executor_id": t.executor_id,
                    "plugin_version": t.plugin_version,
                    "score": t.score,
                }
                for i, t in enumerate(ranked[:10])
            ],
            "rejected": list(self._rejection_store().get(user_id, {}).get(capability, []))[:10],
        }

    async def has_capability(self, capability: str, user_id: str) -> bool:
        try:
            await self.resolve(capability=capability, user_id=user_id)
            return True
        except CapabilityNotAvailable:
            return False

    async def _service_entries(self, user_id: str) -> dict[str, dict[str, Any]]:
        return await self.services.entries(user_id) if self.services is not None else {}

    async def list_capabilities(self, user_id: str) -> list[str]:
        index = await self._get_index(user_id)
        return sorted(index.keys())

    async def describe_capabilities(
        self,
        user_id: str,
    ) -> dict[str, list[dict[str, Any]]]:
        index = await self._get_index(user_id)
        return {
            cap: [
                {
                    "plugin_id": t.plugin_id,
                    "device_id": t.device_id,
                    "executor_id": t.executor_id,
                    "device_type": t.device_type,
                    "plugin_version": t.plugin_version,
                }
                for t in targets
            ]
            for cap, targets in index.items()
        }

    async def describe_capabilities_with_schema(
        self,
        user_id: str,
    ) -> dict[str, dict[str, Any]]:
        tracer = get_tracer()
        async with tracer.span(
            "router.describe_with_schema",
            user_id=user_id,
        ) as span:
            targets_by_cap = await self.describe_capabilities(user_id)
            catalog = {p.id: p for p in self.plugin_manager.get_catalog()}
            builtin_schemas = self.builtin_registry.describe_with_schema() if self.builtin_registry is not None else {}
            service_schemas = await self._service_entries(user_id)

            out: dict[str, dict[str, Any]] = {}
            missing_schema = 0

            for cap_id, targets in targets_by_cap.items():
                # ── Builtin: registry is the source of truth ──
                if cap_id in builtin_schemas:
                    entry = dict(builtin_schemas[cap_id])
                    entry["targets"] = targets  # keep the resolved targets
                    out[cap_id] = entry
                    continue

                if cap_id in service_schemas and targets[0]["executor_id"] == MCP_EXECUTOR:
                    out[cap_id] = {**service_schemas[cap_id], "targets": targets}
                    continue

                # ── Plugin: look up schema in the catalog ──
                # `catalog` holds PluginInfo (lightweight, no schemas).
                # Use get_manifest() to get the full PluginManifest which
                # has capability_schemas with parameter definitions.
                schema_entry = None
                plugin = None
                for target in targets:
                    plugin_id_candidate = target["plugin_id"]
                    plugin = catalog.get(plugin_id_candidate)
                    # Try full manifest first (has parameters)
                    # The schema of the version this target actually runs, not the newest one.
                    manifest = self.plugin_manager.get_manifest(plugin_id_candidate, target.get("plugin_version"))
                    if manifest and cap_id in manifest.capability_schemas:
                        schema_entry = manifest.capability_schemas[cap_id]
                        # Also attach requires_confirmation and precondition from manifest
                        cap_spec = manifest.get_capability(cap_id)
                        if cap_spec:
                            schema_entry = dict(schema_entry)
                            schema_entry.setdefault(
                                "requires_confirmation",
                                getattr(cap_spec, "requireConfirmation", False),
                            )
                            schema_entry.setdefault(
                                "retryable",
                                getattr(cap_spec, "retryable", True),
                            )
                            # How it runs: from the MANIFEST, resolved onto the plan by the decomposer.
                            schema_entry.setdefault(
                                "task_type",
                                getattr(getattr(cap_spec, "taskType", None), "value", "one_shot"),
                            )
                            schema_entry.setdefault("timeout_seconds", getattr(cap_spec, "timeoutSeconds", None))
                            schema_entry.setdefault(
                                "confirmation_reason",
                                getattr(cap_spec, "confirmationReason", ""),
                            )
                            schema_entry.setdefault(
                                "precondition",
                                getattr(cap_spec, "precondition", None),
                            )
                        break
                    # Fallback: check PluginInfo (no schemas, rarely set)
                    if plugin and cap_id in getattr(plugin, "capability_schemas", {}):
                        schema_entry = plugin.capability_schemas[cap_id]
                        break

                if schema_entry is None:
                    schema_entry = {"description": "", "parameters": {}}
                    missing_schema += 1

                # Several plugins can offer one capability (files.list: a desktop plugin and a server plugin). When
                # they declare DIFFERENT result shapes, the plan is shown only the part they all agree on
                # (`common_shape`, open where they differ): a reference into the rest is then not checked while
                # planning, and is checked against the real result at run time.
                # Parameters likewise: one contract for the id (`contract_parameters`), not the first target's
                # names, with what only some plugins accept marked as such (PAI-ORCH-034 section 4.7).
                shapes: dict[str, Any] = {}
                parameter_offers: list[tuple[str, object]] = []
                for target in targets:
                    m = self.plugin_manager.get_manifest(target["plugin_id"], target.get("plugin_version"))
                    if m and cap_id in m.capability_schemas:
                        out_shape = m.capability_schemas[cap_id].get("output")
                        shapes[json.dumps(out_shape, sort_keys=True, default=str)] = out_shape
                        parameter_offers.append((target["plugin_id"], m.capability_schemas[cap_id].get("parameters")))
                output_shape = schema_entry.get("output") if len(shapes) <= 1 else common_shape(list(shapes.values()))
                parameters = (
                    contract_parameters(parameter_offers)
                    if len(parameter_offers) > 1
                    else schema_entry.get("parameters", {})
                )

                plugin_metadata = getattr(plugin, "metadata", None)

                out[cap_id] = {
                    "id": cap_id,
                    "requires_confirmation": schema_entry.get("requires_confirmation", False),
                    "confirmation_reason": schema_entry.get("confirmation_reason", ""),
                    "retryable": schema_entry.get("retryable", True),
                    "task_type": schema_entry.get("task_type", "one_shot"),
                    "timeout_seconds": schema_entry.get("timeout_seconds"),
                    "precondition": schema_entry.get("precondition"),
                    "description": schema_entry.get("description", ""),
                    "plugin_metadata": {
                        k: v
                        for k, v in (plugin_metadata or {}).items()
                        if k in {"allowed_prefixes"}  # whitelist which keys pass through
                    },
                    "parameters": parameters,
                    "output": output_shape,
                    "targets": targets,
                }

            # Defensive: a core built-in missing from the index is listed rather than dropped. A built-in PLUGIN's
            # capability (`requires_user_enable`) is missing on purpose when the user has not switched that plugin on:
            # listing it showed the planner tools it may not use, made every planner prompt larger and cost a whole
            # correction call whenever the model picked one (`builtin_missing_from_index`, ISS-0393).
            for cap_id, entry in builtin_schemas.items():
                if cap_id not in out and not entry.get("requires_user_enable"):
                    out[cap_id] = entry

            span.set_attribute("capability_count", len(out))
            span.set_attribute("missing_schema_count", missing_schema)  # should be 0
            span.set_attribute(
                "builtin_capability_count",
                len(builtin_schemas),
            )
            return out

    # ------------------------------------------------------------------
    # Index construction
    # ------------------------------------------------------------------

    async def _get_index(self, user_id: str) -> dict[str, list[CapabilityTarget]]:
        async with self._cache_lock:
            entry = self._cache.get(user_id)
            if entry and (time.time() - entry.built_at) < _CACHE_TTL_SECONDS:
                return entry.index

        changes = self._changes
        index = await self._build_index(user_id)
        async with self._cache_lock:
            if changes != self._changes:  # something was switched meanwhile: this list may be out of date
                return index
            self._cache[user_id] = _CacheEntry(index=index, built_at=time.time())
        return index

    async def _build_index(self, user_id: str) -> dict[str, list[CapabilityTarget]]:
        tracer = get_tracer()
        async with tracer.span("router.build_index", user_id=user_id) as span:
            # ── Built-ins: unconditional, don't need devices or plugins ──
            index: dict[str, list[CapabilityTarget]] = {}
            enabled_ids = await self._user_enabled_plugin_ids(user_id)
            if self.builtin_registry is not None:
                for cap_id, entry in self.builtin_registry.describe_with_schema().items():
                    # Built-in PLUGINS (e.g. "agent") are offered only to users who turned them on.
                    if entry.get("requires_user_enable") and not any(
                        t.get("plugin_id") in enabled_ids for t in entry.get("targets", [])
                    ):
                        continue
                    for t in entry.get("targets", []):
                        index.setdefault(cap_id, []).append(
                            CapabilityTarget(
                                capability=cap_id,
                                plugin_id=t.get("plugin_id", "builtin"),
                                device_id=t.get("device_id", "self"),
                                executor_id=t.get("executor_id", "builtin_executor"),
                                device_type=t.get("device_type", "server"),
                                score=100.0,
                                requires_device=False,  # built-ins don't require a device to run
                            )
                        )
                set_attribute_once(
                    span,
                    "builtin_capabilities",
                    sorted(self.builtin_registry.describe_with_schema().keys()),
                )

            # ── Tools of the services this user connected: no device either ──
            for cap_id, entry in (await self._service_entries(user_id)).items():
                index[cap_id] = [
                    CapabilityTarget(
                        capability=cap_id,
                        plugin_id=entry["targets"][0]["plugin_id"],
                        device_id=SERVER_TARGET,
                        executor_id=MCP_EXECUTOR,
                        device_type="server",
                        score=100.0,
                        requires_device=False,
                    )
                ]

            # ---- 1. User-enabled plugins ----
            span.set_attribute("user_enabled_plugins", sorted(enabled_ids))
            if not enabled_ids:
                span.set_attribute("stage", "no_user_plugins")
                return index

            # ---- 2. Those in the catalog with capabilities ----
            # Built-in plugins run in the backend (handled above): they are not device plugins.
            catalog = {p.id: p for p in self.plugin_manager.get_catalog() if not p.builtin}
            set_attribute_once(
                span,
                "catalog_capability_counts",
                {pid: len(p.capabilities) for pid, p in catalog.items()},
            )
            span.set_attribute(
                "missing_from_catalog",
                [pid for pid in enabled_ids if pid not in catalog],
            )

            # In id order, like the devices below: the FIRST target of a capability gives the planner its description and
            # parameters, and a set (or a query without an order) made that another device's after every restart.
            capable = {
                pid: catalog[pid] for pid in sorted(enabled_ids) if pid in catalog and catalog[pid].capabilities
            }
            span.set_attribute("capable_plugins", sorted(capable.keys()))
            if not capable:
                span.set_attribute("stage", "no_capable_plugins")
                return index

            # ---- 3. User's devices ----
            devices = await self.device_manager.list_devices(user_id)
            online: dict[str, Any] = {}
            offline_reasons: dict[str, str] = {}

            for d in sorted(devices, key=lambda device: str(device.id)):
                status = getattr(d, "status", "unknown")
                if status == DeviceStatus.ONLINE:
                    online[d.id] = d
                else:
                    offline_reasons[d.id] = status

            span.set_attribute(
                "device_breakdown",
                {
                    "total": len(devices),
                    "online": len(online),
                    "offline": len(offline_reasons),
                },
            )
            set_attribute_once(
                span,
                "online_devices",
                [
                    {
                        "id": d.id,
                        "name": getattr(d, "name", "") or "",
                        "type": getattr(d, "device_type", "unknown"),
                        "platform": getattr(d, "platform", "unknown"),
                        "user_id": getattr(d, "user_id", None),
                    }
                    for d in online.values()
                ],
            )
            if offline_reasons:
                span.set_attribute("offline_devices", offline_reasons)

            if not online:
                span.set_attribute("stage", "no_online_devices")
                return index

            # ---- 4. Per-device plugin state ----
            # Only device plugins appear here — server plugins are not
            # "installed" on any device, so they'll be handled below
            # separately.
            device_plugins = await self._device_enabled_plugin_ids(
                list(online.keys()),
            )
            set_attribute_once(
                span,
                "device_plugin_state",
                {did: {pid: i.version for pid, i in sorted(pv.items())} for did, pv in device_plugins.items()},
            )

            # ---- 5. Cross-product ----
            skipped: list[dict[str, str]] = []
            server_plugins: list[str] = []

            for plugin_id, plugin in capable.items():
                executor_id = self._executor_for(plugin)

                if executor_id == _EXECUTOR_SERVER:
                    # Server plugins run on the backend and are available
                    # to *every* online device (the device_id is the
                    # session's device, not a delivery target). Add one
                    # target per online device so preferred-device
                    # ranking still works.
                    server_plugins.append(plugin_id)
                    for device_id, device in online.items():
                        for cap in plugin.capabilities:
                            index.setdefault(cap, []).append(
                                CapabilityTarget(
                                    capability=cap,
                                    plugin_id=plugin_id,
                                    device_id=device_id,
                                    executor_id=_EXECUTOR_SERVER,
                                    device_type=getattr(device, "device_type", "") or "",
                                    score=self._score(device, plugin),
                                    plugin_version=plugin.version,
                                )
                            )
                    continue

                # Device plugins: only add targets for devices that have
                # the plugin installed AND enabled in `device_plugins`.
                for device_id, device in online.items():
                    if plugin_id not in device_plugins.get(device_id, {}):
                        skipped.append(
                            {
                                "device": device_id,
                                "plugin": plugin_id,
                                "reason": "not installed/enabled on device",
                            }
                        )
                        continue

                    # Offer only what the INSTALLED version exposes (e.g. a device still on
                    # camera 1.0.0 never gets camera.stream that arrived in 2.0.0).
                    install = device_plugins[device_id][plugin_id]
                    installed_version = install.version
                    manifest = self.plugin_manager.get_manifest(plugin_id, installed_version)
                    if manifest is None:
                        skipped.append(
                            {
                                "device": device_id,
                                "plugin": plugin_id,
                                "reason": f"installed version {installed_version} unknown to server",
                            }
                        )
                        continue
                    compat = self.plugin_manager.registry.entry_compatibility(
                        manifest, getattr(device, "app_version", None)
                    )
                    if not compat.compatible:
                        skipped.append(
                            {
                                "device": device_id,
                                "plugin": plugin_id,
                                "reason": f"{installed_version}: {compat.reason}",
                            }
                        )
                        continue

                    # The user has not allowed this plugin's permission ON THAT DEVICE (as the device reports):
                    # it would refuse every call, so do not offer its capabilities to the planner or agents.
                    blocked = not_allowed_on_device(manifest, install.permissions)
                    if blocked:
                        skipped.append(
                            {
                                "device": device_id,
                                "plugin": plugin_id,
                                "reason": f"permission not allowed on the device: {', '.join(blocked)}",
                            }
                        )
                        continue

                    for cap in manifest.capability_names:
                        index.setdefault(cap, []).append(
                            CapabilityTarget(
                                capability=cap,
                                plugin_id=plugin_id,
                                device_id=device_id,
                                executor_id=_EXECUTOR_DEVICE,
                                device_type=getattr(device, "device_type", "") or "",
                                score=self._score(device, plugin),
                                plugin_version=installed_version,
                            )
                        )

            # Offline devices are left out too: record it per plugin so a trace can say "it would have routed if that
            # device were online" (pai.causal.replay). Trace-only; routing above is unchanged.
            trace_only = list(skipped)
            for device_id, status in offline_reasons.items():
                for plugin_id, plugin in capable.items():
                    if self._executor_for(plugin) != _EXECUTOR_SERVER:
                        trace_only.append(
                            {
                                "device": device_id,
                                "plugin": plugin_id,
                                "reason": f"device offline ({getattr(status, 'value', status)})",
                            }
                        )
            rejections: dict[str, list[dict[str, str]]] = {}
            for entry in trace_only:
                plugin = capable.get(entry["plugin"])
                for cap in plugin.capabilities if plugin is not None else []:
                    rejections.setdefault(str(cap), []).append(entry)
            self._rejection_store()[user_id] = rejections

            set_attribute_once(span, "capabilities", sorted(index.keys()))
            span.set_attribute(
                "targets_total",
                sum(len(v) for v in index.values()),
            )
            span.set_attribute("server_plugins", sorted(server_plugins))
            if skipped:
                set_attribute_once(span, "skipped_combinations", skipped[:20])

            logger.info(
                "Router: built index for user={} "
                "capabilities={} targets={} "
                "(devices online={}, offline={}, skipped={}, "
                "server_plugins={})",
                user_id,
                len(index),
                sum(len(v) for v in index.values()),
                len(online),
                len(offline_reasons),
                len(skipped),
                len(server_plugins),
            )
            return index

    # ------------------------------------------------------------------
    # Repository queries
    # ------------------------------------------------------------------

    async def _user_enabled_plugin_ids(self, user_id: str) -> set[str]:
        if self._session_factory is None:
            return set()
        session = self._session_factory()
        try:
            repo = UserPluginRepository(session)
            records = await repo.list_for_user(user_id)
            return {r.plugin_id for r in records if r.is_enabled}
        finally:
            await session.close()

    async def _device_enabled_plugin_ids(
        self,
        device_ids: list[str],
    ) -> dict[str, dict[str, _DeviceInstall]]:
        """device_id -> {plugin_id: what is installed + what the user allowed} for installed AND enabled plugins."""
        if self._session_factory is None or not device_ids:
            return {d: {} for d in device_ids}

        out: dict[str, dict[str, _DeviceInstall]] = {d: {} for d in device_ids}
        session = self._session_factory()
        try:
            repo = DevicePluginRepository(session)
            for device_id in device_ids:
                for r in await repo.list_for_device(device_id):
                    if r.is_installed and r.enabled_on_device:
                        out[device_id][r.plugin_id] = _DeviceInstall(r.version, dict(r.permissions or {}))
        finally:
            await session.close()
        return out

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    async def _diagnose(self, capability: str, user_id: str) -> CapabilityError:
        tracer = get_tracer()
        async with tracer.span(
            "router.diagnose",
            capability=capability,
            user_id=user_id,
        ) as span:
            # Built-ins should never be missing from the index — if they are,
            # it's a wiring bug, not a user problem.
            if self.builtin_registry is not None and self.builtin_registry.has(capability):
                return CapabilityError(
                    capability=capability,
                    reason=(
                        f"Built-in '{capability}' is registered but missing from the index — router wiring is broken."
                    ),
                    detail={"stage": "builtin_missing_from_index"},
                )

            catalog = self.plugin_manager.get_catalog()
            providers = [p for p in catalog if capability in p.capabilities]
            if not providers:
                span.set_attribute("stage", "not_in_catalog")
                return CapabilityError(
                    capability=capability,
                    reason=(
                        f"No plugin in the catalog provides '{capability}'. Install a plugin that does, then enable it."
                    ),
                    detail={"stage": "not_in_catalog"},
                )

            enabled = await self._user_enabled_plugin_ids(user_id)
            enabled_providers = [p for p in providers if p.id in enabled]
            if not enabled_providers:
                span.set_attribute("stage", "not_enabled_by_user")
                return CapabilityError(
                    capability=capability,
                    reason=(
                        f"'{capability}' is provided by "
                        f"{[p.id for p in providers]} but none are enabled "
                        f"for your account. Enable the plugin first."
                    ),
                    detail={
                        "stage": "not_enabled_by_user",
                        "providers": [p.id for p in providers],
                    },
                )

            # Server plugin → only needs an online device (any will do)
            server_providers = [p for p in enabled_providers if self._executor_for(p) == _EXECUTOR_SERVER]
            devices = await self.device_manager.list_devices(user_id)
            online = [d for d in devices if d.status == DeviceStatus.ONLINE.value]

            if not online:
                span.set_attribute("stage", "no_online_devices")
                return CapabilityError(
                    capability=capability,
                    reason=(f"'{capability}' is enabled but you have no online devices. Connect a device and retry."),
                    detail={
                        "stage": "no_online_devices",
                        "providers": [p.id for p in enabled_providers],
                    },
                )

            if server_providers:
                # Device is online, plugin is server-side → should have
                # worked. Something else is wrong (cache staleness,
                # executor not registered, etc.)
                span.set_attribute("stage", "server_plugin_missing_from_index")
                return CapabilityError(
                    capability=capability,
                    reason=(
                        f"'{capability}' is served by server plugins "
                        f"{[p.id for p in server_providers]}, and devices "
                        f"are online — but it's not in the index. The "
                        f"executor may be misconfigured or the cache is "
                        f"stale."
                    ),
                    detail={
                        "stage": "server_plugin_missing_from_index",
                        "providers": [p.id for p in server_providers],
                        "online_devices": [d.id for d in online],
                    },
                )

            # Device plugin → needs installation + enablement on a compatible device
            provider_ids = [p.id for p in enabled_providers]
            state = await self._device_enabled_plugin_ids([d.id for d in online])

            installed_somewhere = False
            compatible_somewhere = False
            not_allowed: dict[str, list[str]] = {}  # device -> permissions the user has not allowed there
            allowed_somewhere = False
            for device_id, plugin_set in state.items():
                if not any(pid in plugin_set for pid in provider_ids):
                    continue
                installed_somewhere = True
                for pid in provider_ids:
                    inst = plugin_set.get(pid)
                    if inst is None:
                        continue
                    manifest = self.plugin_manager.get_manifest(pid, inst.version)
                    blocked = not_allowed_on_device(manifest, inst.permissions) if manifest else []
                    if blocked:
                        not_allowed.setdefault(device_id, []).extend(blocked)
                    else:
                        allowed_somewhere = True
                device = next(d for d in online if d.id == device_id)
                for plugin in enabled_providers:
                    if self._plugin_supports_device(plugin, device):
                        compatible_somewhere = True
                        break
                if compatible_somewhere:
                    break

            if installed_somewhere and not_allowed and not allowed_somewhere:
                names = sorted({p for perms in not_allowed.values() for p in perms})
                span.set_attribute("stage", "permission_not_allowed_on_device")
                return CapabilityError(
                    capability=capability,
                    reason=(
                        f"'{capability}' is installed on your device but you have not allowed "
                        f"{', '.join(repr(n) for n in names)} access there. Allow it in the PAI app "
                        f"(Plugins) on that device and try again."
                    ),
                    detail={
                        "stage": "permission_not_allowed_on_device",
                        "providers": provider_ids,
                        "permissions": names,
                        "devices": sorted(not_allowed),
                    },
                )

            stage = "not_enabled_on_device" if installed_somewhere else "not_installed_on_device"
            if installed_somewhere and not compatible_somewhere:
                stage = "platform_mismatch"

            span.set_attribute("stage", stage)

            return CapabilityError(
                capability=capability,
                reason=(
                    f"'{capability}' is enabled but no online device has "
                    f"plugin(s) {provider_ids} installed AND enabled for "
                    f"this platform. Install and enable the plugin on a "
                    f"compatible device."
                ),
                detail={
                    "stage": stage,
                    "providers": provider_ids,
                    "online_devices": [d.id for d in online],
                    "device_platforms": {d.id: getattr(d, "platform", "unknown") for d in online},
                },
            )

    # ------------------------------------------------------------------
    # Executor mapping — one function, one job
    # ------------------------------------------------------------------

    @staticmethod
    def _executor_for(plugin: Any) -> str:
        """
        Return the executor id for `plugin`.

        Only two executors exist:

          - `device_executor` — plugins whose artifact is downloaded and
            loaded on the device (camera, notifications, etc.). These
            carry a `package_url` because `PluginManager._load_device_plugin`
            always sets one.

          - `server_executor` — BUILT-IN plugins the backend itself provides
            (`builtin=True`, e.g. `agent`): no artifact, nothing to install.

        A plugin with a downloadable artifact runs on a device, whatever its
        `runtime.kind`: `runtime.kind: server` means "a server-type device
        (pai-device, `deviceTypes: [server]`)", e.g. `browser_linux` and
        `files_server`. The device installs its `dependencies` / `postInstall`
        and reports progress; the backend never imports its code.

        Preference order:
          1. `plugin.builtin` — provided by the backend, so server_executor
          2. `plugin.package_url` — has an artifact, so device_executor
          3. `plugin.runtime.kind` — callers that pass a full PluginManifest
          4. Default to server_executor
        """
        if getattr(plugin, "builtin", False):
            return _EXECUTOR_SERVER
        if getattr(plugin, "packageUrl", None) or getattr(plugin, "package_url", None):
            return _EXECUTOR_DEVICE

        # 1. Explicit runtime kind — PluginInfo uses runtimeKind/runtimeSpec;
        #    legacy objects may use runtime.kind.
        runtime_kind = getattr(plugin, "runtimeKind", None)
        if runtime_kind is not None:
            kind = str(runtime_kind).lower()
            if "device" in kind or "native" in kind:
                return _EXECUTOR_DEVICE
            if "server" in kind:
                return _EXECUTOR_SERVER

        # Fallback: legacy objects with a .runtime attribute
        runtime = getattr(plugin, "runtime", None)
        if runtime is not None:
            kind = str(getattr(runtime, "kind", "") or "").lower()
            if kind in ("device", "native"):
                return _EXECUTOR_DEVICE
            if kind == "server":
                return _EXECUTOR_SERVER

        # 4. Everything else runs in-process
        return _EXECUTOR_SERVER

    @staticmethod
    def _plugin_supports_device(plugin: Any, device: Any) -> bool:
        """True if the plugin declares support for the device's platform."""
        plugin_platforms = {(p or "").lower() for p in (getattr(plugin, "platforms", []) or []) if p}
        if not plugin_platforms:
            return True

        device_platform = (getattr(device, "platform", "") or "").lower()
        if not device_platform:
            return True

        allowed = _PLATFORM_ALIASES.get(device_platform, {device_platform})
        return bool(plugin_platforms & allowed)

    @staticmethod
    def _score(device: Any, plugin: Any) -> float:
        """Ranking score — prefer the right device for the capability."""
        dt = (getattr(device, "device_type", "") or "").lower()
        caps = getattr(plugin, "capabilities", []) or []

        score = 0.0
        if any("camera" in c or "microphone" in c for c in caps):
            score += 10 if dt in ("mobile", "phone", "tablet") else 0
        if any("browser" in c or "desktop" in c or "screenshot" in c for c in caps):
            score += 10 if dt in ("desktop", "laptop", "workstation") else 0
        return score
