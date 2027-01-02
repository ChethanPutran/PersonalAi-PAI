"""SQLAlchemy ORM models for every table PAI stores in its main database (chat, tasks, devices, plugins, users, ...)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from pai.common.enums.account import AccountStatus
from pai.storage.database import Base


def utc_now() -> datetime:
    return datetime.now(UTC)


# ====================================================
# Chat
# ===================================================


class ChatSessionModel(Base):
    __tablename__ = "chat_sessions"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(
        String(256),
        default="New chat",
        nullable=False,
    )
    message_count: Mapped[int] = mapped_column(
        Integer,
        default=0,
        nullable=False,
    )
    last_message_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSON,
        default=dict,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    messages: Mapped[list[ChatMessageModel]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="ChatMessageModel.created_at",
    )
    # The running summary of the turns older than the live window (PAI-MEM-008): deleted with the chat.
    summary: Mapped[SessionSummaryModel | None] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        uselist=False,
    )

    __table_args__ = (Index("ix_chat_sessions_user_last", "user_id", "last_message_at"),)


class DeletedSessionModel(Base):
    """A chat the user deleted (PAI-API-009): random ids only, no content. It keeps the chat's id from being used
    again, stops work that was still running from writing to it, and lets the purge be retried until it is complete."""

    __tablename__ = "deleted_sessions"

    session_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    ids: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)  # request, task and agent ids
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True, nullable=True)


class SessionSummaryModel(Base):
    """One guard-checked running summary per chat session (PAI-MEM-008). Data, never instructions."""

    __tablename__ = "session_summaries"

    session_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    covered_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # oldest messages folded in
    covered_through: Mapped[str | None] = mapped_column(String(128), nullable=True)  # id of the last one
    source_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    summary_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    session: Mapped[ChatSessionModel] = relationship(back_populates="summary")


class ChatMessageModel(Base):
    __tablename__ = "chat_messages"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(
        String(16),
        nullable=False,  # 'user' | 'assistant' | 'system'
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)

    # Populated only on assistant messages that ran a plan.
    plan_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str | None] = mapped_column(String(32), nullable=True)

    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSON,
        default=dict,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
        index=True,
    )

    session: Mapped[ChatSessionModel] = relationship(
        back_populates="messages",
    )


# =====================================================
# Users
# =====================================================


class RevokedLoginTokenModel(Base):
    """A login token ended by ``POST /auth/logout`` before it expired (pai.security.tokens.login_revocation, ISS-0443).
    Keyed by the token's ``jti``; the row is useless once ``expires_at`` (epoch seconds) has passed and is pruned."""

    __tablename__ = "revoked_login_tokens"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    expires_at: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)


