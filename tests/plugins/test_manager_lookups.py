"""PluginManager lookups that used the wrong key (ISS-0032 enabled filter, ISS-0034 catalog)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pai.plugins.manager import PluginManager
from pai.plugins.packager import PluginPackager
from pai.plugins.store import LocalArtifactStore
from pai.storage.models import UserPluginModel


def _write_plugin(root: Path, plugin_id: str, capability: str) -> None:
    d = root / plugin_id / "1.0.0" / "linux"
    (d / "artifact").mkdir(parents=True, exist_ok=True)
    (d / "artifact" / "lib.so").write_bytes(b"x")
    (d / "manifest.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "id": plugin_id,
                "name": plugin_id,
                "type": "native",
                "version": "1.0.0",
                "author": "PAI",
                "license": "MIT",
                "runtime": {"kind": "device", "nativeModule": f"pai.{plugin_id}"},
                "platforms": {"linux": {"artifact": "linux/lib.so", "entrypoint": "create"}},
                "architectures": ["x86_64"],
                "deviceTypes": ["desktop"],
                "permissions": [],
                "capabilities": [{"id": capability, "description": "x"}],
            }
        )
    )


@pytest.fixture
async def manager(tmp_path: Path, session_factory) -> PluginManager:
    plugins, pkgs = tmp_path / "plugins", tmp_path / "pkgs"
    pkgs.mkdir()
    _write_plugin(plugins, "alpha", "alpha.run")
    _write_plugin(plugins, "beta", "beta.run")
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


async def test_capability_lookup_finds_the_plugin_that_owns_it(manager: PluginManager) -> None:
    owner = manager.get_plugin_for_capability("beta.run")
    assert owner is not None and owner.id == "beta"
    assert manager.get_plugin_for_capability("nope.run") is None


async def test_status_lists_the_catalog(manager: PluginManager) -> None:
    status = await manager.get_status()
    assert status["plugin_count"] == 2
    assert sorted(status["plugins"]) == ["alpha", "beta"]


async def test_enabled_filter_matches_on_plugin_id_not_row_id(manager: PluginManager, session_factory) -> None:
    async with session_factory() as s:
        # Row ids 1 and 2: the old code looked them up in a dict keyed by plugin id.
        s.add(UserPluginModel(user_id="u1", plugin_id="alpha", is_enabled=True))
        s.add(UserPluginModel(user_id="u1", plugin_id="beta", is_enabled=False))
        await s.commit()
    on = await manager.list_user_plugins("u1", enabled=True)
    off = await manager.list_user_plugins("u1", enabled=False)
    assert [p.plugin_id for p in on] == ["alpha"]
    assert [p.plugin_id for p in off] == ["beta"]
