"""Every manifest in plugin_registry/plugins agrees with its place in the registry.

Layout ``<folder>/<version>/<platform>/manifest.json`` (+ ``artifact/``). Complements the schema/Pydantic tests
(``test_manifest_schema.py``) and the release policy (``tests/plugins/test_registry_tooling.py``) with the cross-file rules.
"""

from __future__ import annotations

from collections import defaultdict

import pytest
from registry_kit import ENTRIES, REGISTRY, Entry, version_key

# The registry stands on its own (no `pai` import): these are ITS copies of the platform and device-type vocabulary.
# `tests/plugins/test_registry_vs_backend.py` fails if they drift from the backend's enums.
KNOWN_PLATFORMS = {"android", "ios", "linux", "macos", "windows", "web"}
SERVER = "server"
# Which device types can run a plugin built for a platform.
DEVICE_TYPES_BY_PLATFORM = {
    "android": {"phone", "tablet"},
    "linux": {"desktop", "laptop", SERVER},
}


def test_the_registry_is_not_empty() -> None:
    # Old versions are pruned (plugin_registry/prune.json), so count plugins, not versions: every folder has a manifest.
    folders = {p.name for p in REGISTRY.iterdir() if p.is_dir()}
    assert len(folders) >= 15 and {e.folder for e in ENTRIES} == folders


@pytest.mark.parametrize("e", ENTRIES, ids=lambda e: e.test_id)
class TestEachManifest:
    def test_version_matches_its_folder(self, e: Entry) -> None:
        assert e.raw["version"] == e.version

    def test_id_is_the_folder_or_folder_and_platform(self, e: Entry) -> None:
        assert e.plugin_id in (e.folder, f"{e.folder}_{e.platform}")

    def test_platform_folder_is_a_declared_platform(self, e: Entry) -> None:
        assert e.platform in KNOWN_PLATFORMS
        assert e.platform in e.raw["platforms"], "the folder's platform must be a key of `platforms`"

    def test_every_platform_key_names_its_own_folder_artifact(self, e: Entry) -> None:
        for platform, spec in e.raw["platforms"].items():
            assert spec["artifact"].split("/")[0] == platform

    def test_device_types_fit_the_platform(self, e: Entry) -> None:
        allowed = DEVICE_TYPES_BY_PLATFORM.get(e.platform)
        assert allowed is not None, f"no device-type rule for platform {e.platform!r}"
        types = set(e.raw.get("deviceTypes") or [])
        assert types, "deviceTypes must say where the plugin runs"
        assert types <= allowed, f"{sorted(types - allowed)} cannot run a {e.platform} plugin"

    def test_runtime_kind_server_means_a_server_device(self, e: Entry) -> None:
        if e.raw["runtime"]["kind"] == "server":
            assert SERVER in e.raw["deviceTypes"]

    def test_schema_version_is_a_positive_integer(self, e: Entry) -> None:
        sv = e.raw["schemaVersion"]
        assert isinstance(sv, int) and not isinstance(sv, bool)
        assert sv >= 1  # the newest the backend reads is checked in tests/plugins/test_registry_vs_backend.py

    def test_every_named_artifact_exists(self, e: Entry) -> None:
        # Size and sha256 are NOT stored in the manifest: the packager computes them from these files
        # (tests/plugins/test_registry_packaging.py proves the package is deterministic).
        for file in e.artifact_files():
            assert file.is_file(), f"missing {file.relative_to(e.version_dir)}"
            assert file.stat().st_size > 0, f"{file.name} is empty"

    def test_capability_ids_are_unique_and_namespaced(self, e: Entry) -> None:
        ids = [c["id"] for c in e.raw["capabilities"]]
        assert len(ids) == len(set(ids)), "duplicate capability id"
        assert all("." in i for i in ids), "capability ids look like <family>.<action>"


def _versions_by_plugin() -> dict[tuple[str, str], list[Entry]]:
    groups: dict[tuple[str, str], list[Entry]] = defaultdict(list)
    for e in ENTRIES:
        groups[(e.folder, e.plugin_id)].append(e)
    return {k: sorted(v, key=lambda x: version_key(x.version)) for k, v in groups.items()}


GROUPS = _versions_by_plugin()


@pytest.mark.parametrize("key", sorted(GROUPS), ids=lambda k: f"{k[0]}:{k[1]}")
class TestEachPluginHistory:
    def test_schema_version_never_decreases(self, key: tuple[str, str]) -> None:
        seen = [e.raw["schemaVersion"] for e in GROUPS[key]]
        assert seen == sorted(seen), f"schemaVersion went down across versions: {seen}"

    def test_every_version_after_the_first_has_a_changelog_summary(self, key: tuple[str, str]) -> None:
        for e in GROUPS[key][1:]:
            summary = (e.raw.get("changelog") or {}).get("summary", "")
            assert summary.strip(), f"{e.test_id}: an update needs changelog.summary (pai-check-plugin-versions)"

    def test_versions_are_unique_per_platform(self, key: tuple[str, str]) -> None:
        versions = [(e.version, e.platform) for e in GROUPS[key]]
        assert len(versions) == len(set(versions))
