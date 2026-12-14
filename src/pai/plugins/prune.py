"""``pai-prune-plugins``: retire old plugin versions from the registry without losing what a device or app still needs.

A released version is immutable (``pai-check-plugin-versions``), so removing one is a reviewed act: this tool lists
what can go and why everything else stays, and with ``--apply`` MOVES the folders to ``plugin_registry/archive/`` (git
history and the archive keep them) and records them in ``plugin_registry/prune.json``, the only list of removals the
immutability check accepts.

A version is kept when ANY of these holds (per plugin folder):

* it is one of the newest ``--keep`` versions (default 3);
* it is the **floor**: the newest version the oldest supported app can still run (``min_supported_app``, the manifest
  schema range and this runtime), so the oldest client we support never ends up with nothing;
* a device still has it installed (``--installed FILE`` or ``--database-url``): rollback, update checks and the
  changelog read it;
* it is the only version left.

The tool refuses ``--apply`` unless it was told what devices run (``--installed`` / ``--database-url``), or
``--ignore-installed`` is given on purpose.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from pai.plugins.versioning import Policy, PolicyError, find_root, load_policy
from pai.version import RUNTIME_VERSION, check_compatibility, version_key

PRUNE_FILE = "prune.json"
ARCHIVE_DIR = "archive"
DEFAULT_KEEP = 3


@dataclass(frozen=True)
class Decision:
    """What happens to one version of one plugin folder, and why."""

    folder: str
    version: str
    prune: bool
    reasons: tuple[str, ...]


@dataclass
class _Version:
    folder: str
    version: str
    plugin_ids: set[str] = field(default_factory=set)
    # (schemaVersion, minPaiVersion, minAppVersion) of each platform manifest
    facts: list[tuple[int, str | None, str | None]] = field(default_factory=list)


def _collect(registry: Path) -> dict[str, list[_Version]]:
    out: dict[str, list[_Version]] = {}
    for folder in sorted(p for p in registry.iterdir() if p.is_dir() and not p.name.startswith(".")):
        for vdir in sorted(p for p in folder.iterdir() if p.is_dir() and not p.name.startswith(".")):
            v = _Version(folder.name, vdir.name)
            for mf in sorted(vdir.glob("*/manifest.json")):
                raw = json.loads(mf.read_text(encoding="utf-8"))
                runtime = raw.get("runtime") or {}
                v.plugin_ids.add(str(raw.get("id", folder.name)))
                v.facts.append(
                    (int(raw.get("schemaVersion", 1)), runtime.get("minPaiVersion"), runtime.get("minAppVersion"))
                )
            if v.facts:
                out.setdefault(folder.name, []).append(v)
    for versions in out.values():
        versions.sort(key=lambda v: version_key(v.version), reverse=True)
    return out


def _runs_on_oldest_supported(v: _Version, policy: Policy) -> bool:
    """Can the oldest supported app (and this runtime) still run every platform build of this version?"""
    return all(
        check_compatibility(
            schema_version=schema,
            min_runtime=min_rt,
            min_app=min_app,
            runtime_version=RUNTIME_VERSION,
            app_version=policy.min_supported_app,
        ).compatible
        and policy.manifest_schema_min <= schema <= policy.manifest_schema_max
        for schema, min_rt, min_app in v.facts
    )


def plan(
    registry: Path,
    policy: Policy,
    *,
    keep: int = DEFAULT_KEEP,
    installed: Mapping[str, set[str]] | None = None,
) -> list[Decision]:
    """Decide every version of every plugin folder. ``installed`` maps a plugin id to the versions devices hold."""
    if keep < 1:
        raise ValueError("keep must be at least 1")
    installed = installed or {}
    decisions: list[Decision] = []
    for folder, versions in _collect(registry).items():
        floor = next((v.version for v in versions if _runs_on_oldest_supported(v, policy)), None)
        for rank, v in enumerate(versions):
            reasons: list[str] = []
            if rank < keep:
                reasons.append(f"one of the newest {keep}")
            if v.version == floor:
                reasons.append(f"floor: newest the oldest supported app ({policy.min_supported_app}) can run")
            holders = sorted(pid for pid in v.plugin_ids if v.version in installed.get(pid, set()))
            if holders:
                reasons.append(f"installed on a device ({', '.join(holders)})")
            if len(versions) == 1:
                reasons.append("the only version")
            decisions.append(Decision(folder, v.version, not reasons, tuple(reasons)))
    return decisions


# ── what devices run ─────────────────────────────────────────────────────────────────────────────


def installed_from_file(path: Path) -> dict[str, set[str]]:
    """``{"plugin_id": ["1.0.0", ...]}``."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected an object {{plugin_id: [versions]}}")
    return {str(k): {str(x) for x in v} for k, v in data.items()}


