"""Static hosting of the admin page's extra-tab assets at /admin/static (ES modules, no CDN)."""

from __future__ import annotations

from pathlib import Path

from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

ADMIN_STATIC_DIR = Path(__file__).resolve().parent / "static"

# Strict CSP sent with the asset files: only our own files, no inline style/script. connect-src 'self' lets the panel call the API on the same origin.
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)

# The terminal tab is the one page that needs inline styles: xterm.js creates <style> elements at run time (dimensions,
# theme). Scripts stay 'self' only, so this cannot run injected code.
TERMINAL_CSP = CSP.replace("style-src 'self'", "style-src 'self' 'unsafe-inline'")

SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"}


class AdminStaticFiles(StaticFiles):
    """StaticFiles + security headers + cache policy (everything revalidates: a changed script shows on the next load, an unchanged one is a cheap 304)."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Content-Security-Policy"] = TERMINAL_CSP if path == "terminal.html" else CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = (
            "no-cache"  # StaticFiles sends ETag/Last-Modified, so unchanged files cost a 304
        )
        return response
