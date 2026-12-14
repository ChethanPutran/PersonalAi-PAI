"""The Android Location plugin (``location``, Kotlin): ``location.get``, held to its manifest and sources
(``kotlin_kit``) and to the limits in ``LocationRules.kt``."""

from __future__ import annotations

import re

from kotlin_kit import KotlinPlugin

PLUGIN = KotlinPlugin("location", "location")


def test_the_plugin_as_a_whole_matches_its_manifest() -> None:
    assert PLUGIN.manifest["permissions"] == ["location"]
    PLUGIN.check_whole_plugin()


def test_location_get_is_declared_dispatched_and_its_result_is_promised_honestly() -> None:
    PLUGIN.check_capability("location.get")


def test_location_get_asks_first_and_says_why() -> None:
    spec = PLUGIN.capability("location.get")
    assert spec["requireConfirmation"] is True and "phone" in spec["confirmationReason"].lower()


def test_the_timeout_limits_match_the_rules_in_the_code() -> None:
    timeout = PLUGIN.capability("location.get")["parameters"]["properties"]["timeout_ms"]
    src = PLUGIN.source
    assert int(re.search(r"DEFAULT_TIMEOUT_MS = ([\d_]+)L", src).group(1).replace("_", "")) == timeout["default"]
    assert int(re.search(r"MAX_TIMEOUT_MS = ([\d_]+)L", src).group(1).replace("_", "")) == timeout["maximum"]
    assert timeout["minimum"] == 1000 and "coerceIn(1_000L, MAX_TIMEOUT_MS)" in src


def test_the_precision_choices_match_the_code_and_an_unknown_one_is_refused() -> None:
    enum = PLUGIN.capability("location.get")["parameters"]["properties"]["precision"]["enum"]
    accepted = re.search(r"if \(v !in setOf\((.*?)\)\)", PLUGIN.source).group(1)
    assert enum == re.findall(r'"(\w+)"', accepted)
    assert "bad_parameter" in PLUGIN.failure_codes


def test_the_failures_a_user_can_hit_have_their_own_codes() -> None:
    assert {"permission_denied", "location_off", "no_location"} <= PLUGIN.failure_codes


def test_a_fix_at_null_island_or_outside_the_globe_is_never_returned() -> None:
    assert "lat in -90.0..90.0" in PLUGIN.source and "lon in -180.0..180.0" in PLUGIN.source
    assert "lat == 0.0 && lon == 0.0" in PLUGIN.source


def test_the_timeout_is_snake_case_and_the_old_name_stays_accepted_as_an_alias() -> None:
    props = PLUGIN.capability("location.get")["parameters"]["properties"]
    assert "timeout_ms" in props and "timeoutMs" not in props
    assert '"timeoutMs" to "timeout_ms"' in PLUGIN.source and "LegacyNames.apply(params)" in PLUGIN.source
