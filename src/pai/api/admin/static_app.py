"""Static hosting of the admin page's extra-tab assets at /admin/static (ES modules, no CDN)."""

from __future__ import annotations

import hashlib
import re
from http import HTTPStatus
from pathlib import Path

from starlette.responses import HTMLResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from pai.appearance import look_of_app, stamp_look

ADMIN_STATIC_DIR = Path(__file__).resolve().parent / "static"

# Strict CSP sent with the asset files: only our own files, no inline style/script. connect-src 'self' lets the panel call the API on the same origin.
# media-src blob: is for sound the panel fetched itself (voice samples, the speech test); no address can be played.
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; media-src blob:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)

# The terminal tab is the one page that needs inline styles: xterm.js creates <style> elements at run time (dimensions,
# theme). Scripts stay 'self' only, so this cannot run injected code.
TERMINAL_CSP = CSP.replace("style-src 'self'", "style-src 'self' 'unsafe-inline'")

SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"}


ASSET_URL = "/admin/static/"
# ``v/<version>/js/main.js`` is ``js/main.js``: the version only makes the address new. Any version is answered with the
# current file, so a tab from before an update still gets one (and reloads itself when it no longer fits).
_VERSION_PREFIX = re.compile(r"^v/[0-9a-f]{12}/")
_ASSET_LINK = re.compile(r'(?P<attr>\b(?:src|href)=")/admin/static/(?!v/)')


def asset_version(root: Path = ADMIN_STATIC_DIR) -> str:
    """A short id that changes whenever any file under ``root`` changes (path, time or size; the files are not read)."""
    digest = hashlib.sha256()
    for file in sorted(p for p in root.rglob("*") if p.is_file()):
        stat = file.stat()
        digest.update(f"{file.relative_to(root).as_posix()}|{stat.st_mtime_ns}|{stat.st_size}\n".encode())
    return digest.hexdigest()[:12]


def version_assets(html: str, version: str) -> str:
    """Point a page's own scripts and styles at ``/admin/static/v/<version>/``.

    ``Cache-Control: no-cache`` asks every cache to check for a newer file, but a proxy or CDN may be set to ignore it
    and hand out old files after an update (ISS-0463). A new address cannot be in any cache. Modules import each other
    by relative path, so the version in the page's address carries over to all of them."""
    return _ASSET_LINK.sub(rf"\g<attr>{ASSET_URL}v/{version}/", html)


class AdminStaticFiles(StaticFiles):
    """StaticFiles + security headers + cache policy (everything revalidates: a changed script shows on the next load, an unchanged one is a cheap 304)."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        path = _VERSION_PREFIX.sub("", path)
        response = await super().get_response(path, scope)
        if path.endswith(".html") and response.status_code == HTTPStatus.OK:
            # Pages carry the configured look on <html> (PAI-FE-011 phase 8), like the /admin page itself.
            page = (ADMIN_STATIC_DIR / path).read_text(encoding="utf-8")
            response = HTMLResponse(version_assets(stamp_look(page, look_of_app(scope.get("app"))), asset_version()))
        response.headers["Content-Security-Policy"] = TERMINAL_CSP if path == "terminal.html" else CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = (
            "no-cache"  # StaticFiles sends ETag/Last-Modified, so unchanged files cost a 304
        )
        return response
