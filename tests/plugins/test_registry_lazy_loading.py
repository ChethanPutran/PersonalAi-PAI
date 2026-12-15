"""The registry loads the version it serves; older versions are read and packaged only when someone asks for them."""

import asyncio
from pathlib import Path

import pytest

from pai.plugins.packager import PluginPackager
from pai.plugins.registry import WARM_VERSIONS, PluginRegistry
from pai.plugins.store import LocalArtifactStore

PLUGINS = Path(__file__).resolve().parents[2] / "plugin_registry" / "plugins"


def _registry(tmp_path: Path) -> PluginRegistry:
    packages = tmp_path / "packages"
    packages.mkdir()
    return PluginRegistry(PLUGINS, LocalArtifactStore(packages), PluginPackager(packages))


def _initialized(tmp_path: Path) -> PluginRegistry:
    reg = _registry(tmp_path)
    asyncio.run(reg.initialize())
    return reg


def _packages(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "packages").rglob("package.tar.gz"))


def test_startup_loads_and_packages_only_the_served_version_of_each_plugin(tmp_path):
    reg = _initialized(tmp_path)
    served = len(reg.get_catalog())
    total = sum(len(v) for v in reg._versions.values())
    assert total > served, "the registry has older versions to leave alone"
    assert reg.loaded_versions() == served
    assert len(_packages(tmp_path)) == served


def test_the_catalog_and_capabilities_are_the_newest_usable_versions(tmp_path):
    reg = _initialized(tmp_path)
    for info in reg.get_catalog():
        newest = max(reg._versions[info.id], key=lambda v: tuple(int(x) for x in v.split(".")))
        assert info.version == newest
        assert info.checksum and info.size > 0 and info.packageUrl
    assert reg.has_capability("files.list")


def test_an_older_version_is_loaded_and_packaged_when_asked_for(tmp_path):
    reg = _initialized(tmp_path)
    before = len(_packages(tmp_path))
    versions = reg.list_versions("files_server")
    assert len(versions) > 1 and versions == sorted(
        versions, key=lambda i: tuple(map(int, i.version.split("."))), reverse=True
    )
    assert len(_packages(tmp_path)) > before
    old = versions[-1]
    assert reg.get_version_manifest("files_server", old.version).version == old.version
    assert old.checksum and old.size > 0


def test_old_versions_stay_in_memory_only_up_to_a_limit(tmp_path):
    reg = _initialized(tmp_path)
    served = len(reg.get_catalog())
    for plugin_id in list(reg._versions):
        reg.list_versions(plugin_id)
    assert reg.loaded_versions() <= served + WARM_VERSIONS
    # and a dropped version simply loads again
    first = reg.list_versions("files")[-1]
    assert reg.get_version_info("files", first.version).checksum == first.checksum


def test_a_download_url_of_a_version_that_was_never_loaded_is_built_on_demand(tmp_path):
    reg = _initialized(tmp_path)
    # oldest by version number, not by text ("1.1.10" sorts before "1.1.6" as text, and is the newest, built at start)
    old = min(reg._versions["files_server"], key=lambda v: tuple(int(x) for x in v.split(".")))
    path = f"files_server/{old}/linux/package.tar.gz"
    target = tmp_path / "packages" / path
    assert not target.exists()
    assert reg.ensure_package(path) is True and target.is_file()
    assert reg.ensure_package("files_server/9.9.9/linux/package.tar.gz") is False
    assert reg.ensure_package("nonsense") is False
    assert reg.ensure_package(f"files_server/{old}/android/package.tar.gz") is False


@pytest.mark.parametrize("app_version", [None, "1.0.0"])
def test_the_compatible_list_does_not_load_older_versions(tmp_path, app_version):
    reg = _initialized(tmp_path)
    loaded = reg.loaded_versions()
    out = asyncio.run(reg.get_compatible_plugins("linux", "x86_64", app_version))
    assert out
    assert reg.loaded_versions() == loaded
