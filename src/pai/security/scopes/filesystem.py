"""Scope check for filesystem permissions: every path must stay inside the allowed roots and out of denied folders."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .models import ScopeResult

if TYPE_CHECKING:
    from pai.security.authorization.request import AuthorizationRequest
    from pai.security.permissions.declaration import PermissionDeclaration

# Every parameter that names a place on disk. ALL of them are checked, so `files.copy`/`files.move`
# cannot smuggle a destination outside the roots and a camera `outputPath` is scoped like a `path`.
_HOME_PATH_PARTS = 3  # "/", "home" or "Users", and the user name
PATH_KEYS = ("path", "outputPath", "source", "destination", "other")


def request_paths(parameters: Mapping[str, Any]) -> list[str]:
    paths = [str(parameters[k]) for k in PATH_KEYS if parameters.get(k)]
    many = parameters.get("paths")  # files.read_many: every entry is checked too
    if isinstance(many, (list, tuple)):
        paths += [str(p) for p in many if p]
    return paths


def infer_device_home(entries: Iterable[Any]) -> str | None:
    """The device user's home, read from the owner's OWN settings (never from the request).

    ``~`` in a device's allowed/denied folders means the DEVICE's home, not the backend's (the backend
    runs as another user, often in a container). When the owner's entries also name an absolute folder
    under ``/home/<user>`` or ``/Users/<user>``, that user's home is the answer, if it is unambiguous.
    """
    homes = set()
    for e in entries:
        parts = Path(str(e)).parts
        if len(parts) >= _HOME_PATH_PARTS and parts[0] == "/" and parts[1] in ("home", "Users"):
            homes.add("/".join(parts[:3]).replace("//", "/"))
    return homes.pop() if len(homes) == 1 else None


def _expand(entry: str, home: str | None) -> Path:
    """Resolve one configured folder; ``~`` is the device's home when known, else (legacy) this process's."""
    e = str(entry)
    if home and (e == "~" or e.startswith("~/")):
        e = home + e[1:]
    return Path(e).expanduser().resolve(strict=False)


class FilesystemScope:
    @staticmethod
    def evaluate(request: AuthorizationRequest, permission: PermissionDeclaration) -> ScopeResult:
        given = request_paths(request.parameters)
        rid = request.resource.id
        if rid and given and rid not in given:
            return ScopeResult(False, "Authorized resource does not match 'path' parameter", {})
        paths = list(dict.fromkeys([*([rid] if rid else []), *given]))
        if not paths:
            # The capability may omit the path only if its manifest does not require one (the camera
            # then writes to its own fixed default folder: nothing caller-chosen to contain).
            if request.context.get("filesystem_path_optional"):
                return ScopeResult(True, "No caller-chosen path: the plugin uses its own default location", {})
            return ScopeResult(False, "Filesystem permission requires a path", {})
        allowed = request.context.get("filesystem_roots", [])
        if not allowed:
            return ScopeResult(False, "No filesystem roots configured", {})
        denied_in = list(request.context.get("filesystem_denied", []))
        home = request.context.get("device_home") or infer_device_home([*allowed, *denied_in])
        roots = [_expand(p, home) for p in allowed]
        # A '~' folder the user excluded whose home is unknown cannot be placed: exclude every path with that tail.
        unplaced = [Path(str(d)[2:]).parts for d in denied_in if str(d).startswith("~/") and not home]
        targets = [_expand(p, home) for p in paths]
        denied = [_expand(p, home) for p in denied_in]
        tail_blocked = [t for t in targets for u in unplaced if u and tuple(t.parts[-len(u) :]) == tuple(u)]
        if tail_blocked:
            return ScopeResult(
                False, "Path is in a folder you excluded in this plugin's settings", {"path": str(tail_blocked[0])}
            )
        blocked = [t for t in targets if any(t == d or d in t.parents for d in denied)]
        if blocked:
            return ScopeResult(
                False,
                "Path is in a folder you excluded in this plugin's settings",
                {"path": str(blocked[0]), "denied": [str(d) for d in denied]},
            )
        outside = [t for t in targets if not any(t == r or r in t.parents for r in roots)]
        return ScopeResult(
            not outside,
            "Path is inside allowed root" if not outside else "Path is outside allowed roots",
            {"path": str(targets[0]), "paths": [str(t) for t in targets], "roots": [str(r) for r in roots]},
        )
