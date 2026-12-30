"""System status, health, and admin endpoints."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, EmailStr, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pai.api.dependencies import get_current_admin, get_db
from pai.app_context import PAIAppContext, get_app_context
from pai.appearance import current_look, stamp_look
from pai.common.enums.account import AccountStatus
from pai.plugins.manifest_info import PluginInfo
from pai.plugins.policies import PluginPolicy, PluginPolicyService, apply_new_account_defaults
from pai.security.audit.models import AuditEventType
from pai.security.password_reset import password_resets_for
from pai.security.tokens.auth import ahash_password, decode_access_token
from pai.security.tokens.login_revocation import login_guard_for, revoke_before_now
from pai.storage.models import (
    DevicePluginModel,
    UserModel,
    UserPluginModel,
)
from pai.storage.repositories import (
    DeviceRepository,
    UserPluginRepository,
    UserRepository,
)
from pai.storage.user_purge import purge_user_rows
from pai.tasks.models import TaskStatus
from pai.tasks.serialization import serialize_task
from pai.tasks.store import TaskNotFoundError
from pai.version import RUNTIME_VERSION

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/system", tags=["system"])

_STARTED_AT = time.time()
_ADMIN_DIR = Path(__file__).resolve().parent.parent / "admin"
_ADMIN_HTML = _ADMIN_DIR / "static" / "index.html"  # the HUD admin console (strict CSP, ES modules)


# ============================================================
# Health / status (public)
# ============================================================


_BEARER = "Bearer "


def _signed_in(request: Request) -> bool:
    """True when the request carries a valid login token (signature and expiry; no database read)."""
    header = request.headers.get("authorization", "")
    if not header.startswith(_BEARER):
        return False
    return decode_access_token(header[len(_BEARER) :].strip()) is not None


@router.get("/health", response_model=None)
async def health_check(request: Request) -> dict[str, str]:
    """Public liveness answer. The exact version is only told to a signed-in caller (the app's update check needs it):
    an anonymous visitor learning it could look up which known bugs this server has (ISS-0441)."""
    body = {"status": "healthy", "system": "Personal AI"}
    if _signed_in(request):
        body["version"] = RUNTIME_VERSION
    return body


@router.get("/info", response_model=None)
async def get_system_info(request: Request) -> dict[str, Any]:
    return {
        "name": "Personal AI (PAI)",
        "version": RUNTIME_VERSION,
        "description": "Context-Aware Autonomous Personal Agent System",
        "components": [
            "AI Kernel",
            "Event Bus",
            "Plugin Manager",
            "Agent Manager",
            "Executor Manager",
            "Memory Service",
            "Device Manager",
        ],
        "documentation": request.app.docs_url,  # None while api.docs is off
        "admin_panel": "/api/v1/system/admin",
    }


@router.get("/status")
async def get_system_status(
    context: PAIAppContext = Depends(get_app_context),
    _admin: str = Depends(get_current_admin),  # device, plugin and agent counts are operator information
) -> dict[str, Any]:
    kernel = context.orchestrator
    return {
        "status": "operational",
        "uptime_seconds": int(time.time() - _STARTED_AT),
        "components": {
            "device_manager": _device_manager_summary(kernel),
            "plugin_manager": await _plugin_manager_summary(kernel),  # ← await
            "agent_manager": _agent_manager_summary(kernel),
            "executor_manager": _executor_manager_summary(kernel),
            "memory_service": _memory_service_summary(kernel),
        },
        "message": "Personal AI System is operational",
    }


# ============================================================
# Request models
# ============================================================


class UserCreateRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=72)
    is_admin: bool = False


class UserUpdateRequest(BaseModel):
    email: EmailStr | None = None
    password: str | None = Field(default=None, min_length=8, max_length=72)
    is_admin: bool | None = None


class PluginToggleRequest(BaseModel):
    enabled: bool


class ActionExecuteRequest(BaseModel):
    user_id: str
    capability: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    device_id: str | None = None


# ============================================================
# Task management (admin) — unchanged
# ============================================================

serialize_task = _serialize_task = serialize_task  # moved to pai.tasks.serialization (kept importable)


@router.get("/llm/usage", dependencies=[Depends(get_current_admin)], response_model=None)
async def llm_usage(recent: int = 20, context: PAIAppContext = Depends(get_app_context)) -> Any:
    """Tokens and cost used by LLM calls: totals overall and per provider / model / route (planner,
    chat, agent), plus the latest calls. Cost is null for a call with no known price (set
    `llm_pricing` / `cost_per_million_*` in config); `unpriced_calls` counts those."""
    tracker = _cost_tracker(context)
    out = tracker.summary(recent=max(0, min(recent, 200)))
    voice = tracker.voice_summary()
    voice["active_sessions"] = context.voice.active_sessions if getattr(context, "voice", None) is not None else 0
    out["voice"] = voice
    return out


@router.get("/llm/usage/series", dependencies=[Depends(get_current_admin)], response_model=None)
async def llm_usage_series(
    bucket: str = "hour",
    since: float | None = None,
    until: float | None = None,
    route: str | None = None,
    model: str | None = None,
    context: PAIAppContext = Depends(get_app_context),
) -> Any:
    """Calls, tokens and cost per time bucket (minute | hour | day) for charts. `since`/`until` are epoch
    seconds (default: the last 24 buckets); `route` (planner/chat/agent) and `model` filter."""
    try:
        return _cost_tracker(context).series(bucket=bucket, since=since, until=until, route=route, model=model)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/models", dependencies=[Depends(get_current_admin)], response_model=None)
async def models_registry(context: PAIAppContext = Depends(get_app_context)) -> Any:
    """The model registry (config/models.yaml): the models each role uses now, every model that can be chosen with
    its capabilities and prices (cheapest first), and any problems (a model missing from the file, a planner/agent
    model without tool support)."""
    from pai.config.model_registry import ModelRegistry, registry_report

    registry = context.model_registry or ModelRegistry(warnings=["no model registry loaded"])
    return registry_report(registry, context.model_roles or {})


class LLMRouteInfo(BaseModel):
    """One route of the catalogue, as the Settings editor lists it."""

    name: str
    group: str
    label: str
    description: str
    needs_tools: bool


class LLMKindInfo(BaseModel):
    """A provider kind: its default API root (None = the vendor SDK's own) and whether it needs a key."""

    kind: str
    default_base_url: str | None
    needs_key: bool


class LLMProviderKeyInfo(BaseModel):
    """Whether a provider's key variable is set (the NAME only; the key never leaves .env)."""

    id: str
    kind: str
    api_key_env: str
    key_set: bool
    # The key was found only in the shared legacy LLM_PROVIDER__API_KEY, not in `api_key_env` (ISS-0368).
    key_from_legacy: bool = False


class LLMCatalog(BaseModel):
    """`GET /system/llm/catalog`: what the providers and routes editors need (design PAI-LLM-011)."""

    routes: list[LLMRouteInfo]
    kinds: list[LLMKindInfo]
    providers: list[LLMProviderKeyInfo]


@router.get("/llm/catalog", dependencies=[Depends(get_current_admin)], response_model=LLMCatalog)
async def llm_catalog() -> LLMCatalog:
    """Every route the code calls (with what it is for), every provider kind with its default endpoint, and per configured
    provider whether its key variable is set in the environment or .env. Read from the saved files, not the running
    router, so a provider added in Settings shows its key state before Reload system."""
    from pai.common.enums.llm import LLMProviderName
    from pai.config.app import Config
    from pai.llm.provider import kind_defaults
    from pai.llm.routes import ROUTE_SPECS

    routes = [
        LLMRouteInfo(
            name=str(s.name), group=str(s.group), label=s.label, description=s.description, needs_tools=s.needs_tools
        )
        for s in ROUTE_SPECS.values()
    ]
    kinds = []
    for kind in LLMProviderName:
        base, needs_key = kind_defaults(kind)
        kinds.append(LLMKindInfo(kind=str(kind), default_base_url=base, needs_key=needs_key))
    try:
        config = Config()  # a fresh read of the saved files (the cached startup config may be older)
    except ValueError as exc:  # pydantic's ValidationError is a ValueError: a broken file must not break the page
        logger.warning("llm catalog: the saved configuration does not load: %s", exc)
        config = None
    providers = (
        [
            LLMProviderKeyInfo(
                id=pid,
                kind=str(e.kind),
                api_key_env=e.key_env(pid),
                key_set=bool(config.llm_api_key(pid)),
                key_from_legacy=config.llm_key_from_legacy(pid),
            )
            for pid, e in config.llm_providers.items()
        ]
        if config is not None
        else []
    )
    return LLMCatalog(routes=routes, kinds=kinds, providers=providers)


# ---- settings editor ------------------------------------------------------------------------------------------


class SettingsChange(BaseModel):
    """`set`: {"voice.text_to_speech.piper.voice": "en_US-ryan-medium", "llm_routes": {...}}; `reset`: dotted paths to take back to config.yaml."""

    set: dict[str, Any] = Field(default_factory=dict, max_length=500)
    reset: list[str] = Field(default_factory=list, max_length=500)

    @field_validator("set", "reset")
    @classmethod
    def _paths(cls, v: Any) -> Any:
        import re

        for p in v.keys() if isinstance(v, dict) else v:
            if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,200}", str(p)):
                raise ValueError(f"invalid setting path {p!r}")
        return v


_settings_lock = asyncio.Lock()


async def save_settings_changes(
    context: PAIAppContext, set_values: Mapping[str, Any], reset: list[str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate (with the real Config model) and save changes to the overrides file; returns (old, new) overrides.
    Nothing is written if any value is invalid (HTTP 400/422 with the errors). Shared by the Settings page and the
    pages that save one setting of their own (admin Alerts rules)."""
    from pai.config import settings_admin as S
    from pai.config.app import Config

    async with _settings_lock:
        base = S.load_base(context.settings_base_path)
        old = S.load_yaml_dict(context.settings_overrides_path)
        try:
            new = S.apply_changes(Config, Config.model_json_schema(), base, old, dict(set_values), list(reset))
        except S.SettingsError as exc:
            raise HTTPException(status_code=exc.status, detail={"message": str(exc), "errors": exc.errors}) from exc
        try:
            S.write_overrides(context.settings_overrides_path, new)
        except OSError as exc:
            raise HTTPException(
                status_code=500, detail={"message": f"could not save settings: {exc}", "errors": []}
            ) from exc
    return old, new


def provider_settings_warnings(context: Any, settings: Mapping[str, Any]) -> list[dict[str, str]]:
    """Warnings (not errors: the value is saved) for families set to ``provider: auto`` whose order has no READY
    provider: every request would fail until a key or URL is set (PAI-BIP-010). Reads configuration only."""
    from pai.config.models.maps import MapsConfig, MapsProviderName
    from pai.config.models.web_search import SearchProviderName, WebSearchConfig
    from pai_providers import auto_readiness_warning

    warnings: list[dict[str, str]] = []
    families: tuple[tuple[str, type[MapsConfig] | type[WebSearchConfig], str], ...] = (
        ("maps", MapsConfig, MapsProviderName.AUTO.value),
        ("web_search", WebSearchConfig, SearchProviderName.AUTO.value),
    )
    for family, model, auto in families:
        service = getattr(context, family, None)
        section = settings.get(family)
        if service is None or not isinstance(section, Mapping) or str(section.get("provider")) != auto:
            continue
        try:
            cfg = model.model_validate(section)
        except ValidationError:
            continue  # an invalid section is reported as an error by the validation itself
        message = auto_readiness_warning(family, service.readiness_preview(cfg))
        if message:
            warnings.append({"path": f"{family}.auto_order", "message": message})
    warnings.extend(_view_family_warnings(context, settings))
    warnings.extend(_reasoning_warnings(context, settings))
    return warnings


def _reasoning_warnings(context: Any, settings: Mapping[str, Any]) -> list[dict[str, str]]:
    """Reasoning levels the chosen model does not take, and what is sent instead (ISS-0489). Configuration only."""
    from pai.config.model_registry import reasoning_notes

    registry = getattr(context, "model_registry", None)
    routes, providers = settings.get("llm_routes"), settings.get("llm_providers")
    reasoning = settings.get("llm_reasoning")
    if registry is None or not isinstance(routes, Mapping):
        return []
    if not isinstance(providers, Mapping) or not isinstance(reasoning, Mapping):
        return []
    targets = {route: t for route, t in routes.items() if isinstance(t, Mapping)}
    kinds = {
        route: str(providers[t["provider"]].get("kind"))
        for route, t in targets.items()
        if isinstance(providers.get(t.get("provider")), Mapping)
    }
    notes = reasoning_notes(
        registry,
        {route: str(t.get("model") or "") for route, t in targets.items()},
        {str(route): str(level) for route, level in reasoning.items() if level},
        kinds,
    )
    return [{"path": f"llm_reasoning.{route}", "message": message} for route, message in notes]


def _view_family_warnings(context: Any, settings: Mapping[str, Any]) -> list[dict[str, str]]:
    """The same warning for generation kinds and OCR set to ``auto`` (PAI-BIP-010 phase D). Configuration only."""
    from pai.config.models.generation import GenerationConfig
    from pai.config.models.ocr import OcrConfig

    warnings: list[dict[str, str]] = []
    sections: tuple[tuple[str, type[GenerationConfig] | type[OcrConfig]], ...] = (
        ("generation", GenerationConfig),
        ("ocr", OcrConfig),
    )
    for name, model in sections:
        service = getattr(context, name, None)
        section = settings.get(name)
        if service is None or not hasattr(service, "settings_warnings") or not isinstance(section, Mapping):
            continue
        try:
            cfg = model.model_validate(section)
        except ValidationError:
            continue  # reported as an error by the validation itself
        warnings.extend({"path": path, "message": message} for path, message in service.settings_warnings(cfg))
    return warnings


def _settings_state(context: PAIAppContext) -> dict[str, Any]:
    from pai.config import settings_admin as S
    from pai.config.app import Config

    base = S.load_base(context.settings_base_path)
    overrides = S.load_yaml_dict(context.settings_overrides_path)
    out = S.snapshot(Config, context.running_settings, base, overrides)
    out["overrides_file"] = context.settings_overrides_path
    out["warnings"] = provider_settings_warnings(context, S.deep_merge(out["base"], out["overrides"]))
    return out


@router.get("/settings", dependencies=[Depends(get_current_admin)], response_model=None)
async def get_settings(context: PAIAppContext = Depends(get_app_context)) -> Any:
    """Every setting with its schema, the value the server runs with, what config.yaml says, what the admin panel
    saved on top, and which saved values are waiting for a restart. Secrets are never returned."""
    return _settings_state(context)


@router.put("/settings", response_model=None)
async def update_settings(
    body: SettingsChange, admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> Any:
    """Validate (with the real Config model) and save changes to the overrides file. Nothing is written if any value is
    invalid. Changes apply on the next start. Secrets cannot be changed here (they live in .env)."""
    from pai.config import settings_admin as S

    old, new = await save_settings_changes(context, body.set, body.reset)
    changed = [
        {"path": p, "old": S.get_path(old, p), "new": S.get_path(new, p)}
        for p in sorted(set(S.flatten(old)) | set(S.flatten(new)))
        if S.get_path(old, p) != S.get_path(new, p)
    ]
    if context.admin is not None:
        context.admin.audit(
            admin_id,
            "settings_update",
            set=",".join(sorted(body.set)) or "-",
            reset=",".join(sorted(body.reset)) or "-",
        )
    state = _settings_state(context)
    state["changed"] = changed
    return state


@router.post("/reload", response_model=None)
async def reload_system(
    admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> Any:
    """Apply the saved settings to the running server WITHOUT a restart and without touching this admin session:
    models/routes/prices, voice, credits and history retention swap in live; anything else is listed under
    `restart_required`. A bad saved configuration changes nothing (`ok: false`)."""
    from pai.config.app import Config
    from pai.config.reload import reload_settings

    async with _settings_lock:
        report = await reload_settings(context, context.settings_loader or (lambda: Config()))
    if context.admin is not None:
        context.admin.audit(
            admin_id,
            "settings_reload",
            ok=report["ok"],
            applied=",".join(a["group"] for a in report["applied"]) or "-",
            restart_required=len(report["restart_required"]),
        )
    report["settings"] = _settings_state(context)
    return report


class CreditsRequest(BaseModel):
    balance_usd: float = Field(ge=0, le=1e9, description="Credits you have right now, in USD")


def _cost_tracker(context: PAIAppContext) -> Any:
    tracker = getattr(context.orchestrator.planner.llm, "cost_tracker", None)
    if tracker is None:
        raise HTTPException(status_code=404, detail="LLM cost tracking is disabled (llm_cost.track: false).")
    return tracker


class UsageLimitBody(BaseModel):
    """``limit_usd`` is the account's monthly LLM spend limit in USD; null removes it (the server default applies)."""

    limit_usd: float | None = Field(default=None, ge=0, le=1_000_000)


@router.get("/users/usage")
async def users_usage(
    context: PAIAppContext = Depends(get_app_context),
    session: AsyncSession = Depends(get_db),
    admin_id: str = Depends(get_current_admin),
) -> dict[str, Any]:
    """Every account's usage this month and its limit (admin only)."""
    guard = getattr(context.orchestrator, "usage_guard", None)
    if guard is None:
        raise HTTPException(status_code=503, detail="Usage tracking is not available")
    users = (await session.execute(select(UserModel).order_by(UserModel.email))).scalars().all()
    return {
        "users": [
            {
                "id": u.id,
                "email": u.email,
                "display_name": u.display_name,
                "is_admin": bool(u.is_admin),
                **await guard.status(u.id),
            }
            for u in users
        ]
    }


@router.put("/users/{user_id}/usage-limit")
async def set_user_usage_limit(
    user_id: str,
    body: UsageLimitBody,
    context: PAIAppContext = Depends(get_app_context),
    session: AsyncSession = Depends(get_db),
    admin_id: str = Depends(get_current_admin),
) -> dict[str, Any]:
    """Set (or, with null, clear) an account's monthly LLM limit. Takes effect on the user's next LLM call."""
    guard = getattr(context.orchestrator, "usage_guard", None)
    if guard is None:
        raise HTTPException(status_code=503, detail="Usage tracking is not available")
    user = (await session.execute(select(UserModel).where(UserModel.id == user_id))).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    before, user.usage_limit_usd = user.usage_limit_usd, body.limit_usd
    await session.commit()  # the guard reads through its own session: it must see the new value
    guard.invalidate(user_id)
    context.orchestrator.security_manager.audit_logger.record(
        AuditEventType.USAGE_LIMIT_CHANGED,
        user_id=admin_id,
        capability="usage.limit",
        allowed=True,
        reason=f"account {user_id}: {before} -> {body.limit_usd}",
        metadata={"target_user": user_id},
    )
    return {"user_id": user_id, "email": user.email, **await guard.status(user_id)}


def _admin_audit(context: PAIAppContext, admin_id: str, action: str, **detail: Any) -> None:
    """Record an admin change for the Audit log (ids and switches only; never a password or a token)."""
    if context.admin is not None:
        context.admin.audit(admin_id, action, **detail)


@router.put("/llm/credits", response_model=None)
async def set_llm_credits(
    body: CreditsRequest, admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> Any:
    """Set the credits you have right now (USD). Remaining credits = this balance minus the cost of calls
    made from now on. Replaces the configured `llm_cost.initial_credits_usd` until reset."""
    result = _cost_tracker(context).set_credits(body.balance_usd)
    _admin_audit(context, admin_id, "credits_set", balance_usd=body.balance_usd)
    return result


@router.delete("/llm/credits", response_model=None)
async def reset_llm_credits(
    admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> Any:
    """Drop the admin-set balance and go back to the configured initial credits (if any)."""
    result = _cost_tracker(context).clear_credits()
    _admin_audit(context, admin_id, "credits_clear")
    return result


@router.get("/tasks", dependencies=[Depends(get_current_admin)])
async def admin_list_tasks(
    status: str | None = None,
    user_id: str | None = None,
    limit: int = 200,
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    tm = context.orchestrator.task_manager
    try:
        raw = await tm.list(
            status=TaskStatus(status) if status else None,
        )
    except Exception as exc:
        logger.warning("list_tasks failed: %s", exc)
        raise HTTPException(500, f"Failed to list tasks: {exc}") from exc

    items = [_serialize_task(t) for t in (raw or [])]
    if user_id:
        items = [t for t in items if t.get("user_id") == user_id]

    items.sort(key=lambda t: t.get("created_at") or "", reverse=True)
    items = items[:limit]
    return {"tasks": items, "total": len(items)}


@router.get("/tasks/{task_id}", dependencies=[Depends(get_current_admin)])
async def admin_get_task(
    task_id: str,
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    try:
        task = await context.orchestrator.task_manager.get(task_id)
    except TaskNotFoundError:
        task = None
    if not task:
        raise HTTPException(404, "Task not found")
    return _serialize_task(task)


async def _task_action(
    task_id: str,
    method: str,
    context: PAIAppContext,
) -> dict[str, Any]:
    tm = context.orchestrator.task_manager
    fn = getattr(tm, method, None)
    if fn is None:
        raise HTTPException(500, f"Task manager has no `{method}` method")
    try:
        result = fn(task_id)
        if asyncio.iscoroutine(result):
            result = await result
    except Exception as exc:
        raise HTTPException(400, f"{method} failed: {exc}") from exc
    if not result:
        raise HTTPException(404, "Task not found")
    return _serialize_task(result)


@router.post("/tasks/{task_id}/pause", dependencies=[Depends(get_current_admin)], response_model=None)
async def admin_pause_task(task_id: str, context: PAIAppContext = Depends(get_app_context)) -> Any:
    return await _task_action(task_id, "pause", context)


@router.post("/tasks/{task_id}/resume", dependencies=[Depends(get_current_admin)], response_model=None)
async def admin_resume_task(task_id: str, context: PAIAppContext = Depends(get_app_context)) -> Any:
    return await _task_action(task_id, "resume", context)


@router.post("/tasks/{task_id}/cancel", dependencies=[Depends(get_current_admin)], response_model=None)
async def admin_cancel_task(task_id: str, context: PAIAppContext = Depends(get_app_context)) -> Any:
    return await _task_action(task_id, "cancel", context)


# ============================================================
# User CRUD (admin) — via UserRepository
# ============================================================


@router.post("/users", status_code=201)
async def admin_create_user(
    payload: UserCreateRequest,
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
    admin_id: str = Depends(get_current_admin),
) -> dict[str, Any]:
    repo = UserRepository(session)

    if await repo.get_by_email(payload.email) is not None:
        raise HTTPException(409, "Email already registered")

    hashed = await ahash_password(payload.password)
    user = await repo.create_with_credentials(
        email=payload.email,
        hashed_password=hashed,
        is_admin=payload.is_admin,
    )
    # Built-in plugins an admin marked "Enabled for new users" (pai.plugins.policies), same transaction.
    defaults = await apply_new_account_defaults(context, session, user.id)
    await session.commit()
    _admin_audit(context, admin_id, "user_create", target_user=user.id, is_admin=bool(user.is_admin))

    return {"id": user.id, "email": user.email, "is_admin": user.is_admin, "plugins_enabled": defaults}


@router.patch("/users/{user_id}")
async def admin_update_user(
    user_id: str,
    payload: UserUpdateRequest,
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
    admin_id: str = Depends(get_current_admin),
) -> dict[str, Any]:
    repo = UserRepository(session)

    user = await repo.get(user_id)
    if user is None:
        raise HTTPException(404, "User not found")

    if payload.email is not None and payload.email != user.email:
        other = await repo.get_by_email(payload.email)
        if other is not None and other.id != user_id:
            raise HTTPException(409, "Email already in use")
        user.email = payload.email

    if payload.password is not None:
        user.hashed_password = await ahash_password(payload.password)
        revoke_before_now(user)  # an admin reset ends the user's sessions (F-SEC-A7)

    if payload.is_admin is not None:
        if user.is_admin and not payload.is_admin:
            # Fail closed: never leave the server without an administrator (ISS-0101).
            admins = (await session.execute(select(UserModel.id).where(UserModel.is_admin.is_(True)))).scalars().all()
            if len([a for a in admins if a != user.id]) == 0:
                raise HTTPException(409, "Cannot remove admin rights from the last administrator")
        user.is_admin = payload.is_admin

    await session.commit()
    login_guard_for(context).forget(user_id)
    changed = [n for n in ("email", "password", "is_admin") if getattr(payload, n) is not None]
    _admin_audit(
        context, admin_id, "user_update", target_user=user_id, changed=",".join(changed) or "-",
        **({"is_admin": bool(payload.is_admin)} if payload.is_admin is not None else {}),
    )

    # Invalidate per-user caches (capability map may include admin gates,
    # plugin enables, etc. — safest to always drop after any user write)
    if context.orchestrator.capability_router is not None:
        context.orchestrator.capability_router.invalidate(user_id)

    return {"id": user.id, "email": user.email, "is_admin": user.is_admin}


class PasswordResetCode(BaseModel):
    """A one-time reset code for an account: shown to the admin once, never stored or logged in clear."""

    code: str
    expires_at: str


@router.post("/users/{user_id}/password-reset-code", response_model=PasswordResetCode)
async def admin_password_reset_code(
    user_id: str,
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
    admin_id: str = Depends(get_current_admin),
) -> PasswordResetCode:
    """Issue a one-time password reset code for an account (admin only; replaces any earlier code; audited without
    the code). The user enters it with their e-mail at ``POST /auth/reset-password`` (PAI-SEC-013)."""
    user = await UserRepository(session).get(user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    code, code_hash, expires_at = password_resets_for(context).issue(user_id)
    user.password_reset_hash, user.password_reset_expires_at = code_hash, expires_at
    await session.commit()
    context.orchestrator.security_manager.audit_logger.record(
        AuditEventType.PASSWORD_RESET_CODE_ISSUED,
        user_id=admin_id,
        capability="account.password_reset_code",
        allowed=True,
        reason=f"reset code issued for account {user_id}",
        metadata={"target_user": user_id, "expires_at": expires_at},
    )
    return PasswordResetCode(code=code, expires_at=datetime.fromtimestamp(expires_at, UTC).isoformat())


@router.post("/users/{user_id}/two-factor/reset", status_code=204)
async def admin_reset_two_factor(
    user_id: str,
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
    admin_id: str = Depends(get_current_admin),
) -> Response:
    """Turn two-step verification off for an account that lost its authenticator and its recovery codes (admin only,
    audited). The account's existing sessions end; the user signs in with the password alone and may set it up
    again (PAI-SEC-014)."""
    user = await UserRepository(session).get(user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    was_on = bool(user.two_factor_enabled_at)
    user.two_factor_secret = None
    user.two_factor_enabled_at = None
    user.two_factor_recovery = None
    user.two_factor_last_step = None
    user.two_factor_failures = 0  # the sign-in back-off ends with it (ISS-0443)
    user.two_factor_locked_until = None
    revoke_before_now(user)
    await session.commit()
    login_guard_for(context).forget(user_id)
    context.orchestrator.security_manager.audit_logger.record(
        AuditEventType.TWO_FACTOR_RESET,
        user_id=admin_id,
        capability="account.two_factor",
        allowed=True,
        reason=f"two-step verification reset for account {user_id}",
        metadata={"target_user": user_id, "was_on": was_on},
    )
    return Response(status_code=204)


async def _forget_user_memory(context: PAIAppContext, user_id: str) -> None:
    """Purge the deleted account's memory in every layer; best effort (a failure is logged, the deletion stands)."""
    memory = getattr(context.orchestrator, "memory_manager", None)
    if memory is None:
        return
    try:
        await memory.forget_user(user_id)
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:  # the account is already gone: log, don't raise
        logger.warning("admin_delete_user: memory purge for %s failed: %s", user_id, exc)


@router.delete("/users/{user_id}", status_code=204)
async def admin_delete_user(
    user_id: str,
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
    current_admin_id: str = Depends(get_current_admin),
) -> Response:
    if user_id == current_admin_id:
        raise HTTPException(400, "You cannot delete your own account")

    user_repo = UserRepository(session)
    user = await user_repo.get(user_id)
    if user is None:
        raise HTTPException(404, "User not found")

    # Cascade 1: unregister owned devices through DeviceManager.
    # unregister() detaches the WebSocket, removes the device from the
    # registry, deletes the DB row, invalidates the router — all in one
    # traced call. Uses its own session, so it commits independently;
    # failure for one device is logged and skips to the next.
    dm = context.orchestrator.device_manager
    for device in await DeviceRepository(session).list_for_user(user_id):
        try:
            await dm.unregister(device.id)
        except Exception as exc:  # noqa: BLE001 - one failing device is logged and skipped
            logger.warning(
                "admin_delete_user: unregister %s failed: %s",
                device.id,
                exc,
            )

    # Cascade 2: delete user_plugins rows (FK owner)
    up_repo = UserPluginRepository(session)
    for record in await up_repo.list_for_user(user_id):
        await up_repo.delete(user_id, record.plugin_id)

    # Cascade 3: rows that only carry a user_id (tasks, consents, notes, watches ...), then the user (ISS-0092)
    purged = await purge_user_rows(session, user_id)
    await user_repo.delete(user_id)
    await session.commit()
    await _forget_user_memory(context, user_id)
    login_guard_for(context).forget(user_id)  # its tokens stop working at once (F-SEC-A7)
    _admin_audit(context, current_admin_id, "user_delete", target_user=user_id, purged_tables=sorted(purged))

    if context.orchestrator.capability_router is not None:
        context.orchestrator.capability_router.invalidate(user_id)

    return Response(status_code=204)


# ============================================================
# Device management (admin) — via DeviceManager
# ============================================================


@router.post("/devices/{device_id}/disconnect")
async def admin_disconnect_device(
    device_id: str,
    context: PAIAppContext = Depends(get_app_context),
    admin_id: str = Depends(get_current_admin),
) -> dict[str, Any]:
    dm = context.orchestrator.device_manager
    try:
        await dm.disconnect(device_id)
    except Exception as exc:
        raise HTTPException(400, f"Disconnect failed: {exc}") from exc
    _admin_audit(context, admin_id, "device_disconnect", device=device_id)
    return {"device_id": device_id, "disconnected": True}


@router.delete("/devices/{device_id}", status_code=204)
async def admin_delete_device(
    device_id: str,
    context: PAIAppContext = Depends(get_app_context),
    admin_id: str = Depends(get_current_admin),
) -> Response:
    dm = context.orchestrator.device_manager
    removed = await dm.unregister(device_id)
    if not removed:
        raise HTTPException(404, "Device not found")
    _admin_audit(context, admin_id, "device_delete", device=device_id)
    return Response(status_code=204)


# ============================================================
# Plugin management (admin) — via PluginManager
# ============================================================


@router.post("/users/{user_id}/plugins/{plugin_id}/toggle")
async def admin_toggle_user_plugin(
    user_id: str,
    plugin_id: str,
    payload: PluginToggleRequest,
    context: PAIAppContext = Depends(get_app_context),
    admin_id: str = Depends(get_current_admin),
) -> dict[str, Any]:
    pm = context.orchestrator.plugin_manager
    try:
        if payload.enabled:
            await pm.enable(user_id=user_id, plugin_id=plugin_id)
        else:
            await pm.disable(user_id=user_id, plugin_id=plugin_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(500, str(exc)) from exc
    action = "user_plugin_enable" if payload.enabled else "user_plugin_disable"
    _admin_audit(context, admin_id, action, target_user=user_id, plugin=plugin_id)

    return {
        "user_id": user_id,
        "plugin_id": plugin_id,
        "is_enabled": payload.enabled,
    }


@router.delete("/users/{user_id}/plugins/{plugin_id}", status_code=204)
async def admin_delete_user_plugin(
    user_id: str,
    plugin_id: str,
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
    admin_id: str = Depends(get_current_admin),
) -> Response:
    repo = UserPluginRepository(session)
    deleted = await repo.delete(user_id, plugin_id)
    if not deleted:
        raise HTTPException(404, "Plugin record not found")
    await session.commit()
    _admin_audit(context, admin_id, "user_plugin_delete", target_user=user_id, plugin=plugin_id)

    if context.orchestrator.capability_router is not None:
        context.orchestrator.capability_router.invalidate(user_id)

    return Response(status_code=204)


# ============================================================
# Direct action execution (admin)
# ============================================================


@router.post("/actions/execute")
async def admin_execute_action(
    payload: ActionExecuteRequest,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    """Run one action AS ``payload.user_id`` (admin only). Nothing is pre-approved: the action goes through that user's
    authorization and confirmation like any other, and the call is audited naming the admin and the user (ISS-0438)."""
    _admin_audit(
        context,
        admin_id,
        "action_execute",
        target_user=payload.user_id,
        capability=payload.capability,
        device=payload.device_id or "-",
    )
    try:
        return await context.orchestrator.execute_action(
            user_id=payload.user_id,
            capability=payload.capability,
            params=payload.parameters,
            device_id=payload.device_id,
        )
    except Exception as exc:
        raise HTTPException(400, f"Action failed: {exc}") from exc


# ============================================================
# Admin panel HTML (public shell — data is behind /admin/data)
# ============================================================


@router.get("/admin", response_class=HTMLResponse)
async def admin_panel(context: PAIAppContext = Depends(get_app_context)) -> HTMLResponse:
    from pai.api.admin.static_app import CSP, SECURITY_HEADERS, asset_version, version_assets

    if context.admin is None:
        # admin.enabled=false: the console's assets and API are not mounted, so there is nothing to serve.
        return HTMLResponse(
            "<h1>Admin panel is off</h1><p>Set <code>admin.enabled: true</code> in the configuration and restart.</p>",
            status_code=404,
        )
    if not _ADMIN_HTML.exists():
        return HTMLResponse(
            f"<h1>Admin panel not installed</h1><p>Expected file: {_ADMIN_HTML}</p>",
            status_code=500,
        )
    # The look goes on <html> before any script runs, so the quiet look never flashes the HUD (PAI-FE-011 phase 8).
    page = stamp_look(_ADMIN_HTML.read_text(encoding="utf-8"), current_look(context.running_settings))
    return HTMLResponse(
        version_assets(page, asset_version()),
        headers={"Content-Security-Policy": CSP, "Cache-Control": "no-cache", **SECURITY_HEADERS},
    )


# ============================================================
# Admin — aggregate
# ============================================================


@router.get("/admin/data", dependencies=[Depends(get_current_admin)])
async def admin_data(
    context: PAIAppContext = Depends(get_app_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    kernel = context.orchestrator

    devices = await _collect_devices(kernel)

    install_rows = await session.execute(select(DevicePluginModel))
    installs = list(install_rows.scalars().all())

    users = await UserRepository(session).list_all()

    user_plugin_rows = await session.execute(select(UserPluginModel))
    user_plugins = list(user_plugin_rows.scalars().all())

    plugins = _collect_plugins(kernel, installs)
    online = sum(1 for d in devices if d["connected"])

    return {
        "summary": {
            "uptime_seconds": int(time.time() - _STARTED_AT),
            "devices_total": len(devices),
            "devices_online": online,
            "plugins_catalog": len(plugins),
            "plugin_installations": sum(p["installations"] for p in plugins),
            "users_total": len(users),
            "users_pending": sum(1 for u in users if getattr(u, "status", None) == AccountStatus.PENDING),  # PAI-SEC-016
        },
        "devices": devices,
        "plugins": plugins,
        "users": _collect_users(users, user_plugins),
    }


# ============================================================
# Admin — granular reads (direct SQL is fine; read-only)
# ============================================================


@router.get("/devices", dependencies=[Depends(get_current_admin)])
async def list_devices(
    context: PAIAppContext = Depends(get_app_context),
) -> list[dict[str, Any]]:
    return await _collect_devices(context.orchestrator)


@router.get("/devices/{device_id}", dependencies=[Depends(get_current_admin)])
async def get_device(
    device_id: str,
    context: PAIAppContext = Depends(get_app_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Everything known about one device: live state, owner, platform, switches, installed plugins."""
    live = next((d for d in await _collect_devices(context.orchestrator) if d["id"] == device_id), None)
    row = await DeviceRepository(session).get(device_id)
    if live is None and row is None:
        raise HTTPException(404, f"Device '{device_id}' not found")
    out: dict[str, Any] = dict(live or {"id": device_id, "connected": False})
    if row is not None:
        owner = await UserRepository(session).get(row.user_id) if row.user_id else None
        plugins = (
            (await session.execute(select(DevicePluginModel).where(DevicePluginModel.device_id == device_id)))
            .scalars()
            .all()
        )
        caps = row.capabilities or []
        out.update(
            {
                "name": row.name or out.get("name"),
                "status": out.get("status") or row.status,
                "platform_version": row.platform_version,
                "os_version": row.os_version,
                "runtime_version": row.runtime_version,
                "app_version": row.app_version,
                "hostname": row.hostname,
                "architecture": row.architecture,
                "platform": row.platform,
                "device_type": row.device_type,
                "created_at": _iso(row.created_at),
                "updated_at": _iso(row.updated_at),
                "last_seen": _iso(row.last_seen),
                "owner": {
                    "id": row.user_id,
                    "email": getattr(owner, "email", None),
                    "display_name": getattr(owner, "display_name", None),
                }
                if row.user_id
                else None,
                "capabilities": [c.get("id") or c.get("name") if isinstance(c, dict) else str(c) for c in caps],
                "switches": {
                    "remote_install": bool(row.allow_remote_install),
                    "remote_invoke": bool(row.allow_remote_invoke),
                    "log_streaming": bool(row.allow_log_streaming),
                    "terminal": bool(row.allow_terminal),
                    "resource_reporting": bool(row.allow_resource_reporting),
                },
                "resource_profile": row.resource_profile,
                "resources": (
                    getattr(context, "device_resources", None).latest(device_id)
                    if getattr(context, "device_resources", None) is not None
                    else None
                ),
                "plugins": [
                    {
                        "id": p.plugin_id,
                        "version": p.version,
                        "installed": bool(p.is_installed),
                        "enabled": bool(p.enabled_on_device),
                    }
                    for p in plugins
                ],
            }
        )
    return out


@router.get("/routing/shadow", dependencies=[Depends(get_current_admin)])
async def get_routing_shadow(context: PAIAppContext = Depends(get_app_context)) -> dict[str, Any]:
    """Shadow-mode resource scorer (PAI-ORCH-016): how often there was a free choice between devices, how often the
    scorer agrees with the router, how much data it had, and the latest decisions. Routing is never changed by it."""
    selector = getattr(context.orchestrator, "device_selector", None)
    if selector is None:
        raise HTTPException(404, "no device selector")
    return {"mode": selector.resource_routing, **selector.shadow.summary()}


@router.get("/devices/{device_id}/resources", dependencies=[Depends(get_current_admin)])
async def get_device_resources(
    device_id: str,
    range: str = "24h",
    context: PAIAppContext = Depends(get_app_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Resource history of a device: one point per stored bucket (averages and peaks of CPU, memory, GPU, network,
    battery, PAI's own use), oldest first. ``range`` is 1h|24h|7d|10d (kept ``devices.resource_retention_days``)."""
    from datetime import datetime, timedelta

    ranges = {"1h": 3600, "24h": 86400, "7d": 7 * 86400, "10d": 10 * 86400}
    if range not in ranges:
        raise HTTPException(422, f"range must be one of {', '.join(ranges)}")
    row = await DeviceRepository(session).get(device_id)
    if row is None:
        raise HTTPException(404, f"Device '{device_id}' not found")
    service = getattr(context, "device_resources", None)
    until = datetime.now(UTC)
    since = until - timedelta(seconds=ranges[range])
    points = await service.history(device_id, since, until) if service is not None else []
    return {
        "device_id": device_id,
        "range": range,
        "sharing": bool(row.allow_resource_reporting),
        "bucket_seconds": getattr(service, "bucket_seconds", None),
        "retention_days": getattr(service, "retention_days", None),
        "since": since.isoformat(),
        "until": until.isoformat(),
        "profile": row.resource_profile,
        "latest": service.latest(device_id) if service is not None else None,
        "points": [{**p, "bucket_start": p["bucket_start"].isoformat()} for p in points],
    }


@router.get("/devices/{device_id}/resources/latest", dependencies=[Depends(get_current_admin)])
async def get_device_resources_latest(
    device_id: str,
    context: PAIAppContext = Depends(get_app_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Only the newest figures of a device (no stored buckets): what the admin page polls while a device is open and no
    live ``device.resources`` event arrived (PAI-DEV-021 live view). Nothing while the owner's sharing switch is off."""
    row = await DeviceRepository(session).get(device_id)
    if row is None:
        raise HTTPException(404, f"Device '{device_id}' not found")
    sharing = bool(row.allow_resource_reporting)
    service = getattr(context, "device_resources", None)
    return {
        "device_id": device_id,
        "sharing": sharing,
        "latest": service.latest(device_id) if service is not None and sharing else None,
    }


_HISTORY_RANGES = {"1h": 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "90d": 90 * 86400}


@router.get("/devices/{device_id}/history", dependencies=[Depends(get_current_admin)])
async def get_device_history(
    device_id: str,
    range: str = "24h",
    bucket: str | None = None,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """How a device evolved: every online/offline transition in the window, the intervals between them,
    uptime figures and online time per hour/day (for load analysis). ``range`` is 1h|24h|7d|30d|90d,
    ``bucket`` hour|day (default: hour up to 7d, day beyond)."""
    from datetime import datetime, timedelta

    from pai.devices.presence_history import bucketize, build_intervals, summarize

    if range not in _HISTORY_RANGES:
        raise HTTPException(422, f"range must be one of {', '.join(_HISTORY_RANGES)}")
    if bucket not in (None, "hour", "day"):
        raise HTTPException(422, "bucket must be 'hour' or 'day'")
    repo = DeviceRepository(session)
    if await repo.get(device_id) is None:
        raise HTTPException(404, f"Device '{device_id}' not found")

    until = datetime.now(UTC)
    since = until - timedelta(seconds=_HISTORY_RANGES[range])
    events = await repo.presence_events(device_id, since=since, until=until)
    before = await repo.presence_before(device_id, since)
    pairs = [(e.at if e.at.tzinfo else e.at.replace(tzinfo=UTC), e.status) for e in events]
    intervals = build_intervals(pairs, before.status if before else None, since, until)
    bucket = bucket or ("hour" if _HISTORY_RANGES[range] <= 7 * 86400 else "day")
    return {
        "device_id": device_id,
        "range": range,
        "bucket": bucket,
        "since": since.isoformat(),
        "until": until.isoformat(),
        "summary": summarize(intervals, pairs),
        "events": [{"at": _iso(e.at), "status": e.status, "reason": e.reason} for e in reversed(events)],
        "intervals": [
            {"status": i.status, "start": i.start.isoformat(), "end": i.end.isoformat(), "seconds": round(i.seconds, 1)}
            for i in intervals
        ],
        "buckets": bucketize(intervals, since, until, 3600 if bucket == "hour" else 86400),
    }


@router.get("/users", dependencies=[Depends(get_current_admin)])
async def list_users(
    session: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    users = await UserRepository(session).list_all()
    plugin_rows = await session.execute(select(UserPluginModel))
    user_plugins = list(plugin_rows.scalars().all())
    return _collect_users(users, user_plugins)


@router.get("/users/{user_id}/plugins", dependencies=[Depends(get_current_admin)])
async def user_plugins(
    user_id: str,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    records = await UserPluginRepository(session).list_for_user(user_id)
    return {
        "user_id": user_id,
        "plugins": [
            {
                "plugin_id": r.plugin_id,
                "is_enabled": r.is_enabled,
                "metadata": r.metadata_json or {},
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
            }
            for r in records
        ],
    }


@router.get("/plugins", dependencies=[Depends(get_current_admin)])
async def list_plugins_admin(
    context: PAIAppContext = Depends(get_app_context),
    session: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    install_rows = await session.execute(select(DevicePluginModel))
    installs = list(install_rows.scalars().all())
    return _collect_plugins(context.orchestrator, installs)


class PluginPolicyView(PluginPolicy):
    """A plugin's admin policy plus what may be set on it."""

    builtin: bool = False  # "Enabled for new users" applies to built-in plugins only


class PluginPolicyUpdate(BaseModel):
    """Body of PUT /system/plugins/{id}/policy: fields left out keep their value."""

    model_config = {"extra": "forbid"}

    enabled_for_new_users: bool | None = None
    ask_each_use: bool | None = None


def _policies(context: PAIAppContext) -> PluginPolicyService:
    service: PluginPolicyService | None = getattr(context.orchestrator.security_manager, "plugin_policies", None)
    if service is None:
        raise HTTPException(status_code=503, detail="Plugin policies are not available")
    return service


def _known_plugin(context: PAIAppContext, plugin_id: str) -> bool:
    pm = context.orchestrator.plugin_manager
    return pm.get_plugin(plugin_id) is not None or plugin_id in pm.services


@router.get("/plugin-policies", dependencies=[Depends(get_current_admin)])
async def list_plugin_policies(context: PAIAppContext = Depends(get_app_context)) -> list[PluginPolicyView]:
    """Every plugin that has an admin policy (a plugin without one has both switches off)."""
    pm = context.orchestrator.plugin_manager
    return [
        PluginPolicyView(**p.model_dump(), builtin=pm.is_builtin_plugin(p.plugin_id))
        for p in await _policies(context).all_policies()
    ]


@router.get("/plugins/{plugin_id}/policy", dependencies=[Depends(get_current_admin)])
async def get_plugin_policy(plugin_id: str, context: PAIAppContext = Depends(get_app_context)) -> PluginPolicyView:
    """One plugin's "Enabled for new users" and "Ask before each use" switches."""
    if not _known_plugin(context, plugin_id):
        raise HTTPException(status_code=404, detail="Plugin not found")
    policy = await _policies(context).get(plugin_id)
    return PluginPolicyView(
        **policy.model_dump(), builtin=context.orchestrator.plugin_manager.is_builtin_plugin(plugin_id)
    )


@router.put("/plugins/{plugin_id}/policy")
async def set_plugin_policy(
    plugin_id: str,
    body: PluginPolicyUpdate,
    context: PAIAppContext = Depends(get_app_context),
    admin_id: str = Depends(get_current_admin),
) -> PluginPolicyView:
    """Change a plugin's admin policy (pai.plugins.policies). "Enabled for new users" affects accounts created from
    now on only; "Ask before each use" makes every use of the plugin ask, for that run only, from the next action."""
    if not _known_plugin(context, plugin_id):
        raise HTTPException(status_code=404, detail="Plugin not found")
    builtin = context.orchestrator.plugin_manager.is_builtin_plugin(plugin_id)
    if body.enabled_for_new_users and not builtin:
        raise HTTPException(
            status_code=422,
            detail="Only built-in plugins can be on for new users; a device plugin needs an install on each device",
        )
    service = _policies(context)
    before = await service.get(plugin_id)
    policy = await service.set(
        plugin_id,
        admin_id=admin_id,
        enabled_for_new_users=body.enabled_for_new_users,
        ask_each_use=body.ask_each_use,
    )
    context.orchestrator.security_manager.audit_logger.record(
        AuditEventType.PLUGIN_POLICY_CHANGED,
        user_id=admin_id,
        plugin_id=plugin_id,
        capability="plugin.policy",
        allowed=True,
        reason=(
            f"enabled_for_new_users {before.enabled_for_new_users} -> {policy.enabled_for_new_users}, "
            f"ask_each_use {before.ask_each_use} -> {policy.ask_each_use}"
        ),
        metadata={
            "enabled_for_new_users": policy.enabled_for_new_users,
            "ask_each_use": policy.ask_each_use,
        },
    )
    return PluginPolicyView(**policy.model_dump(), builtin=builtin)


@router.get("/plugins/{plugin_id}/installations", dependencies=[Depends(get_current_admin)])
async def plugin_installations(
    plugin_id: str,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    result = await session.execute(select(DevicePluginModel).where(DevicePluginModel.plugin_id == plugin_id))
    records = list(result.scalars().all())
    return {
        "plugin_id": plugin_id,
        "installations": [
            {
                "device_id": r.device_id,
                "version": r.version,
                "is_installed": r.is_installed,
                "enabled_on_device": r.enabled_on_device,
                "installed_at": r.installed_at.isoformat() if r.installed_at else None,
                "last_error": r.last_error,
            }
            for r in records
        ],
    }


# ============================================================
# Collectors
# ============================================================


def _device_manager_summary(kernel: Any) -> dict[str, Any]:
    dm = getattr(kernel, "device_manager", None)
    if dm is None:
        return {"available": False}
    connections = getattr(dm, "_connections", {})
    return {"connected": len(connections)}


async def _plugin_manager_summary(kernel: Any) -> dict[str, Any]:
    pm = getattr(kernel, "plugin_manager", None)
    if pm is None:
        return {"available": False}
    try:
        status = await pm.get_status()
        return {
            "initialized": status.get("initialized", False),
            "catalog_size": status.get("plugin_count", 0),
            "plugins": status.get("plugins", []),
            "registry_dir": status.get("plugin_registry_dir"),
        }
    except Exception as exc:  # noqa: BLE001 - failure is logged and reported as unavailable
        logger.warning("plugin manager status failed: %s", exc)
        return {"available": False}


def _agent_manager_summary(kernel: Any) -> dict[str, Any]:
    am = getattr(kernel, "agent_manager", None)
    if am is None:
        return {"available": False}
    agents = getattr(am, "_agents", {})
    return {"agents": len(agents)}


def _executor_manager_summary(kernel: Any) -> dict[str, Any]:
    em = getattr(kernel, "executor_scheduler", None)
    if em is None:
        return {"available": False}
    executors = getattr(em, "_executors", {})
    return {"executors": len(executors)}


def _memory_service_summary(kernel: Any) -> dict[str, Any]:
    mm = getattr(kernel, "memory_manager", None)
    if mm is None:
        return {"available": False}
    return {"initialized": getattr(mm, "_initialized", False)}


async def _collect_devices(kernel: Any) -> list[dict[str, Any]]:
    dm = getattr(kernel, "device_manager", None)
    if dm is None:
        return []

    try:
        all_devices = await dm.registry.all()
    except TypeError:
        all_devices = await dm.registry.all("anonymous")
    except Exception as exc:  # noqa: BLE001 - failure is logged and an empty list is returned
        logger.warning("device list failed: %s", exc)
        return []

    connections = getattr(dm, "_connections", {})

    return [
        {
            "id": getattr(d, "id", None) or getattr(d, "device_id", None) or str(d),
            "name": getattr(d, "name", None) or getattr(d, "id", ""),
            "platform": getattr(d, "platform", None),
            "architecture": getattr(d, "architecture", None),
            "device_type": getattr(d, "device_type", None),
            "status": getattr(d, "status", "unknown"),
            "connected": (getattr(d, "id", None) in connections),
            "last_seen": _iso(getattr(d, "last_seen", None)),
            "hostname": getattr(d, "hostname", None),
            "app_version": getattr(d, "app_version", None),
        }
        for d in all_devices
    ]


def _collect_plugins(kernel: Any, installs: list[Any]) -> list[dict[str, Any]]:
    pm = getattr(kernel, "plugin_manager", None)
    catalog_info: list[PluginInfo] = []
    if pm is not None:
        try:
            catalog_info = pm.get_catalog() or []
        except Exception as exc:  # noqa: BLE001 - failure is logged and the catalog is left empty
            logger.warning("plugin catalog access failed: %s", exc)

    per_plugin: dict[str, list[Any]] = {}
    for row in installs:
        per_plugin.setdefault(row.plugin_id, []).append(row)

    catalog: dict[str, dict[str, Any]] = {}
    for info in catalog_info:
        pid = info.id
        if not pid:
            continue
        catalog[pid] = {
            "id": pid,
            "name": info.name,
            "version": info.version,
            "description": info.description or "",
            "type": info.type or "action",
            "platforms": list(info.platforms or []),
            "architectures": list(info.architectures or []),
            "capabilities": list(info.capabilities or []),
            "package_url": info.packageUrl,
            "checksum": info.checksum,
            "size": info.size or 0,
        }

    for plugin_id in per_plugin:
        if plugin_id not in catalog:
            catalog[plugin_id] = {
                "id": plugin_id,
                "name": plugin_id,
                "version": "",
                "description": "(not in catalog)",
                "plugin_type": "unknown",
                "platforms": [],
                "architectures": [],
                "capabilities": [],
                "package_url": None,
                "checksum": None,
                "size": 0,
            }

    out: list[dict[str, Any]] = []
    for pid, info in catalog.items():
        rows = per_plugin.get(pid, [])
        out.append(
            {
                **info,
                "installations": sum(1 for r in rows if r.is_installed),
                "enabled_on_devices": sum(1 for r in rows if r.enabled_on_device),
                "devices": [
                    {
                        "device_id": r.device_id,
                        "version": r.version,
                        "is_installed": r.is_installed,
                        "enabled_on_device": r.enabled_on_device,
                        "last_error": r.last_error,
                    }
                    for r in rows
                ],
            }
        )
    return out


def _collect_users(users: list[Any], plugin_records: list[Any]) -> list[dict[str, Any]]:
    per_user: dict[str, list[Any]] = {}
    for row in plugin_records:
        per_user.setdefault(row.user_id, []).append(row)

    out: list[dict[str, Any]] = []
    for u in users:
        user_plugins = per_user.get(u.id, [])
        out.append(
            {
                "id": u.id,
                "email": getattr(u, "email", None),
                "is_admin": getattr(u, "is_admin", False),
                "two_factor": bool(getattr(u, "two_factor_enabled_at", None)),  # PAI-SEC-014
                "status": getattr(u, "status", None) or AccountStatus.ACTIVE.value,  # pending = waits for approval (PAI-SEC-016)
                "created_at": _iso(getattr(u, "created_at", None)),
                "plugins_total": len(user_plugins),
                "plugins_enabled": sum(1 for p in user_plugins if p.is_enabled),
                "plugins": [
                    {
                        "plugin_id": p.plugin_id,
                        "is_enabled": p.is_enabled,
                        "metadata": p.metadata_json or {},
                    }
                    for p in user_plugins
                ],
            }
        )
    return out


def _iso(dt: Any) -> str | None:
    if dt is None:
        return None
    try:
        return dt.isoformat()
    except (AttributeError, TypeError, ValueError):
        return str(dt)
