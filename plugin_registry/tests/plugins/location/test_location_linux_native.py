"""The native Linux Location plugin (``location``, newest linux version): ``location.get`` is called through the C ABI
against a MOCK ``org.freedesktop.portal.Location`` on a private D-Bus (``plugin_registry/shared/testing``), and every
result, success and failure, must fit the declared ``outputSchema``.

Nothing here asks the real desktop (or GeoClue) where the machine is: the mock portal answers with a fixed fix.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from native_kit import conforms, host_result, library
from registry_kit import REGISTRY, latest_manifest

sys.path.insert(0, str(REGISTRY.parent / "shared" / "testing"))
from portal_harness import MockPortal, PluginSession, PrivateBus, base_env

MANIFEST = latest_manifest("location", "linux")
SCHEMAS = {c["id"]: c["outputSchema"] for c in MANIFEST["capabilities"]}
CAP = "location.get"


class Rig:
    """A private desktop bus, optionally a mock portal, and one plugin process."""

    def __init__(self, tmp: Path, so: Path, portal: bool, **mock_env: str) -> None:
        self.bus = PrivateBus(tmp)
        self.portal = MockPortal(self.bus, tmp, **mock_env) if portal else None
        self.plugin = PluginSession(so, base_env(self.bus, tmp))

    def call(self, **params: object) -> dict:
        out = self.plugin.call(CAP, params)
        result = host_result(out)
        assert not conforms(SCHEMAS[CAP], result), (result, conforms(SCHEMAS[CAP], result))
        return {**result, "_error": out["error"]}

    def close(self) -> None:
        self.plugin.close()
        if self.portal:
            self.portal.close()
        self.bus.close()


@pytest.fixture
def rig(tmp_path):
    so = library("location", "libpai_location.so", "PAI_LOCATION_SO")
    made: list[Rig] = []

    def _rig(portal: bool = True, **mock_env: str) -> Rig:
        made.append(Rig(tmp_path, so, portal, **mock_env))
        return made[-1]

    yield _rig
    for r in made:
        r.close()


def test_the_manifest_declares_location_get_only_with_a_valid_schema_and_asks_first() -> None:
    assert sorted(SCHEMAS) == [CAP]
    Draft202012Validator.check_schema(SCHEMAS[CAP])
    cap = MANIFEST["capabilities"][0]
    assert cap["requireConfirmation"] is True
    assert MANIFEST["permissions"] == ["location"]
    assert MANIFEST["deviceTypes"] == ["desktop"]


def test_location_get_returns_the_portal_fix_and_closes_the_session(rig) -> None:
    r = rig(MOCK_LOCATION="48.8584,2.2945,12,35", MOCK_LOCATION_DESC="Champ de Mars")
    out = r.call()
    assert out["_error"] is None
    assert out["ok"] is True
    assert out["latitude"] == pytest.approx(48.8584)
    assert out["longitude"] == pytest.approx(2.2945)
    assert out["accuracy_m"] == pytest.approx(12)
    assert out["altitude_m"] == pytest.approx(35)
    assert out["description"] == "Champ de Mars"
    assert out["provider"] == "geoclue"
    assert out["time_ms"] == 1765900000250
    assert r.portal.calls("Session.Close"), "the location session must be closed"


def test_unknown_altitude_is_left_out(rig) -> None:
    out = rig(MOCK_LOCATION="12.9716,77.5946,35").call()
    assert out["ok"] is True and "altitude_m" not in out


def test_precision_picks_the_portal_accuracy(rig) -> None:
    r = rig()
    r.call(precision="high")
    r.call(precision="balanced")
    params = [c["params"] for c in r.portal.calls("Location.CreateSession")]
    assert len(params) == 2
    assert "uint32 5" in params[0] and "uint32 4" in params[1], params


def test_a_fix_that_arrives_before_the_answer_still_counts(rig) -> None:
    out = rig(MOCK_LOCATION_EARLY="1").call()
    assert out["ok"] is True and out["latitude"] == pytest.approx(12.9716)


def test_a_refusal_is_permission_denied_with_a_hint(rig) -> None:
    out = rig(MOCK_LOCATION_CODE="1").call()
    assert out["_error"] == "permission_denied"
    assert out["message"] and out["hint"]


def test_no_fix_from_the_portal_is_no_fix(rig) -> None:
    out = rig(MOCK_LOCATION_NONE="1").call(timeout_ms=1500)
    assert out["_error"] == "no_fix"
    assert out["hint"]


def test_no_location_portal_is_portal_unavailable(rig) -> None:
    out = rig(portal=False).call(timeout_ms=1000)
    assert out["_error"] == "portal_unavailable"
    assert out["hint"]


def test_a_bad_precision_is_refused_before_asking_the_portal(rig) -> None:
    r = rig()
    out = r.call(precision="exactish")
    assert out["_error"] == "bad_parameter"
    assert not r.portal.calls("Location.CreateSession")


def test_last_known_reuses_the_previous_fix_without_asking_again(rig) -> None:
    r = rig()
    first = r.call()
    assert first["ok"] is True
    before = len(r.portal.calls("Location.CreateSession"))
    again = r.call(precision="last_known")
    assert again["ok"] is True and again["provider"] == "last_known"
    assert again["latitude"] == first["latitude"]
    assert len(r.portal.calls("Location.CreateSession")) == before


def test_last_known_without_a_previous_fix_asks_the_portal(rig) -> None:
    r = rig()
    out = r.call(precision="last_known")
    assert out["ok"] is True and out["provider"] == "geoclue"
