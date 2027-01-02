"""JWT authentication middleware."""

from __future__ import annotations

import re

from fastapi import Request
from loguru import logger
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import JSONResponse, Response

from pai.api.csrf import cookie_request_allowed, public_host
from pai.common.constants import API_PREFIX
from pai.security.tokens.auth import decode_access_token
from pai.security.tokens.device_scope import decode_device_token, device_path_allowed, device_token_issued_at
from pai.security.tokens.login_revocation import login_token_is_current
from pai.security.tokens.stream_ticket import redeem_stream_ticket

# ============================================================
# Public paths — exact match after trailing-slash normalization
# ============================================================
_PUBLIC_PATHS: set[str] = {
    "/",
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/favicon.ico",
    "/chat",  # the web chat shell (no data; its API calls need a token)
    "/reset-password",  # the web "Reset your password" page (no data; it posts to /api/v1/auth/reset-password)
    "/web-device.js",
    "/code-step.js",
    "/voice-prefs.js",
    "/message-actions.js",  # the web chat's Copy and Edit buttons (no data)
    "/reply-recovery.js",  # the web chat's recovery from a dead reply stream (no data)
    "/voice-captions.js",  # the web voice call's live captions (no data)
    "/prompt-tools.js",
    "/integrations-settings.js",
    "/todo-settings.js",
    "/suggestions.js",
    "/learned.js",
    "/skills-settings.js",
    "/skill-run.js",
    "/mic-worklet.js",  # the web voice call's microphone worklet (no data)
    "/approval-dialog.js",
    "/site-header.js",  # the site header's account menu (no data)
    "/site.css",  # shared theme of the web pages (no data)
    f"{API_PREFIX}/health",
    f"{API_PREFIX}/system/health",
    f"{API_PREFIX}/devices/enroll",  # a managed container trades its single-use secret for a device token
    f"{API_PREFIX}/appearance",  # which look the app uses (no data; the sign-in screen needs it)
    f"{API_PREFIX}/auth/register",
    f"{API_PREFIX}/auth/registration",  # how new accounts are taken (mode only, PAI-SEC-016)
    f"{API_PREFIX}/auth/login",
    f"{API_PREFIX}/auth/login/two-factor",  # second sign-in step: the challenge in the body is the credential
    f"{API_PREFIX}/auth/reset-password",
    "/settings",  # alias redirecting to the page below
    f"{API_PREFIX}/account/settings",  # the Settings page shell (no data; its API calls need a token)
    f"{API_PREFIX}/account/help",  # the capabilities help page (static, no data)
    f"{API_PREFIX}/system/admin",
}


# GET {API_PREFIX}/tasks/{session_id}/events (SSE). Nothing else accepts a query-string token.
_SSE_PATH = re.compile(rf"^{re.escape(API_PREFIX)}/tasks/[^/]+/events$")


# The pages of a browser sign-in at a connected service. That browser has no login; the pages check their own single-use
# secret and cookie (pai.integrations.oauth).
_SIGN_IN_PATH = re.compile(rf"{re.escape(API_PREFIX)}/integrations/oauth/(start|[0-9a-f]{{32}}/callback)")

# Static JS/CSS modules of the admin page's extra tabs. Its API calls (/api/v1/admin/*) still need an
# admin bearer token; only the files themselves are public.
_PUBLIC_PREFIXES: tuple[str, ...] = ("/admin/static/", "/theme/")


