"""The Android Device info plugin (``device_info``, Kotlin): ``device.info``, held to its manifest and its sources
(``kotlin_kit``) and to the section names ``InfoRules.kt`` accepts."""

from __future__ import annotations

import re

from kotlin_kit import KotlinPlugin

PLUGIN = KotlinPlugin("device_info", "device_info")


def test_the_plugin_as_a_whole_matches_its_manifest() -> None:
    assert PLUGIN.manifest["permissions"] == []
    PLUGIN.check_whole_plugin()


def test_device_info_is_declared_dispatched_and_its_result_is_promised_honestly() -> None:
    # the four section names are the result keys; the code builds them from `InfoRules.SECTIONS` (checked below)
    PLUGIN.check_capability("device.info", dynamic_keys=frozenset({"system", "battery", "network", "storage"}))


def test_device_info_only_reads_and_never_asks() -> None:
    spec = PLUGIN.capability("device.info")
    assert not spec.get("requireConfirmation") and spec.get("risk") in {None, "low"}


def test_the_sections_the_manifest_offers_are_exactly_the_ones_the_code_accepts() -> None:
    enum = PLUGIN.capability("device.info")["parameters"]["properties"]["sections"]["items"]["enum"]
    in_code = re.search(r"val SECTIONS = listOf\((.*?)\)", PLUGIN.source).group(1)
    assert enum == re.findall(r'"(\w+)"', in_code)


def test_an_unknown_section_is_an_error_and_not_silently_ignored() -> None:
    assert "unknown section(s)" in PLUGIN.source and "bad_parameter" in PLUGIN.failure_codes


def test_each_section_builds_the_fields_the_schema_promises() -> None:
    schema = PLUGIN.capability("device.info")["outputSchema"]["properties"]
    sections = re.search(r"val SECTIONS = listOf\((.*?)\)", PLUGIN.source).group(1)
    assert "for (s in wanted) out[s] = when (s)" in PLUGIN.source  # one key per requested section
    for section in re.findall(r'"(\w+)"', sections):
        assert section in schema, f"the result has no `{section}` section"
        for field in schema[section].get("properties", {}):
            assert field in PLUGIN.result_keys, f"{section}.{field} is never built"
