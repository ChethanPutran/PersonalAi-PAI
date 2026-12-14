"""PluginRegistry: discovers plugin manifests and artifacts on disk and serves the catalog, with version and compatibility checks."""

from __future__ import annotations

import json
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from loguru import logger
from packaging.version import InvalidVersion, Version

from pai.common.enums.device import DevicePlatform
from pai.core.lifecycle import Lifecycle
from pai.observability.tracer import get_tracer
from pai.plugins.manifest import PluginManifest
from pai.plugins.manifest_info import PluginInfo
from pai.plugins.manifest_install import load_manifest_file
from pai.plugins.packager import PluginPackager
from pai.plugins.store import PluginArtifactStore
from pai.version import RUNTIME_VERSION, Compatibility, check_compatibility, version_key

MANIFEST_FILENAME = "manifest.json"


#: Full manifests/infos kept warm for versions that are NOT the served one (older versions, on demand).
WARM_VERSIONS = 24


@dataclass(frozen=True)
class _Meta:
    """The few facts needed to pick a version without holding its manifest or package: read once at discovery."""

    plugin_id: str
    name: str
    version: str
    platform: str
    platforms: frozenset[str]
    architectures: frozenset[str]
    schema_version: int
    min_runtime: str | None
    min_app: str | None
    version_dir: Path
    manifest_path: Path


def _read_meta(manifest_path: Path, version_dir: Path, platform: str) -> _Meta:
    """The selection facts of one manifest, from its raw JSON (no model validation)."""
    DevicePlatform(platform)  # a folder that is not a platform is skipped
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    runtime = raw.get("runtime") or {}
    platforms = raw.get("platforms") or {}
    if platform not in platforms:
        raise ValueError(f"Platform {platform!r} is not declared by {raw.get('id')}")
    return _Meta(
        plugin_id=str(raw["id"]),
        name=str(raw.get("name", raw["id"])),
        version=str(raw["version"]),
        platform=platform,
        platforms=frozenset(str(k) for k in platforms),
        architectures=frozenset(str(a) for a in raw.get("architectures") or []),
        schema_version=int(raw["schemaVersion"]),
        min_runtime=runtime.get("minPaiVersion"),
        min_app=runtime.get("minAppVersion"),
        version_dir=version_dir,
        manifest_path=manifest_path,
    )


class _Entry:
    """One version of one plugin. The manifest and the catalog info are loaded on first use (see ``PluginRegistry``)."""

    __slots__ = ("info", "manifest", "meta")

    def __init__(self, meta: _Meta) -> None:
        self.meta = meta
        self.manifest: PluginManifest | None = None
        self.info: PluginInfo | None = None


