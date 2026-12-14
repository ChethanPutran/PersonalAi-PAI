"""Native (C ABI, desktop) and Kotlin (Android) plugins drive hardware, so they are tested through their MANIFEST only.

Their code needs a device (libs, Android runtime); what is checkable everywhere is that each declares what the planner
and the consent dialog need. Registry-wide rules live in ``plugin_registry/tests/registry/``.
"""

from __future__ import annotations

import pytest
from registry_kit import ENTRIES, Entry

HARDWARE = [e for e in ENTRIES if e.raw["type"] in {"native", "kotlin"}]
MIN_DESCRIPTION = 15
# Released versions are immutable: `files` (desktop, native) asks first on `files.list` without a confirmationReason in
# every version so far. Recorded, not hidden: strict, so the entry must go once the gap is gone.
NO_REASON_IN_RELEASED = {f"files/{v}/linux" for v in ("1.0.0", "1.1.0", "1.1.1", "1.1.2", "1.2.0", "1.2.1", "1.2.2", "1.2.3")}


def test_the_hardware_plugins_were_found() -> None:
    assert {e.raw["type"] for e in HARDWARE} == {"native", "kotlin"} and len(HARDWARE) >= 40


@pytest.mark.parametrize("e", HARDWARE, ids=lambda e: e.test_id)
def test_every_capability_is_described_and_takes_an_object(e: Entry) -> None:
    for cap in e.raw["capabilities"]:
        assert len(cap.get("description", "").strip()) >= MIN_DESCRIPTION, f"{cap['id']}: describe it for the planner"
        assert cap["parameters"]["type"] == "object", cap["id"]


@pytest.mark.parametrize("e", HARDWARE, ids=lambda e: e.test_id)
def test_a_capability_that_asks_first_says_why(e: Entry) -> None:
    without = {
        c["id"]
        for c in e.raw["capabilities"]
        if c.get("requireConfirmation") is True and not c.get("confirmationReason", "").strip()
    }
    assert bool(without) == (e.test_id in NO_REASON_IN_RELEASED), (
        f"{e.test_id}: asks without a reason: {sorted(without)}"
    )


@pytest.mark.parametrize("e", HARDWARE, ids=lambda e: e.test_id)
def test_it_is_not_a_server_plugin(e: Entry) -> None:
    assert e.raw["runtime"]["kind"] != "server" and "server" not in e.raw["deviceTypes"]
