"""Cross-site request check for requests signed in by the login COOKIE (ISS-0443).

A browser sends the ``access_token`` cookie along with any request to this site. SameSite stops other sites, but every
sub-domain of the same registrable domain (``*.chethan.dev``) counts as the SAME site, so a page there could still post a
form here with the user's cookie. A request that authenticated with the cookie and changes something must therefore
come from a page of this server: its ``Origin`` (or, when a browser sends none, its ``Referer``) must name this host.

A request with an ``Authorization: Bearer`` header is not affected: another site cannot make a browser add one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from urllib.parse import urlsplit

#: Methods that never change anything and so need no origin check.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _host_of(url: str | None) -> str | None:
    """``host[:port]`` of a URL in lower case, or None when it has none (``null``, garbage)."""
    if not url:
        return None
    try:
        netloc = urlsplit(url.strip()).netloc
    except ValueError:
        return None
    return netloc.lower() or None


def cookie_request_allowed(method: str, headers: Mapping[str, str], own_hosts: Iterable[str | None]) -> bool:
    """True when a cookie-authenticated request may go on: a safe method, or an ``Origin`` / ``Referer`` whose host
    is one of ``own_hosts`` (the request's ``Host`` header and the configured public address). No origin at all on a
    state-changing request is refused: every browser sends one on a cross-site POST, and our own pages send one too."""
    if method.upper() in SAFE_METHODS:
        return True
    hosts = {h.lower() for h in own_hosts if h}
    source = headers.get("origin") or headers.get("referer")
    host = _host_of(source)
    return host is not None and host in hosts


def public_host(context: object) -> str | None:
    """Host of ``integrations.public_base_url`` (the address users type), if configured; never raises."""
    settings = getattr(context, "running_settings", None)
    integrations = settings.get("integrations") if isinstance(settings, dict) else None
    url = integrations.get("public_base_url") if isinstance(integrations, dict) else None
    return _host_of(url) if isinstance(url, str) else None
