"""``pai-provisioner``: the only process that holds the Docker socket.

The backend never talks to Docker. It asks this small service to run, stop and remove managed-server containers, and
this service decides what a container may look like: the image is fixed, limits are capped, names and volumes follow
one pattern, only four environment keys pass, and the hardening flags and the network come from here, not from the
request. A compromised backend therefore cannot ask for a privileged container, a host mount or another image.

Runs as its own container (docker/Dockerfile.provisioner), reachable only on the internal Docker network, with a
shared secret (``PAI_PROVISIONER_TOKEN``) on every call but ``/health``.
"""

from __future__ import annotations

import hmac
import os
import re
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from .docker_provider import DockerProvider
from .provider import ContainerSpec, ProviderError

NAME_RE = re.compile(r"^pai-srv-[0-9a-f]{16}$")
VOLUME_RE = re.compile(r"^pai-srv-[0-9a-f]{16}-data$")
MIN_MEMORY_MB = 256
MIN_PIDS = 32
MIN_TOKEN_CHARS = 24
SERVER_ID_RE = re.compile(r"^[0-9a-f]{16,64}$")
ALLOWED_ENV: frozenset[str] = frozenset(
    {"PAI_BACKEND_URL", "PAI_ENROLL_TOKEN", "PAI_DEVICE_TYPE", "PAI_DEVICE_NAME", "PAI_LOG_LEVEL"}
)
# The one agent setting an owner may choose is checked here too: a compromised backend must not smuggle anything else in.
_ENV_VALUE_RULES = {"PAI_LOG_LEVEL": re.compile(r"^(DEBUG|INFO|WARNING|ERROR)$")}


@dataclass(frozen=True)
class ProvisionerPolicy:
    image: str  # the one image a managed server may run
    max_cpus: float = 8.0
    max_memory_mb: int = 16384
    max_disk_gb: int = 100
    max_pids: int = 2048
    allowed_env: frozenset[str] = field(default=ALLOWED_ENV)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> ProvisionerPolicy:
        e = env if env is not None else os.environ
        return cls(
            image=e.get("PAI_PROVISIONER_IMAGE", "pai-device:latest"),
            max_cpus=float(e.get("PAI_PROVISIONER_MAX_CPUS", 8)),
            max_memory_mb=int(e.get("PAI_PROVISIONER_MAX_MEMORY_MB", 16384)),
            max_disk_gb=int(e.get("PAI_PROVISIONER_MAX_DISK_GB", 100)),
            max_pids=int(e.get("PAI_PROVISIONER_MAX_PIDS", 2048)),
        )

    def check(self, spec: SpecBody) -> ContainerSpec:
        problems = []
        if not NAME_RE.match(spec.name):
            problems.append("name")
        if not VOLUME_RE.match(spec.volume) or spec.volume != spec.name + "-data":
            problems.append("volume")
        if spec.image != self.image:
            problems.append("image")
        if not 0 < spec.cpus <= self.max_cpus:
            problems.append("cpus")
        if not MIN_MEMORY_MB <= spec.memory_mb <= self.max_memory_mb:
            problems.append("memory_mb")
        if not 1 <= spec.disk_gb <= self.max_disk_gb:
            problems.append("disk_gb")
        if not MIN_PIDS <= spec.pids <= self.max_pids:
            problems.append("pids")
        extra = sorted(set(spec.env) - self.allowed_env)
        if extra:
            problems.append("env: " + ", ".join(extra))
        for key, rule in _ENV_VALUE_RULES.items():
            if key in spec.env and not rule.match(spec.env[key]):
                problems.append(key)
        url = spec.env.get("PAI_BACKEND_URL", "")
        if url and not re.match(r"^https?://[^\s]+$", url):
            problems.append("PAI_BACKEND_URL")
        server = spec.labels.get("pai.server", "")
        if server and not SERVER_ID_RE.match(server):
            problems.append("label pai.server")
        if problems:
            raise HTTPException(422, "refused by the provisioner policy: " + "; ".join(problems))
        # Labels are ours: only the server id is taken from the request.
        labels = {"pai.managed": "true", **({"pai.server": server} if server else {})}
        return ContainerSpec(
            name=spec.name,
            volume=spec.volume,
            image=self.image,
            env=dict(spec.env),
            cpus=spec.cpus,
            memory_mb=spec.memory_mb,
            disk_gb=spec.disk_gb,
            pids=spec.pids,
            labels=labels,
        )


