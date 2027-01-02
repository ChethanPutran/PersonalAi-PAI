"""The Android Computer control plugin (``computer_control_android``, Kotlin, Accessibility Service): the eleven
``computer.*`` capabilities. They need a phone with the service switched on, so each one is held to its manifest and
Kotlin sources (``kotlin_kit``) and to the contract every platform implements (``src/pai/agent/COMPUTER_CONTROL.md``).
Behaviour: ``ControlRulesTest.kt``."""

from __future__ import annotations

import pytest
from kotlin_kit import KotlinPlugin

PLUGIN = KotlinPlugin(
    "computer_control",
    "computer_control_android",
    aliases=frozenset({"observation_id"}),
    helper_reads=frozenset({"from", "to"}),
)
CAPABILITIES = [
    "computer.status",
    "computer.observe",
    "computer.click",
    "computer.long_press",
    "computer.type",
    "computer.key",
    "computer.scroll",
    "computer.swipe",
    "computer.apps.list",
    "computer.apps.launch",
    "computer.apps.foreground",
]
READ_ONLY = {"computer.status", "computer.apps.list", "computer.apps.foreground"}
ACTING = set(CAPABILITIES) - READ_ONLY - {"computer.observe", "computer.apps.launch"}


def test_the_plugin_as_a_whole_matches_its_manifest() -> None:
    assert PLUGIN.manifest["permissions"] == ["screen", "input"]
    PLUGIN.check_whole_plugin()


@pytest.mark.parametrize("cap", CAPABILITIES)
def test_the_capability_is_declared_dispatched_and_its_result_is_promised_honestly(cap: str) -> None:
    PLUGIN.check_capability(cap)


@pytest.mark.parametrize("cap", CAPABILITIES)
def test_what_changes_the_phone_or_shows_its_screen_asks_first_and_the_rest_does_not(cap: str) -> None:
    spec = PLUGIN.capability(cap)
    asks = bool(spec.get("requireConfirmation"))
    assert asks is (cap not in READ_ONLY)
    if cap in ACTING:
        assert spec["risk"] == "high"
    if asks:
        assert spec["confirmationReason"].strip()


def test_the_calls_that_need_the_accessibility_service_say_so_when_it_is_off() -> None:
    assert "accessibility_not_enabled" in PLUGIN.failure_codes
    assert "computer.status" in PLUGIN.source


def test_typing_never_goes_into_a_password_field() -> None:
    assert "password_field" in PLUGIN.failure_codes and "node.password" in PLUGIN.source
    assert PLUGIN.capability("computer.type")["parameters"]["required"] == ["text"]


def test_click_and_scroll_name_a_target_either_by_element_or_by_coordinates() -> None:
    for cap in ("computer.click", "computer.long_press", "computer.scroll"):
        props = PLUGIN.capability(cap)["parameters"]["properties"]
        assert {"element_id", "x", "y"} <= set(props), cap
    assert "Give element_id (from computer.observe) or both x and y" in PLUGIN.source
    assert {"stale_element", "bad_parameter"} <= PLUGIN.failure_codes


def test_android_has_no_right_click_so_the_code_says_so() -> None:
    assert "Android has no right or middle click" in PLUGIN.source and "unsupported" in PLUGIN.failure_codes


def test_scroll_directions_match_the_code() -> None:
    directions = PLUGIN.capability("computer.scroll")["parameters"]["properties"]["direction"]
    assert set(directions.get("enum", ["up", "down", "left", "right"])) == {"up", "down", "left", "right"}
    for word in ("ACTION_SCROLL_DOWN", "ACTION_SCROLL_UP", "ACTION_SCROLL_LEFT", "ACTION_SCROLL_RIGHT"):
        assert word in PLUGIN.source


def test_swipe_needs_both_ends_as_x_y_points() -> None:
    swipe = PLUGIN.capability("computer.swipe")["parameters"]
    assert swipe["required"] == ["from", "to"] and "must be {x, y}" in PLUGIN.source
    assert 'point("from")' in PLUGIN.source and 'point("to")' in PLUGIN.source


def test_observe_bounds_match_the_clamps_in_the_code() -> None:
    props = PLUGIN.capability("computer.observe")["parameters"]["properties"]
    assert (
        props["max_nodes"].get("maximum", 1000) == 1000
        and 'intIn(p["max_nodes"], "max_nodes", TreeBuilder.DEFAULT_MAX_NODES, 1, 1000)' in PLUGIN.source
    )
    assert (
        props["max_depth"].get("maximum", 40) == 40
        and 'intIn(p["max_depth"], "max_depth", TreeBuilder.DEFAULT_MAX_DEPTH, 1, 40)' in PLUGIN.source
    )


def test_launching_an_app_never_launches_a_guess() -> None:
    assert {"app_not_found", "app_not_launchable"} <= PLUGIN.failure_codes
    assert "name (or id) of the app is required" in PLUGIN.source


def test_the_key_names_the_manifest_offers_are_parsed_by_the_code() -> None:
    assert PLUGIN.capability("computer.key")["parameters"]["required"] == ["keys"]
    assert "Keys.parse" in PLUGIN.source


def test_results_use_the_shared_contract_names_and_keep_the_old_ones_for_one_version() -> None:
    """PAI-ORCH-034 4.7 (1.0.5): method / keys / amount / typed / count are declared; via / key / steps / typed_length
    are still built (``Results.kt``) for one version but no longer declared."""
    declared = {cap: set(PLUGIN.capability(cap)["outputSchema"]["properties"]) for cap in CAPABILITIES}
    assert {"method", "target"} <= declared["computer.click"] and "via" not in declared["computer.click"]
    assert "method" in declared["computer.long_press"] and "via" not in declared["computer.long_press"]
    assert "keys" in declared["computer.key"] and "key" not in declared["computer.key"]
    assert "amount" in declared["computer.scroll"] and "steps" not in declared["computer.scroll"]
    assert {"typed", "method"} <= declared["computer.type"] and "typed_length" not in declared["computer.type"]
    assert {"count", "total", "truncated"} <= declared["computer.apps.list"]  # total, truncated: 1.0.7
    assert all({"error", "message"} <= fields for fields in declared.values())
    assert {"via", "key", "steps", "typed_length"} <= PLUGIN.result_keys
    for cap in ("computer.long_press", "computer.scroll", "computer.type"):
        assert "observation_id" in PLUGIN.capability(cap)["parameters"]["properties"], cap


@pytest.mark.parametrize("cap", CAPABILITIES)
def test_the_description_floor(cap: str) -> None:
    spec = PLUGIN.capability(cap)
    assert len(spec["description"]) >= 60
    assert all(p.get("description") for p in spec["parameters"].get("properties", {}).values())
