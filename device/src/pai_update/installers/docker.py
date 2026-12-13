"""Digest-pinned container updates, run by the ``pai-updater`` sidecar (the backend never replaces itself).

Only the image DIGEST from the signed manifest is ever pulled, so even though the sidecar can talk to Docker (which is
root-equivalent) it can only run images the release key signed for. Activation rewrites a small env file that the
compose file reads (``image: ${PAI_BACKEND_IMAGE:-pai-backend:local}``) and recreates that one service; rollback writes
the previous digest back.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from http import HTTPStatus
from pathlib import Path

import httpx

from ..errors import HealthCheckFailed, InstallError
from ..models import Artifact, ComponentRelease
from .base import Installer, run_command

Runner = Callable[..., Awaitable[tuple[int, str]]]


class DockerInstaller(Installer):
    needs_download = False
    requires_restart = False  # the service is recreated by activate() itself

    def __init__(
        self,
        *,
        service: str,
        image: str,
        compose_file: Path,
        env_file: Path,
        env_var: str = "PAI_BACKEND_IMAGE",
        base_env_files: Sequence[Path] = (),
        project_name: str | None = None,
        health_url: str | None = None,
        health_timeout: float = 120.0,
        docker: str = "docker",
        runner: Runner = run_command,
        http: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.service, self.image = service, image
        self.base_env_files, self.project_name = [Path(p) for p in base_env_files], project_name
        self.compose_file, self.env_file, self.env_var = Path(compose_file), Path(env_file), env_var
        self.meta_file = self.env_file.with_name(self.env_file.name + ".json")
        self.health_url, self.health_timeout = health_url, health_timeout
        self.docker, self._run, self._http, self._sleep = docker, runner, http, sleep
        self._staged: tuple[str, str] | None = None

    # ---- bookkeeping: {"current": {"version","digest"}, "previous": {...}} -----------------------
    def _meta(self) -> dict:
        try:
            return json.loads(self.meta_file.read_text())
        except (OSError, ValueError):
            return {}

    def _write(self, path: Path, text: str) -> None:
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:6]}")
        tmp.write_text(text)
        os.replace(tmp, path)

    async def current_version(self) -> str | None:
        return (self._meta().get("current") or {}).get("version")

    def _ref(self, digest: str) -> str:
        return f"{self.image}@{digest}"

    async def stage(self, release: ComponentRelease, artifact: Artifact, file: Path | None) -> None:
        if artifact.format != "oci" or not artifact.digest:
            raise InstallError("docker installer needs an oci artifact with a digest")
        rc, out = await self._run([self.docker, "pull", self._ref(artifact.digest)], timeout=1800)
        if rc != 0:
            raise InstallError(f"docker pull failed: {out[-400:]}")
        self._staged = (release.version, artifact.digest)

    async def activate(self, release: ComponentRelease, previous: str | None) -> None:
        staged = self._staged
        if not staged or staged[0] != release.version:
            raise InstallError("nothing staged for this version")
        meta = self._meta()
        meta["previous"] = meta.get("current")
        meta["current"] = {"version": release.version, "digest": staged[1]}
        await self._point_at(meta)
        await self._wait_healthy()

    async def rollback(self, to_version: str, from_version: str) -> None:
        meta = self._meta()
        prev = meta.get("previous")
        if not prev or prev.get("version") != to_version:
            raise InstallError(f"no record of version {to_version} to roll back to")
        meta["current"], meta["previous"] = prev, meta.get("current")
        await self._point_at(meta)
        await self._wait_healthy()

    async def _point_at(self, meta: dict) -> None:
        self._write(self.env_file, f"{self.env_var}={self._ref(meta['current']['digest'])}\n")
        self._write(self.meta_file, json.dumps(meta))
        rc, out = await self._run(
            [
                self.docker,
                "compose",
                "-f",
                str(self.compose_file),
                *(["-p", self.project_name] if self.project_name else []),
                *[a for p in self.base_env_files for a in ("--env-file", str(p))],  # base settings first, then ...
                "--env-file",
                str(self.env_file),  # ... the image pointer wins
                "up",
                "-d",
                "--no-deps",
                self.service,
            ],
            timeout=600,
        )
        if rc != 0:
            raise InstallError(f"docker compose up failed: {out[-400:]}")

    async def _wait_healthy(self) -> None:
        if not self.health_url:
            return
        deadline = time.monotonic() + self.health_timeout
        client = self._http or httpx.AsyncClient(timeout=5.0)
        try:
            while time.monotonic() < deadline:
                try:
                    if (await client.get(self.health_url)).status_code == HTTPStatus.OK:
                        return
                except httpx.HTTPError:
                    pass
                await self._sleep(2.0)
        finally:
            if self._http is None:
                await client.aclose()
        raise HealthCheckFailed(f"{self.service} did not become healthy within {self.health_timeout:.0f}s")

    async def cleanup(self, keep: set[str]) -> None:
        return None  # old images are left to `docker image prune`; they are the rollback path
