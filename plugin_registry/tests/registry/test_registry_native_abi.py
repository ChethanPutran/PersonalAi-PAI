"""Every native plugin's NEWEST version speaks the native C ABI v2 (typed JSON, blobs): its manifest says so and its
committed library exports the version symbol the hosts check before they create the module.

Older versions keep their v1 libraries (released versions are immutable) and are no longer loaded by any host; the
newest version of each native plugin must be a v2 one, or the plugin cannot run anywhere.
"""

from __future__ import annotations

import ctypes
import re

import pytest
from native_kit import library_permissions
from pai_device import blobs
from registry_kit import ENTRIES, REGISTRY, version_key

ABI_HEADER = REGISTRY.parent / "interface" / "c" / "pai_plugin_abi.h"
NATIVE = [e for e in ENTRIES if e.raw["type"] == "native"]


def _newest_native() -> list:
    newest: dict[tuple[str, str], object] = {}
    for e in NATIVE:
        key = (e.plugin_id, e.platform)
        if key not in newest or version_key(e.version) > version_key(newest[key].version):
            newest[key] = e
    return sorted(newest.values(), key=lambda e: e.test_id)


NEWEST = _newest_native()


def _header_constant(name: str) -> int:
    text = ABI_HEADER.read_text(encoding="utf-8")
    raw = re.search(rf"#define {name}\s+\(?([0-9u *]+)\)?", text).group(1)
    product = 1
    for factor in raw.split("*"):
        product *= int(factor.strip().rstrip("u"))
    return product


def test_there_are_native_plugins() -> None:
    assert {e.plugin_id for e in NEWEST} >= {"camera_linux", "computer_control_linux", "desktop", "files", "input", "screen", "shell"}


@pytest.mark.parametrize("e", NEWEST, ids=lambda e: e.test_id)
def test_the_newest_version_declares_abi_2_and_the_schema_that_has_the_field(e) -> None:
    assert e.raw["schemaVersion"] >= 3, e.test_id
    for platform, spec in e.raw["platforms"].items():
        assert spec["abiVersion"] == 2, f"{e.test_id}: platforms.{platform}.abiVersion"


@pytest.mark.parametrize("e", NEWEST, ids=lambda e: e.test_id)
def test_the_committed_library_exports_the_abi_version_symbol_and_answers_2(e) -> None:
    for artifact in e.artifact_files():
        assert artifact.is_file(), f"{artifact} is not committed"
        try:
            lib = ctypes.CDLL(str(artifact))
        except OSError as err:  # a library built against a newer glibc than this machine has
            pytest.skip(f"{artifact.name} cannot be loaded here: {err}")
        assert hasattr(lib, "pai_plugin_abi_version"), f"{artifact} exports no pai_plugin_abi_version (an ABI 1 library)"
        lib.pai_plugin_abi_version.restype = ctypes.c_int
        assert lib.pai_plugin_abi_version() == 2
        assert hasattr(lib, "pai_plugin_module_create") and hasattr(lib, "pai_plugin_module_destroy")


@pytest.mark.parametrize("e", NEWEST, ids=lambda e: e.test_id)
def test_the_library_needs_only_permissions_the_manifest_asks_for(e) -> None:
    """The app asks the user for the MANIFEST's list but checks the LIBRARY's list before every call: a name only the
    library has is never asked for, so every call is refused (ISS-0505)."""
    asked = set(e.raw["permissions"])
    for artifact in e.artifact_files():
        try:
            needed = library_permissions(artifact)
        except OSError as err:  # a library built against a newer glibc than this machine has
            pytest.skip(f"{artifact.name} cannot be loaded here: {err}")
        assert needed <= asked, f"{e.test_id}: never asked for: {sorted(needed - asked)}"


def test_the_device_agents_blob_limits_are_the_headers() -> None:
    assert _header_constant("PAI_PLUGIN_ABI_VERSION") == 2
    assert _header_constant("PAI_MAX_BLOBS_PER_RESULT") == blobs.MAX_BLOBS_PER_RESULT
    assert _header_constant("PAI_MAX_BLOB_BYTES") == blobs.MAX_BLOB_BYTES
    assert _header_constant("PAI_MAX_RESULT_BLOB_BYTES") == blobs.MAX_RESULT_BLOB_BYTES
    assert _header_constant("PAI_MAX_RESULT_JSON_BYTES") == blobs.MAX_RESULT_JSON_BYTES


def test_no_manifest_outside_the_native_ones_claims_an_abi_version() -> None:
    for e in ENTRIES:
        if e.raw["type"] != "native":
            assert all("abiVersion" not in spec for spec in e.raw["platforms"].values()), e.test_id

