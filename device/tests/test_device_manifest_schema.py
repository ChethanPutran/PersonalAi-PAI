"""The device agent refuses a plugin manifest newer than it understands."""

import pytest

from pai_device.manifest_schema import MANIFEST_SCHEMA_MAX, ManifestSchemaError, check_manifest_schema


def test_current_and_older_manifests_are_accepted():
    check_manifest_schema({"schemaVersion": MANIFEST_SCHEMA_MAX})
    check_manifest_schema({"schemaVersion": 1})
    check_manifest_schema({})  # no value = the oldest format


def test_a_newer_manifest_is_refused_with_a_clear_message():
    with pytest.raises(ManifestSchemaError, match="newer than this device agent understands"):
        check_manifest_schema({"schemaVersion": MANIFEST_SCHEMA_MAX + 1})


@pytest.mark.parametrize("bad", ["2", 2.0, True, None, [2]])
def test_a_schema_version_that_is_not_a_whole_number_is_refused(bad):
    with pytest.raises(ManifestSchemaError):
        check_manifest_schema({"schemaVersion": bad})


@pytest.mark.asyncio
async def test_install_and_load_refuse_a_newer_manifest(tmp_path):
    from pai_device.plugins import DevicePluginManager

    mgr = DevicePluginManager(tmp_path / "plugins")
    with pytest.raises(ManifestSchemaError):
        await mgr.install("x", "1.0.0", {"id": "x", "schemaVersion": MANIFEST_SCHEMA_MAX + 1}, tmp_path / "a.bin", None)
    assert mgr.list_all() == []

    d = tmp_path / "plugins" / "x" / "1.0.0"
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(f'{{"id": "x", "version": "1.0.0", "schemaVersion": {MANIFEST_SCHEMA_MAX + 1}}}')
    (d / "x.py").write_text("")
    await mgr.load_existing()
    assert mgr.list_all() == []  # skipped, not registered


def test_the_device_copy_matches_the_backends():
    import re
    from pathlib import Path

    text = (Path(__file__).resolve().parents[2] / "src" / "pai" / "version.py").read_text()
    assert int(re.search(r"^MANIFEST_SCHEMA_MAX\s*=\s*(\d+)", text, re.M).group(1)) == MANIFEST_SCHEMA_MAX