class UserModel(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)

    email: Mapped[str] = mapped_column(
        String(256),
        unique=True,
        nullable=False,
        index=True,
    )
    hashed_password: Mapped[str] = mapped_column(String(256), nullable=False)

    is_admin: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
        index=True,
    )

    # Profile (settings page / apps). All optional.
    display_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)  # IANA, e.g. "Asia/Kolkata"
    locale: Mapped[str | None] = mapped_column(String(16), nullable=True)  # e.g. "en", "hi-IN"
    # What the user told us about themselves (likes, interests, style ...): pai.users.profile.Personalization
    personalization: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Monthly LLM spend limit in USD, set by an admin. NULL = the server default (llm_cost.default_user_limit_usd).
    usage_limit_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The user's own voice choices ({"voice": "<tts voice id>"}); NULL = the server's voice. See pai.voice.user_voice.
    voice_prefs: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Login tokens issued before this second (epoch) are dead: set by a password change or an admin reset
    # (pai.security.tokens.login_revocation). NULL/0 = no revocation yet.
    tokens_valid_after: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The current admin-issued password reset code: SHA-256 of "<id>:<code>" and its expiry (epoch seconds); both
    # NULL when there is none (pai.security.password_reset). The code itself is never stored.
    password_reset_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    password_reset_expires_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Two-step verification (pai.security.two_factor, PAI-SEC-014). The TOTP secret is stored encrypted with
    # SECURITY__ENCRYPTION_KEY; it is set while setting up (enabled_at NULL) and stays while on. enabled_at = epoch
    # second it was turned on (NULL = off). recovery = SHA-256 hashes of the unused recovery codes. last_step = the
    # last accepted 30-second step (a code is never accepted twice).
    two_factor_secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    two_factor_enabled_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    two_factor_recovery: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    two_factor_last_step: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # pai.common.enums.account.AccountStatus: "pending" = registered on a server that wants new accounts approved and
    # not approved yet; it cannot sign in and none of its tokens count (PAI-SEC-016). Existing rows are "active".
    status: Mapped[str] = mapped_column(String(16), default=AccountStatus.ACTIVE.value, nullable=False)
    # Wrong two-step codes at sign-in since the last right one, and until when (epoch) the code step is locked:
    # every 5th wrong code locks it, 5 minutes doubling up to 24 hours (ISS-0443). Kept here so a restart does not
    # hand a guesser a fresh budget.
    two_factor_failures: Mapped[int | None] = mapped_column(Integer, nullable=True)
    two_factor_locked_until: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    # ---- relationships ----
    plugins: Mapped[list[UserPluginModel]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    devices: Mapped[list[DeviceModel]] = relationship(
        back_populates="user",
    )


# =====================================================
# Devices
# =====================================================


class DeviceModel(Base):
    """
    Persistent device record.

    Mirrors what the in-memory DeviceRegistry holds, so devices survive
    backend restarts. This is what makes 'Device not found' go away after
    a reboot.
    """

    __tablename__ = "devices"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)

    name: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    device_type: Mapped[str] = mapped_column(String(64), default="unknown", nullable=False)
    platform: Mapped[str] = mapped_column(String(64), default="unknown", nullable=False)
    platform_version: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    os_version: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    architecture: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    hostname: Mapped[str] = mapped_column(String(256), default="", nullable=False)

    app_version: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    runtime_version: Mapped[str] = mapped_column(String(64), default="", nullable=False)

    status: Mapped[str] = mapped_column(String(32), default="offline", nullable=False)
    last_seen: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # NOT NULL, so the owner's deletion removes the device (SET NULL raised IntegrityError, ISS-0185). A database
    # created before this keeps the old rule; ``admin_delete_user`` unregisters the devices first either way.
    user_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    capabilities: Mapped[list[Any]] = mapped_column(JSON, default=list, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSON,
        default=dict,
        nullable=False,
    )

    # What the OWNER lets their OTHER devices (and scheduled/agent runs) do to this one.
    # Off by default: a device only accepts remote plugin installs / invocations once its user
    # turns the matching switch on. Enforced server-side and again on the device.
    allow_remote_install: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    allow_remote_invoke: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    # Gate B of live log channels: may lines of files on THIS device leave it? Off by default; owner only.
    allow_log_streaming: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    # Live terminal: may the owner open a shell on THIS device from the app / admin panel? Off by default; owner only.
    allow_terminal: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    # Resource reporting: may THIS device tell PAI its CPU / memory / battery / network figures (for the admin view and,
    # later, routing)? ON by default; the owner can turn it off (turning it off also deletes what was stored).
    allow_resource_reporting: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1", nullable=False)
    # Static hardware profile the device last reported ({"cpu_model", "cores", "ram_total", "gpus", ...}); None = never.
    resource_profile: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # What the device reported about its own folders ({"folders": {"downloads": "/abs", ...}, "volumes": [...]}),
    # advisory (design PAI-PLG-015); None = never reported.
    known_folders: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    known_folders_reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    # ---- relationships ----
    user: Mapped[UserModel | None] = relationship(back_populates="devices")
    plugins: Mapped[list[DevicePluginModel]] = relationship(
        back_populates="device",
        cascade="all, delete-orphan",
    )


