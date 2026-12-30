"""Scope check for filesystem permissions: every path must stay inside the allowed roots and out of denied folders."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pai.files import KnownFolder, KnownFolders, PathProblem, resolve_path

from .models import ScopeResult

if TYPE_CHECKING:
    from pai.security.authorization.request import AuthorizationRequest
    from pai.security.permissions.declaration import PermissionDeclaration

# Every parameter that names a place on disk. ALL of them are checked, so `files.copy`/`files.move`
# cannot smuggle a destination outside the roots and a camera `outputPath` is scoped like a `path`.
_HOME_PATH_PARTS = 3  # "/", "home" or "Users", and the user name
# `outputPath` is the legacy spelling (released plugins); new plugins use snake_case, so `output_path` is a path too
PATH_KEYS = ("path", "outputPath", "output_path", "source", "destination", "other")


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


def device_home_from(entries: Iterable[Any], known: KnownFolders | None) -> str | None:
    """The device user's home: from the owner's own entries, else what the device itself reported.

    A device with the default folders has only ``~`` entries, so nothing can be inferred from them. The report only says
    where the owner's ``~`` folders ARE on that device; it adds no folder, and the device checks its own rules again.
    """
    reported = known.get(KnownFolder.HOME) if known is not None else None
    return infer_device_home(entries) or (reported if reported and reported.strip("/") else None)


def _expand(entry: str, home: str | None) -> Path:
    """Resolve one configured folder; ``~`` is the device's home when known, else (legacy) this process's."""
    e = str(entry)
    if home and (e == "~" or e.startswith("~/")):
        e = home + e[1:]
    return Path(e).expanduser().resolve(strict=False)


def known_folders_from(raw: Any) -> KnownFolders | None:
    """The device's reported folders from the trusted scope context (unknown names and relative paths are dropped)."""
    if not isinstance(raw, Mapping):
        return None
    folders = {
        KnownFolder(k): str(v) for k, v in raw.items() if k in KnownFolder._value2member_map_ and str(v).startswith("/")
    }
    return KnownFolders(folders=folders) if folders else None


def _place_target(text: str, home: str | None, roots: list[str], folders: KnownFolders | None) -> Path | PathProblem:
    """One path parameter as an absolute path on the DEVICE.

    A ``~`` path keeps the existing handling. Anything else (an absolute path, or a name such as ``Downloads``,
    ``/Downloads``, ``root``, ``docs/a.txt``) goes through the resolver, never through ``Path.resolve()``, which would place it under the
    BACKEND's working directory (``/app/Downloads``) and make it fail the folder check whatever the device allows.
    """
    if text.startswith("~"):
        return _expand(text, home)
    outcome = resolve_path(text, folders=folders, allowed_roots=roots, device_home=home)
    return outcome if isinstance(outcome, PathProblem) else Path(outcome.path).resolve(strict=False)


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
        known = known_folders_from(request.context.get("known_folders"))
        home = request.context.get("device_home") or device_home_from([*allowed, *denied_in], known)
        roots = [_expand(p, home) for p in allowed]
        # A '~' folder the user excluded whose home is unknown cannot be placed: exclude every path with that tail.
        unplaced = [Path(str(d)[2:]).parts for d in denied_in if str(d).startswith("~/") and not home]
        placed = [_place_target(p, home, [str(r) for r in allowed], known) for p in paths]
        problem = next((t for t in placed if isinstance(t, PathProblem)), None)
        if problem is not None:
            return ScopeResult(False, problem.message, {"path": problem.text, "problem": problem.code.value})
        targets = [t for t in placed if isinstance(t, Path)]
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
        reason = "Path is inside allowed root" if not outside else "Path is outside allowed roots"
        named = [p for p, t in zip(paths, placed, strict=True) if isinstance(t, Path) and t != Path(p).resolve(strict=False)]
        if outside and named:  # say what the name came to, so the user can allow that folder
            reason = f"'{named[0][:80]}' is {outside[0]} on this device, which is outside the allowed folders for this plugin"
        elif outside and not home and any(str(p).startswith("~") for p in allowed):
            reason = (
                "Path is outside allowed roots: this device has not told PAI where its home folder is, so '~' folders "
                "cannot be matched. Add the folder's full path in the plugin's settings, or update the app on that device"
            )
        return ScopeResult(
            not outside,
            reason,
            {"path": str(targets[0]), "paths": [str(t) for t in targets], "roots": [str(r) for r in roots]},
        )
