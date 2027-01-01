"""Consent models: permission-level consent records and capability/parameter-bound grants."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, overload
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from pai.common.enums.permission import ConsentScope
from pai.security.consent.binding import DEFAULT_BINDING, ParamBinding
from pai.utils.helpers import get_date


@dataclass
class ConsentRecord:
    """The pipeline's answer to "is this permission consented?" (one per permission check).

    Legacy permission-level consents are stored as these. A capability/parameter-bound GRANT
    (``ConsentGrant``) that covers the call is surfaced to the pipeline as an active record with
    ``grant_id`` set, so ApprovalPolicy / DefaultDeny work unchanged.
    """

    subject: str
    plugin_id: str | None
    permission: str | None
    granted: bool
    expires_at: datetime | None = None
    approval_required: bool = False
    created_at: datetime = field(default_factory=get_date)
    grant_id: str | None = None  # set when a ConsentGrant satisfied the check

    def __post_init__(self) -> None:
        if self.created_at is None:
            self.created_at = datetime.now(UTC)

    def active(self) -> bool:
        return self.granted and (self.expires_at is None or datetime.now(UTC) < self.expires_at)


@overload
def _aware(v: datetime) -> datetime: ...


@overload
def _aware(v: datetime | None) -> datetime | None: ...


def _aware(v: datetime | None) -> datetime | None:
    if v is not None and v.tzinfo is None:
        return v.replace(tzinfo=UTC)  # SQLite returns naive datetimes; we store UTC
    return v


class ParamPreview(BaseModel):
    """One parameter as shown to the person approving it (secrets already masked)."""

    name: str
    value_preview: str


class ConsentGrant(BaseModel):
    """A standing approval: "this user allowed <capability> on <device>" for a scope + binding.

    Always bound to (user_id, plugin_id, capability, device_id). SESSION grants are also bound
    to one session_id. The parameter binding decides how much of the call's parameters must
    match. ONCE approvals are never stored.
    """

    model_config = ConfigDict(frozen=False)

    id: str = Field(default_factory=lambda: uuid4().hex)
    user_id: str
    plugin_id: str
    capability: str
    device_id: str
    scope: ConsentScope  # SESSION | ALWAYS
    session_id: str | None = None
    binding: ParamBinding = DEFAULT_BINDING
    params_hash: str = ""  # '' for binding 'any'
    params_preview: list[ParamPreview] = Field(default_factory=list)
    risk: str = "low"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime
    granted_by: str
    last_used_at: datetime | None = None
    use_count: int = 0
    revoked_at: datetime | None = None

    def is_active(self, now: datetime | None = None) -> bool:
        now = now or datetime.now(UTC)
        return self.revoked_at is None and _aware(self.expires_at) > now

    def covers(
        self,
        *,
        user_id: str,
        plugin_id: str,
        capability: str,
        device_id: str,
        session_id: str | None,
        parameters: dict[str, Any] | None,
        now: datetime | None = None,
    ) -> bool:
        """Would this grant approve exactly this call right now? (the ONE matching rule)"""
        if not self.is_active(now):
            return False
        if (self.user_id, self.plugin_id, self.capability, self.device_id) != (
            user_id,
            plugin_id,
            capability,
            device_id,
        ):
            return False
        if self.scope == ConsentScope.SESSION and (not self.session_id or self.session_id != session_id):
            return False
        return self.binding.matches(self.params_hash, parameters)


class PlacePreview(BaseModel):
    """One line of the question for everything a script reads (PAI-ORCH-045, section 4.1)."""

    id: str = Field(description="What the answer names it by; only valid for this question")
    device_id: str
    device_name: str
    text: str = Field(description="A folder, a file, or what a tool gives: `logs of containers`")


class ConfirmationInfo(BaseModel):
    """What the person is asked to approve, and the choices the SERVER allows them."""

    capability: str
    plugin_id: str
    device_id: str
    risk: str
    parameters_summary: list[ParamPreview] = Field(default_factory=list)
    # A connected service only: the account and what an id in the parameters stands for, looked up by the server.
    # Clients then show these and every parameter.
    facts: list[ParamPreview] = Field(default_factory=list)
    allowed_scopes: list[ConsentScope] = Field(default_factory=lambda: [ConsentScope.ONCE])
    can_bind_params: bool = False
    default_binding: ParamBinding = DEFAULT_BINDING
    # Parameters any remembered approval must be tied to (shell: the command). Clients must not offer 'any'.
    required_binding_keys: list[str] = Field(default_factory=list)
    reason: str | None = None
    # Set when an agent is acting: the OTHER tools of that agent. The dialog may offer to approve them
    # together for this session (GrantRequest.agent_tools); the server decides which are allowed.
    agent_tools: list[str] = Field(default_factory=list)
    # The device the request came from (None: web / schedule / unknown). Only that device's app and
    # floating panel show this prompt; the device that merely executes it does not ask.
    requested_by_device: str | None = None
    # Parameters that hold text from untrusted content (web page, file, e-mail...). Non-empty: this run can only be
    # approved once; no remembered approval is offered or accepted (planning/taint.py).
    untrusted_inputs: list[str] = Field(default_factory=list)
    # True when an admin asks for approval each time this plugin is used (pai.plugins.policies): this run can only be
    # approved once; no remembered approval is offered or accepted.
    admin_asks_each_use: bool = False
    # Everything the script of this step wants to read. Not empty: approving with `places` answers for all its steps, this
    # run only. A client that does not know the field approves the one step, and the next one asks again.
    places: list[PlacePreview] = Field(default_factory=list)


class GrantRequest(BaseModel):
    """Body of POST /tasks/{id}/confirm (all optional; empty body = approve once)."""

    model_config = ConfigDict(extra="forbid")

    scope: ConsentScope = ConsentScope.ONCE
    binding: ParamBinding = DEFAULT_BINDING
    days: int | None = None  # ALWAYS only; default 90, max 365
    agent_tools: bool = False  # SESSION only: also approve the acting agent's other tools
    places: list[str] | None = None  # ids of `ConfirmationInfo.places` that may be read; the others are declined


class PreflightDecision(StrEnum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


class PreflightResult(BaseModel):
    decision: PreflightDecision
    reason: str = ""
    confirmation: ConfirmationInfo | None = None


class ConsentError(Exception):
    """A consent request the server refuses. ``status`` is the HTTP status to use."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status