class DevicePresenceEventModel(Base):
    """One online/offline TRANSITION of a device (append-only). Written by ``DeviceRepository`` whenever the stored
    status changes, so the admin panel can rebuild when a device was up and run load analysis over any period.
    ``reason`` says why: connected | disconnected | heartbeat_timeout | backend_restart | registered."""

    __tablename__ = "device_presence_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_id: Mapped[str] = mapped_column(String(128), ForeignKey("devices.id", ondelete="CASCADE"), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # "online" | "offline"
    reason: Mapped[str] = mapped_column(String(32), default="", server_default="", nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    __table_args__ = (Index("ix_device_presence_device_at", "device_id", "at"),)


class DeviceResourceSampleModel(Base):
    """One time bucket (default 5 minutes) of a device's resource figures: averages and peaks of the heartbeat samples
    that fell into it. Raw 20-second samples are never stored. Kept ``devices.resource_retention_days`` (default 10)."""

    __tablename__ = "device_resource_samples"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_id: Mapped[str] = mapped_column(String(128), ForeignKey("devices.id", ondelete="CASCADE"), nullable=False)
    bucket_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    samples: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Every figure is nullable: a device that cannot measure something leaves it empty (never a fake 0).
    cpu_avg: Mapped[float | None] = mapped_column(Float, nullable=True)
    cpu_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    mem_used_pct_avg: Mapped[float | None] = mapped_column(Float, nullable=True)
    mem_used_pct_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    disk_used_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    gpu_util_avg: Mapped[float | None] = mapped_column(Float, nullable=True)
    gpu_util_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    gpu_mem_used_pct_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_rx_bps_avg: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_tx_bps_avg: Mapped[float | None] = mapped_column(Float, nullable=True)
    rtt_ms_avg: Mapped[float | None] = mapped_column(Float, nullable=True)
    battery_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    battery_last: Mapped[float | None] = mapped_column(Float, nullable=True)
    charging: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # at the end of the bucket
    pai_cpu_avg: Mapped[float | None] = mapped_column(Float, nullable=True)
    pai_rss_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    tasks_running_max: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (Index("ux_device_resource_bucket", "device_id", "bucket_start", unique=True),)


class TrustedDeviceModel(Base):
    __tablename__ = "trusted_devices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String, index=True)
    device_id: Mapped[str] = mapped_column(String, index=True)
    trusted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
    )

    __table_args__ = (
        # A user trusts each device at most once
        {"sqlite_autoincrement": True},
    )


# =====================================================
# User plugins
# =====================================================


class UserPluginModel(Base):
    """
    Per-user plugin AUTHORIZATION and CONFIG.

    is_enabled means: "user X has authorized this plugin".
    It does NOT mean the plugin is installed on any particular device.

    metadata holds the user's plugin configuration (JSON).
    """

    __tablename__ = "user_plugins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    plugin_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)

    is_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSON,
        default=dict,
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    # ---- relationship ----
    user: Mapped[UserModel] = relationship(back_populates="plugins")

    __table_args__ = (UniqueConstraint("user_id", "plugin_id", name="uq_user_plugin"),)


class PluginAuditModel(Base):
    __tablename__ = "plugin_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String, index=True)
    device_id: Mapped[str] = mapped_column(String, index=True)
    source_device_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    task_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    capability: Mapped[str] = mapped_column(String(128), index=True)
    parameters_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    result_status: Mapped[str] = mapped_column(String(32))  # allowed|denied|confirmed|cancelled|completed|failed
    result_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    decision_reason: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        index=True,
    )


# =====================================================
# Schedules
# =====================================================


class ScheduleModel(Base):
    __tablename__ = "schedules"

    id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    user_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
    )
    target_device_id: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )

    title: Mapped[str] = mapped_column(String(255))
    body: Mapped[str | None] = mapped_column(Text, nullable=True)

    kind: Mapped[str] = mapped_column(String(16))
    fire_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    cron: Mapped[str | None] = mapped_column(String(100), nullable=True)
    interval_seconds: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")

    capability: Mapped[str] = mapped_column(
        String(128),
        default="system.notifications.show",
    )
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    catch_up: Mapped[str] = mapped_column(String(8), default="once")
    # How late (seconds) a missed fire may still run. NULL = no limit. See SchedulerService._fire.
    misfire_grace_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)

    enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        index=True,
    )
    last_fired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    next_fire_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    # ---- scheduled plugin calls: validation result, standing consent, last outcome ----
    # (Added after the first release: see pai.storage.migrations for the SQLite upgrade.)
    requires_consent: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="0",
    )
    risk: Mapped[str] = mapped_column(String(16), default="low", server_default="low")
    executor: Mapped[str | None] = mapped_column(String(32), nullable=True)
    consent_granted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    consent_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    consent_granted_by: Mapped[str | None] = mapped_column(String, nullable=True)
    # sha256 of (user, capability, canonical parameters, device): the consent is only valid
    # while the schedule still matches exactly what the user approved.
    consent_binding_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_run_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    last_run_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_run_said: Mapped[str | None] = mapped_column(Text, nullable=True)  # what a scheduled script printed
    last_task_id: Mapped[str | None] = mapped_column(String, nullable=True)

    __table_args__ = (Index("ix_schedules_due", "enabled", "next_fire_at"),)


