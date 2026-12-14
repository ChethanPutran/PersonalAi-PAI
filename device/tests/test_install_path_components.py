"""A plugin id or version that could leave the plugin folder is refused before anything is written (ISS-0157)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pai_device.plugins import DevicePluginManager

MANIFEST = {"schemaVersion": 1, "id": "p", "name": "p"}


@pytest.mark.parametrize(
    ("plugin_id", "version"),
    [
        ("../evil", "1.0.0"),
        ("a/b", "1.0.0"),
        ("p", "../../x"),
        ("p", "1.0/../.."),
        ("", "1.0.0"),
        ("p", ""),
        (".hidden", "1.0.0"),
    ],
)
async def test_path_traversal_in_id_or_version_is_refused(tmp_path: Path, plugin_id: str, version: str) -> None:
    root = tmp_path / "plugins"
    mgr = DevicePluginManager(root)
    artifact = tmp_path / "pkg.bin"
    artifact.write_bytes(b"x")
    with pytest.raises(ValueError, match="invalid"):
        await mgr.install(plugin_id, version, MANIFEST, artifact, None)
    assert [p for p in tmp_path.rglob("*") if p != artifact and p != root and p.name != "plugins"] == []
