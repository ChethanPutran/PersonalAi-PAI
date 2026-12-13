"""Docker implementation of :class:`ServerProvider`, through the ``docker`` CLI (no new dependency).

Every container is started with a locked-down profile: no capabilities, no privilege escalation, CPU / memory /
process limits, no published ports, and NEVER the Docker socket or any backend secret. ``runtime`` (for example
``runsc``) swaps in a sandbox runtime. The CLI talks to ``docker_host`` (a restricted socket proxy in production)
or the local daemon.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
from collections.abc import Awaitable, Callable, Sequence

from loguru import logger

from .provider import ContainerSpec, ContainerState, ProviderError

_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")

Runner = Callable[[Sequence[str], dict[str, str]], Awaitable[tuple[int, str]]]


async def _run(argv: Sequence[str], env: dict[str, str]) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=300)
    return proc.returncode or 0, out.decode(errors="replace")


class DockerProvider:
    name = "docker"

    def __init__(
        self,
        *,
        docker: str = "docker",
        docker_host: str | None = None,
        network: str | None = None,
        runtime: str | None = None,
        enforce_disk_quota: bool = False,
        runner: Runner = _run,
    ) -> None:
        self._docker, self._network, self._runtime = docker, network, runtime
        self._disk_quota, self._runner = enforce_disk_quota, runner
        self._env = {**os.environ, **({"DOCKER_HOST": docker_host} if docker_host else {})}

    async def _docker_cmd(self, *args: str, check: bool = True) -> tuple[int, str]:
        code, out = await self._runner([self._docker, *args], self._env)
        if check and code != 0:
            raise ProviderError(_first_line(out) or f"docker {args[0]} failed")
        return code, out

    # ------------------------------------------------------------------ build the command
    def run_args(self, spec: ContainerSpec, env_file: str) -> list[str]:
        for label, value in (("container name", spec.name), ("volume name", spec.volume)):
            if not _SAFE.match(value):
                raise ProviderError(f"unsafe {label}: {value!r}")
        args = [
            "run",
            "-d",
            "--name",
            spec.name,
            "--restart",
            "no",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--cpus",
            f"{spec.cpus:g}",
            "--memory",
            f"{spec.memory_mb}m",
            "--memory-swap",
            f"{spec.memory_mb}m",
            "--pids-limit",
            str(spec.pids),
            "--mount",
            f"type=volume,source={spec.volume},target=/home/pai/.pai",
            "--add-host",
            "host.docker.internal:host-gateway",
            "--env-file",
            env_file,
        ]
        if self._disk_quota:
            args += ["--storage-opt", f"size={spec.disk_gb}g"]
        if self._runtime:
            args += ["--runtime", self._runtime]
        if self._network:
            args += ["--network", self._network]
        for k, v in sorted(spec.labels.items()):
            args += ["--label", f"{k}={v}"]
        return [*args, spec.image]

    # ------------------------------------------------------------------ ServerProvider
    async def start(self, spec: ContainerSpec) -> None:
        await self._docker_cmd("volume", "create", spec.volume)
        await self._docker_cmd("rm", "-f", spec.name, check=False)  # a stale one of the same name
        # The secrets go through a 0600 file, not argv (visible in `ps`), and the file is gone right after.
        try:
            fd, path = tempfile.mkstemp(prefix="pai-srv-", suffix=".env")
        except OSError as exc:
            raise ProviderError(f"cannot write the temporary environment file ({exc.strerror or exc})") from exc
        try:
            with os.fdopen(fd, "w") as f:
                f.write("".join(f"{k}={v}\n" for k, v in spec.env.items() if "\n" not in f"{k}{v}"))
            await self._docker_cmd(*self.run_args(spec, path))
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        logger.info("managed server container {} started (image {})", spec.name, spec.image)

    async def stop(self, container: str) -> None:
        await self._docker_cmd("stop", "-t", "15", container, check=False)
        await self._docker_cmd("rm", "-f", container, check=False)

    async def destroy(self, container: str, volume: str) -> None:
        await self.stop(container)
        code, out = await self._docker_cmd("volume", "rm", "-f", volume, check=False)
        if code != 0 and "No such volume" not in out:
            raise ProviderError(_first_line(out) or "could not remove the volume")

    async def state(self, container: str) -> ContainerState:
        code, out = await self._docker_cmd("inspect", "-f", "{{.State.Running}}", container, check=False)
        if code != 0:
            return ContainerState.MISSING
        return ContainerState.RUNNING if out.strip() == "true" else ContainerState.STOPPED

    async def sandbox(self) -> str | None:
        """The configured runtime if the daemon really has it installed, else None (never trust the setting alone)."""
        if not self._runtime:
            return None
        code, out = await self._docker_cmd("info", "--format", "{{json .Runtimes}}", check=False)
        if code != 0:
            return None
        try:
            return self._runtime if self._runtime in json.loads(out.strip() or "{}") else None
        except ValueError:
            return None

    async def logs(self, container: str, tail: int = 100) -> str:
        _, out = await self._docker_cmd("logs", "--tail", str(max(1, min(tail, 1000))), container, check=False)
        return out


def _first_line(text: str) -> str:
    for line in text.strip().splitlines():
        if line.strip():
            return line.strip()[:300]
    return ""