# =====================================================
# Tasks
# =====================================================
class TaskModel(Base):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String, primary_key=True)

    # --- indexed query/sort columns (denormalized from payload) ---
    status: Mapped[str] = mapped_column(String(16), index=True)
    user_id: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    session_id: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    parent_task_id: Mapped[str | None] = mapped_column(
        String,
        index=True,
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
    )

    # --- full serialized Task — source of truth ---
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)

    # One (request, plan step) pair is one task: UNIQUE, NULL for tasks made without a key (several NULLs are allowed).
    idempotency_key: Mapped[str | None] = mapped_column(String, unique=True, index=True, nullable=True)

    # --- housekeeping ---
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
    )

    __table_args__ = (
        Index("ix_tasks_user_status", "user_id", "status"),
        Index("ix_tasks_status_created", "status", "created_at"),
    )


# =====================================================
# Plans
# =====================================================
class PlanModel(Base):
    """One plan the planner produced for a goal: the strategy, not the work (the work is in ``tasks``).

    A goal is a user request (``goal_id`` = its request id). It can have several plans: the stages of a staged
    request (``stage``, each pointing at the previous one through ``parent_plan_id``) and, later, replacement plans
    (``version``). Rows are never rewritten to hide history: a plan that stops being the current one gets another
    status, it is not deleted.
    """

    __tablename__ = "plans"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    goal_id: Mapped[str] = mapped_column(String, index=True)
    user_id: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    session_id: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    parent_plan_id: Mapped[str | None] = mapped_column(String, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    stage: Mapped[int] = mapped_column(Integer, default=1)
    kind: Mapped[str] = mapped_column(String(16), default="initial")  # initial | stage | replan
    status: Mapped[str] = mapped_column(
        String(16), index=True
    )  # created|executing|completed|failed|interrupted|cancelled|superseded
    goal: Mapped[str] = mapped_column(Text, default="")
    tasks: Mapped[list[Any]] = mapped_column(JSON)  # the planned steps (see pai.plans.record)
    outcome: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True
    )  # ids of completed / failed steps once it ended
    extra: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True
    )  # plan.metadata (pitfall codes ...), truncated flags
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))

    __table_args__ = (Index("ix_plans_user_status", "user_id", "status"),)


# Task attempts
# =====================================================
class TaskAttemptModel(Base):
    """What ONE attempt of a runtime task produced: its output (or error), who ran it and how it ended.

    ``tasks`` keeps the latest state of a task; this keeps every attempt, so "which task produced this input?",
    "why was it retried?" and "what can be reused after a restart?" have an answer. Outputs are capped
    (``output_truncated``); the hash is always kept, so a consumer can tell which version it read.
    """

    __tablename__ = "task_attempts"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid4()))
    task_id: Mapped[str] = mapped_column(String, index=True)  # the runtime task (tasks.id)
    request_id: Mapped[str] = mapped_column(String, index=True)  # the goal this attempt belongs to
    spec_id: Mapped[str | None] = mapped_column(String, nullable=True)  # the planned step's id within its plan
    stage: Mapped[int] = mapped_column(Integer, default=1)  # staged planning: 1 for the first plan of a request
    user_id: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    capability: Mapped[str | None] = mapped_column(String, nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=0)  # 0 = first try
    status: Mapped[str] = mapped_column(String(16))  # completed | failed
    failure_class: Mapped[str | None] = mapped_column(String(32), nullable=True)
    may_have_run: Mapped[bool] = mapped_column(Boolean, default=False)  # a timeout / lost device: outcome unknown
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    executor_id: Mapped[str | None] = mapped_column(String, nullable=True)
    device_id: Mapped[str | None] = mapped_column(String, nullable=True)
    output: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    output_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    output_bytes: Mapped[int] = mapped_column(Integer, default=0)
    output_truncated: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))

    __table_args__ = (Index("ix_task_attempts_request_spec", "request_id", "spec_id"),)


