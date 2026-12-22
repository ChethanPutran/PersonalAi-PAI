"""Plugin loading + lifecycle for the device agent.

Two adapters are provided:

  * NativePluginAdapter — ctypes, for .so/.dll/.dylib artifacts (plugin C ABI v2, PAI-PLG-016)
  * PythonPluginAdapter — direct import, for .py artifacts
"""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import importlib.util
import inspect
import json
import logging
import os
import re
import shutil
import sys
import tarfile
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pai_device.blobs import (
    MAX_BLOB_BYTES,
    MAX_BLOBS_PER_RESULT,
    MAX_RESULT_BLOB_BYTES,
    MAX_RESULT_JSON_BYTES,
    BlobError,
    BlobStore,
    RawBlob,
)
from pai_device.manifest_schema import ManifestSchemaError, check_manifest_schema

logger = logging.getLogger(__name__)


# ============================================================================
# Adapters
# ============================================================================


class PluginAdapter(ABC):
    """Abstract plugin runtime.

    A concrete adapter is chosen per installed artifact by
    :func:`pick_adapter` based on file extension. Each adapter owns the
    full lifecycle of a single plugin:

      * :meth:`start` — load and initialise (may be slow, may do I/O).
      * :meth:`invoke` — run a capability and return its result. Adapters
        should serialise concurrent invocations via an internal lock
        unless they can guarantee their backend is reentrant.
      * :meth:`stop` — release resources.

    All three are coroutines so adapters can bridge to sync backends
    via ``asyncio.to_thread`` / ``run_in_executor`` if needed.
    """

    @abstractmethod
    async def start(self, manifest: dict[str, Any], artifact: Path, config: dict[str, Any]) -> None:
        """Load ``artifact`` and initialise the plugin with ``config``."""
        ...

    @abstractmethod
    async def invoke(self, capability: str, parameters: dict[str, Any]) -> Any:
        """Execute ``capability`` with ``parameters``; return any JSON-able value."""
        ...

    @abstractmethod
    async def stop(self) -> None:
        """Release plugin resources. Safe to call when not started."""
        ...


class _CBlob(ctypes.Structure):
    """pai_blob_t (plugin_registry/interface/c/pai_plugin_abi.h)."""

    _fields_ = [
        ("name", ctypes.c_char_p),
        ("mime_type", ctypes.c_char_p),
        ("data", ctypes.POINTER(ctypes.c_ubyte)),
        ("length", ctypes.c_size_t),
    ]


class _CResult(ctypes.Structure):
    """pai_result_t."""

    _fields_ = [
        ("json", ctypes.c_char_p),
        ("blobs", ctypes.POINTER(_CBlob)),
        ("blob_count", ctypes.c_size_t),
    ]


class _CModule(ctypes.Structure):
    """pai_plugin_module_t (ABI 2)."""


_CModule._fields_ = [
    ("abi_version", ctypes.c_int),
    ("name", ctypes.CFUNCTYPE(ctypes.c_char_p)),
    ("capabilities", ctypes.CFUNCTYPE(ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_size_t))),
    ("permissions", ctypes.CFUNCTYPE(ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_size_t))),
    ("invoke", ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(_CResult))),
    (
        "request_permissions",
        ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(ctypes.c_char_p), ctypes.c_size_t, ctypes.POINTER(_CResult)),
    ),
    ("free_result", ctypes.CFUNCTYPE(None, ctypes.POINTER(_CResult))),
]

PAI_PLUGIN_ABI_VERSION = 2
ABI_UNSUPPORTED = "abi_unsupported"
ABI_UNSUPPORTED_MESSAGE = (
    "This plugin was built for an older plugin interface (C ABI {found}); this app only runs ABI "
    f"{PAI_PLUGIN_ABI_VERSION}. Install a newer version of the plugin."
)


class PluginAbiError(RuntimeError):
    """A native library that does not speak the plugin C ABI this agent supports. ``code`` is ``abi_unsupported``."""

    code = ABI_UNSUPPORTED

    def __init__(self, found: object) -> None:
        super().__init__(f"{ABI_UNSUPPORTED}: " + ABI_UNSUPPORTED_MESSAGE.format(found=found))


