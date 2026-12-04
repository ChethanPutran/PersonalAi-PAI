"""Update settings shared by the backend (``update:`` in config.yaml) and the device agent (config file / env)."""
from __future__ import annotations

import json
from datetime import datetime
from importlib import resources
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .crypto import TrustStore
from .versioning import Channel, require_version

DEFAULT_ALLOWED_HOSTS = [
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
]


class InstallWindow(BaseModel):
    """Local-time hours in which an update may be INSTALLED (downloads are not limited). start == end means always."""
    model_config = ConfigDict(extra="forbid")
    start_hour: int = Field(default=2, ge=0, le=23)
    end_hour: int = Field(default=5, ge=0, le=23)

    def allows(self, now: datetime) -> bool:
        h = now.astimezone().hour
        if self.start_hour == self.end_hour:
            return True
        if self.start_hour < self.end_hour:
            return self.start_hour <= h < self.end_hour
        return h >= self.start_hour or h < self.end_hour          # wraps midnight, e.g. 22 -> 6


class ComponentPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    channel: Optional[Channel] = None          # None: the global channel
    auto_download: bool = True
    auto_install: bool = True
    pin: Optional[str] = None                  # exactly this version, never another
    max_version: Optional[str] = None          # never above this version
    managed_by: Literal["self", "external"] = "self"   # external: only reported (e.g. a Docker sidecar installs it)

    @field_validator("pin", "max_version")
    @classmethod
    def _v(cls, v: Optional[str]) -> Optional[str]:
        if v:
            require_version(v)
        return v or None


def builtin_trust() -> Dict[str, object]:
    try:
        raw = resources.files(__package__).joinpath("trusted_keys.json").read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError, FileNotFoundError):
        return {"keys": {}, "revoked": []}
    return {"keys": dict(data.get("keys") or {}), "revoked": list(data.get("revoked") or [])}


class UpdateSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    channel: Channel = Channel.STABLE
    repository: str = "ChethanPutran/PersonalAi-PAI"
    #: where the signed ``<channel>.json`` files live; default is the rolling ``update-manifests`` GitHub release
    manifest_base_url: Optional[str] = None
    check_interval_hours: float = Field(default=6.0, ge=0.05)
    jitter: float = Field(default=0.2, ge=0.0, le=0.9)       # +/- fraction of the interval, so a fleet does not stampede
    install_window: Optional[InstallWindow] = None
    confirm_timeout_seconds: int = Field(default=300, ge=10)  # a new version must prove itself healthy within this
    max_boot_attempts: int = Field(default=3, ge=1)           # unconfirmed starts before an automatic rollback
    confirm_after_seconds: int = Field(default=30, ge=0)      # no health probe supplied: surviving this long confirms
    keep_versions: int = Field(default=2, ge=2)               # installed versions kept on disk (current + previous)
    download_rate_limit_kbps: Optional[int] = Field(default=None, ge=1)
    allowed_hosts: List[str] = Field(default_factory=lambda: list(DEFAULT_ALLOWED_HOSTS))
    trusted_keys: Dict[str, str] = Field(default_factory=dict)    # key id -> base64 public key (added to the built-in ones)
    revoked_keys: List[str] = Field(default_factory=list)
    signature_threshold: int = Field(default=1, ge=1)
    components: Dict[str, ComponentPolicy] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _repo(self) -> "UpdateSettings":
        if self.manifest_base_url is None and self.repository.count("/") != 1:
            raise ValueError("repository must look like owner/name")
        if self.manifest_base_url is not None and not self.manifest_base_url.startswith("https://"):
            raise ValueError("manifest_base_url must be https://")
        return self

    @property
    def base_url(self) -> str:
        return (self.manifest_base_url or
                f"https://github.com/{self.repository}/releases/download/update-manifests").rstrip("/")

    def policy_for(self, component_id: str) -> ComponentPolicy:
        return self.components.get(component_id) or ComponentPolicy()

    def channel_for(self, component_id: str) -> Channel:
        return self.policy_for(component_id).channel or self.channel

    def channels_in_use(self, component_ids: List[str]) -> List[Channel]:
        return sorted({self.channel_for(c) for c in component_ids}, key=lambda c: c.rank)

    def trust_store(self) -> TrustStore:
        built = builtin_trust()
        keys = {**built["keys"], **self.trusted_keys}                       # type: ignore[dict-item]
        revoked = set(built["revoked"]) | set(self.revoked_keys)            # type: ignore[arg-type]
        return TrustStore(keys, revoked, self.signature_threshold)