def _normalize_path(path: str) -> str:
    stripped = path.rstrip("/")
    return stripped or "/"


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = _normalize_path(request.url.path)
        method = request.method

        if method == "OPTIONS":
            return await call_next(request)

        if path in _PUBLIC_PATHS or path.startswith(_PUBLIC_PREFIXES) or _SIGN_IN_PATH.fullmatch(path):
            logger.debug("authz: public {} {}", method, path)
            return await call_next(request)

        auth_header = request.headers.get("Authorization", "")
        token = None

        if auth_header.startswith("Bearer "):
            token = auth_header[len("Bearer ") :].strip()

        if not token:
            token = request.cookies.get("access_token")
            if token and not cookie_request_allowed(
                method,
                request.headers,
                (request.headers.get("host"), public_host(getattr(request.app.state, "context", None))),
            ):
                # Signed in by the cookie, changing something, and not from a page of this server (ISS-0443).
                logger.warning("authz: reject {} {}: cookie request from another origin", method, path)
                return JSONResponse(
                    {"detail": "This request did not come from a page of this server", "code": "cross_site_request"},
                    status_code=403,
                )

        # EventSource cannot set headers: the SSE status stream ONLY may be opened with a single-use ?ticket= from
        # POST /auth/stream-ticket (ISS-0442). The long-lived login token is never taken from its URL any more.
        if not token and method == "GET" and _SSE_PATH.match(path) and request.query_params.get("ticket"):
            context = getattr(request.app.state, "context", None)
            ticket_user = await redeem_stream_ticket(context, request.query_params.get("ticket")) if context else None
            if ticket_user is None:
                logger.warning("authz: reject {} {} — invalid, used or expired stream ticket", method, path)
                return JSONResponse(
                    {"detail": "Invalid or expired stream ticket", "code": "invalid_ticket"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
            if "state" not in request.scope:
                request.scope["state"] = {}
            request.scope["state"]["user_id"] = ticket_user
            request.scope["state"]["token"] = None
            request.state.user_id = ticket_user
            request.state.token = None
            request.state.device_scope = None
            return await call_next(request)

        if not token:
            logger.warning(
                "authz: reject {} {} — missing token",
                method,
                path,
            )
            return JSONResponse(
                {
                    "detail": "Missing or invalid token",
                    "code": "missing_token",
                },
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )

        user_id = decode_access_token(token)
        device_scope = None
        if user_id is not None:
            # A signed login token outlives a password change and the account itself: refuse it then (F-SEC-A7).
            context = getattr(request.app.state, "context", None)
            if context is not None:
                try:
                    current = await login_token_is_current(context, user_id, token)
                except Exception:  # noqa: BLE001  (never let the call through)
                    current = False
                if not current:
                    logger.warning(
                        "authz: login token for {}… refused on {} {}: password changed or account gone",
                        user_id[:8],
                        method,
                        path,
                    )
                    return JSONResponse(
                        {"detail": "This session is no longer valid. Please sign in again.", "code": "login_revoked"},
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
        if user_id is None:
            scoped = decode_device_token(token)
            if scoped is not None:
                # A managed container's credential: only the routes a device agent needs, only for its own device.
                if not device_path_allowed(method, path, scoped[1]):
                    logger.warning("authz: device token for {} refused on {} {}", scoped[1][:8], method, path)
                    return JSONResponse(
                        {"detail": "This device credential cannot call this route", "code": "device_scope"},
                        status_code=403,
                    )
                user_id, device_scope = scoped
                # A signed token outlives its device: refuse it once the device is deleted, is someone else's, or the
                # token predates the deletion. Only the registration call may run for a device that does not exist yet.
                try:
                    dm = request.app.state.context.orchestrator.device_manager
                    current = await dm.token_is_current(
                        user_id,
                        device_scope,
                        device_token_issued_at(token),
                        allow_unregistered=(method == "POST" and path == f"{API_PREFIX}/devices/register"),
                    )
                except Exception as exc:  # noqa: BLE001 - the check could not be made: never let the call through
                    logger.warning("authz: cannot verify device {} for {} {}: {}", device_scope[:8], method, path, exc)
                    return JSONResponse(
                        {"detail": "Device credential could not be verified", "code": "device_check_unavailable"},
                        status_code=503,
                    )
                if not current:
                    logger.warning(
                        "authz: device token for {} refused on {} {}: revoked or device gone",
                        device_scope[:8],
                        method,
                        path,
                    )
                    return JSONResponse(
                        {"detail": "This device credential is no longer valid", "code": "device_revoked"},
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
        if user_id is None:
            logger.warning(
                "authz: reject {} {} — invalid or expired token",
                method,
                path,
            )
            return JSONResponse(
                {
                    "detail": "Invalid or expired token",
                    "code": "invalid_token",
                },
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )

        logger.debug(
            "authz: allow {} {} user={}…",
            method,
            path,
            user_id[:8],
        )

        if "state" not in request.scope:
            request.scope["state"] = {}
        request.scope["state"]["user_id"] = user_id
        request.scope["state"]["token"] = token
        request.state.user_id = user_id
        request.state.token = token
        request.state.device_scope = device_scope

        return await call_next(request)