class NativePluginAdapter(PluginAdapter):
    """Loads a native plugin library that speaks the plugin C ABI v2 (``plugin_registry/interface/c/pai_plugin_abi.h``).

    One JSON object goes in, one comes out, plus binary blobs that never travel inside the JSON. Blobs are stored as
    files in the device's blob folder and replaced in the result by a descriptor with the file's path (PAI-PLG-016).
    A library without ``pai_plugin_abi_version`` or with another version (every v1 library) is refused with the code
    ``abi_unsupported`` before any module call.
    """

    VERSION_SYM = "pai_plugin_abi_version"
    CREATE_SYM = "pai_plugin_module_create"
    DESTROY_SYM = "pai_plugin_module_destroy"

    def __init__(self, blob_store: BlobStore | None = None) -> None:
        # Populated by start(); all None until the library is loaded.
        self._lib: ctypes.CDLL | None = None
        self._module: Any = None  # POINTER(_CModule)
        self.blob_store = blob_store
        # Serialises invoke() calls: plugins may keep process-wide state (a camera, an X connection).
        self._lock = asyncio.Lock()

    async def start(self, manifest: dict[str, Any], artifact: Path, config: dict[str, Any]) -> None:
        """Load the library, check its ABI version, create the module."""
        logger.debug("Loading native plugin %s from %s", manifest.get("id"), artifact)
        lib = ctypes.CDLL(str(artifact))
        try:
            version_fn = getattr(lib, self.VERSION_SYM)
        except AttributeError:
            raise PluginAbiError("1 (no pai_plugin_abi_version symbol)") from None
        version_fn.argtypes = []
        version_fn.restype = ctypes.c_int
        found = version_fn()
        if found != PAI_PLUGIN_ABI_VERSION:
            raise PluginAbiError(found)
        create = getattr(lib, self.CREATE_SYM)
        create.argtypes = []
        create.restype = ctypes.POINTER(_CModule)
        module = create()
        if not module:
            raise RuntimeError(f"{self.CREATE_SYM} returned NULL for {manifest.get('id')}")
        if module.contents.abi_version != PAI_PLUGIN_ABI_VERSION:
            raise PluginAbiError(module.contents.abi_version)
        self._lib = lib
        self._module = module
        logger.info("Native plugin initialised: %s", manifest.get("id"))

    def describe(self) -> dict[str, Any]:
        """The module's own name, capabilities and permissions (the manifest stays authoritative)."""
        if self._module is None:
            raise RuntimeError("Plugin not started")
        mod = self._module.contents

        def names(fn: Any) -> list[str]:
            n = ctypes.c_size_t()
            ptr = fn(ctypes.byref(n))
            return [ptr[i].decode() for i in range(n.value)] if ptr else []

        return {
            "name": (mod.name() or b"").decode(),
            "abi_version": mod.abi_version,
            "capabilities": names(mod.capabilities),
            "permissions": names(mod.permissions),
        }

    def _call(self, capability: str, parameters: dict[str, Any]) -> tuple[int, bytes, list[RawBlob]]:
        """One blocking module call; copies everything out of plugin memory, then frees it once."""
        mod = self._module.contents
        out = _CResult()
        rc = mod.invoke(capability.encode(), json.dumps(parameters).encode(), ctypes.byref(out))
        try:
            raw = out.json or b""
            blobs: list[RawBlob] = []
            total = 0
            for i in range(out.blob_count if out.blobs else 0):
                b = out.blobs[i]
                total += b.length
                if b.length > MAX_BLOB_BYTES or total > MAX_RESULT_BLOB_BYTES or i >= MAX_BLOBS_PER_RESULT:
                    # Refuse before copying a huge buffer; check_blobs reports the code.
                    blobs.append(RawBlob((b.name or b"").decode(errors="replace"), "", b""))
                    raise BlobError("blob_too_large", "The plugin returned more data than a result may carry")
                data = ctypes.string_at(b.data, b.length) if b.length else b""
                blobs.append(RawBlob((b.name or b"").decode(), (b.mime_type or b"").decode(), data))
            return rc, raw, blobs
        finally:
            mod.free_result(ctypes.byref(out))

    async def invoke(self, capability: str, parameters: dict[str, Any]) -> Any:
        """Call the module and return its result object (blob references replaced by descriptors)."""
        if self._module is None:
            raise RuntimeError("Plugin not started")
        async with self._lock:
            try:
                rc, raw, blobs = await asyncio.to_thread(self._call, capability, parameters)
            except BlobError as err:
                return contract_failure(err.code, err.message)
        if len(raw) > MAX_RESULT_JSON_BYTES:
            return contract_failure("result_too_large", "The plugin returned more data than a result may carry")
        try:
            result = json.loads(raw.decode("utf-8", errors="replace")) if raw else None
        except ValueError:
            return contract_failure("device_error", "The plugin returned a result that is not valid JSON")
        if not isinstance(result, dict):
            return contract_failure("device_error", "The plugin did not return a result object")
        if rc != 0 or result.get("ok") is False:
            return contract_result({**result, "ok": False})
        try:
            if self.blob_store is None:
                if blobs:
                    return contract_failure("device_error", "This device has no folder for binary plugin results")
                return contract_result(result)
            return contract_result(self.blob_store.attach(result, blobs))
        except BlobError as err:
            return contract_failure(err.code, err.message)
        except OSError as err:
            logger.exception("could not store a plugin blob")
            return contract_failure(
                "device_error", f"Could not store the plugin's binary result: {err.strerror or err}"
            )

    async def stop(self) -> None:
        """Drop the module and the library (the library stays mapped in the process; ctypes cannot unload it)."""
        self._module = None
        self._lib = None
        logger.debug("Native plugin stopped")


