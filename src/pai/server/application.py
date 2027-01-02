"""Main entry point for the Personal AI system."""

from __future__ import annotations

from typing import TypedDict

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from pai.api.admin.static_app import ADMIN_STATIC_DIR, AdminStaticFiles
from pai.api.client_address import parse_trusted_proxies
from pai.api.middleware.auth import AuthMiddleware
from pai.api.middleware.logging import LoggingMiddleware
from pai.api.routes import account as account_routes
from pai.api.routes import admin as admin_routes
from pai.api.routes import admin_ai as admin_ai_routes
from pai.api.routes import agents as agents_routes
from pai.api.routes import alerts as alerts_routes
from pai.api.routes import appearance as appearance_routes
from pai.api.routes import approvals as approvals_routes
from pai.api.routes import auth, chat, devices, plugins, system, tasks
from pai.api.routes import channels as channels_routes
from pai.api.routes import consents as consents_routes
from pai.api.routes import documents as documents_routes
from pai.api.routes import home as home_routes
from pai.api.routes import integrations as integrations_routes
from pai.api.routes import integrations_sign_in as integrations_sign_in_routes
from pai.api.routes import learned as learned_routes
from pai.api.routes import notes as notes_routes
from pai.api.routes import notifications as notifications_routes
from pai.api.routes import observability as observability_routes
from pai.api.routes import plans as plans_routes
from pai.api.routes import saved_prompts as saved_prompts_routes
from pai.api.routes import servers as servers_routes
from pai.api.routes import skills as skills_routes
from pai.api.routes import suggestions as suggestion_routes
from pai.api.routes import terminal as terminal_routes
from pai.api.routes import todo as todo_routes
from pai.api.routes import transfers as transfers_routes
from pai.api.routes import two_factor as two_factor_routes
from pai.api.routes import updates as updates_routes
from pai.api.routes import voice as voice_routes
from pai.api.routes import watches as watches_routes
from pai.api.routes.push_tokens import router as push_tokens_router
from pai.api.routes.schedules import router as schedules_router
from pai.api.security_headers import SecurityHeadersMiddleware
from pai.app_context import PAIAppContext
from pai.config.app import Config
from pai.config.models.app import api_docs_enabled
from pai.security.encryption import configure_encryption_key
from pai.security.tokens.auth import configure_jwt_secret
from pai.server.lifespan import create_lifespan


class DocsRoutes(TypedDict):
    """FastAPI's three docs arguments (a TypedDict, so ``**`` unpacking keeps their types)."""

    docs_url: str | None
    redoc_url: str | None
    openapi_url: str | None


def docs_routes(config: Config) -> DocsRoutes:
    """FastAPI's docs arguments: its defaults when the docs are on, None for all three (no route, 404) when off."""
    if api_docs_enabled(config.api, config.app.environment):
        return {"docs_url": "/docs", "redoc_url": "/redoc", "openapi_url": "/openapi.json"}
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}


