"""The Android Phone plugin (``phone``, Kotlin): clipboard, notifications, volume, media keys, flashlight and apps.
Each capability is held to its manifest and Kotlin sources (``kotlin_kit``); the enums and limits the manifest offers
are compared with ``PhoneRules.kt``."""

from __future__ import annotations

import re

import pytest
from kotlin_kit import KotlinPlugin

# `body` / `package` / `app` / `uri` are accepted spellings of `message` / `id` / `url`.
PLUGIN = KotlinPlugin("phone", "phone", aliases=frozenset({"body", "package", "app", "uri"}))
CAPABILITIES = [
    "clipboard.read",
    "clipboard.write",
    "notifications.send",
    "audio.volume",
    "media.control",
    "flashlight.set",
    "app.list",
    "app.launch",
    "app.open",
]
ASK_FIRST = {"clipboard.read", "clipboard.write", "app.launch", "app.open"}


def _enum(cap: str, name: str) -> list[str]:
    return PLUGIN.capability(cap)["parameters"]["properties"][name]["enum"]


def _list_in_code(name: str) -> list[str]:
    return re.findall(r'"(\w+)"', re.search(rf"val {name} = listOf\((.*?)\)", PLUGIN.source).group(1))


def test_the_plugin_as_a_whole_matches_its_manifest() -> None:
    assert PLUGIN.manifest["permissions"] == ["clipboard", "notifications"]
    PLUGIN.check_whole_plugin()


@pytest.mark.parametrize("cap", CAPABILITIES)
def test_the_capability_is_declared_dispatched_and_its_result_is_promised_honestly(cap: str) -> None:
    PLUGIN.check_capability(cap)


@pytest.mark.parametrize("cap", CAPABILITIES)
def test_exactly_the_capabilities_that_read_or_open_things_ask_first(cap: str) -> None:
    assert bool(PLUGIN.capability(cap).get("requireConfirmation")) is (cap in ASK_FIRST)


def test_clipboard_read_explains_that_android_only_allows_it_in_the_foreground() -> None:
    assert "clipboard_unavailable" in PLUGIN.failure_codes
    assert PLUGIN.capability("clipboard.write")["parameters"]["required"] == ["text"]
    assert "MAX_CLIP" in PLUGIN.source


def test_notifications_send_needs_a_title_and_a_message_and_a_granted_permission() -> None:
    assert PLUGIN.capability("notifications.send")["parameters"]["required"] == ["title", "message"]
    assert re.search(r'PhoneRules\.text\(p\["title"\], "title", 120\)', PLUGIN.source)
    assert "permission_denied" in PLUGIN.failure_codes


def test_audio_volume_choices_and_range_match_the_code() -> None:
    assert _enum("audio.volume", "action") == _list_in_code("VOLUME_ACTIONS")
    assert _enum("audio.volume", "stream") == _list_in_code("VOLUME_STREAMS")
    level = PLUGIN.capability("audio.volume")["parameters"]["properties"]["level"]
    assert (level["minimum"], level["maximum"]) == (0, 100) and "coerceIn(0, 100)" in PLUGIN.source
    assert _enum("audio.volume", "action").count("set") == 1 and "level (0 to 100) is required" in PLUGIN.source


def test_media_control_choices_match_the_code_and_the_action_is_required() -> None:
    assert _enum("media.control", "action") == _list_in_code("MEDIA_ACTIONS")
    assert PLUGIN.capability("media.control")["parameters"]["required"] == ["action"]


def test_flashlight_set_needs_an_explicit_boolean() -> None:
    assert PLUGIN.capability("flashlight.set")["parameters"]["required"] == ["on"]
    assert 'p["on"] as? Boolean ?: throw PhoneError("bad_parameter"' in PLUGIN.source
    assert "no_flashlight" in PLUGIN.failure_codes


def test_app_list_limit_matches_the_clamp_in_the_code() -> None:
    limit = PLUGIN.capability("app.list")["parameters"]["properties"]["limit"]
    assert (limit["minimum"], limit["maximum"]) == (1, 500) and "limit.coerceIn(1, 500)" in PLUGIN.source


def test_app_launch_never_launches_a_guess() -> None:
    assert {"app_not_found", "app_not_launchable"} <= PLUGIN.failure_codes
    assert "name (or id) of the app is required" in PLUGIN.source


def test_app_open_only_opens_the_link_kinds_the_manifest_names() -> None:
    schemes = set(
        re.search(r"OPENABLE = setOf\((.*?)\)", PLUGIN.source, re.S)
        .group(1)
        .replace('"', "")
        .replace(" ", "")
        .split(",")
    )
    description = PLUGIN.capability("app.open")["parameters"]["properties"]["url"]["description"]
    assert schemes == {"http", "https", "mailto", "tel", "geo", "sms", "smsto"}
    assert all(s in description for s in ("http", "https", "mailto", "tel", "geo", "sms"))
    assert {"scheme_not_allowed", "no_app_for_link"} <= PLUGIN.failure_codes
    for dangerous in ("intent", "file", "content", "javascript"):
        assert dangerous not in schemes
