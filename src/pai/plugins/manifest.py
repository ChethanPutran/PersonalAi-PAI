# ---------------------------------------------------------------------------
# Root model
# ---------------------------------------------------------------------------

"""The root `PluginManifest` model: identity, runtime, targeting, policy and capabilities of one plugin."""

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, model_validator

from pai.common.enums.device import DeviceArchitecture, DevicePlatform, DeviceType
from pai.common.enums.permission import PermissionResource
from pai.plugins.manifest_enums import PluginLanguage, RuntimeKind
from pai.plugins.manifest_models import (
    _STRICT,
    CapabilitySpec,
    Changelog,
    PlatformSpec,
    PluginRuntime,
)

if TYPE_CHECKING:
    from pai.plugins.manifest_info import PluginInfo


#: The one plugin C ABI the hosts load (design PAI-PLG-016), and the manifest schemaVersion from which a native
#: plugin must declare it.
NATIVE_ABI_VERSION = 2
NATIVE_ABI_MANIFEST_SCHEMA = 3
#: The manifest schemaVersion from which a capability may list ``unsupported`` parameters (PAI-ORCH-034 4.7).
UNSUPPORTED_PARAMETERS_MANIFEST_SCHEMA = 4


class PluginManifest(BaseModel):
    model_config = _STRICT

    # ── identity ────────────────────────────────────────────────
    schemaVersion: int = Field(ge=1)
    id: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9._-]*$")
    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    changelog: Changelog | None = None
    description: str = ""
    author: str = Field(min_length=1)
    license: str = Field(min_length=1)

    # ── runtime (where + how it's loaded) ───────────────────────
    type: PluginLanguage
    runtime: PluginRuntime

    # ── targeting ───────────────────────────────────────────────
    platforms: dict[DevicePlatform, PlatformSpec] = Field(default_factory=dict)
    architectures: list[DeviceArchitecture] = Field(default_factory=list)
    deviceTypes: list[DeviceType] = Field(default_factory=list)

    # ── policy ──────────────────────────────────────────────────
    permissions: list[PermissionResource] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    postInstall: list[list[str]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    # ── capabilities ────────────────────────────────────────────
    capabilities: list[CapabilitySpec] = Field(default_factory=list)
    configSchema: dict[str, Any] = Field(default_factory=dict)

    # ── validators ──────────────────────────────────────────────
    @model_validator(mode="after")
    def _finalize(self) -> "PluginManifest":
        from pai.version import MANIFEST_SCHEMA_MAX, is_valid_version

        if not is_valid_version(self.version):
            raise ValueError(f"version {self.version!r} is not a valid version (use e.g. 1.2.0)")
        if self.schemaVersion > MANIFEST_SCHEMA_MAX:
            # Parsed leniently elsewhere (so the catalog can show "needs a newer server"), but a
            # manifest from the future is never loaded as if we understood it.
            raise ValueError(
                f"schemaVersion {self.schemaVersion} is newer than this server supports (max {MANIFEST_SCHEMA_MAX})"
            )
        # kind ↔ deviceTypes
        if self.runtime.kind is RuntimeKind.SERVER:
            if "server" not in self.deviceTypes:
                raise ValueError("runtime.kind='server' requires 'server' in deviceTypes")
        else:
            if "server" in self.deviceTypes:
                raise ValueError("runtime.kind='device' must not include 'server' in deviceTypes")
        if not self.capabilities:
            raise ValueError(f"plugin {self.id!r} must declare at least one capability")
        # A native library must say which C ABI it speaks; the hosts load only ABI 2 (code abi_unsupported otherwise).
        if self.type == "native" and self.schemaVersion >= NATIVE_ABI_MANIFEST_SCHEMA:
            for name, spec in self.platforms.items():
                if spec.abiVersion != NATIVE_ABI_VERSION:
                    raise ValueError(f"native plugin {self.id!r}: platforms.{name}.abiVersion must be {NATIVE_ABI_VERSION}")

        # `unsupported` is a structure older readers do not know: they would accept the parameter and ignore the list.
        if self.schemaVersion < UNSUPPORTED_PARAMETERS_MANIFEST_SCHEMA:
            listing = sorted(c.id for c in self.capabilities if c.unsupported)
            if listing:
                raise ValueError(
                    f"capabilities {listing} list unsupported parameters: that needs schemaVersion "
                    f"{UNSUPPORTED_PARAMETERS_MANIFEST_SCHEMA} or newer"
                )

        # duplicate capability ids
        ids = [c.id for c in self.capabilities]
        if len(ids) != len(set(ids)):
            dupes = sorted({i for i in ids if ids.count(i) > 1})
            raise ValueError(f"duplicate capability ids: {dupes}")

        return self

    # ── convenience API (kept from the dataclass version) ───────
    @property
    def capability_names(self) -> list[str]:
        return [c.id for c in self.capabilities]

    @property
    def capability_schemas(self) -> dict[str, dict[str, Any]]:
        """Raw JSON Schema per capability — for LLM prompt building.

        Uses `model_dump()` which includes Pydantic `extra="allow"`
        fields, so every original JSON-Schema keyword is preserved.
        """
        return {
            c.id: {
                "description": c.description,
                "parameters": c.parameters.model_dump(exclude_none=True),
                **({"output": c.outputSchema.model_dump(exclude_none=True, by_alias=True)} if c.outputSchema else {}),
            }
            for c in self.capabilities
        }

    def get_capability(self, capability_id: str) -> CapabilitySpec | None:
        for c in self.capabilities:
            if c.id == capability_id:
                return c
        return None

    def validate_capability(self, capability_id: str) -> None:
        if capability_id not in self.capability_names:
            raise ValueError(f"Plugin {self.id!r} has no capability {capability_id!r} (has: {self.capability_names})")

    # ── legacy-shaped entry point kept for compatibility ────────
    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PluginManifest":
        return cls.model_validate(data)

    # ── catalog projection ──────────────────────────────────────
    def to_info(
        self,
        *,
        packageUrl: str | None = None,
        checksum: str | None = None,
        size: int = 0,
    ) -> "PluginInfo":
        """Project this manifest into the lightweight catalog view.

        Uses a deferred import so `manifest_models` does not depend on
        `manifest_info` at module-load time (which would create a
        circular import — `manifest_info` imports `manifest_models`).

        `packageUrl` / `checksum` / `size` are *not* manifest fields;
        they are supplied by the packager or registry that produced the
        tarball. Pass them here, or call `.with_packaging(...)` on the
        result.
        """
        from .manifest_info import PluginInfo

        return PluginInfo.from_manifest(
            self,
            packageUrl=packageUrl,
            checksum=checksum,
            size=size,
        )