def create_app(config: Config, context: PAIAppContext) -> FastAPI:
    # Login tokens are signed with SECURITY__JWT_SECRET. Refuse to start with a missing, placeholder or short one:
    # a guessable secret lets anyone forge a login.
    configure_jwt_secret(config.secrets.jwt_secret)
    # Two-step verification secrets are stored encrypted with SECURITY__ENCRYPTION_KEY (PAI-SEC-014).
    configure_encryption_key(config.secrets.encryption_key)

    app = FastAPI(
        title=config.app.name,
        description=config.app.description,
        version=config.app.version,
        lifespan=create_lifespan(config, context),
        # Every request body is cut off at this size, Content-Length or not (ISS-0444); file routes set their own cap.
        max_body_size=config.api.max_request_body_bytes,
        **docs_routes(config),
    )

    app.state.context = context
    # Which direct peers may tell us the real client address (ISS-0436); read by pai.api.client_address.
    app.state.trusted_proxies = parse_trusted_proxies(config.api.trusted_proxies)

    # Middleware
    app.add_middleware(AuthMiddleware)

    # CORS middleware should be added after AuthMiddleware to ensure that authentication
    # headers are processed before CORS checks. This allows for proper handling of preflight
    #  requests and ensures that authenticated requests are not blocked by CORS policies.
    if config.api.cors.enabled:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=config.api.cors.allow_origins,
            allow_credentials=config.api.cors.allow_credentials,
            allow_methods=config.api.cors.allow_methods,
            allow_headers=config.api.cors.allow_headers,
        )

    # Logging middleware should be added after CORS to ensure that logs capture the final
    # response status, including any CORS headers.
    app.add_middleware(LoggingMiddleware)

    # Outermost: browser security headers on every response, the auth middleware's 401s included (ISS-0441).
    app.add_middleware(SecurityHeadersMiddleware, hsts_max_age_seconds=config.api.hsts_max_age_seconds)

    # Malformed /schedules bodies get the same 422 shape as our own schedule validation.
    from fastapi.exceptions import RequestValidationError

    from pai.api.routes.schedules import request_validation_handler

    app.add_exception_handler(RequestValidationError, request_validation_handler)

    # Routers
    app.include_router(home_routes.router)  # public landing page at "/"
    app.include_router(auth.router, prefix=config.api.prefix)
    app.include_router(appearance_routes.router, prefix=config.api.prefix)  # public: the look clients use
    app.include_router(account_routes.router, prefix=config.api.prefix)
    app.include_router(learned_routes.router, prefix=config.api.prefix)
    app.include_router(two_factor_routes.router, prefix=config.api.prefix)  # PAI-SEC-014
    app.include_router(devices.router, prefix=config.api.prefix)
    app.include_router(plugins.router, prefix=config.api.prefix)
    app.include_router(tasks.router, prefix=config.api.prefix)
    app.include_router(approvals_routes.router, prefix=config.api.prefix)
    app.include_router(consents_routes.router, prefix=config.api.prefix)
    app.include_router(chat.router, prefix=config.api.prefix)
    app.include_router(voice_routes.router, prefix=config.api.prefix)
    app.include_router(agents_routes.router, prefix=config.api.prefix)
    app.include_router(watches_routes.router, prefix=config.api.prefix)
    app.include_router(notes_routes.router, prefix=config.api.prefix)
    app.include_router(todo_routes.router, prefix=config.api.prefix)
    app.include_router(suggestion_routes.router, prefix=config.api.prefix)
    app.include_router(notifications_routes.router, prefix=config.api.prefix)
    app.include_router(plans_routes.router, prefix=config.api.prefix)
    app.include_router(saved_prompts_routes.router, prefix=config.api.prefix)
    app.include_router(integrations_sign_in_routes.router, prefix=config.api.prefix)
    app.include_router(integrations_routes.router, prefix=config.api.prefix)
    app.include_router(skills_routes.router, prefix=config.api.prefix)
    app.include_router(servers_routes.router, prefix=config.api.prefix)
    app.include_router(transfers_routes.router, prefix=config.api.prefix)
    app.include_router(channels_routes.router, prefix=config.api.prefix)
    app.include_router(channels_routes.device_router, prefix=config.api.prefix)
    app.include_router(terminal_routes.router, prefix=config.api.prefix)
    app.include_router(updates_routes.router, prefix=config.api.prefix)
    if config.admin.enabled:
        app.include_router(admin_routes.router, prefix=config.api.prefix)
        from pai.api.routes import admin_audit as admin_audit_routes  # Audit log screen (read-only, admin only)

        app.include_router(admin_audit_routes.router, prefix=config.api.prefix)
        app.include_router(alerts_routes.router, prefix=config.api.prefix)
        from pai.api.routes import backups as backups_routes  # admin Backups (PAI-API-008)

        app.include_router(backups_routes.router, prefix=config.api.prefix)
        from pai.api.routes import admin_skills as admin_skills_routes  # admin Skills (use counts)

        app.include_router(admin_skills_routes.router, prefix=config.api.prefix)
        # admin Registrations: accounts waiting for approval and invite codes (PAI-SEC-016)
        from pai.api.routes import admin_registrations as admin_registrations_routes

        app.include_router(admin_registrations_routes.router, prefix=config.api.prefix)
        # JS/CSS modules for the new tabs of the EXISTING admin page (GET {prefix}/system/admin).
        # The files are public (no data); every API call they make needs an admin bearer token.
        app.mount("/admin/static", AdminStaticFiles(directory=str(ADMIN_STATIC_DIR)), name="admin-static")
    app.include_router(system.router, prefix=config.api.prefix)
    from pai.api.routes import dev_plugins as dev_plugins_routes  # Plugin Lab: every route 404s outside a dev server

    app.include_router(dev_plugins_routes.router, prefix=config.api.prefix)
    from pai.api.routes import dev_code_review as dev_code_review_routes  # Code Review: same dev-only gate

    app.include_router(dev_code_review_routes.router, prefix=config.api.prefix)
    from pai.api.routes import dev_memory as dev_memory_routes  # Memory inspector: same dev-only gate

    app.include_router(dev_memory_routes.router, prefix=config.api.prefix)
    app.include_router(observability_routes.router, prefix=config.api.prefix)
    app.include_router(admin_ai_routes.router, prefix=config.api.prefix)
    app.include_router(documents_routes.router, prefix=config.api.prefix)
    app.include_router(schedules_router, prefix=config.api.prefix)
    app.include_router(push_tokens_router, prefix=config.api.prefix)

    # Short link to the user's Settings page (a static shell; its API calls need a login).
    from fastapi.responses import RedirectResponse

    @app.get("/settings", include_in_schema=False)
    async def _settings_alias() -> RedirectResponse:
        return RedirectResponse(f"{config.api.prefix}/account/settings")

    return app
