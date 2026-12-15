"""Typed, immutable representation of a plugin manifest.

This replaces the dataclass-based `PluginManifest.from_dict` parser.
Every field name matches the JSON key verbatim (camelCase), so there
is no alias magic and no legacy shim.

Layers of validation (all raise `pydantic.ValidationError`):
  • field types + required fields
  • `required ⊆ properties` for parameters (recursive)
  • duplicate capability ids
  • `kind` ↔ `deviceTypes` consistency
  • `type` ↔ language consistency
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from pai.common.enums.permission import ConsentScope, RiskLevel
from pai.common.enums.task import TaskType
from pai.common.task_controls import TaskControls

from .manifest_enums import (
    PreconditionType,
    RuntimeKind,
)

# ---------------------------------------------------------------------------
# Base configs
# ---------------------------------------------------------------------------

_STRICT = ConfigDict(
    extra="forbid",
    frozen=True,
    str_strip_whitespace=True,
    populate_by_name=True,
)

_OPEN = ConfigDict(
    extra="allow",  # preserves unknown JSON Schema keywords verbatim
    frozen=True,
    str_strip_whitespace=True,
    populate_by_name=True,
)


# ---------------------------------------------------------------------------
# Leaf models
# ---------------------------------------------------------------------------


class PlatformSpec(BaseModel):
    model_config = _STRICT

    artifact: str
    entrypoint: str
    # Native C/C++ libraries only: the C ABI the library implements. 2 is the only version (v1 is gone, see
    # design_docs/02_plugin_system/native_abi_v2.md). Required of a native plugin from schemaVersion 3 on.
    abiVersion: Literal[2] | None = None


class PluginRuntime(BaseModel):
    model_config = _STRICT

    kind: RuntimeKind
    nativeModule: str = Field(min_length=1)
    minPaiVersion: str | None = None  # oldest backend/runtime that can host this plugin
    minAppVersion: str | None = None  # oldest client app that can run it (device plugins)

    @model_validator(mode="after")
    def _check_versions(self) -> PluginRuntime:
        from pai.version import is_valid_version

        for f in ("minPaiVersion", "minAppVersion"):
            v = getattr(self, f)
            if v is not None and not is_valid_version(v):
                raise ValueError(f"runtime.{f} {v!r} is not a valid version")
        return self

    @property
    def is_server(self) -> bool:
        return self.kind is RuntimeKind.SERVER

    @property
    def is_device(self) -> bool:
        return self.kind is RuntimeKind.DEVICE


class Changelog(BaseModel):
    """What changed in THIS plugin version, shown to the user next to the Update button.

    Optional and purely informational: the capability add/remove diff shown in the UI is
    computed from the manifests themselves, so it can never disagree with what the plugin
    really exposes.
    """

    model_config = _STRICT

    summary: str = ""
    features: list[str] = Field(default_factory=list)
    fixes: list[str] = Field(default_factory=list)
    breaking: list[str] = Field(default_factory=list)


class Precondition(BaseModel):
    model_config = _STRICT

    type: PreconditionType
    field: str = Field(min_length=1)
    allowedRootsRef: str | None = None
    allowedPrefixesRef: str | None = None


class CapabilityParameter(BaseModel):
    """One parameter in a JSON Schema `properties` map.

    Extra JSON Schema keywords (`format`, `examples`, `$ref`, …) are
    preserved via `extra="allow"` so nothing is lost for prompt
    building.
    """

    model_config = _OPEN

    type: Literal[
        "string",
        "number",
        "integer",
        "boolean",
        "array",
        "object",
        "null",
    ]
    description: str | None = None
    default: Any = None
    enum: list[Any] | None = None
    properties: dict[str, CapabilityParameter] | None = None
    required: list[str] | None = None  # only for type="object"
    items: CapabilityParameter | None = None  # only for type="array"
    pattern: str | None = None
    # Traces show a placeholder instead of this parameter's value (text typed, file content...).
    sensitive: bool | None = None
    # "file": this parameter names a file on the executing device, so it can take a file from an earlier task
    # (task references, Phase 2). Never text. Declared in the manifest as `x-pai-kind: file`.
    pai_kind: Literal["file"] | None = Field(default=None, alias="x-pai-kind")
    minimum: float | None = None
    maximum: float | None = None
    minLength: int | None = Field(default=None, ge=0)
    maxLength: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check_structure(self) -> CapabilityParameter:
        if self.type == "object":
            if self.required is not None and self.properties is not None:
                missing = set(self.required) - set(self.properties)
                if missing:
                    raise ValueError(f"'required' references unknown nested properties: {sorted(missing)}")
        elif self.type != "object" and self.required:
            raise ValueError("'required' is only valid when type='object'")
        if self.type == "array" and self.items is None:
            raise ValueError("array parameter must declare 'items'")
        return self


class ParametersSchema(BaseModel):
    """The full `parameters` JSON Schema of a capability."""

    model_config = _OPEN

    type: Literal["object"] = "object"
    properties: dict[str, CapabilityParameter] = Field(default_factory=dict)
    required: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_required(self) -> ParametersSchema:
        missing = set(self.required) - set(self.properties)
        if missing:
            raise ValueError(f"'required' references unknown properties: {sorted(missing)}")
        return self


PostconditionType = Literal["not_empty", "has_field", "min_items", "one_of", "contains"]
SideEffects = Literal["none", "idempotent", "reversible", "irreversible"]


class Postcondition(BaseModel):
    """One deterministic check on a capability's RESULT, run by the backend after the device reports success
    (``pai.tasks.verification``). A failed check makes the task fail as ``verification_failed``. No regular
    expressions on purpose: a third-party manifest must not be able to cost the server time."""

    model_config = _STRICT

    type: PostconditionType
    path: str = ""  # JSON pointer into the result; "" = the whole result
    n: int | None = Field(default=None, ge=0, le=100000)  # min_items
    values: list[Any] | None = Field(default=None, max_length=50)  # one_of
    text: str | None = Field(default=None, min_length=1, max_length=200)  # contains
    message: str | None = Field(default=None, max_length=300)  # shown to the user when the check fails

    @model_validator(mode="after")
    def _check_fields(self) -> Postcondition:
        if self.path and not self.path.startswith("/"):
            raise ValueError("postcondition 'path' must be a JSON pointer starting with '/' (or empty)")
        needs = {"min_items": ("n", self.n), "one_of": ("values", self.values), "contains": ("text", self.text)}
        if self.type in needs and needs[self.type][1] is None:
            raise ValueError(f"postcondition '{self.type}' needs '{needs[self.type][0]}'")
        return self


class ResourceUse(BaseModel):
    """What one parameter of a capability names and how the capability uses it (PAI-ORCH-026).

    Lets the scheduler order two steps of one plan that would race on the same file. ``mode`` is `write` for anything
    that creates, changes or removes the thing. ``recursive`` / ``recursiveParam`` say the value is a directory whose
    whole subtree is used (always, or when the named boolean parameter of the call is true).
    """

    model_config = _STRICT

    param: str = Field(min_length=1, max_length=64)
    kind: Literal["path"] = "path"
    mode: Literal["read", "write"]
    recursive: bool = False
    recursiveParam: str | None = Field(default=None, min_length=1, max_length=64)


class CapabilitySpec(BaseModel):
    model_config = _STRICT

    id: str = Field(min_length=1)
    description: str
    risk: RiskLevel = RiskLevel.LOW
    requireConfirmation: bool = False
    retryable: bool = True  # False: never auto-retry/re-send (non-idempotent actions); manual retry still allowed
    # What a user may do once it is running: pause (needs the plugin to ack) / how cancel behaves.
    controls: TaskControls = Field(default_factory=TaskControls)
    # How the action runs: one_shot (returns a result), long_running (keeps going until done or
    # stopped: no deadline), stream (emits frames until stopped: no deadline). Declared here, NEVER
    # taken from the LLM's plan. `timeoutSeconds` (one_shot only) overrides the default deadline.
    taskType: TaskType = TaskType.ONE_SHOT
    timeoutSeconds: float | None = Field(default=None, gt=0, le=3600)
    # Broadest "remember my approval" a user may give for this action (once < session < always).
    # None = derived from `risk` (low/medium: always, high: session, critical: once). It can only
    # make the default STRICTER, never broader.
    maxGrantScope: ConsentScope | None = None
    confirmationReason: str | None = None
    confirmationPreview: dict[str, Any] | None = None
    precondition: Precondition | None = None
    permissions: list[str] = Field(default_factory=list)
    # Traces hide this capability's output (file content, contacts...). Parameters: `sensitive` on each one.
    sensitiveResult: bool = False
    # The shape of the result, so the planner can pass a field of it to a later task (`$ref` path) and a wrong path is
    # rejected while planning. Same JSON-Schema subset as a parameter. None = not declared (the result is not checked).
    outputSchema: CapabilityParameter | None = None
    # What the backend checks in the result before it calls the task a success (see Postcondition).
    postconditions: list[Postcondition] = Field(default_factory=list, max_length=20)
    # What running it again does. `irreversible` (sends, deletes, buys...): when the outcome is UNKNOWN (a timeout, a
    # lost connection) it is never re-sent automatically. None = not declared = today's behaviour.
    sideEffects: SideEffects | None = None
    # The capability needs a GPU: where `orchestration.resource_routing` is `on`, devices that report a free GPU are
    # preferred and devices that report none are penalized (never excluded). False = not declared.
    needsGpu: bool = False
    # Free memory (MiB) the capability needs to run well: where `orchestration.resource_routing` is `on`, a device whose
    # latest report shows less available memory is penalized (never excluded); a device that reported nothing is unknown,
    # not worse. None = not declared.
    minMemoryMb: int | None = Field(default=None, ge=1, le=1048576)
    # One plain sentence on how the user can undo what this capability did ("Delete the file it created."). Shown ONLY
    # when a later step of the same request failed, next to the step that already ran. Text for the user, never run.
    undoHint: str | None = Field(default=None, min_length=1, max_length=300)
    # The things this capability's parameters name and whether it reads or writes them. Where
    # `orchestrator.resource_locks` is on, two steps of one plan that conflict on one resource run in plan order.
    # Empty = unconstrained.
    resources: list[ResourceUse] = Field(default_factory=list, max_length=8)
    parameters: ParametersSchema = Field(default_factory=ParametersSchema)
    # Parameters of this capability's shared contract (``plugin_registry/contracts/<family>.json``) that THIS plugin does
    # not accept, instead of silently leaving them out or renaming them (PAI-ORCH-034 4.7). The device answers a call that
    # uses one with ``unsupported_parameter``; the planner sees the parameter marked as not available everywhere.
    # A name here must not also be declared in ``parameters``. Needs manifest schemaVersion 4.
    unsupported: list[Annotated[str, Field(min_length=1)]] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def _check_unsupported(self) -> CapabilitySpec:
        names = set(self.parameters.properties)
        both = sorted(names.intersection(self.unsupported))
        if both:
            raise ValueError(f"capability {self.id}: {both} are both declared and listed as unsupported")
        if len(set(self.unsupported)) != len(self.unsupported):
            raise ValueError(f"capability {self.id}: unsupported lists a name twice")
        return self

    @model_validator(mode="after")
    def _check_resources(self) -> CapabilitySpec:
        names = set(self.parameters.properties)
        for r in self.resources:
            bad = [n for n in (r.param, r.recursiveParam) if n is not None and n not in names]
            if bad:
                raise ValueError(f"capability {self.id}: resources names unknown parameter(s) {bad}")
        return self

    @model_validator(mode="before")
    @classmethod
    def _infer_risk(cls, data: Any) -> Any:
        """If `risk` is not explicit, derive it from confirmation + precondition."""
        if not isinstance(data, dict) or data.get("risk") is not None:
            return data
        needs = bool(data.get("requireConfirmation", False))
        has_pre = data.get("precondition") is not None
        d = dict(data)
        d["risk"] = (
            RiskLevel.HIGH.value if needs and has_pre else RiskLevel.MEDIUM.value if needs else RiskLevel.LOW.value
        )
        return d


# Resolve forward refs (CapabilityParameter is recursive)
CapabilityParameter.model_rebuild()
ParametersSchema.model_rebuild()
