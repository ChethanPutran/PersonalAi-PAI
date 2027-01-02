"""Ordering parallel steps that touch the same file (PAI-ORCH-026). Pure functions, stdlib only.

The scheduler starts every step whose dependencies are done, at once. Two steps that no edge orders can therefore race:
a write and a read of one file, two writes, a delete under a directory another step reads. This module finds such pairs
from what the capabilities DECLARE (manifest ``resources``, or the table below for the file plugins that do not declare
it yet) and adds a ``depends_on`` edge from the earlier step to the later one, in the order the planner listed them.

What it does not do: it never looks at a value it cannot see at plan time (a ``$ref`` gives no key; the ``$ref`` already
orders that step behind its producer), it does not resolve symlinks, ``~`` or relative paths (the server cannot see the
device's file system; the device re-checks every path), and it orders steps of ONE plan only.
"""

from __future__ import annotations

import dataclasses
import posixpath
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

ANY_DEVICE = "*"


@dataclass(frozen=True)
class Use:
    """One declared use: parameter name, mode, and whether the value's whole subtree is used."""

    param: str
    mode: str  # "read" | "write"
    recursive: bool = False
    recursive_param: str | None = None


@dataclass(frozen=True)
class Key:
    device: str
    path: str
    mode: str
    subtree: bool


R, W = "read", "write"

#: capability -> declared uses for the file plugins (`files`, `files_server`, `files_android`: same ids). A manifest's
#: own `resources` wins over this table.
FILE_FALLBACK: dict[str, tuple[Use, ...]] = {
    "files.list": (Use("path", R, recursive_param="recursive"),),
    "files.read": (Use("path", R),),
    "files.stat": (Use("path", R),),
    "files.hash": (Use("path", R),),
    "files.count": (Use("path", R),),
    "files.grep": (Use("path", R, recursive=True),),
    "files.grep_groups": (Use("path", R, recursive=True),),
    "files.du": (Use("path", R, recursive=True),),
    "files.diff": (Use("path", R), Use("other", R)),
    "files.read_many": (Use("paths", R),),
    "files.write": (Use("path", W),),
    "files.mkdir": (Use("path", W),),
    "files.delete": (Use("path", W, recursive_param="recursive"),),
    "files.copy": (Use("source", R), Use("destination", W)),
    "files.move": (Use("source", W), Use("destination", W)),
    "files.archive": (Use("source", R, recursive=True), Use("destination", W)),
    "files.extract": (Use("source", R), Use("destination", W, recursive=True)),
}

_declared: dict[str, tuple[Use, ...]] = {}  # capability -> uses from manifests (the last one loaded wins)


def load_manifest(manifest: Any) -> int:
    """Register the `resources` every capability of a plugin manifest declares. Returns how many capabilities declared any."""
    n = 0
    for cap in getattr(manifest, "capabilities", None) or []:
        uses = tuple(
            Use(r.param, r.mode, bool(r.recursive), r.recursiveParam)
            for r in (getattr(cap, "resources", None) or [])
            if getattr(r, "kind", "path") == "path"
        )
        if uses:
            _declared[cap.id] = uses
            n += 1
    return n


def reset() -> None:
    _declared.clear()


def uses_of(capability: str | None) -> tuple[Use, ...]:
    cap = capability or ""
    return _declared.get(cap) or FILE_FALLBACK.get(cap, ())


def normalize(value: Any) -> str | None:
    """A comparable path, or None when the value is not a plain literal string (a `$ref`, a number, empty)."""
    if not isinstance(value, str) or not value.strip():
        return None
    v = value.strip()
    if "\\" in v or (len(v) > 1 and v[1] == ":"):
        return v  # not a POSIX path: compare the text as it is
    return posixpath.normpath(v)


def keys_of(spec: Any) -> list[Key]:
    """The resource keys of one step. A value that is not a literal gives no key."""
    uses = uses_of(getattr(spec, "capability", None))
    if not uses:
        return []
    params = getattr(spec, "parameters", None) or {}
    device = getattr(spec, "preferred_device", None) or ANY_DEVICE
    out: list[Key] = []
    for u in uses:
        raw = params.get(u.param)
        values: Iterable[Any] = raw if isinstance(raw, (list, tuple)) else [raw]
        subtree = u.recursive or bool(u.recursive_param and params.get(u.recursive_param) is True)
        for v in values:
            path = normalize(v)
            if path is not None:
                out.append(Key(device, path, u.mode, subtree))
    return out


def _under(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip("/") + "/")


def overlaps(a: Key, b: Key) -> bool:
    """Same resource: devices can be the same, and the paths are equal or one covers the other's subtree."""
    if a.device != b.device and ANY_DEVICE not in (a.device, b.device):
        return False
    return a.path == b.path or (a.subtree and _under(b.path, a.path)) or (b.subtree and _under(a.path, b.path))


def conflicts(a: Key, b: Key) -> bool:
    """Two reads never conflict; anything with a write on the same resource does."""
    return (a.mode == W or b.mode == W) and overlaps(a, b)


def _reaches(deps: dict[str, list[str]], start: str, target: str) -> bool:
    """True when `start` depends, directly or not, on `target`."""
    seen, stack = set(), [start]
    while stack:
        cur = stack.pop()
        for d in deps.get(cur, ()):
            if d == target:
                return True
            if d not in seen and d in deps:
                seen.add(d)
                stack.append(d)
    return False


def add_resource_edges(specs: Sequence[Any]) -> tuple[list[Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ``(specs, added, skipped)``.

    For every pair (i earlier, j later, in list order) that conflicts and that no dependency path orders yet, j gets
    ``depends_on`` i and ``metadata["resource_edges"]`` says why. A pair the plan ALREADY ordered the other way round
    (i depends on j) is left alone and reported in ``skipped``: the planner said so on purpose. Deterministic: the
    same plan always gets the same edges. Steps without keys, and plans without conflicts, come back unchanged.
    """
    specs = list(specs)
    keys = [keys_of(s) for s in specs]
    if not any(keys):
        return specs, [], []
    ids = [str(s.id) for s in specs]
    deps: dict[str, list[str]] = {
        i: list(getattr(s, "depends_on", None) or []) for i, s in zip(ids, specs, strict=False)
    }
    reasons: dict[str, list[dict[str, Any]]] = {}
    added: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for j in range(len(specs)):
        for i in range(j):
            if not keys[i] or not keys[j] or ids[i] == ids[j]:
                continue
            hit = next(((a, b) for a in keys[i] for b in keys[j] if conflicts(a, b)), None)
            if hit is None:
                continue
            if _reaches(deps, ids[j], ids[i]):
                continue  # already ordered earlier -> later
            if _reaches(deps, ids[i], ids[j]):
                skipped.append(
                    {"after": ids[i], "step": ids[j], "path": hit[1].path, "why": "plan orders them the other way"}
                )
                continue
            deps[ids[j]].append(ids[i])
            mode = "write" if W in (hit[0].mode, hit[1].mode) else "read"
            edge = {"step": ids[j], "after": ids[i], "path": hit[1].path, "mode": mode}
            reasons.setdefault(ids[j], []).append({k: edge[k] for k in ("after", "path", "mode")})
            added.append(edge)
    if not added:
        return specs, [], skipped
    out = []
    for s, sid in zip(specs, ids, strict=False):
        if sid in reasons:
            s = dataclasses.replace(
                s,
                depends_on=list(deps[sid]),
                metadata={**(getattr(s, "metadata", None) or {}), "resource_edges": reasons[sid]},
            )
        out.append(s)
    return out, added, skipped
