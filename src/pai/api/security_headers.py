"""Browser security headers on every HTTP response, and the Content-Security-Policy of the user web pages (ISS-0441).

Two parts:

* ``SecurityHeadersMiddleware`` (pure ASGI, so streamed responses such as SSE are not buffered) adds a safe default to
  EVERY response unless the route already set that header: ``nosniff``, no framing (``X-Frame-Options`` and
  ``frame-ancestors``), no referrer, a minimal ``Permissions-Policy`` (the web chat's voice needs the microphone on its
  own origin) and, over https, ``Strict-Transport-Security``. Pages with their own stricter CSP (the admin console, the
  terminal, the integrations sign-in pages) keep it: nothing here overwrites a header a route set.
* ``user_page_response`` serves a user web page (home, chat, login, help, settings, reset, the old admin page) with a
  real CSP: scripts only from this origin plus the exact inline ``<script>`` blocks of the page as it is sent, by their
  sha256 hash. An injected script (one a bug let through into the page) has no matching hash and does not run, so it
  cannot read the login token kept in the browser. Inline styles stay allowed (``'unsafe-inline'`` for style only):
  the pages use ``style=`` attributes, and a style cannot run code.

Https is decided from the connection itself, or from ``X-Forwarded-Proto`` only when the direct peer is a trusted
proxy (``api.trusted_proxies``, the same rule as the client address).
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import re

from fastapi.responses import HTMLResponse
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pai.api.client_address import IPNetwork

__all__ = [
    "DEFAULT_CSP",
    "PERMISSIONS_POLICY",
    "SecurityHeadersMiddleware",
    "inline_script_hashes",
    "page_response",
    "user_page_csp",
    "user_page_response",
]

# A response without a CSP of its own (JSON, error pages, ...) may still not be framed and may not set a <base>.
DEFAULT_CSP = "frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
# The web chat's voice call asks for the microphone on this origin; nothing else is needed by any page.
PERMISSIONS_POLICY = "camera=(), geolocation=(), microphone=(self), payment=(), usb=()"
HSTS_HEADER = "strict-transport-security"

_DEFAULTS: tuple[tuple[str, str], ...] = (
    ("x-content-type-options", "nosniff"),
    ("x-frame-options", "DENY"),
    ("referrer-policy", "no-referrer"),
    ("permissions-policy", PERMISSIONS_POLICY),
    ("content-security-policy", DEFAULT_CSP),
)

# An inline (executable) script: a <script> tag WITHOUT a src attribute. Its hash covers the text between the tags.
_INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script\s*>", re.IGNORECASE | re.DOTALL)
# A Host header we are willing to echo into connect-src (name or address, optional port).
_SAFE_HOST = re.compile(r"^[A-Za-z0-9.\-]+(:\d{1,5})?$|^\[[0-9A-Fa-f:.]+\](:\d{1,5})?$")


def inline_script_hashes(html: str) -> list[str]:
    """CSP source expressions (``'sha256-...'``) for every inline script of ``html``, in page order, no duplicates."""
    hashes: list[str] = []
    for match in _INLINE_SCRIPT.finditer(html):
        digest = base64.b64encode(hashlib.sha256(match.group(1).encode("utf-8")).digest()).decode("ascii")
        source = f"'sha256-{digest}'"
        if source not in hashes:
            hashes.append(source)
    return hashes


def user_page_csp(html: str, host: str | None) -> str:
    """The CSP of one user web page as sent: this origin's scripts plus the page's own inline scripts by hash."""
    scripts = " ".join(["'self'", *inline_script_hashes(html)])
    # 'self' covers same-origin WebSockets in current browsers; the explicit ws(s) origin keeps older ones working.
    sockets = f" wss://{host} ws://{host}" if host and _SAFE_HOST.match(host) else ""
    return (
        "default-src 'self'; "
        f"script-src {scripts}; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "media-src 'self' blob:; "  # voice samples and replies are played from blob: URLs
        "font-src 'self' data:; "
        f"connect-src 'self'{sockets}; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )


def page_response(html: str, *, host: str | None, cache_control: str = "no-cache") -> HTMLResponse:
    """``html`` (already rendered: look stamped, header filled) with its CSP and cache policy."""
    return HTMLResponse(
        html,
        headers={"Content-Security-Policy": user_page_csp(html, host), "Cache-Control": cache_control},
    )


def user_page_response(request: Request, html: str, *, cache_control: str = "no-cache") -> HTMLResponse:
    """``page_response`` for a page route: the WebSocket origin is the request's own host."""
    return page_response(html, host=request.headers.get("host"), cache_control=cache_control)


def _peer_is_trusted(scope: Scope, trusted: tuple[IPNetwork, ...]) -> bool:
    client = scope.get("client")
    if not trusted or not client:
        return False
    try:
        peer = ipaddress.ip_address(client[0])
    except ValueError:
        return False
    return any(peer in net for net in trusted)


def _is_https(scope: Scope, trusted: tuple[IPNetwork, ...]) -> bool:
    if scope.get("scheme") == "https":
        return True
    if not _peer_is_trusted(scope, trusted):
        return False
    headers: list[tuple[bytes, bytes]] = scope.get("headers", [])
    for name, value in headers:
        if name == b"x-forwarded-proto":
            proto: str = value.decode("latin-1").split(",")[0].strip().lower()
            return proto == "https"
    return False


class SecurityHeadersMiddleware:
    """Adds the default security headers to every HTTP response that does not already carry them (see module doc)."""

    def __init__(self, app: ASGIApp, *, hsts_max_age_seconds: int = 0) -> None:
        self.app = app
        self.hsts_max_age_seconds = hsts_max_age_seconds

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        trusted: tuple[IPNetwork, ...] = getattr(scope["app"].state, "trusted_proxies", ()) if "app" in scope else ()
        hsts = (
            f"max-age={self.hsts_max_age_seconds}; includeSubDomains"
            if self.hsts_max_age_seconds > 0 and _is_https(scope, trusted)
            else None
        )

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers: list[tuple[bytes, bytes]] = list(message.get("headers", []))
                present = {name.lower() for name, _ in headers}
                for name, value in _DEFAULTS:
                    if name.encode() not in present:
                        headers.append((name.encode(), value.encode()))
                if hsts and HSTS_HEADER.encode() not in present:
                    headers.append((HSTS_HEADER.encode(), hsts.encode()))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)
