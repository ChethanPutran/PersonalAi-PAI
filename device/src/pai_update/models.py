"""The signed update manifest: what is published, per release channel.

Wire format (one file per channel, e.g. ``stable.json``):

    {"format": "pai-update-envelope/1",
     "payload": "<base64 of the manifest JSON bytes>",
     "signatures": [{"keyid": "...", "sig": "<base64 Ed25519 signature>"}]}

The signature covers ``DOMAIN + payload bytes`` (see ``crypto``), so the bytes that are verified are exactly the
bytes that are parsed. Whoever transports the file (GitHub, a mirror, the PAI backend) is NOT trusted.

Payload models ignore unknown fields so a newer publisher can add information without breaking older clients;
``schema_version`` is how an incompatible change is announced.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Dict, List, Literal, Optional

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .versioning import Channel, release_channel, require_version

SCHEMA_VERSION = 1            # payload schema this code understands
UPDATER_PROTOCOL = 1          # what a release's ``min_updater`` is compared with
ENVELOPE_FORMAT = "pai-update-envelope/1"

COMPONENT_ID = re.compile(r"^(app|backend|agent|(plugin|service):[a-z0-9][a-z0-9._-]{0,63})$")
SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
OCI_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")

ArtifactFormat = Literal["apk", "tar.gz", "wheel", "oci", "registry.tar.gz"]


class _Wire(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Artifact(_Wire):
    platform: str                               # android | linux | macos | windows | any | docker
    arch: str = "any"                           # any | x86_64 | arm64
    format: ArtifactFormat
    url: str = ""
    sha256: str = ""
    size: int = 0
    image: Optional[str] = None                 # oci: repository, pulled BY DIGEST
    digest: Optional[str] = None
    version_code: Optional[int] = None          # android versionCode

    @model_validator(mode="after")
    def _check(self) -> "Artifact":
        if self.format == "oci":
            if not self.image or not self.digest or not OCI_DIGEST.fullmatch(self.digest):
                raise ValueError("an oci artifact needs `image` and a `digest` like sha256:<64 hex>")
            return self
        if not self.url.startswith("https://"):
            raise ValueError("artifact url must be https://")
        if not SHA256_HEX.fullmatch(self.sha256):
            raise ValueError("artifact sha256 must be 64 lowercase hex characters")
        if self.size <= 0:
            raise ValueError("artifact size must be positive")
        return self

    def matches(self, platform: str, arch: str) -> bool:
        return self.platform in (platform, "any") and self.arch in (arch, "any")


class Changelog(_Wire):
    summary: str = ""
    features: List[str] = Field(default_factory=list)
    fixes: List[str] = Field(default_factory=list)
    breaking: List[str] = Field(default_factory=list)


class Rollout(_Wire):
    percent: int = Field(default=100, ge=0, le=100)
    salt: str = ""


class ComponentRelease(_Wire):
    id: str
    version: str
    channel: Channel
    released_at: Optional[datetime] = None
    min_updater: int = 1
    requires: Dict[str, str] = Field(default_factory=dict)       # component id -> PEP 440 specifier
    rollout: Rollout = Field(default_factory=Rollout)
    restart: Literal["required", "none"] = "required"
    changelog: Changelog = Field(default_factory=Changelog)
    artifacts: List[Artifact] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not COMPONENT_ID.fullmatch(v):
            raise ValueError(f"bad component id: {v!r}")
        return v

    @field_validator("version")
    @classmethod
    def _version(cls, v: str) -> str:
        require_version(v)
        return v

    @field_validator("requires")
    @classmethod
    def _requires(cls, v: Dict[str, str]) -> Dict[str, str]:
        for comp, spec in v.items():
            if not COMPONENT_ID.fullmatch(comp):
                raise ValueError(f"bad component id in requires: {comp!r}")
            try:
                SpecifierSet(spec)
            except InvalidSpecifier as exc:
                raise ValueError(f"bad version specifier for {comp}: {spec!r}") from exc
        return v

    @model_validator(mode="after")
    def _channel_matches_version(self) -> "ComponentRelease":
        if release_channel(self.version) != self.channel:
            raise ValueError(
                f"{self.id} {self.version} is labelled {self.channel.value} but its version says "
                f"{release_channel(self.version).value}")
        return self

    @property
    def kind(self) -> str:
        return self.id.split(":", 1)[0]

    def artifact_for(self, platform: str, arch: str) -> Optional[Artifact]:
        """Most specific artifact first: exact platform+arch, then arch-independent, then platform-independent."""
        best: Optional[Artifact] = None
        best_score = -1
        for a in self.artifacts:
            if not a.matches(platform, arch):
                continue
            score = (2 if a.platform == platform else 0) + (1 if a.arch == arch else 0)
            if score > best_score:
                best, best_score = a, score
        return best


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class UpdateManifest(_Wire):
    schema_version: int
    channel: Channel
    sequence: int = Field(gt=0)          # strictly increases with every published manifest of a channel
    generated_at: datetime
    expires_at: datetime
    repository: str = ""
    components: List[ComponentRelease] = Field(default_factory=list)

    @model_validator(mode="after")
    def _times(self) -> "UpdateManifest":
        self.generated_at, self.expires_at = _aware(self.generated_at), _aware(self.expires_at)
        if self.expires_at <= self.generated_at:
            raise ValueError("expires_at must be after generated_at")
        return self

    def releases_for(self, component_id: str) -> List[ComponentRelease]:
        rel = [c for c in self.components if c.id == component_id]
        return sorted(rel, key=lambda c: require_version(c.version), reverse=True)


class Signature(_Wire):
    keyid: str
    sig: str


class Envelope(_Wire):
    format: str
    payload: str
    signatures: List[Signature] = Field(default_factory=list)