# =====================================================
# Prompt renders
# =====================================================
class PromptRenderModel(Base):
    __tablename__ = "prompt_renders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    prompt_id: Mapped[str] = mapped_column(String(128), index=True)
    prompt_version: Mapped[str] = mapped_column(String(32), index=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    user_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    rendered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
    )
    rendered_length: Mapped[int] = mapped_column(Integer)
    extra: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


# =====================================================
# Device plugins
# =====================================================


class DevicePluginModel(Base):
    """
    Per-device plugin INSTALLATION state.

    One row per (device_id, plugin_id). Updated when:
      - the backend sends plugin.install and the device confirms success
      - the device uninstalls a plugin
      - the device reports its installed set on connect (reconciliation)

    'enabled_on_device' means the .so is currently loaded by the host
    process on that device. It's independent of the user's is_enabled
    flag in user_plugins.
    """

    __tablename__ = "device_plugins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    device_id: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("devices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    plugin_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(64), nullable=False)

    is_installed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    enabled_on_device: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    artifact_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(512), nullable=True)

    # What the user has allowed ON THE DEVICE for this plugin, as the device last reported it:
    # {"screen": "granted" | "denied" | "pending"}. ADVISORY: the device re-checks before every invoke, so
    # this only lets the server say "not allowed on that device" early and stop offering the capability.
    # None / a missing key = unknown (never reported), which blocks nothing.
    permissions: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)
    permissions_reported_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # The user's CONFIGURATION of this plugin on this device (declared by the manifest's configSchema),
    # e.g. {"allowedPaths": [...], "deniedPaths": [...]}. Only keys the user changed; defaults come from
    # the schema. Validated by pai.plugins.config_schema before it is stored.
    config: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    installed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    # ---- relationship ----
    device: Mapped[DeviceModel] = relationship(back_populates="plugins")

    __table_args__ = (UniqueConstraint("device_id", "plugin_id", name="uq_device_plugin"),)


# =====================================================
# Consent grants ("allow for this session" / "always allow")
# =====================================================
class ConsentGrantModel(Base):
    """A standing approval. See pai.security.consent.models.ConsentGrant for the semantics."""

    __tablename__ = "consent_grants"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, index=True)
    plugin_id: Mapped[str] = mapped_column(String(128))
    capability: Mapped[str] = mapped_column(String(128))
    device_id: Mapped[str] = mapped_column(String(128))
    scope: Mapped[str] = mapped_column(String(16))
    session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    binding_mode: Mapped[str] = mapped_column(String(8), default="exact")
    binding_keys: Mapped[list[Any]] = mapped_column(JSON, default=list)
    params_hash: Mapped[str] = mapped_column(String(64), default="")
    params_preview: Mapped[list[Any]] = mapped_column(JSON, default=list)
    risk: Mapped[str] = mapped_column(String(16), default="low")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    granted_by: Mapped[str] = mapped_column(String)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    use_count: Mapped[int] = mapped_column(Integer, default=0)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_consent_lookup", "user_id", "plugin_id", "capability", "device_id"),)


class PluginOperationModel(Base):
    """One remote plugin install / uninstall, from request to outcome.

    The row is the single source of truth for "what is happening to plugin P on device D":
    the device reports progress frames, the server moves ``status`` forward (never back) and
    pushes every change to the user's connected devices, so no client has to poll.
    """

    __tablename__ = "plugin_operations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    device_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    plugin_id: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # install | uninstall
    # requested | delivered | downloading | verifying | installing | awaiting_permission
    #   | succeeded | failed
    status: Mapped[str] = mapped_column(String(24), default="requested", nullable=False, index=True)
    requested_by_device: Mapped[str | None] = mapped_column(String(128), nullable=True)

    error_code: Mapped[str | None] = mapped_column(String(48), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)  # plain words, for the user
    error_hint: Mapped[str | None] = mapped_column(Text, nullable=True)  # what to do about it
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)  # raw text, for logs/support

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_plugin_op_target", "device_id", "plugin_id"),)


