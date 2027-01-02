"""The Android Contacts plugin (``contacts``, Kotlin, read only): ``contacts.search`` and ``contacts.get``.

The code needs the Android runtime, so each capability is held to its manifest and its Kotlin source (``kotlin_kit``);
the limits the manifest promises are compared with the constants of ``ContactRules.kt``. Behaviour: the JVM tests in
``src/test/kotlin``.
"""

from __future__ import annotations

import re

import pytest
from kotlin_kit import KotlinPlugin

PLUGIN = KotlinPlugin("contacts", "contacts")


def test_the_plugin_as_a_whole_matches_its_manifest() -> None:
    assert PLUGIN.manifest["permissions"] == ["contacts"]
    PLUGIN.check_whole_plugin()


@pytest.mark.parametrize("cap", ["contacts.search", "contacts.get"])
def test_the_capability_is_declared_dispatched_and_its_result_is_promised_honestly(cap: str) -> None:
    PLUGIN.check_capability(cap)


@pytest.mark.parametrize("cap", ["contacts.search", "contacts.get"])
def test_reading_someones_contacts_asks_first_and_says_why(cap: str) -> None:
    spec = PLUGIN.capability(cap)
    assert spec["requireConfirmation"] is True and spec["risk"] in {"medium", "high"}
    assert "contact" in spec["confirmationReason"].lower()


def test_contacts_search_limits_match_the_rules_in_the_code() -> None:
    limit = PLUGIN.capability("contacts.search")["parameters"]["properties"]["limit"]
    rules = PLUGIN.source
    assert int(re.search(r"MAX_LIMIT = (\d+)", rules).group(1)) == limit["maximum"] == 100
    assert int(re.search(r"DEFAULT_LIMIT = (\d+)", rules).group(1)) == limit["default"]
    assert limit["minimum"] == 1 and "coerceIn(1, MAX_LIMIT)" in rules


def test_contacts_search_looks_for_one_more_than_it_returns_to_say_whether_there_are_more() -> None:
    """1.0.4: without `truncated` the first 20 people called Anna look like all of them."""
    assert "truncated" in PLUGIN.capability("contacts.search")["outputSchema"]["properties"]
    assert "matching(cr, q, limit + 1)" in PLUGIN.source and '"truncated" to (ids.size > limit)' in PLUGIN.source


def test_contacts_search_refuses_a_query_shorter_than_two_characters() -> None:
    assert "q.length < 2" in PLUGIN.source and "bad_parameter" in PLUGIN.failure_codes
    assert "2+" in PLUGIN.capability("contacts.search")["parameters"]["properties"]["query"]["description"]


def test_contacts_search_escapes_the_like_wildcards_a_user_types() -> None:
    assert 'replace("%", "\\\\%")' in PLUGIN.source and "ESCAPE" in PLUGIN.source


def test_contacts_get_reports_a_missing_id_and_an_unknown_contact_with_stable_codes() -> None:
    assert {"bad_parameter", "not_found", "permission_denied"} <= PLUGIN.failure_codes
    assert PLUGIN.capability("contacts.get")["parameters"]["required"] == ["id"]


def test_the_plugin_cannot_create_change_or_delete_a_contact() -> None:
    forbidden = ("ContentProviderOperation", ".insert(", ".update(", ".delete(", "WRITE_CONTACTS")
    assert not [word for word in forbidden if word in PLUGIN.source]


@pytest.mark.parametrize("cap", ["contacts.search", "contacts.get"])
def test_the_capability_meets_the_description_floor(cap: str) -> None:
    """1.0.3 (PAI-ORCH-034 4.7): at least 60 characters saying what it returns, every parameter described."""
    spec = PLUGIN.capability(cap)
    assert len(spec["description"]) >= 60
    assert all(p.get("description") for p in (spec["parameters"].get("properties") or {}).values())