async def _installed_from_db(url: str) -> dict[str, set[str]]:
    from sqlalchemy import text
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine

    parsed = make_url(url)
    if parsed.password is None and os.environ.get("DATABASE__PASSWORD"):
        parsed = parsed.set(password=os.environ["DATABASE__PASSWORD"])
    engine = create_async_engine(parsed)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(text("SELECT DISTINCT plugin_id, version FROM device_plugins WHERE is_installed"))
            out: dict[str, set[str]] = {}
            for plugin_id, version in rows:
                out.setdefault(str(plugin_id), set()).add(str(version))
            return out
    finally:
        await engine.dispose()


def installed_from_db(url: str) -> dict[str, set[str]]:
    """Versions any device has installed, read from ``device_plugins`` (password from ``DATABASE__PASSWORD``)."""
    return asyncio.run(_installed_from_db(url))


# ── apply ────────────────────────────────────────────────────────────────────────────────────────


def prune_file(root: Path, policy: Policy) -> Path:
    return root / Path(policy.registry).parent / PRUNE_FILE


def read_pruned(root: Path, policy: Policy) -> set[tuple[str, str]]:
    """(plugin folder, version) pairs a reviewer approved for removal."""
    path = prune_file(root, policy)
    if not path.is_file():
        return set()
    return {
        (str(e["folder"]), str(e["version"])) for e in json.loads(path.read_text(encoding="utf-8")).get("pruned", [])
    }


def apply(root: Path, policy: Policy, decisions: Sequence[Decision], *, now: datetime | None = None) -> list[Decision]:
    """Move the pruned versions to the archive and record them. Returns what was moved."""
    registry = root / policy.registry
    archive = registry.parent / ARCHIVE_DIR
    moved = [d for d in decisions if d.prune]
    path = prune_file(root, policy)
    entries = json.loads(path.read_text(encoding="utf-8")).get("pruned", []) if path.is_file() else []
    stamp = (now or datetime.now(UTC)).date().isoformat()
    for d in moved:
        target = archive / d.folder / d.version
        if target.exists():
            raise FileExistsError(f"{target} already exists")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(registry / d.folder / d.version), str(target))
        entries.append({"folder": d.folder, "version": d.version, "pruned_at": stamp})
        folder = registry / d.folder
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    if moved:
        entries.sort(key=lambda e: (e["folder"], version_key(e["version"])))
        path.write_text(json.dumps({"pruned": entries}, indent=2) + "\n", encoding="utf-8")
    return moved


# ── CLI ──────────────────────────────────────────────────────────────────────────────────────────


def main(argv: Sequence[str] | None = None) -> int:
    """`pai-prune-plugins`: list (default) or archive old plugin versions nothing needs any more."""
    ap = argparse.ArgumentParser(prog="pai-prune-plugins", description=main.__doc__)
    ap.add_argument(
        "--keep", type=int, default=DEFAULT_KEEP, help=f"newest versions kept per plugin (default {DEFAULT_KEEP})"
    )
    ap.add_argument(
        "--installed", type=Path, help='JSON {"plugin_id": ["1.0.0", ...]}: versions devices have installed'
    )
    ap.add_argument("--database-url", help="read the installed versions from device_plugins (async SQLAlchemy URL)")
    ap.add_argument(
        "--ignore-installed", action="store_true", help="prune without knowing what devices run (dangerous)"
    )
    ap.add_argument(
        "--apply", action="store_true", help="move the prunable versions to the archive (default: only list)"
    )
    ap.add_argument("--verbose", action="store_true", help="also list the versions that are kept, with the reason")
    a = ap.parse_args(argv)
    try:
        root = find_root()
        policy = load_policy(root)
        installed: dict[str, set[str]] = {}
        if a.installed:
            installed = installed_from_file(a.installed)
        if a.database_url:
            for pid, versions in installed_from_db(a.database_url).items():
                installed.setdefault(pid, set()).update(versions)
        known = bool(a.installed or a.database_url)
        if a.apply and not known and not a.ignore_installed:
            print(
                "error: refusing to --apply without knowing which versions devices run: give --installed FILE or "
                "--database-url URL (or --ignore-installed if you really mean it)",
                file=sys.stderr,
            )
            return 2
        decisions = plan(root / policy.registry, policy, keep=a.keep, installed=installed)
    except (PolicyError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    prunable = [d for d in decisions if d.prune]
    if not known:
        print(
            "note: no --installed / --database-url given: versions devices still run are NOT protected", file=sys.stderr
        )
    for d in decisions:
        if d.prune:
            print(f"prune  {d.folder}/{d.version}")
        elif a.verbose:
            print(f"keep   {d.folder}/{d.version}  ({'; '.join(d.reasons)})")
    print(
        f"{len(prunable)} of {len(decisions)} version(s) can be pruned (kept: newest {a.keep} per plugin, floor, installed)"
    )
    if a.apply and prunable:
        moved = apply(root, policy, decisions)
        print(
            f"moved {len(moved)} to {Path(policy.registry).parent / ARCHIVE_DIR} and recorded them in "
            f"{Path(policy.registry).parent / PRUNE_FILE}: commit both, then run pai-check-plugin-versions"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
