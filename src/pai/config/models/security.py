"""Settings for authentication, authorization policies and encryption (the ``security:`` section)."""

from enum import StrEnum
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from pai.common.enums.permission import PermissionAction, PermissionResource, Role

#: Default lifetime of an admin-issued password reset code (minutes).
DEFAULT_PASSWORD_RESET_CODE_MINUTES = 30
#: Default and longest lifetime of an admin-issued invite code (days, PAI-SEC-016).
DEFAULT_INVITE_CODE_DAYS = 7
MAX_INVITE_CODE_DAYS = 90


class AuthenticationConfig(BaseModel):
    """Authentication configuration."""

    enabled: bool = Field(default=True)
    access_token_expire_minutes: int = Field(default=60)
    refresh_token_expiration_days: int = Field(default=7)
    algorithm: str = Field(default="HS256")
    # How long an admin-issued password reset code works (pai.security.password_reset, PAI-SEC-013).
    password_reset_code_minutes: int = Field(default=DEFAULT_PASSWORD_RESET_CODE_MINUTES, ge=5, le=24 * 60)
    # Admin accounts must turn on two-step verification before the admin API answers them (PAI-SEC-014). Off by
    # default; an admin without it gets 403 ``two_factor_setup_required`` until they set it up in their Settings.
    require_two_factor_for_admins: bool = Field(default=False)
    # Open self-registration (``POST /auth/register``). On by default (unchanged behaviour). Off = only the very first
    # account (the bootstrap admin) and holders of an admin-issued invite code (PAI-SEC-016) can register; everyone
    # else is created by an admin or refused (ISS-0098).
    allow_registration: bool = Field(default=True)
    # With open registration, an account created WITHOUT an invite code waits for an admin to approve it (Users page)
    # and cannot sign in until then (PAI-SEC-016). Off by default (unchanged behaviour). An invite code always works,
    # even while registration is closed.
    registration_approval: bool = Field(default=False)
    # How long an admin-issued invite code works unless the admin picks another lifetime (days).
    invite_code_days: int = Field(default=DEFAULT_INVITE_CODE_DAYS, ge=1, le=MAX_INVITE_CODE_DAYS)
    # DEPRECATED (ISS-0442): accept the long-lived login token as ``?token=`` in a WebSocket URL, where proxies and
    # access logs can record it. Clients PAI ships now send an ``Authorization`` header or a single-use 60-second
    # ``?ticket=`` (``POST /auth/stream-ticket``). On by default only so apps and device agents installed before
    # that keep connecting; turn it off once every client is updated. The SSE task stream never takes ``?token=``.
    allow_token_in_url: bool = Field(default=True)


class AuthorizationPolicy(StrEnum):
    """Authorization policies."""

    DEFAULT_POLICY = "default_policy"
    ADMIN_POLICY = "admin_policy"
    USER_POLICY = "user_policy"


class AuthorizationPolicyConfig(BaseModel):
    """Authorization policy configuration."""

    rules: dict[PermissionResource, list[PermissionAction]] = Field(default_factory=dict)


class DefaultAuthorizationPolicyConfig(BaseModel):
    """Default authorization policy configuration."""

    policy: str = Field(default=AuthorizationPolicy.DEFAULT_POLICY.value)


class RolePolicyConfig(BaseModel):
    """Role-based authorization policy configuration."""

    # `name` is accepted as an alias: the YAML used `name:` and it was silently ignored, which
    # collapsed every role into "user" (last one wins) and denied `execute` to everybody.
    model_config = ConfigDict(populate_by_name=True)
    role: Role = Field(default=Role.USER, validation_alias=AliasChoices("role", "name"))
    permissions: list[PermissionAction] = Field(default=[PermissionAction.READ, PermissionAction.WRITE])


class PolicyRuleConfig(BaseModel):
    """Declarative authorization rule. Populated fields are ANDed; list items are
    glob-matched and ORed; empty = wildcard. See security/policies/rules.py."""

    id: str
    effect: Literal["allow", "deny", "approval_required"]
    permissions: list[str] = Field(default_factory=list)  # e.g. "camera.*"
    capabilities: list[str] = Field(default_factory=list)
    plugins: list[str] = Field(default_factory=list)
    origins: list[str] = Field(default_factory=list)
    roles: list[str] = Field(default_factory=list)
    devices: list[str] = Field(default_factory=list)
    users: list[str] = Field(default_factory=list)
    min_risk: Literal["low", "medium", "high", "critical"] | None = None
    priority: int = 50
    reason: str = ""


