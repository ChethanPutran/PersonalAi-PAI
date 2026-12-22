"""``managed_servers:`` settings (pai.managed_servers): the cloud server PAI runs for a user in a Docker container."""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from pai.config.ports import default_backend_url, default_provisioner_url


class SizePreset(BaseModel):
    cpus: float = Field(gt=0, le=64)
    memory_mb: int = Field(ge=256, le=262144)
    disk_gb: int = Field(ge=1, le=4096)
    pids: int = Field(default=512, ge=32, le=65536)


def _default_presets() -> dict[str, SizePreset]:
    return {
        "small": SizePreset(cpus=1, memory_mb=2048, disk_gb=10),
        "medium": SizePreset(cpus=2, memory_mb=4096, disk_gb=20),
        "large": SizePreset(cpus=4, memory_mb=8192, disk_gb=40),
    }


class ManagedServersConfig(BaseModel):
    #: off by default: an operator turns the feature on once Docker and the image are in place
    enabled: bool = False
    #: ``docker``: this backend runs the ``docker`` CLI itself (development only: it needs the Docker socket).
    #: ``remote``: ask the ``pai-provisioner`` sidecar at ``provisioner_url``, the only holder of the socket (production).
    provider: Literal["docker", "remote"] = "remote"
    #: where the provisioner listens; unset = port ``PAI_PROVISIONER_PORT`` (its shared secret is ``PAI_PROVISIONER_TOKEN`` in .env)
    provisioner_url: str = Field(default_factory=default_provisioner_url)
    #: the device-agent image (docker/Dockerfile.device)
    image: str = "pai-device:latest"
    #: the backend's address AS THE CONTAINER SEES IT (host.docker.internal is mapped to the Docker host);
    #: unset = the published port, ``PAI_PORT``
    backend_url: str = Field(default_factory=default_backend_url)
    #: ``DOCKER_HOST`` for the provisioner (a restricted socket proxy in production); None = the local default
    docker_host: str | None = None
    #: an existing Docker network for the containers; None = Docker's default bridge
    network: str | None = None
    #: a sandbox runtime such as ``runsc`` (gVisor); None = Docker's default runtime. Plain Docker is not a
    #: sufficient boundary for hostile multi-tenant code: set this in production.
    runtime: str | None = None
    #: refuse to start any server unless a sandbox runtime (``runtime``, e.g. gVisor ``runsc``) is installed AND in use.
    #: Plain Docker shares the host kernel: turn this on before letting strangers run code.
    require_sandbox_runtime: bool = False
    #: compute quota: hours a user's server may RUN per calendar month (UTC); None = unlimited. An admin can set another
    #: value for one account. A running server is stopped when it reaches the limit and cannot be started again until
    #: the next month or a higher limit.
    default_monthly_hours_limit: float | None = Field(default=None, gt=0, le=744)
    #: pass ``--storage-opt size=`` (needs overlay2 on xfs with pquota; Docker refuses it elsewhere)
    enforce_disk_quota: bool = False
    presets: dict[str, SizePreset] = Field(default_factory=_default_presets)
    default_preset: str = "medium"
    #: stop a server after this long without work (its volume is kept); a user may pick another value in range
    default_idle_timeout_minutes: int = Field(default=30, ge=5, le=1440)
    max_idle_timeout_minutes: int = Field(default=1440, ge=5, le=10080)
    #: how long a starting server may take to connect before it is marked failed
    start_timeout_seconds: int = Field(default=180, ge=10, le=1800)
    #: how often idle servers are looked for
    check_interval_seconds: int = Field(default=60, ge=5, le=3600)

    @model_validator(mode="after")
    def _check(self) -> "ManagedServersConfig":
        if self.default_preset not in self.presets:
            raise ValueError(f"default_preset '{self.default_preset}' is not one of presets {sorted(self.presets)}")
        if not self.default_idle_timeout_minutes <= self.max_idle_timeout_minutes:
            raise ValueError("default_idle_timeout_minutes must not exceed max_idle_timeout_minutes")
        return self
