"""Backend side of the files_server plugin: its settings schema is valid and safe, and the registry offers it to server
devices only. The plugin's own behaviour is tested in plugin_registry/tests/plugins/files_server/."""

import json
from pathlib import Path

import pytest

from pai.plugins.config_schema import ConfigError, defaults, validate
from pai.plugins.packager import PluginPackager
from pai.plugins.registry import PluginRegistry
from pai.plugins.store import LocalArtifactStore

REGISTRY = Path(__file__).resolve().parents[2] / "plugin_registry" / "plugins"
PLUGIN_DIR = REGISTRY / "files_server" / "1.1.6" / "linux"


def manifest(path=PLUGIN_DIR / "manifest.json"):
    return json.loads(path.read_text())


# ------------------------------------------------------------------------------------- the manifest and the registry


# ---------------------------- the settings schema and the registry (backend code)


def test_the_settings_defaults_are_valid_safe_and_include_redaction_patterns():
    schema = manifest()["configSchema"]
    d = defaults(schema)
    assert d["allowedPaths"] == ["/tmp/pai", "/data/pai"] and d["readOnly"] is False and d["redactPatterns"] == []
    assert "~/.ssh" in d["deniedPaths"] and "~/.aws" in d["deniedPaths"]
    assert validate(schema, d)["allowedPaths"] == ["/tmp/pai", "/data/pai"]
    assert validate(schema, {"redactPatterns": [r"ACME-\d+"]})["redactPatterns"] == [r"ACME-\d+"]
    for bad in ({"redactPatterns": ["x"] * 21}, {"allowedPaths": ["relative/path"]}, {"nope": 1}):
        with pytest.raises(ConfigError):
            validate(schema, bad)


@pytest.mark.asyncio
async def test_the_registry_offers_it_to_servers_and_not_to_desktops(tmp_path):
    packages = tmp_path / "pkgs"
    packages.mkdir()
    reg = PluginRegistry(REGISTRY, LocalArtifactStore(packages), PluginPackager(packages))
    await reg.initialize()
    linux = await reg.get_compatible_plugins("linux", "x86_64")
    for_device = lambda kind: {p.id for p in linux if not p.deviceTypes or kind in p.deviceTypes}
    assert "files_server" in for_device("server") and "browser_linux" in for_device("server")
    assert "files_server" not in for_device("desktop") and "files" in for_device("desktop")
    assert "files" not in for_device("server")  # the native one still is not a server plugin
    newest = max(
        (d.name for d in (REGISTRY / "files_server").iterdir() if d.is_dir()),
        key=lambda v: tuple(int(x) for x in v.split(".")),
    )
    assert reg.get_plugin("files_server").version == newest