class SpecBody(BaseModel):
    name: str = Field(max_length=64)
    volume: str = Field(max_length=80)
    image: str = Field(max_length=200)
    env: dict[str, str] = Field(default_factory=dict, max_length=16)
    cpus: float
    memory_mb: int
    disk_gb: int
    pids: int
    labels: dict[str, str] = Field(default_factory=dict, max_length=16)


def create_provisioner_app(provider: Any, policy: ProvisionerPolicy, token: str) -> FastAPI:
    if not token or len(token) < MIN_TOKEN_CHARS:
        raise RuntimeError("PAI_PROVISIONER_TOKEN must be set (at least 24 characters; openssl rand -hex 32)")
    app = FastAPI(title="pai-provisioner", docs_url=None, redoc_url=None, openapi_url=None)

    def auth(authorization: str = Header(default="")) -> None:
        supplied = authorization[7:] if authorization.startswith("Bearer ") else ""
        if not hmac.compare_digest(supplied.encode(), token.encode()):
            raise HTTPException(401, "invalid provisioner token")

    def name_of(name: str) -> str:
        if not NAME_RE.match(name):
            raise HTTPException(404, "not a managed server container")  # we never touch anything else
        return name

    async def guarded(coro: Awaitable[Any]) -> Any:
        try:
            return await coro
        except ProviderError as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/info", dependencies=[Depends(auth)])
    async def info() -> dict[str, Any]:
        sandbox = getattr(provider, "sandbox", None)
        return {"sandbox": await guarded(sandbox()) if sandbox else None}

    @app.post("/v1/containers", dependencies=[Depends(auth)])
    async def start(spec: SpecBody) -> dict[str, str]:
        await guarded(provider.start(policy.check(spec)))
        return {"status": "started"}

    @app.post("/v1/containers/{name}/stop", dependencies=[Depends(auth)])
    async def stop(name: str) -> dict[str, str]:
        await guarded(provider.stop(name_of(name)))
        return {"status": "stopped"}

    @app.delete("/v1/containers/{name}", dependencies=[Depends(auth)])
    async def destroy(name: str, volume: str = Query(...)) -> dict[str, str]:
        if volume != name_of(name) + "-data":
            raise HTTPException(422, "the volume must be the container's own")
        await guarded(provider.destroy(name, volume))
        return {"status": "destroyed"}

    @app.get("/v1/containers/{name}/state", dependencies=[Depends(auth)])
    async def state(name: str) -> dict[str, str]:
        return {"state": str(await guarded(provider.state(name_of(name))))}

    @app.get("/v1/containers/{name}/logs", dependencies=[Depends(auth)])
    async def logs(name: str, tail: int = Query(100, ge=1, le=1000)) -> dict[str, str]:
        return {"logs": await guarded(provider.logs(name_of(name), tail))}

    return app


def main() -> None:  # pragma: no cover - process entry point
    import uvicorn

    env = os.environ
    provider = DockerProvider(
        network=env.get("PAI_PROVISIONER_NETWORK") or None,
        runtime=env.get("PAI_PROVISIONER_RUNTIME") or None,
        enforce_disk_quota=env.get("PAI_PROVISIONER_DISK_QUOTA", "").lower() in ("1", "true", "yes"),
    )
    app = create_provisioner_app(provider, ProvisionerPolicy.from_env(), env.get("PAI_PROVISIONER_TOKEN", ""))
    uvicorn.run(app, host=env.get("PAI_PROVISIONER_HOST", "0.0.0.0"), port=int(env.get("PAI_PROVISIONER_PORT") or 9000))
