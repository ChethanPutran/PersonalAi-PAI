"""Installs plugin releases into the server's plugin registry folder.

A plugin release artifact is a ``registry.tar.gz`` holding exactly ``<plugin_id>/<version>/...``. Rules:

* A version folder that already exists is NEVER overwritten (released versions are immutable; ``pai-check-plugin-versions``
  enforces the same in CI). Identical content is accepted as "already installed".
* The new folder is extracted in a private staging dir, checked (id and version match the signed release; every
  platform manifest parses), then moved into place with one rename.
* Rollback removes only a version folder THIS updater added (marked with ``.pai-update``), so the previous version
  becomes the latest again; it never touches anything an admin put there.
* After a change the registry is re-scanned.
"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from packaging.version import InvalidVersion, Version

from pai_update.errors import InstallError
from pai_update.installers.base import Installer
from pai_update.models import Artifact, ComponentRelease
from pai_update.verify import safe_extract_tar

MARKER = ".pai-update"


def plugin_id_of(component_id: str) -> str:
    return component_id.split(":", 1)[1]


def installed_plugin_versions(registry_dir: Path) -> dict[str, str]:
    """{plugin folder id: newest semver folder}; folders that are not versions are ignored."""
    out: dict[str, str] = {}
    if not registry_dir.is_dir():
        return out
    for pdir in sorted(registry_dir.iterdir()):
        if not pdir.is_dir() or pdir.name.startswith("."):
            continue
        best: Version | None = None
        for vdir in pdir.iterdir():
            if vdir.is_dir() and not vdir.name.startswith("."):
                try:
                    v = Version(vdir.name)
                except InvalidVersion:
                    continue
                if best is None or v > best:
                    best = v
        if best is not None:
            out[pdir.name] = str(best)
    return out


class PluginRegistryInstaller(Installer):
    needs_download = True
    requires_restart = False

    def __init__(
        self,
        registry_dir: Path,
        component_id: str,
        rescan: Callable[[], Awaitable[None]],
        validate: Callable[[Path], None] | None = None,
    ) -> None:
        self.dir = Path(registry_dir)
        self.pid = plugin_id_of(component_id)
        self._rescan = rescan
        self._validate = validate
        self._staged: dict[str, Path] = {}
        self._work: Path | None = None

    async def current_version(self) -> str | None:
        return installed_plugin_versions(self.dir).get(self.pid)

    async def stage(self, release: ComponentRelease, artifact: Artifact, file: Path | None) -> None:
        if file is None:
            raise InstallError("no downloaded file to install")
        if artifact.format != "registry.tar.gz":
            raise InstallError(f"unsupported plugin artifact format {artifact.format}")
        work = self.dir / f".stage-{uuid.uuid4().hex[:8]}"
        try:
            await asyncio.to_thread(safe_extract_tar, file, work)
            src = work / self.pid / release.version
            tops = {p.name for p in work.iterdir()}
            if (
                tops != {self.pid}
                or not src.is_dir()
                or {p.name for p in (work / self.pid).iterdir()} != {release.version}
            ):
                raise InstallError(f"bundle must contain exactly {self.pid}/{release.version}")
            if not any(p.name == "manifest.json" for d in src.iterdir() if d.is_dir() for p in d.iterdir()):
                raise InstallError("bundle has no platform manifest.json")
            if self._validate:
                self._validate(src)
            self._staged[release.version] = src
            self._work = work
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise

    async def activate(self, release: ComponentRelease, previous: str | None) -> None:
        src = self._staged.pop(release.version, None)
        if src is None:
            raise InstallError("nothing staged")
        dest = self.dir / self.pid / release.version
        try:
            if dest.exists():
                if _same_tree(src, dest):
                    return  # already there, identical: nothing to do
                raise InstallError(
                    f"{self.pid} {release.version} already exists with different content "
                    f"(released versions are immutable; publish a new version)"
                )
            dest.parent.mkdir(parents=True, exist_ok=True)
            (src / MARKER).write_text(release.version, encoding="utf-8")
            src.rename(dest)
        finally:
            shutil.rmtree(self._work or src.parent.parent, ignore_errors=True)
        await self._rescan()

    async def rollback(self, to_version: str, from_version: str) -> None:
        bad = self.dir / self.pid / from_version
        if (bad / MARKER).is_file():
            shutil.rmtree(bad, ignore_errors=True)
        await self._rescan()

    async def health(self, release: ComponentRelease) -> bool:
        return (self.dir / self.pid / release.version).is_dir()

    async def cleanup(self, keep: set[str]) -> None:
        for stale in self.dir.glob(".stage-*"):
            shutil.rmtree(stale, ignore_errors=True)  # never touch version folders: they are history


def _tree_files(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file() and p.name != MARKER
    }


def _same_tree(a: Path, b: Path) -> bool:
    return _tree_files(a) == _tree_files(b)