class AgentRunModel(Base):
    """One long-running agent (pai.agent): what it was asked, where it got to, its recent events.

    Saved as the agent works so a server restart does not lose it: a run that was still going comes back
    PAUSED (the app asks the user whether to continue), a finished one stays readable.
    """

    __tablename__ = "agent_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    state: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    spec: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # AgentSpec.model_dump()
    tools: Mapped[list[Any]] = mapped_column(JSON, default=list)  # the capability ids it was granted
    steps: Mapped[int] = mapped_column(default=0)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    pause_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    events: Mapped[list[Any]] = mapped_column(JSON, default=list)  # the last events (wire form), bounded
    last_seq: Mapped[int] = mapped_column(default=0)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class WatchModel(Base):
    """A watch on a long-running job (pai.watch): what to look at, the latest sample, the last event."""

    __tablename__ = "watches"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    device_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), default="")
    spec: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    condition: Mapped[str] = mapped_column(String(16), default="ok")
    sample: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    last_event: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    flags: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DeviceEnrollmentModel(Base):
    """A single-use, short-lived secret that lets ONE device exchange it for a device-scoped token
    (``security/tokens/device_scope.py``). Only the hash of the secret is stored."""

    __tablename__ = "device_enrollments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: uuid4().hex)
    secret_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    device_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class DeviceRevocationModel(Base):
    """When a device was last deleted. A device-scoped token issued at or before this time is dead
    (``security/tokens/device_revocation.py``). Rows older than the longest token lifetime are pruned."""

    __tablename__ = "device_revocations"

    device_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class ManagedServerModel(Base):
    """The one PAI-managed cloud server of a user (``pai.managed_servers``). ``user_id`` is UNIQUE: the limit of one
    server per user is enforced by the database, not only by the API. The device switches (remote install/invoke,
    terminal, log streaming) live on the device record, the single place they are changed; only what is specific
    to the container is kept here."""

    __tablename__ = "managed_servers"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: uuid4().hex)
    user_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    device_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="docker")
    preset: Mapped[str] = mapped_column(String(32), nullable=False)
    container_name: Mapped[str] = mapped_column(String(128), nullable=False)
    volume_name: Mapped[str] = mapped_column(String(128), nullable=False)
    # creating | starting | running | stopping | stopped | failed | destroying
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="creating", index=True)
    status_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)  # idle | user | error | ...
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    idle_timeout_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    last_active_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )
    # compute quota: seconds the server ran in ``usage_month`` ("YYYY-MM", UTC); closed intervals only
    usage_month: Mapped[str | None] = mapped_column(String(7), nullable=True)
    usage_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # an admin's monthly hours limit for this account; NULL = the configured default
    hours_limit: Mapped[float | None] = mapped_column(Float, nullable=True)
    # what the owner chose for the device agent inside (log_level, heartbeat_interval, ...), passed as environment
    # variables at every start; NULL = the agent's defaults
    agent_settings: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class NoteModel(Base):
    """A note the user wrote (pai.notes, used when ``notes.storage: database``)."""

    __tablename__ = "notes"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(255), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list[Any]] = mapped_column(JSON, default=list)
    links: Mapped[list[Any]] = mapped_column(JSON, default=list)  # ids of related notes (two-way)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class TodoModel(Base):
    """Something the user has to do (pai.todo). A list is only a name on the item. ``due_on`` is the day in the user's
    time zone; ``due_at`` is set too when a time was given."""

    __tablename__ = "todos"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    list_name: Mapped[str] = mapped_column(String(60), nullable=False)
    due_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    schedule_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # its reminder, an ordinary schedule
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # empty = still to do


