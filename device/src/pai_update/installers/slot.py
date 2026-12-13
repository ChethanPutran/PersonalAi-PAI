"""Side-by-side install slots with an atomically switched ``current`` symlink (Linux app bundle, agent, registry
bundles) and the same idea for Python wheels in a private virtualenv (backend run from the CLI).

    <root>/<component>/slots/1.4.0/...        <- previous, kept for rollback
    <root>/<component>/slots/1.5.0/...        <- new
    <root>/<component>/current -> slots/1.5.0 <- the one and only thing activation changes (rename(2) is atomic)
"""

from __future__ import annotations

import os
import shutil
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path

from ..errors import InstallError
from ..models import Artifact, ComponentRelease
from ..verify import safe_extract_tar
from .base import Installer, run_command


def _dirname(component_id: str) -> str:
    return component_id.replace(":", "_")


class SlotInstaller(Installer):
    def __init__(self, root: Path, component_id: str, *, required_files: Sequence[str] = ()) -> None:
        self.base = Path(root) / _dirname(component_id)
        self.slots = self.base / "slots"
        self.current = self.base / "current"
        self.required_files = list(required_files)
        self.slots.mkdir(parents=True, exist_ok=True)

    # ---- queries ---------------------------------------------------------------------------------
    def slot_path(self, version: str) -> Path:
        return self.slots / version

    def current_path(self) -> Path | None:
        return self.current.resolve() if self.current.is_symlink() else None

    async def current_version(self) -> str | None:
        if not self.current.is_symlink():
            return None
        return os.path.basename(os.readlink(self.current))

    def adopt(self, version: str) -> None:
        """Make an already unpacked slot current (first run / migration of an existing install)."""
        self._switch(version)

    # ---- stage / activate / rollback ------------------------------------------------------------
    async def stage(self, release: ComponentRelease, artifact: Artifact, file: Path | None) -> None:
        if file is None:
            raise InstallError("no downloaded file to unpack")
        if artifact.format not in ("tar.gz", "registry.tar.gz"):
            raise InstallError(f"slot installer cannot unpack a {artifact.format} artifact")
        tmp = self.slots / f".stage-{release.version}-{uuid.uuid4().hex[:8]}"
        try:
            safe_extract_tar(file, tmp)
            await self._populate(tmp, release, artifact, file)
            for rel in self.required_files:
                if not (tmp / rel).exists():
                    raise InstallError(f"the package is missing {rel}")
            final = self.slot_path(release.version)
            if final.exists():
                if await self.current_version() == release.version:
                    raise InstallError(f"{release.version} is already the active version")
                shutil.rmtree(final)
            os.rename(tmp, final)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

    async def _populate(self, tmp: Path, release: ComponentRelease, artifact: Artifact, file: Path) -> None:
        """Hook for subclasses to add to the unpacked slot before the checks."""

    async def activate(self, release: ComponentRelease, previous: str | None) -> None:
        self._switch(release.version)

    async def rollback(self, to_version: str, from_version: str) -> None:
        self._switch(to_version)

    def _switch(self, version: str) -> None:
        target = self.slot_path(version)
        if not target.is_dir():
            raise InstallError(f"version {version} is not on disk")
        tmp = self.base / f"current.new-{uuid.uuid4().hex[:8]}"
        os.symlink(os.path.join("slots", version), tmp)
        os.replace(tmp, self.current)  # atomic

    async def cleanup(self, keep: set[str]) -> None:
        for p in self.slots.iterdir():
            if p.name.startswith(".stage-") or (p.is_dir() and p.name not in keep):
                shutil.rmtree(p, ignore_errors=True)


class VenvInstaller(SlotInstaller):
    """Installs a Python wheel (or a ``tar.gz`` holding ``wheels/``) into a private venv per version.

    The entry point to run is ``<current>/venv/bin/<script>``; the launcher resolves ``{current}``.
    """

    def __init__(
        self,
        root: Path,
        component_id: str,
        *,
        package: str,
        import_name: str | None = None,
        python: str = sys.executable,
        smoke: Sequence[str] | None = None,
        pip_args: Sequence[str] = (),
        pip_timeout: float = 1800,
    ) -> None:
        super().__init__(root, component_id)
        self.package = package  # the pip DISTRIBUTION name, e.g. ai_personal_agent
        self.import_name = import_name or package.replace("-", "_")  # the module to import in the smoke test
        self.python = python
        self.smoke = list(smoke) if smoke else ["{python}", "-c", f"import {self.import_name}"]
        self.pip_args = list(pip_args)
        self.pip_timeout = pip_timeout

    async def stage(self, release: ComponentRelease, artifact: Artifact, file: Path | None) -> None:
        if file is None:
            raise InstallError("no downloaded file to install")
        # Built at its FINAL path: a venv records absolute paths (script shebangs), so it must never be moved.
        final = self.slot_path(release.version)
        if final.exists():
            if await self.current_version() == release.version:
                raise InstallError(f"{release.version} is already the active version")
            shutil.rmtree(final)
        tmp = final
        work = self.slots / f".work-{uuid.uuid4().hex[:8]}"
        try:
            tmp.mkdir(parents=True)
            venv = tmp / "venv"
            rc, out = await run_command([self.python, "-m", "venv", str(venv)], timeout=300)
            if rc != 0:
                raise InstallError(f"could not create a virtualenv: {out[-400:]}")
            py = str(venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
            if artifact.format == "wheel":
                spec: list[str] = [str(file)]
            elif artifact.format == "tar.gz":
                safe_extract_tar(file, work)
                # OFFLINE: only the signed wheelhouse; nothing may come from PyPI or a PIP_INDEX_URL
                spec = [
                    "--no-index",
                    "--only-binary=:all:",
                    "--find-links",
                    str(work / "wheels"),
                    f"{self.package}=={release.version}",
                ]
            else:
                raise InstallError(f"venv installer cannot use a {artifact.format} artifact")
            rc, out = await run_command(
                [py, "-m", "pip", "install", "--no-input", "--disable-pip-version-check", *self.pip_args, *spec],
                timeout=self.pip_timeout,
            )
            if rc != 0:
                raise InstallError(f"pip install failed: {out[-600:]}")
            rc, out = await run_command([a.replace("{python}", py) for a in self.smoke], timeout=120)
            if rc != 0:
                raise InstallError(f"smoke test failed: {out[-600:]}")
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(work, ignore_errors=True)
