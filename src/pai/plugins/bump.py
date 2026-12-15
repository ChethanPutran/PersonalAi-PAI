"""Bump a PAI plugin version (the logic behind ``bump-plugin`` and ``scripts/bump_plugin.py``).

Usage:
    bump-plugin browser patch --summary "What changed"
    bump-plugin browser minor --summary "..." --dry-run
    bump-plugin browser 2.0.0 --summary "..."
    bump-plugin --list

Registry layout: ``<registry>/<folder>/<version>/<platform>/manifest.json`` (+ ``artifact/``). The version lives in
the version folder name and in every ``manifest.version`` below it. This copies the highest version folder to the
new one, rewrites ``version`` in each platform's manifest, and writes ``changelog.summary`` (the release policy
requires one on every update: ``pai-check-plugin-versions``). The old version folder is left untouched, so devices
can pin or roll back, and a released version stays immutable.

Standard library only, so it imports outside a source checkout (the ``bump-plugin`` console script).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
DEFAULT_REGISTRY = "plugin_registry/plugins"
MANIFEST_NAME = "manifest.json"
HTTP_ERROR = 400  # first HTTP status that means the reload failed
# Mirrors ``pai.plugins.versioning.VERSION_FOLDER_TEST_GLOB`` (this module stays standard-library only): pytest files
# inside a version folder are never run by CI and rot (ISS-0347), so a new version does not inherit them.
VERSION_FOLDER_TEST_PREFIX, VERSION_FOLDER_TEST_SUFFIX = "test_", ".py"


class BumpError(Exception):
    """The bump cannot be done (bad version, missing manifest, no summary...)."""


def parse_semver(v: str) -> tuple[int, int, int]:
    m = SEMVER_RE.match(v)
    if not m:
        raise ValueError(f"not semver: {v!r}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def bump(v: str, kind: str) -> str:
    major, minor, patch = parse_semver(v)
    if kind == "major":
        return f"{major + 1}.0.0"
    if kind == "minor":
        return f"{major}.{minor + 1}.0"
    if kind == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise ValueError(f"unknown kind: {kind!r}")


def find_current(plugin_dir: Path) -> tuple[str, Path]:
    """Return (highest_version, its_directory) under plugin_dir."""
    versions = [(d.name, d) for d in plugin_dir.iterdir() if d.is_dir() and SEMVER_RE.match(d.name)]
    if not versions:
        raise FileNotFoundError(f"No semver directories under {plugin_dir}")
    versions.sort(key=lambda t: parse_semver(t[0]), reverse=True)
    return versions[0][0], versions[0][1]


def platform_manifests(version_dir: Path) -> list[Path]:
    """The ``<platform>/manifest.json`` files of one version folder."""
    return sorted(version_dir.glob(f"*/{MANIFEST_NAME}"))


def _version_folder_tests(_directory: str, names: list[str]) -> set[str]:
    """The ``copytree`` ignore hook: the pytest files of the old version (tests live in ``plugin_registry/tests``)."""
    return {n for n in names if n.startswith(VERSION_FOLDER_TEST_PREFIX) and n.endswith(VERSION_FOLDER_TEST_SUFFIX)}


def apply_bump(plugin_dir: Path, new_version: str, summary: str) -> Path:
    """Copy the highest version folder (without its pytest files) to ``new_version`` and rewrite its manifests.

    Returns the new folder."""
    _, current_dir = find_current(plugin_dir)
    if not platform_manifests(current_dir):
        raise BumpError(f"no <platform>/{MANIFEST_NAME} under {current_dir}")
    new_dir = plugin_dir / new_version
    shutil.copytree(current_dir, new_dir, ignore=_version_folder_tests)
    try:
        for manifest_path in platform_manifests(new_dir):
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["version"] = new_version
            changelog = dict(manifest.get("changelog") or {})
            # The old entry described the OLD version: keep the shape, replace the text.
            changelog = {"summary": summary, **{k: [] for k in ("features", "fixes", "breaking") if k in changelog}}
            manifest["changelog"] = changelog
            manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except (OSError, ValueError):
        shutil.rmtree(new_dir)
        raise
    return new_dir


def reload_backend() -> int:
    """
    Ask the backend to re-read the plugin_registry directory.

    Requires:
      - PAI_BACKEND_URL   e.g. http://localhost:8000
      - PAI_ADMIN_TOKEN   a JWT with is_admin=true
                         (or fall back to PAI_EMAIL + PAI_PASSWORD)

    Returns the HTTP status code, or -1 on connection error.
    """
    try:
        import httpx
    except ImportError:
        print(
            "  reload skipped: httpx not installed",
            file=sys.stderr,
        )
        return -1

    base = os.environ.get("PAI_BACKEND_URL")
    if not base:
        print(
            "  reload skipped: PAI_BACKEND_URL not set",
            file=sys.stderr,
        )
        return -1

    token = os.environ.get("PAI_ADMIN_TOKEN")
    if not token:
        # Fall back to a login round-trip using agent credentials.
        email = os.environ.get("PAI_EMAIL") or os.environ.get("PAI_USERNAME")
        password = os.environ.get("PAI_PASSWORD")
        if not email or not password:
            print(
                "  reload skipped: set PAI_ADMIN_TOKEN, or PAI_EMAIL + PAI_PASSWORD",
                file=sys.stderr,
            )
            return -1
        try:
            login = httpx.post(
                f"{base.rstrip('/')}/api/v1/auth/login",
                json={"email": email, "password": password},
                timeout=10,
            )
            login.raise_for_status()
            body = login.json()
            if not body.get("is_admin"):
                print(
                    "  reload skipped: login user is not admin",
                    file=sys.stderr,
                )
                return -1
            token = body["access_token"]
        except httpx.HTTPError as exc:
            print(f"  reload failed: login error: {exc}", file=sys.stderr)
            return -1

    try:
        r = httpx.post(
            f"{base.rstrip('/')}/api/v1/plugins/system/reload",
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
    except httpx.HTTPError as exc:
        print(f"  reload failed: {exc}", file=sys.stderr)
        return -1

    if r.is_success:
        try:
            count = r.json().get("plugin_count", "?")
        except (ValueError, AttributeError):  # body is not JSON, or JSON that is not an object
            count = "?"
        print(f"  backend reloaded ({r.status_code}, {count} plugins)")
    else:
        print(
            f"  reload failed: HTTP {r.status_code}: {r.text[:200]}",
            file=sys.stderr,
        )
    return r.status_code


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("plugin", nargs="?", help="plugin folder, e.g. browser")
    p.add_argument("target", nargs="?", help="patch|minor|major|<explicit-version>")
    p.add_argument("--summary", help="changelog.summary of the new version (required unless --dry-run)")
    p.add_argument("--registry", default=DEFAULT_REGISTRY, help=f"plugin registry root (default: ./{DEFAULT_REGISTRY})")
    p.add_argument("--delete-old", action="store_true", help="remove the previous version directory after bump")
    p.add_argument("--dry-run", action="store_true", help="show what would happen; no writes")
    p.add_argument("--commit", action="store_true", help="git add + commit the bump (requires git repo)")
    p.add_argument(
        "--reload-backend",
        action="store_true",
        help="call POST /plugins/system/reload after bumping "
        "(needs PAI_BACKEND_URL + PAI_ADMIN_TOKEN, or PAI_EMAIL + PAI_PASSWORD)",
    )
    p.add_argument("--list", action="store_true", help="list every plugin and its current version")
    args = p.parse_args(argv)

    registry = Path(args.registry).resolve()
    if not registry.is_dir():
        print(f"error: registry not found: {registry}", file=sys.stderr)
        return 1

    if args.list:
        for plugin_dir in sorted(registry.iterdir()):
            if not plugin_dir.is_dir() or plugin_dir.name.startswith("_"):
                continue
            try:
                v, vdir = find_current(plugin_dir)
                platforms = ",".join(m.parent.name for m in platform_manifests(vdir))
                print(f"{plugin_dir.name:<20} {v:<10} {platforms}")
            except FileNotFoundError:
                print(f"{plugin_dir.name:<20} (no versions)")
        return 0

    if not args.plugin or not args.target:
        p.error("plugin and target are required (or use --list)")

    plugin_dir = registry / args.plugin
    if not plugin_dir.is_dir():
        print(f"error: plugin not found: {plugin_dir}", file=sys.stderr)
        return 1
    try:
        current_version, current_dir = find_current(plugin_dir)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    try:
        new_version = bump(current_version, args.target) if args.target in ("patch", "minor", "major") else args.target
        parse_semver(new_version)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if parse_semver(new_version) <= parse_semver(current_version):
        print(f"error: new version {new_version} is not greater than current {current_version}", file=sys.stderr)
        return 1
    if (plugin_dir / new_version).exists():
        print(f"error: already exists: {plugin_dir / new_version}", file=sys.stderr)
        return 1

    print(f"  plugin : {args.plugin}")
    print(f"  current: {current_version}  ({current_dir.name}/)")
    print(f"  new    : {new_version}  ({new_version}/)")
    print(f"  platforms: {', '.join(m.parent.name for m in platform_manifests(current_dir))}")

    if args.dry_run:
        print("\n[dry-run] no changes written")
        return 0
    if not (args.summary or "").strip():
        print("error: --summary is required (changelog.summary: the release policy needs it)", file=sys.stderr)
        return 1

    try:
        new_dir = apply_bump(plugin_dir, new_version, args.summary.strip())
    except (BumpError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.delete_old:
        shutil.rmtree(current_dir)
        print(f"  removed: {current_dir.name}/")

    print(f"\n✓ {args.plugin}  {current_version} → {new_version}")

    if args.commit:
        msg = f"{args.plugin}: {current_version} → {new_version}\n\nBumped plugin registry version."
        subprocess.run(["git", "add", "-A", str(new_dir.parent)], check=True)
        subprocess.run(["git", "commit", "-m", msg], check=True)
        print("  committed")

    if args.reload_backend:
        rc = reload_backend()
        if rc < 0 or rc >= HTTP_ERROR:
            print(
                "  note: backend reload did not succeed; "
                "the device will still pick up the new version via /index.json on its next _sync_once (<=60s)",
                file=sys.stderr,
            )

    print("\nnext: pai-check-plugin-versions, then open a PR")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