class PluginRegistry(Lifecycle):
    name = "plugin_registry"
    """
        Discovers plugin manifests and stores in the plugin store.
        EVERY version found on disk is kept (`_versions`); the flat `_info`/`_manifests`/`_paths`
        maps and the capability registry point at the newest version this runtime can host.
        Older versions stay addressable because a device may still have them installed, and
        what that device can do is decided by the version it actually has. The registry is
        responsible for:
        - Discovering plugins in the plugins directory
        - Loading and validating plugin manifests
        - Registering plugin metadata in the registry
        - Resolving capabilities to plugins
        """

    def __init__(self, plugins_dir: Path, artifact_store: PluginArtifactStore, packager: PluginPackager) -> None:
        if isinstance(plugins_dir, str):
            plugins_dir = Path(plugins_dir)
        if not plugins_dir.exists():
            raise FileNotFoundError(f"Plugin directory does not exist: {plugins_dir}")
        if not plugins_dir.is_dir():
            raise NotADirectoryError(f"Plugin directory is not a directory: {plugins_dir}")
        self.plugins_dir = plugins_dir
        self.packager = packager
        self.artifact_store = artifact_store
        self._info: dict[str, PluginInfo] = {}
        self._manifests: dict[str, PluginManifest] = {}
        self._paths: dict[str, Path] = {}  # id -> plugin dir
        # plugin id -> version -> entry (all versions on disk)
        self._versions: dict[str, dict[str, _Entry]] = {}
        # entries (not served) whose manifest/info are currently loaded, oldest first: bounded by WARM_VERSIONS
        self._warm: OrderedDict[tuple[str, str], _Entry] = OrderedDict()
        self._served: set[tuple[str, str]] = set()  # (id, version) kept loaded: what the catalog serves
        # capability -> plugin ID -> PluginInfo
        self._capability_registry: dict[str, dict[str, PluginInfo]] = {}
        self._initialized = False

    # ── lifecycle ───────────────────────────────────────────────
    def is_initialized(self) -> bool:
        return self._initialized

    async def initialize(self) -> None:
        """Discover plugins and register them."""
        tracer = get_tracer()
        with tracer.span("plugin_registry.initialize"):
            await self.discover()
            self._initialized = True

    async def shutdown(self) -> None:
        """Clear all plugin registrations."""
        self._manifests.clear()
        self._capability_registry.clear()
        self._info.clear()
        self._paths.clear()
        self._versions.clear()
        self._warm.clear()
        self._served.clear()
        self._initialized = False
        logger.info("PluginRegistry: shutdown complete")

    # ── discovery ───────────────────────────────────────────────
    async def discover(self) -> None:
        """Discover all plugins under the plugins directory."""
        tracer = get_tracer()
        logger.info("Discovering plugins in '{}'", self.plugins_dir)
        async with tracer.span("plugin_registry.discover") as span:
            self._info.clear()
            self._manifests.clear()
            self._paths.clear()
            self._versions.clear()
            self._warm.clear()
            self._served.clear()
            self._capability_registry.clear()

            if not self.plugins_dir.exists():
                span.set_error(f"directory_not_found: {self.plugins_dir}")
                raise FileNotFoundError(f"Plugin directory does not exist: {self.plugins_dir}")

            discovered = 0
            skipped_non_server = 0
            failures: list[dict[str, str]] = []

            for plugin_dir in sorted(self.plugins_dir.iterdir()):
                try:
                    with tracer.span("plugin_registry.ingest_plugin", plugin_dir=plugin_dir.name):
                        if not plugin_dir.is_dir() or plugin_dir.name.startswith("."):
                            continue
                        self._ingest(plugin_dir)
                except Exception as exc:  # noqa: BLE001 - one bad plugin folder must not stop discovery; recorded
                    logger.warning("failed to ingest {}: {}", plugin_dir.name, exc)
                    failures.append({"plugin": plugin_dir.name, "error": str(exc)})

            self._rebuild_latest()
            span.set_attribute("registered", len(self._info))
            span.set_attribute("failures", failures)
            span.set_attribute(
                "capability_registry_size",
                len(self._capability_registry),
            )

            logger.info(
                "Plugin discovery complete: {} registered, {} skipped (non-server), {} failed, {} capabilities",
                discovered,
                skipped_non_server,
                len(failures),
                len(self._capability_registry),
            )

    def _ingest(self, plugin_dir: Path) -> None:
        for version_dir in sorted(plugin_dir.iterdir()):
            if not version_dir.is_dir() or version_dir.name.startswith("."):
                continue

            for platform_dir in sorted(version_dir.iterdir()):
                if not platform_dir.is_dir() or platform_dir.name.startswith("."):
                    continue

                manifest_path = platform_dir / MANIFEST_FILENAME

                if not manifest_path.is_file():
                    continue

                try:
                    meta = _read_meta(manifest_path, version_dir, platform_dir.name)
                    versions = self._versions.setdefault(meta.plugin_id, {})
                    if meta.version in versions:
                        raise ValueError(f"Duplicate plugin {meta.plugin_id}@{meta.version}")
                    # Only the facts that choose a version are kept (read from the raw JSON: full validation is the
                    # expensive part and happens when a version is actually loaded).
                    versions[meta.version] = _Entry(meta)
                except Exception as exc:  # noqa: BLE001 - one bad version must not hide the others; logged
                    # One bad version must not hide the plugin's other versions.
                    logger.warning(
                        "skipping {}/{}/{}: {}",
                        plugin_dir.name,
                        version_dir.name,
                        platform_dir.name,
                        exc,
                    )

    async def get_compatible_plugins(
        self,
        platform: str,
        architecture: str,
        app_version: str | None = None,
    ) -> list[PluginInfo]:
        """One entry per plugin for this platform: the newest version this runtime AND the
        given app can run. A plugin with no runnable version is still listed, flagged
        ``compatible=False`` with the reason, so the UI can explain instead of hiding it."""
        if not self._initialized:
            await self.initialize()
        out: list[PluginInfo] = []
        for versions in self._versions.values():
            ordered = sorted(versions.values(), key=lambda e: version_key(e.meta.version), reverse=True)
            ordered = [e for e in ordered if platform in e.meta.platforms and architecture in e.meta.architectures]
            if not ordered:
                continue
            for e in ordered:
                if self._meta_compatibility(e.meta, app_version).compatible:
                    if (info := self._try_info(e)) is not None:
                        out.append(info)
                    break
            else:
                reason = self._meta_compatibility(ordered[0].meta, app_version).reason
                if (info := self._try_info(ordered[0])) is not None:
                    out.append(info.model_copy(update={"compatible": False, "incompatibleReason": reason}))
        if not out:
            logger.warning(
                "No compatible plugins found for platform={} architecture={}",
                platform,
                architecture,
            )
        return out

    def _check_initialized(self) -> None:
        if not self._initialized:
            raise RuntimeError("PluginRegistry is not initialized")

    def get_plugin(self, plugin_id: str) -> PluginInfo | None:
        self._check_initialized()
        for p in self._info.values():
            if p.id == plugin_id:
                return p
        return None

    async def get_plugin_at_version(
        self, plugin_name: str, version: str, platform: str, architecture: str
    ) -> PluginInfo | None:
        if not self._initialized:
            await self.initialize()
        for versions in self._versions.values():
            e = versions.get(version)
            if (
                e is not None
                and e.meta.name == plugin_name
                and platform in e.meta.platforms
                and architecture in e.meta.architectures
            ):
                return self._try_info(e)
        return None

    async def get_latest_plugin(self, plugin_name: str, platform: str, architecture: str) -> PluginInfo | None:
        if not self._initialized:
            await self.initialize()
        candidates = [
            p
            for p in self._info.values()
            if p.name == plugin_name and platform in p.platforms and architecture in p.architectures
        ]
        if not candidates:
            return None
        latest = max(candidates, key=self._version_key)
        return latest

    @staticmethod
    def _version_key(p: PluginInfo) -> Version:
        try:
            return Version(p.version)
        except InvalidVersion:
            return Version("0.0.0")

    # ── lazy loading ────────────────────────────────────────────
    # Discovery keeps only a `_Meta` per version. The manifest is read, and the package built or verified, the first
    # time a version is asked for; the served (newest usable) version of each plugin stays loaded, the others are kept
    # warm up to WARM_VERSIONS and dropped oldest-first.

    def _manifest_of(self, e: _Entry) -> PluginManifest:
        if e.manifest is None:
            e.manifest = load_manifest_file(e.meta.manifest_path)
            self._touch(e)
        return e.manifest

    def _info_of(self, e: _Entry) -> PluginInfo:
        if e.info is None:
            manifest = self._manifest_of(e)
            artifact = self.packager.package(
                manifest=manifest, version_dir=e.meta.version_dir, platform=DevicePlatform(e.meta.platform)
            )
            e.info = manifest.to_info(
                packageUrl=self.artifact_store.url_for(artifact), checksum=artifact.checksum, size=artifact.size
            )
            self._touch(e)
            logger.debug("loaded {}@{} ({} bytes)", manifest.id, manifest.version, artifact.size)
        return e.info

    def _try_info(self, e: _Entry) -> PluginInfo | None:
        """The info of a version, or None (logged) when its manifest or package cannot be built."""
        try:
            return self._info_of(e)
        except Exception as exc:  # noqa: BLE001 - one bad version must not break the catalog; logged
            logger.warning("cannot load {}@{}: {}", e.meta.plugin_id, e.meta.version, exc)
            return None

    def _touch(self, e: _Entry) -> None:
        key = (e.meta.plugin_id, e.meta.version)
        if key in self._served:
            return
        self._warm[key] = e
        self._warm.move_to_end(key)
        while len(self._warm) > WARM_VERSIONS:
            _, old = self._warm.popitem(last=False)
            old.manifest = None
            old.info = None

    def ensure_package(self, artifact_path: str) -> bool:
        """Build the package behind a download URL path (``<id>/<version>/<platform>/package.tar.gz``) if it is missing."""
        parts = artifact_path.strip("/").split("/")
        if len(parts) < 3:  # noqa: PLR2004 - id/version/platform
            return False
        entry = self._versions.get(parts[0], {}).get(parts[1])
        if entry is None or entry.meta.platform != parts[2]:
            return False
        return self._try_info(entry) is not None

    def loaded_versions(self) -> int:
        """How many versions currently hold a manifest in memory (served + warm): for tests and the admin view."""
        return len(self._served) + len(self._warm)

    # ── latest / compatibility ──────────────────────────────────

    @staticmethod
    def entry_compatibility(
        manifest: PluginManifest,
        app_version: str | None = None,
    ) -> Compatibility:
        return check_compatibility(
            schema_version=manifest.schemaVersion,
            min_runtime=manifest.runtime.minPaiVersion,
            min_app=manifest.runtime.minAppVersion,
            runtime_version=RUNTIME_VERSION,
            app_version=app_version,
        )

    def _meta_compatibility(self, meta: _Meta, app_version: str | None = None) -> Compatibility:
        return check_compatibility(
            schema_version=meta.schema_version,
            min_runtime=meta.min_runtime,
            min_app=meta.min_app,
            runtime_version=RUNTIME_VERSION,
            app_version=app_version,
        )

    def _rebuild_latest(self) -> None:
        """Point the flat maps + capability registry at the newest runtime-compatible version."""
        self._info.clear()
        self._manifests.clear()
        self._paths.clear()
        self._capability_registry.clear()
        self._served.clear()
        for plugin_id in list(self._versions):
            versions = self._versions[plugin_id]
            chosen: _Entry | None = None
            usable = False
            while versions:
                ordered = sorted(versions.values(), key=lambda e: version_key(e.meta.version), reverse=True)
                good = [e for e in ordered if self._meta_compatibility(e.meta).compatible]
                candidate = (good or ordered)[0]
                usable = bool(good)
                if self._try_info(candidate) is not None:
                    chosen = candidate
                    break
                versions.pop(candidate.meta.version)  # its package cannot be built: as before, the version is skipped
            if chosen is None:
                self._versions.pop(plugin_id, None)
                continue
            self._served.add((plugin_id, chosen.meta.version))
            self._warm.pop((plugin_id, chosen.meta.version), None)
            manifest, info = self._manifest_of(chosen), self._info_of(chosen)
            self._info[plugin_id] = info
            self._manifests[plugin_id] = manifest
            self._paths[plugin_id] = chosen.meta.version_dir
            # None usable: still expose the newest so the catalog can say WHY it can't be installed,
            # but never advertise its capabilities to the planner.
            if not usable:
                logger.warning("{}: no version is compatible with runtime {}", plugin_id, RUNTIME_VERSION)
                continue
            for capability in manifest.capability_names:
                self._capability_registry.setdefault(capability, {})[plugin_id] = info

    # ── multi-version access ────────────────────────────────────

    def list_versions(self, plugin_id: str) -> list[PluginInfo]:
        """Every known version of a plugin, newest first."""
        entries = self._versions.get(plugin_id, {}).values()
        ordered = sorted(entries, key=lambda e: version_key(e.meta.version), reverse=True)
        return [info for e in ordered if (info := self._try_info(e)) is not None]

    def get_version_info(self, plugin_id: str, version: str | None) -> PluginInfo | None:
        if not version:
            return self._info.get(plugin_id)
        e = self._versions.get(plugin_id, {}).get(version)
        return self._try_info(e) if e else None

    def get_version_manifest(self, plugin_id: str, version: str | None) -> PluginManifest | None:
        """Manifest of a specific version (``None`` version = newest usable)."""
        if not version:
            return self._manifests.get(plugin_id)
        e = self._versions.get(plugin_id, {}).get(version)
        if e is None:
            return None
        try:
            return self._manifest_of(e)
        except Exception as exc:  # noqa: BLE001 - an unreadable manifest is "unknown version", logged
            logger.warning("cannot read the manifest of {}@{}: {}", plugin_id, version, exc)
            return None

    def get_catalog(self) -> list[PluginInfo]:
        return list(self._info.values())

    def get_info(self, plugin_id: str, version: str | None = None) -> PluginInfo | None:
        return self.get_version_info(plugin_id, version)

    def require_info(self, plugin_id: str) -> PluginInfo:
        info = self._info.get(plugin_id)
        if info is None:
            raise ValueError(f"plugin {plugin_id!r} not found")
        return info

    def get_manifest(self, plugin_id: str, version: str | None = None) -> PluginManifest | None:
        return self.get_version_manifest(plugin_id, version)

    def get_plugins_for_capability(
        self,
        capability: str,
        platform: str | None = None,
        architecture: str | None = None,
    ) -> list[PluginInfo]:

        providers = self._capability_registry.get(capability, {})

        plugins = list(providers.values())

        if platform is not None:
            plugins = [p for p in plugins if platform in p.platforms]

        if architecture is not None:
            plugins = [p for p in plugins if architecture in p.architectures]

        return plugins

    def get_all_manifests(self, user_id: str | None = None) -> list[PluginManifest]:
        return list(self._manifests.values())

    def get_all_capabilities(self) -> dict[str, list[str]]:
        return {capability: list(providers.keys()) for capability, providers in self._capability_registry.items()}

    def has_plugin(self, plugin_id: str, version: str) -> bool:
        if version is not None:
            return version in self._versions.get(plugin_id, {})
        return plugin_id in self._versions

    def has_capability(self, capability: str) -> bool:
        return capability in self._capability_registry