# ---- Plugin result contract (plugin_registry/interface/CONTRACT.md) --------------------------------------------
# {"ok": true, ...} or {"ok": false, "error": "<snake_case_code>", "message": "...", "hint": "..."?}.
# Kept here (not imported from the backend): the device package imports nothing from `pai`.


def contract_failure(code: str, message: str, hint: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": False, "error": code, "message": message}
    if hint:
        out["hint"] = hint
    return out


def contract_result(result: Any) -> Any:
    """Make a Python plugin's return value follow the contract (dicts only; anything else is passed through)."""
    if not isinstance(result, dict):
        return result
    if "ok" not in result:
        return {"ok": True, **result}
    if result["ok"] is False or str(result["ok"]).lower() == "false":
        fixed = dict(result)
        fixed["ok"] = False
        if not fixed.get("error"):
            fixed["error"] = "failed"
        if not fixed.get("message"):
            fixed["message"] = "The action did not succeed"
        return fixed
    return result


class PythonPluginAdapter(PluginAdapter):
    """
    Loads a Python module and instantiates either:

        create_plugin(config) -> Plugin-like object
        Plugin(config)        -> Plugin-like object

    Plugin-like object must expose:

        invoke(capability: str, parameters: dict) -> Any
        shutdown() -> None          # optional
    """

    def __init__(self) -> None:
        # Populated by start(); all None until the module is imported.
        self._module = None
        self._plugin = None
        self._plugin_dir: Path | None = None
        # Serialises invoke() calls — user plugins are not required to be
        # reentrant.
        self._lock = asyncio.Lock()

    async def _install_dependencies(self, manifest: dict[str, Any]) -> None:
        """
        Concurrency caveat: two plugins with overlapping dep ranges can fight.
        If plugin A needs httpx<0.28 and plugin B needs httpx>=0.28, the second
        pip install downgrades or upgrades the shared site-packages, silently
        breaking the first. This is the strongest argument for eventually moving
        to per-plugin venvs (Part 2, Level 2). For now, keep plugin dep ranges
        non-overlapping and pin tightly.
        """
        deps: list[str] = list(manifest.get("dependencies") or [])
        # The manifest key is `postInstall` (manifest.schema.json); `post_install` is accepted for old callers.
        # Reading only the snake_case name silently skipped it, so Chromium for `browser` was never downloaded.
        post: list[list[str]] = list(manifest.get("postInstall") or manifest.get("post_install") or [])

        # Hash based idempotency: skip if we've already installed these deps
        # for this plugin directory. Delete this file (or bump the plugin
        # version) to force a re-install.
        marker = self._plugin_dir

        # inside _install_dependencies
        fingerprint = hashlib.sha256(json.dumps({"deps": deps, "post": post}, sort_keys=True).encode()).hexdigest()

        stamp = None
        if marker is not None:
            stamp = marker / ".deps-installed"
            if stamp.exists() and stamp.read_text().strip() == fingerprint:
                logger.info("Deps already installed for %s — skipping", marker)
                return

        # Install deps first, then run post_install scripts. If post_install fails,
        # we don't write the fingerprint, so the next agent restart will retry.
        if deps:
            await self._pip_install(deps)

        for argv in post:
            argv = [sys.executable if a in ("python", "python3") and i == 0 else a for i, a in enumerate(argv)]
            await self._run_streamed(argv, "post_install")

        # at the end, after post_install succeeds:
        if marker is not None and stamp is not None:
            stamp.write_text(fingerprint + "\n")
            logger.debug("Wrote dependency fingerprint to %s", stamp)

    async def _run_streamed(self, argv: list[str], label: str) -> None:
        """Run a subprocess, streaming each output line to the logger."""
        logger.info("%s: starting (%s)", label, " ".join(argv))
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        lines: list[str] = []
        assert proc.stdout is not None

        async for raw in proc.stdout:
            text = raw.decode(errors="replace").rstrip()
            if not text:
                continue
            lines.append(text)
            logger.info("  %s: %s", label, text)

        rc = await proc.wait()
        if rc != 0:
            raise RuntimeError(f"{label} failed ({rc}):\n" + "\n".join(lines[-40:]))
        logger.info("%s: done", label)

    async def _pip_install(self, deps: list[str]) -> None:
        """
        Install packages into the agent's own interpreter.

        uv-created venvs do not contain pip, so `python -m pip` fails there.
        Prefer `uv pip install --python <sys.executable>` — that targets the
        venv the agent is actually running in, without needing pip inside it.
        Fall back to the classic pip invocation for non-uv environments.
        """
        uv_path = shutil.which("uv")
        if uv_path:
            argv = [
                uv_path,
                "pip",
                "install",
                "--python",
                sys.executable,
                *deps,
            ]
        else:
            argv = [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-input",
                *deps,
            ]

        logger.info("Installing plugin deps: %s", deps)
        await self._run_streamed(argv, "pip")
        self._expose_user_site()

    @staticmethod
    def _expose_user_site() -> None:
        """pip falls back to the user site when site-packages is not writable (a non-root container).
        A directory created after the interpreter started is not on sys.path, so the plugin could not
        import what was just installed until the next restart: add it now."""
        import importlib
        import site

        try:
            user_site = site.getusersitepackages()
            if user_site and os.path.isdir(user_site) and user_site not in sys.path:
                site.addsitedir(user_site)
        except Exception:  # no usable user site: nothing to expose
            logger.debug("could not expose the user site", exc_info=True)
        importlib.invalidate_caches()

    async def start(self, manifest: dict[str, Any], artifact: Path, config: dict[str, Any]) -> None:
        """Install deps, import the entry module, and instantiate the plugin."""
        self._plugin_dir = artifact.parent
        logger.debug(
            "Starting python plugin %s from %s",
            manifest.get("id"),
            artifact,
        )

        # 1. install declared dependencies into the agent's interpreter
        await self._install_dependencies(manifest)

        # 2. locate + load the module
        runtime = manifest.get("runtime") or {}
        entry = runtime.get("entry_point") or "plugin.py"

        if artifact.suffix == ".py":
            plugin_path = artifact
        else:
            plugin_path = artifact.parent / entry
            if not plugin_path.exists():
                raise FileNotFoundError(f"Python entry not found: {plugin_path}")

        module_name = f"pai_device_plugin_{manifest['id'].replace('-', '_')}"
        spec = importlib.util.spec_from_file_location(module_name, plugin_path)

        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load {plugin_path}")

        self._module = importlib.util.module_from_spec(spec)
        # Register under sys.modules so pickling / introspection / relative
        # imports from within the plugin work.
        sys.modules[module_name] = self._module
        spec.loader.exec_module(self._module)

        if not hasattr(self._module, "create_plugin"):
            raise RuntimeError(
                f"{plugin_path} must expose create_plugin(config). "
                f"Found: {[n for n in dir(self._module) if not n.startswith('_')]}"
            )
        result = self._module.create_plugin(config)
        # Support both ``def create_plugin(...)`` and ``async def ...``.
        self._plugin = await result if hasattr(result, "__await__") else result
        logger.info("Python plugin initialised: %s", manifest.get("id"))

    async def invoke(self, capability: str, parameters: dict[str, Any]) -> Any:
        """Call ``plugin.invoke(capability, parameters)`` under the lock."""
        if self._plugin is None:
            raise RuntimeError("Plugin not started")
        async with self._lock:
            try:
                call = self._plugin.invoke
                if inspect.iscoroutinefunction(call):
                    result = await call(capability, parameters)
                else:
                    # A synchronous ``invoke`` (the documented reference interface) must not run on the event
                    # loop: it would stop heartbeats, pings, cancel frames and every other task for as long as it
                    # runs (ISS-0256). A worker thread keeps the loop free; a cancel or time limit then abandons
                    # the thread's result (a thread cannot be killed) instead of freezing the agent.
                    result = await asyncio.to_thread(call, capability, parameters)
                # A plain function may still hand back an awaitable.
                if hasattr(result, "__await__"):
                    result = await result
            except asyncio.CancelledError:
                raise
            except KeyError as exc:  # params["url"] on a missing parameter
                name = exc.args[0] if exc.args else "?"
                return contract_failure("missing_required_param", f"Missing required parameter: {name}")
            except Exception as exc:  # never throw across the plugin boundary
                logger.exception("python plugin %s failed", capability)
                return contract_failure("device_error", str(exc) or type(exc).__name__)
            return contract_result(result)

    async def stop(self) -> None:
        """Call ``plugin.shutdown()`` (if defined) and drop references."""
        if self._plugin is not None and hasattr(self._plugin, "shutdown"):
            try:
                r = self._plugin.shutdown()
                if hasattr(r, "__await__"):
                    await r
            except Exception:
                logger.exception("python plugin shutdown failed")
        self._plugin = None
        self._module = None
        logger.debug("Python plugin stopped")


def pick_adapter(artifact: Path, blob_store: BlobStore | None = None) -> PluginAdapter:
    """Choose a plugin adapter based on the artifact's file extension.

    * ``.so`` / ``.dylib`` / ``.dll`` → :class:`NativePluginAdapter`
    * ``.py``                          → :class:`PythonPluginAdapter`

    Raises :class:`RuntimeError` for any other extension.
    """
    suffix = artifact.suffix.lower()
    if suffix in (".so", ".dylib", ".dll"):
        return NativePluginAdapter(blob_store)
    if suffix == ".py":
        return PythonPluginAdapter()
    raise RuntimeError(f"Unsupported plugin artifact: {artifact}")


# ============================================================================
# Installed plugin record
# ============================================================================


#: Error code of a call that uses a parameter the plugin's manifest lists as ``unsupported`` (PAI-ORCH-034 4.7).
UNSUPPORTED_PARAMETER = "unsupported_parameter"


def unsupported_parameters(manifest: dict[str, Any], capability: str, parameters: dict[str, Any]) -> list[str]:
    """The parameters of this call that the plugin declares it does not accept (its capability's ``unsupported`` list).

    A shared capability (``files.read`` on a laptop, a phone and a server) has one contract; a platform that cannot honour
    one of its parameters lists it instead of silently ignoring it, so the call is refused with a clear error rather than
    run without the option the plan asked for.
    """
    for cap in manifest.get("capabilities") or []:
        if isinstance(cap, dict) and cap.get("id") == capability:
            listed = cap.get("unsupported") or []
            return sorted(name for name in parameters if name in listed)
    return []


def unsupported_parameter_failure(plugin_id: str, capability: str, names: list[str]) -> dict[str, Any]:
    """The failure result for :func:`unsupported_parameters` (the shape every plugin failure has)."""
    return {
        "ok": False,
        "error": UNSUPPORTED_PARAMETER,
        "message": f"{capability} on this device ({plugin_id}) does not support: {', '.join(names)}.",
        "hint": "Leave these parameters out, or run the step on a device whose plugin supports them.",
        "unsupported": names,
    }


@dataclass
class InstalledPlugin:
    """A plugin that has been installed on this device.

    ``manifest`` is the full plugin manifest from the registry; ``dir`` is
    the on-disk install directory (``plugin_root / id / version``);
    ``artifact`` is the actual file (library or script) inside that dir;
    ``adapter`` is populated lazily on first :meth:`DevicePluginManager.start`.
    """

    id: str
    version: str
    dir: Path
    manifest: dict[str, Any]
    artifact: Path
    sha256: str | None
    adapter: PluginAdapter | None = None
    capabilities: list[str] = field(default_factory=list)
    running: bool = False

    def __post_init__(self) -> None:
        # Capabilities in the manifest may be plain strings (newer format) or
        # dicts with an ``id``/``name`` (older format). Normalise to strings.
        if not self.capabilities:
            caps = self.manifest.get("capabilities") or []
            for c in caps:
                if isinstance(c, str):
                    self.capabilities.append(c)
                elif isinstance(c, dict):
                    cid = c.get("id") or c.get("name")
                    if cid:
                        self.capabilities.append(cid)


# ============================================================================
# Manager
# ============================================================================


_PATH_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")


def _check_path_component(what: str, value: str) -> None:
    """A plugin id or version is used as a folder name: refuse anything that could leave ``plugin_root``."""
    if not isinstance(value, str) or ".." in value or not _PATH_COMPONENT.fullmatch(value):
        raise ValueError(f"invalid {what}: {value!r}")


class DevicePluginManager:
    """Owns the installed plugin set + dispatch by capability."""

    def __init__(self, plugin_root: Path, blob_dir: Path | None = None) -> None:
        """Create a manager rooted at ``plugin_root``; native plugins store their binary results in ``blob_dir``.

        The directory is created if it does not exist. ``_plugins`` is the
        authoritative in-memory registry; ``_cap_index`` is a fast lookup
        from capability name to owning plugin id.
        """
        self.plugin_root = plugin_root
        self.plugin_root.mkdir(parents=True, exist_ok=True)
        self.blob_store = BlobStore(blob_dir) if blob_dir is not None else None
        self._plugins: dict[str, InstalledPlugin] = {}
        self._cap_index: dict[str, str] = {}
        # Serialises install / stop / uninstall so they cannot interleave.
        self._lock = asyncio.Lock()

    # -------- introspection --------

    def has(self, plugin_id: str) -> bool:
        """True if a plugin with this id is installed (regardless of running state)."""
        return plugin_id in self._plugins

    def is_running(self, plugin_id: str) -> bool:
        """True if the plugin is installed *and* currently started."""
        p = self._plugins.get(plugin_id)
        return bool(p and p.running)

    def list_ids(self) -> list[str]:
        """Return the ids of every installed plugin."""
        return list(self._plugins.keys())

    def list_all(self) -> list[InstalledPlugin]:
        """Return the full ``InstalledPlugin`` records."""
        return list(self._plugins.values())

    def find_by_capability(self, capability: str) -> InstalledPlugin | None:
        """Return the plugin that provides ``capability``, or None if none does."""
        pid = self._cap_index.get(capability)
        return self._plugins.get(pid) if pid else None

    # -------- lifecycle --------

    async def load_existing(self) -> None:
        """
        Rebuild in-memory state from disk on startup.

        Registers every on-disk plugin into the capability index, but
        does NOT start them. Startup policy is decided by the backend
        during the first _sync_once() — which knows what the user has
        enabled. This avoids the flap where load_existing() starts a
        plugin the sync loop then immediately stops (because
        enabled_on_device=False in the backend).
        """
        if not self.plugin_root.exists():
            return
        for plugin_dir in self.plugin_root.iterdir():
            if not plugin_dir.is_dir():
                continue
            for version_dir in plugin_dir.iterdir():
                manifest_path = version_dir / "manifest.json"
                if not manifest_path.exists():
                    continue
                try:
                    manifest = json.loads(manifest_path.read_text())
                    try:
                        check_manifest_schema(manifest)
                    except ManifestSchemaError as err:
                        logger.warning("Not loading %s: %s", version_dir, err)
                        continue
                    artifact = self._find_artifact(version_dir)
                    if artifact is None:
                        logger.warning("No artifact in %s", version_dir)
                        continue
                    plugin = InstalledPlugin(
                        id=manifest["id"],
                        version=manifest.get("version", version_dir.name),
                        dir=version_dir,
                        manifest=manifest,
                        artifact=artifact,
                        sha256=self._read_sha(version_dir),
                    )
                    self._register(plugin)
                    logger.info(
                        "Registered plugin from disk (not started): %s@%s",
                        plugin.id,
                        plugin.version,
                    )
                except Exception:
                    logger.exception("Failed to load plugin at %s", version_dir)

    async def install(
        self,
        plugin_id: str,
        version: str,
        manifest: dict[str, Any],
        artifact: Path,
        sha256: str | None,
    ) -> InstalledPlugin:
        """Move ``artifact`` into the plugin root and start the plugin.

        If a previous version is installed under the same id, it is stopped
        and forgotten first. The manifest and sha256 (when supplied) are
        persisted alongside the artifact so :meth:`load_existing` can
        rebuild state on restart.
        """
        check_manifest_schema(manifest)  # the backend filters too; the agent never trusts it alone
        _check_path_component("plugin id", plugin_id)  # both become folder names under plugin_root
        _check_path_component("plugin version", version)
        previous: InstalledPlugin | None = None
        was_running = False  # a failed upgrade restarts the old version only if it was running
        async with self._lock:
            if plugin_id in self._plugins:
                previous = self._plugins[plugin_id]
                was_running = previous.running
                logger.info(
                    "Replacing existing %s@%s with %s@%s",
                    plugin_id,
                    previous.version,
                    plugin_id,
                    version,
                )
                await self._stop_locked(plugin_id)
                self._forget(plugin_id)
            target_dir = self.plugin_root / plugin_id / version
            try:
                plugin = self._place(plugin_id, version, manifest, artifact, sha256, target_dir)
            except Exception:
                await self._roll_back(plugin_id, previous, target_dir, was_running)
                raise

        # Start outside the lock so a slow adapter (dep install, etc.) does
        # not block other lifecycle operations.
        try:
            await self.start(plugin_id)
        except Exception:
            async with self._lock:
                await self._roll_back(plugin_id, previous, target_dir, was_running)
            raise
        return plugin

    def _place(
        self,
        plugin_id: str,
        version: str,
        manifest: dict[str, Any],
        artifact: Path,
        sha256: str | None,
        target_dir: Path,
    ) -> InstalledPlugin:
        """Put the download in place, write its records and register it (not started)."""
        # The backend serves a plugin as a .tar.gz package (<platform>/<files>); unpack it and find the
        # library/script the manifest names. A bare artifact file (older backends, tests) is simply copied.
        target_dir.mkdir(parents=True, exist_ok=True)
        if tarfile.is_tarfile(artifact):
            target_artifact = self._unpack_package(artifact, target_dir, manifest)
        else:
            target_artifact = target_dir / artifact.name
            if artifact.resolve() != target_artifact.resolve():
                shutil.copy2(artifact, target_artifact)
        if artifact.resolve() != target_artifact.resolve():
            try:
                artifact.unlink()
            except OSError:
                # Non-fatal: leftover in _downloads will be overwritten.
                logger.debug("Could not remove temp artifact %s", artifact)

        (target_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
        if sha256:
            (target_dir / "sha256.txt").write_text(sha256)

        plugin = InstalledPlugin(
            id=plugin_id,
            version=version,
            dir=target_dir,
            manifest=manifest,
            artifact=target_artifact,
            sha256=sha256,
        )
        self._register(plugin)
        logger.info("Installed %s@%s at %s", plugin_id, version, target_dir)
        return plugin

    async def _roll_back(
        self, plugin_id: str, previous: InstalledPlugin | None, new_dir: Path, restart: bool
    ) -> None:
        """Undo a failed install or upgrade (ISS-0158): drop the new version and bring the old one back running.

        The caller holds ``_lock``. A first install that failed leaves nothing registered or on disk; an upgrade that
        failed restores the previous version exactly as it was (its folder is never touched by the new one).
        """
        await self._stop_locked(plugin_id)
        self._forget(plugin_id)
        if previous is None or new_dir.resolve() != previous.dir.resolve():
            shutil.rmtree(new_dir, ignore_errors=True)
        if previous is None:
            logger.warning("Install of %s failed and was removed", plugin_id)
            return
        previous.running = False
        previous.adapter = None
        self._register(previous)
        logger.warning("Upgrade of %s failed; restored %s", plugin_id, previous.version)
        if restart:
            try:
                await self.start(plugin_id)
            except Exception:
                logger.exception("Could not restart the restored %s@%s", plugin_id, previous.version)

    async def start(self, plugin_id: str) -> None:
        """Start an installed plugin if it is not already running.

        The adapter is lazily instantiated on first start, so a plugin
        loaded from disk but never started pays the cost of adapter
        construction only when it is actually needed.
        """
        plugin = self._plugins.get(plugin_id)
        if plugin is None or plugin.running:
            return
        if plugin.adapter is None:
            plugin.adapter = pick_adapter(plugin.artifact, self.blob_store)
        await plugin.adapter.start(plugin.manifest, plugin.artifact, config={})
        plugin.running = True
        logger.info("Plugin started: %s@%s", plugin.id, plugin.version)

    async def stop(self, plugin_id: str) -> None:
        """Stop a running plugin. No-op if not installed / not running."""
        async with self._lock:
            await self._stop_locked(plugin_id)

    async def _stop_locked(self, plugin_id: str) -> None:
        """Implementation of :meth:`stop`, assuming the caller holds ``_lock``."""
        plugin = self._plugins.get(plugin_id)
        if plugin is None or not plugin.running:
            return
        if plugin.adapter is not None:
            try:
                await plugin.adapter.stop()
            except Exception:
                logger.exception("stop failed for %s", plugin_id)
        plugin.running = False
        logger.info("Plugin stopped: %s@%s", plugin.id, plugin.version)

    async def uninstall(self, plugin_id: str) -> None:
        """Stop the plugin (if running) and remove its files from disk."""
        async with self._lock:
            plugin = self._plugins.get(plugin_id)
            if plugin is None:
                return
            await self._stop_locked(plugin_id)
            try:
                shutil.rmtree(plugin.dir.parent, ignore_errors=True)
            except Exception:
                logger.exception("Failed to remove %s", plugin.dir.parent)
            self._forget(plugin_id)
            logger.info("Plugin uninstalled: %s", plugin_id)

    async def shutdown(self) -> None:
        """Stop every running plugin. Called once during agent teardown."""
        for pid in list(self._plugins.keys()):
            await self.stop(pid)
            logger.info("Plugin shutdown: %s", pid)

    # -------- invoke --------

    async def invoke(self, capability: str, parameters: dict[str, Any]) -> Any:
        """Dispatch ``capability`` to the plugin that provides it.

        Raises :class:`RuntimeError` if no plugin provides the capability,
        the plugin is not running, or its adapter is missing.
        """
        plugin = self.find_by_capability(capability)
        if plugin is None:
            raise RuntimeError(f"No plugin provides '{capability}'")
        if not plugin.running:
            raise RuntimeError(f"Plugin '{plugin.id}' is not running")
        if plugin.adapter is None:
            raise RuntimeError(f"Plugin '{plugin.id}' has no adapter")
        refused = unsupported_parameters(plugin.manifest, capability, parameters)
        if refused:
            return unsupported_parameter_failure(plugin.id, capability, refused)
        return await plugin.adapter.invoke(capability, parameters)

    # -------- internal --------

    def _register(self, plugin: InstalledPlugin) -> None:
        """Add ``plugin`` to the registry and capability index."""
        self._plugins[plugin.id] = plugin
        for cap in plugin.capabilities:
            self._cap_index[cap] = plugin.id
        logger.debug(
            "Registered plugin %s with capabilities %s",
            plugin.id,
            plugin.capabilities,
        )

    def _forget(self, plugin_id: str) -> None:
        """Remove ``plugin_id`` from the registry and prune its capabilities."""
        plugin = self._plugins.pop(plugin_id, None)
        if plugin is None:
            return
        for cap in plugin.capabilities:
            if self._cap_index.get(cap) == plugin_id:
                self._cap_index.pop(cap, None)
        logger.debug("Forgot plugin %s", plugin_id)

    #: A plugin package is a few MB; anything far beyond this is a bomb, not a plugin.
    MAX_PACKAGE_BYTES = 512 * 1024 * 1024

    def _unpack_package(self, archive: Path, target_dir: Path, manifest: dict[str, Any]) -> Path:
        """Extract a plugin package into ``target_dir`` and return the artifact file inside it.

        Safe by construction: only regular files and directories, no absolute or ``..`` paths, no
        links (``filter="data"`` refuses them too), and a cap on the unpacked size. The artifact is the
        path the manifest names for its platform (``platforms.<p>.artifact``, e.g. ``linux/libx.so``);
        failing that, the first library/script found.
        """
        with tarfile.open(archive, "r:*") as tar:
            members = tar.getmembers()
            total = 0
            for m in members:
                name = Path(m.name)
                if name.is_absolute() or ".." in name.parts:
                    raise RuntimeError(f"unsafe path in plugin package: {m.name!r}")
                if not (m.isfile() or m.isdir()):
                    raise RuntimeError(f"unsupported entry in plugin package: {m.name!r}")
                total += max(m.size, 0)
            if total > self.MAX_PACKAGE_BYTES:
                raise RuntimeError("plugin package is too large to unpack")
            tar.extractall(target_dir, members=members, filter="data")

        root = target_dir.resolve()
        for spec in (manifest.get("platforms") or {}).values():
            rel = (spec or {}).get("artifact") if isinstance(spec, dict) else None
            if rel:
                candidate = (target_dir / rel).resolve()
                if candidate.is_file() and root in candidate.parents:
                    return candidate
        found = self._find_artifact(target_dir)
        if found is None:
            raise RuntimeError("no artifact found in the plugin package")
        return found

    def _find_artifact(self, version_dir: Path) -> Path | None:
        """Return the first supported artifact file found under ``version_dir``."""
        for suffix in (".so", ".dylib", ".dll", ".py"):
            for p in version_dir.rglob(f"*{suffix}"):
                return p
        return None

    def _read_sha(self, version_dir: Path) -> str | None:
        """Read the persisted ``sha256.txt`` under ``version_dir``, if present."""
        f = version_dir / "sha256.txt"
        return f.read_text().strip() if f.exists() else None
