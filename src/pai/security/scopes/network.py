"""Scope check for network permissions: the target host must be on the allowlist.

The target is a ``url`` (http/https) or a ``host`` with an optional ``port`` (system_server ``network.check``).
The allowlist is trusted server config (``security.authorization.network_hosts``); empty denies everything,
``"*"`` allows any host.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from .models import ScopeResult

if TYPE_CHECKING:
    from pai.security.authorization.request import AuthorizationRequest
    from pai.security.permissions.declaration import PermissionDeclaration

WILDCARD_HOST = "*"
MAX_PORT = 65535
# Letters, digits, dots, hyphens and colons (IPv6 literal); no scheme, path, space or credentials.
_HOST_RE = re.compile(r"^[A-Za-z0-9.\-:]{1,253}$")


def _port_ok(raw: object) -> bool:
    """A port is absent or an integer 1..65535 (a bool is not a port)."""
    if raw is None or raw == "":
        return True
    if isinstance(raw, bool):
        return False
    if not isinstance(raw, (int, str)):
        return False
    try:
        return 1 <= int(raw) <= MAX_PORT
    except ValueError:
        return False


class NetworkScope:
    @staticmethod
    def evaluate(request: AuthorizationRequest, permission: PermissionDeclaration) -> ScopeResult:
        url = request.resource.id
        param = request.parameters.get("url")
        if url and param and param != url:
            return ScopeResult(False, "Authorized resource does not match 'url' parameter", {})
        url = url or param
        if url:
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                return ScopeResult(False, "Only valid HTTP(S) URLs are permitted", {})
            host = parsed.hostname.lower()
        else:
            raw_host = request.parameters.get("host")
            if not isinstance(raw_host, str) or not raw_host:
                return ScopeResult(False, "Network permission requires a url or a host", {})
            if not _HOST_RE.match(raw_host):
                return ScopeResult(False, "Only a plain host name or address is permitted", {})
            if not _port_ok(request.parameters.get("port")):
                return ScopeResult(False, "The port must be a number from 1 to 65535", {})
            host = raw_host.lower()
        allow = request.context.get("network_hosts", [])
        if not allow:
            return ScopeResult(False, "No network hosts configured", {})
        allowed = any(
            item == WILDCARD_HOST or host == item.lower() or host.endswith("." + item.lower()) for item in allow
        )
        return ScopeResult(allowed, "Host allowed" if allowed else "Host not in allowlist", {"host": host})