class AuthorizationConfig(BaseModel):
    """Authorization configuration."""

    enabled: bool = Field(default=True)
    roles: list[RolePolicyConfig] = Field(
        default=[
            RolePolicyConfig(role=Role.USER, permissions=[PermissionAction.READ, PermissionAction.WRITE]),
            RolePolicyConfig(
                role=Role.ADMIN,
                permissions=[
                    PermissionAction.READ,
                    PermissionAction.WRITE,
                    PermissionAction.EXECUTE,
                    PermissionAction.MANAGE,
                ],
            ),
            RolePolicyConfig(role=Role.GUEST, permissions=[PermissionAction.READ]),
        ]
    )

    default_role: Role = Field(default=Role.USER)
    admin_role: Role = Field(default=Role.ADMIN)
    # How far an approval of keyboard/mouse actions may reach ("input" permission).
    #   once     every action asks again (the default: typing and clicking is the most powerful thing
    #            a plugin can do, and nothing it approved can be remembered)
    #   session  "approve for this session" may be offered (up to 8 hours; high-risk actions never get
    #            "always"). Lets an agent work without a prompt per click, after ONE explicit approval.
    # Camera control is not affected: it stays once-only whatever this says.
    input_grant_scope: Literal["once", "session"] = "once"
    # Hosts a plugin capability that declares the `network` permission may reach (a host name matches itself and its
    # sub-domains; "*" = any host). Empty (the default) = every such capability is denied. Used for both a `url`
    # parameter and a `host` (+ optional `port`) pair such as system_server `network.check` (ISS-0008).
    network_hosts: list[str] = Field(default_factory=list)
    # Fan-out limits (orchestration.task_foreach; ADR-0004). Security settings, not tuning: a plan may only ask for
    # LESS. Checked when the plan is made and again on the real list when it runs (a longer list fails, nothing starts).
    #   foreach_max_items        items one fan-out may run (the list is refused, never cut, when it is longer)
    #   foreach_max_concurrency  items of one fan-out running at once (inside the run's own step limit)
    #   foreach_max_per_plan     fan-out steps one plan may hold
    foreach_max_items: int = Field(default=20, ge=1, le=100)
    foreach_max_concurrency: int = Field(default=4, ge=1, le=16)
    foreach_max_per_plan: int = Field(default=2, ge=1, le=8)
    # The same for plans written as scripts (orchestration.plan_language; PAI-ORCH-044). How many rounds of a loop run
    # at once is foreach_max_concurrency.
    script_max_loops: int = Field(default=10, ge=1, le=40, description="Steps in loops one script plan may have.")
    script_max_calls: int = Field(
        default=100,
        ge=1,
        le=500,
        description="Calls the loops of one script plan may make together. More fail; the list is never cut.",
    )
    auth_policy: AuthorizationPolicy = Field(default=AuthorizationPolicy.DEFAULT_POLICY)
    rules: list[PolicyRuleConfig] = Field(default_factory=list)


class EncryptionConfig(BaseModel):
    """Encryption configuration."""

    algorithm: str = Field(default="AES-256-GCM")
    key_length: int = Field(default=32)  # 32 bytes for AES-256
    iv_length: int = Field(default=12)  # 12 bytes for GCM
    tag_length: int = Field(default=16)  # 16 bytes for GCM


#: Default number of days the security audit log is kept in the database.
DEFAULT_AUDIT_RETENTION_DAYS = 90


class AuditConfig(BaseModel):
    """The security audit log's database copy (PAI-SEC-014). Restart to change."""

    retention_days: int = Field(
        default=DEFAULT_AUDIT_RETENTION_DAYS,
        ge=1,
        le=3650,
        description="Days an audit event is kept in the database; older ones are deleted once a day.",
    )
    flush_seconds: float = Field(
        default=1.0,
        ge=0.1,
        le=60.0,
        description="Longest wait before recorded events are written to the database (they are written in batches).",
    )
    persist: bool = Field(
        default=True, description="Keep the audit log in the database. Off = memory only (cleared on restart)."
    )


class ScriptConfig(BaseModel):
    """What one script plan may cost (PAI-ORCH-043). The other bounds of a script are fixed: ``ScriptLimits``."""

    max_text_chars: int = Field(default=12_000, ge=1_000, le=50_000, description="Longest script, in characters.")
    max_operations: int = Field(
        default=200_000, ge=10_000, le=2_000_000, description="Work one evaluation of a script may do."
    )
    max_seconds: float = Field(
        default=1.0, ge=0.1, le=10.0, description="Seconds one evaluation of a script may take."
    )


class SecurityConfig(BaseModel):
    """Security configuration."""

    authentication: AuthenticationConfig = AuthenticationConfig()
    authorization: AuthorizationConfig = AuthorizationConfig()
    encryption: EncryptionConfig = EncryptionConfig()
    audit: AuditConfig = AuditConfig()
    script: ScriptConfig = Field(default=ScriptConfig(), description="Limits of script plans.")