class SavedPromptModel(Base):
    """A request the user saved to run again (``/saved-prompts``). Only the user's own words are stored: running it
    again sends the text through the normal chat pipeline, so approvals are decided at run time, not saved here."""

    __tablename__ = "saved_prompts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(120), default="")
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SkillModel(Base):
    """A skill a user wrote (``/skills``, PAI-ORCH-023): instructions only, never an approval or a result. Built-in
    skills are files, not rows."""

    __tablename__ = "skills"
    __table_args__ = (UniqueConstraint("user_id", "slug", name="uq_skills_user_slug"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(String(300), default="")
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    triggers: Mapped[list[Any]] = mapped_column(JSON, default=list)
    requires: Mapped[list[Any]] = mapped_column(JSON, default=list)
    parameters: Mapped[list[Any]] = mapped_column(JSON, default=list)
    body: Mapped[str] = mapped_column(Text, default="")
    steps: Mapped[list[Any]] = mapped_column(JSON, default=list)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    forked_from: Mapped[str | None] = mapped_column(String(80), nullable=True)  # builtin.<slug> this is a copy of
    forked_from_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class SkillOffModel(Base):
    """A built-in skill one user switched off. Their own skills have ``enabled`` instead."""

    __tablename__ = "skills_off"

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    skill_id: Mapped[str] = mapped_column(String(80), primary_key=True)


class SkillRunModel(Base):
    """One run of a skill. What its steps returned is in the plan records of ``request_id``, not here."""

    __tablename__ = "skill_runs"
    __table_args__ = (Index("ix_skill_runs_user_started", "user_id", "started_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    skill_id: Mapped[str] = mapped_column(String(80), index=True, nullable=False)  # a row's id, or builtin.<slug>
    skill_version: Mapped[int] = mapped_column(Integer, nullable=False)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    waiting_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    current_step: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class IntegrationConnectionModel(Base):
    """One outside service a user connected (``/integrations``, PAI-PLG-019). The token is in ``integration_secrets``."""

    __tablename__ = "integration_connections"
    __table_args__ = (
        UniqueConstraint("user_id", "connector_id", "account_label", name="uq_integration_connections_account"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    connector_id: Mapped[str] = mapped_column(String(64), nullable=False)
    account_label: Mapped[str] = mapped_column(String(200), default="", nullable=False)  # who, at the service
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(64), nullable=True)  # a stable code, never the raw text
    #: A server the user added by address: what a connector file says about the others. NULL for those.
    custom_spec: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class IntegrationToolModel(Base):
    """A tool of a connection as its server last described it, and whether the user keeps it on."""

    __tablename__ = "integration_tools"

    connection_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("integration_connections.id", ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    definition: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class IntegrationSecretModel(Base):
    """The encrypted token of a connection (``pai.security.encryption``); never returned by an API."""

    __tablename__ = "integration_secrets"

    connection_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("integration_connections.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)


class IntegrationOAuthModel(Base):
    """What a browser sign-in left behind (``pai.storage.repositories.oauth_store``): tokens, PAI's registration at the
    service, sign-ins on their way. Encrypted; the key says nothing about the user or the service."""

    __tablename__ = "integration_oauth"

    key: Mapped[str] = mapped_column(String(160), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)  # None: not finished yet
    value: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True, nullable=True)


class NotificationModel(Base):
    """One entry of a user's notification feed (``GET /notifications``, pai.notifications.feed). Recorded by the
    server from events it already publishes; only short, already-plain text is kept, never tool output."""

    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(String(400), default="")
    # What it is about: a task / request / device / watch / agent / plugin operation id, for the app's deep link.
    subject_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    subject_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    device_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SuggestionModel(Base):
    """One thing PAI told or offered a user (pai.suggestions, PAI-AGT-008). Holds fixed phrases and cleaned names only."""

    __tablename__ = "suggestions"
    __table_args__ = (Index("ix_suggestions_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(32), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    request_text: Mapped[str] = mapped_column(String(400), default="")
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)


class SuggestionLevelModel(Base):
    """A user's level for one kind of suggestion, and (kind ``quiet_hours``) their quiet hours."""

    __tablename__ = "suggestion_levels"

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    changed_by: Mapped[str] = mapped_column(String(8), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class RepairLessonModel(Base):
    """What repaired a step of this user (PAI-MEM-014): ids and codes only, never a value."""

    __tablename__ = "repair_lessons"

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    capability: Mapped[str] = mapped_column(String(128), primary_key=True)
    parameter: Mapped[str] = mapped_column(String(40), primary_key=True)
    failure_class: Mapped[str] = mapped_column(String(32), primary_key=True)
    looked_with: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    helped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    missed_in_a_row: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sources: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)  # chats that taught it
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class KnownNameModel(Base):
    """A word the user uses for a value (PAI-MEM-014 R4): proposed, confirmed by a button, or declined."""

    __tablename__ = "known_names"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    phrase: Mapped[str] = mapped_column(String(300), nullable=False)
    value: Mapped[str] = mapped_column(String(200), nullable=False)
    family: Mapped[str] = mapped_column(String(64), nullable=False)
    parameter: Mapped[str] = mapped_column(String(40), nullable=False)
    device_id: Mapped[str | None] = mapped_column(String(128))
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    stale: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sources: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)  # chats that taught it
    request_id: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class AlertModel(Base):
    """One admin alert (pai.alerts, design PAI-OBS-010): a rule that fired for one subject (a device, a provider,
    a user, the database, a cloud server or the whole server). At most one OPEN alert (firing or acknowledged) per
    rule and subject; it is resolved by the server when the condition clears or by an admin. Only text the server
    wrote itself is stored."""

    __tablename__ = "alerts"
    __table_args__ = (
        Index("ix_alerts_rule_subject", "rule", "subject_type", "subject_id"),
        Index("ix_alerts_state_last", "state", "last_seen_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    rule: Mapped[str] = mapped_column(String(48), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)  # firing | acknowledged | resolved
    subject_type: Mapped[str] = mapped_column(String(32), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(128), nullable=False)
    subject_label: Mapped[str] = mapped_column(String(200), default="")  # e.g. the device name, for "came back"
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    detail: Mapped[str] = mapped_column(String(400), default="")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acknowledged_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)  # an admin id, or "auto"


class AuditEventModel(Base):
    """One security audit event, kept ``security.audit.retention_days`` (PAI-SEC-014; ISS-0010). Written in batches by
    ``pai.security.audit.db_repository.DbAuditRepository``. ``category`` / ``outcome`` / ``routine`` / ``actor_id`` /
    ``target_id`` / ``search`` are derived at write time so the admin Audit log filters in SQL. Metadata holds what
    the event held (ids, counts, reasons; an authorization's redacted request), never raw parameters."""

    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_at", "at"),
        Index("ix_audit_events_category_at", "category", "at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    routine: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    actor_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    target_id: Mapped[str | None] = mapped_column(String(256), nullable=True, index=True)
    search: Mapped[str] = mapped_column(Text, nullable=False, default="")
    subject: Mapped[str | None] = mapped_column(String(256), nullable=True)
    action: Mapped[str | None] = mapped_column(String(256), nullable=True)
    permission: Mapped[str | None] = mapped_column(String(128), nullable=True)
    resource: Mapped[str | None] = mapped_column(String(512), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    effect: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    risk_level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    policies: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    plugin_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    capability: Mapped[str | None] = mapped_column(String(256), nullable=True)
    device_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class PluginPolicyModel(Base):
    """An admin's policy for one plugin (pai.plugins.policies, PAI-PLG-017): turned on for accounts created from now on,
    and asked about before every use. One row per plugin that has a policy; no row = neither."""

    __tablename__ = "plugin_policies"

    plugin_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    enabled_for_new_users: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ask_each_use: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class RegistrationInviteModel(Base):
    """A one-time invite code an admin gave someone so they can create an account (PAI-SEC-016). Only the SHA-256 of
    the code is stored; ``email`` (optional) limits it to one address. Used or revoked codes stop working; a used row
    is kept so the admin sees who joined with it."""

    __tablename__ = "registration_invites"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: uuid4().hex)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    email: Mapped[str | None] = mapped_column(String(256), nullable=True)
    note: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    used_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
