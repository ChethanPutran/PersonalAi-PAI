"""The folder facts the planner is shown (design PAI-PLG-015, 5.5): real paths per device, never guessed ones."""

from __future__ import annotations

from collections.abc import Sequence

from pai.files.models import DeviceFolders, KnownFolder, PathProblem, PathSource, ResolvedPath
from pai.files.resolver import resolve_path
from pai.security.guards.llm_guard import BOUNDARY_ESCAPE_RE, BOUNDARY_REPLACEMENT

_MAX_DEVICES = 6
_MAX_ROOTS = 4
_SHOWN = (
    KnownFolder.DOWNLOADS,
    KnownFolder.DOCUMENTS,
    KnownFolder.PICTURES,
    KnownFolder.DCIM,
    KnownFolder.MUSIC,
    KnownFolder.VIDEOS,
    KnownFolder.HOME,
    KnownFolder.ROOT,
)


def _clean(value: str, limit: int) -> str:
    """Device text is data: one line, clipped, boundary tokens escaped."""
    return BOUNDARY_ESCAPE_RE.sub(BOUNDARY_REPLACEMENT, " ".join(str(value).split())[:limit])


def _inside(path: str, roots: Sequence[str]) -> bool:
    return any(path == r.rstrip("/") or path.startswith(r.rstrip("/") + "/") for r in roots)


def folders_block(devices: Sequence[DeviceFolders]) -> str:
    """One bounded line group per device: the alias words that resolve there, to which path, and whether it is allowed.

    Paths only (never file names). A folder the device did not report and no platform default covers is left out, so
    the planner is never offered a word that cannot resolve.
    """
    lines: list[str] = []
    for device in list(devices)[:_MAX_DEVICES]:
        entries: list[str] = []
        for folder in _SHOWN:
            outcome = resolve_path(
                folder.value, folders=device.known, allowed_roots=device.allowed_roots, device_home=None
            )
            if isinstance(outcome, PathProblem):
                continue
            entries.append(_entry(folder, outcome, device.allowed_roots))
        roots = ", ".join(_clean(r, 120) for r in device.allowed_roots[:_MAX_ROOTS]) or "none set"
        lines.append(f"- {_clean(device.name, 60)}: {'; '.join(entries) or 'no named folders known'}. Allowed: {roots}")
    return "\n".join(lines)


def _entry(folder: KnownFolder, outcome: ResolvedPath, roots: Sequence[str]) -> str:
    state = "allowed" if _inside(outcome.path, roots) else "NOT allowed"
    guess = ", default" if outcome.source is PathSource.FALLBACK else ""
    return f"{folder.value} = {_clean(outcome.path, 160)} ({state}{guess})"
