"""Release packaging (`pai.plugins.release`) and the per-user enable / disable of `PluginManager` (ISS-0045)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pai.plugins.manager import PluginManager
from pai.plugins.packager import PluginPackager
from pai.plugins.release import ReleaseError, package_release, parse_tag, release_notes
from pai.plugins.store import LocalArtifactStore
from pai.plugins.versioning import Policy

POLICY = Policy(runtime="0.4.0", manifest_schema_min=1, manifest_schema_max=2, min_supported_app="0.1.0", app="0.1.0")


def _write_plugin(root: Path, plugin_id: str, version: str = "1.0.0", changelog: dict | None = None) -> None:
    d = root / plugin_id / version / "linux"
    (d / "artifact").mkdir(parents=True, exist_ok=True)
    (d / "artifact" / "lib.so").write_bytes(b"x")
    manifest: dict = {
        "schemaVersion": 1,
        "id": plugin_id,
        "name": plugin_id,
        "type": "native",
        "version": version,
        "author": "PAI",
        "license": "MIT",
        "runtime": {"kind": "device", "nativeModule": f"pai.{plugin_id}", "minPaiVersion": "0.4.0"},
        "platforms": {"linux": {"artifact": "linux/lib.so", "entrypoint": "create"}},
        "architectures": ["x86_64"],
        "deviceTypes": ["desktop"],
        "permissions": [],
        "capabilities": [{"id": f"{plugin_id}.run", "description": "x"}],
    }
    if changelog:
        manifest["changelog"] = changelog
    (d / "manifest.json").write_text(json.dumps(manifest))


def test_parse_tag_accepts_the_configured_format_and_refuses_the_rest() -> None:
    assert parse_tag(POLICY, "plugin/desktop/v1.2.0") == ("desktop", "1.2.0")
    assert parse_tag(POLICY, "refs/tags/plugin/files_server/v1.1.9") == ("files_server", "1.1.9")
    for bad in ("desktop/v1.2.0", "plugin/desktop/v1.2", "plugin//v1.2.0", "plugin/desktop/1.2.0"):
        with pytest.raises(ReleaseError):
            parse_tag(POLICY, bad)


def test_release_notes_list_the_changelog_and_what_the_version_needs() -> None:
    manifest = {
        "changelog": {"summary": "Faster.", "fixes": ["a bug"], "features": ["a thing"]},
        "runtime": {"minPaiVersion": "0.4.0"},
    }
    text = release_notes("alpha", "1.0.1", [manifest])
    assert text.startswith("# alpha 1.0.1") and "Faster." in text
    assert "## Fixes\n- a bug" in text and "## New\n- a thing" in text and "PAI runtime" in text
    assert "No changelog was provided" in release_notes("alpha", "1.0.0", [{}])


def test_package_release_writes_archive_checksums_and_notes(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    registry = root / POLICY.registry
    _write_plugin(registry, "alpha", changelog={"summary": "First."})
    produced = package_release(root, POLICY, "alpha", "1.0.0", tmp_path / "dist")
    names = sorted(p.name for p in produced)
    assert names == ["RELEASE_NOTES.md", "SHA256SUMS", "alpha-1.0.0-linux.tar.gz"]
    assert "alpha-1.0.0-linux.tar.gz" in (tmp_path / "dist" / "SHA256SUMS").read_text()


def test_package_release_refuses_a_version_that_is_not_in_the_registry_or_does_not_match(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _write_plugin(root / POLICY.registry, "alpha")
    with pytest.raises(ReleaseError):
        package_release(root, POLICY, "alpha", "9.9.9", tmp_path / "dist")
    (root / POLICY.registry / "alpha" / "1.0.0").rename(root / POLICY.registry / "alpha" / "2.0.0")
    with pytest.raises(ReleaseError, match="says version"):
        package_release(root, POLICY, "alpha", "2.0.0", tmp_path / "dist")


@pytest.fixture
async def manager(tmp_path: Path, session_factory) -> PluginManager:
    plugins, pkgs = tmp_path / "plugins", tmp_path / "pkgs"
    pkgs.mkdir()
    _write_plugin(plugins, "alpha")
    pm = PluginManager(
        event_bus=None,
        plugin_registry_dir=plugins,
        artifact_store=LocalArtifactStore(pkgs),
        packager=PluginPackager(pkgs),
        session_factory=session_factory,
    )
    await pm.registry.initialize()
    await pm.registry.discover()
    pm._initialized = True
    return pm


async def test_enable_then_disable_is_per_user_and_unknown_plugins_are_refused(manager: PluginManager) -> None:
    assert not await manager.is_enabled_for_user("u1", "alpha")
    await manager.enable("u1", "alpha")
    assert await manager.is_enabled_for_user("u1", "alpha")
    assert not await manager.is_enabled_for_user("u2", "alpha")
    await manager.disable("u1", "alpha")
    assert not await manager.is_enabled_for_user("u1", "alpha")
    with pytest.raises(ValueError):
        await manager.enable("u1", "nope")
