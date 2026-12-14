"""Every capability of every manifest carries the safety facts the backend relies on.

Complements ``tests/security/test_manifest_permissions_resolve.py`` (permissions resolve) and
``tests/plugins/test_manifest_postconditions.py``: here the registry's own declarations are held to the risk registry.

Manifests of RELEASED versions are immutable, so a gap in one cannot be fixed in place (it needs a new version). Only
the NEWEST version of each ``<folder>/<platform>`` is judged: it is what the registry offers, and an older one is
superseded history that can never change. Known gaps are listed in ``registry_risk_known_gaps.json`` as
``<rule> <folder>/<version>/<platform> <capability>``: a NEW gap fails, and an entry whose gap no longer exists must be
removed (a ratchet, like ``scripts/lint_baseline``).

A capability that asks first (``requireConfirmation`` or HIGH risk, declared or in the risk registry) must also say why
(``confirmationReason``): the dialog shows it. Gaps of that kind (native plugins, being fixed) are listed in
``registry_confirmation_reason_known_gaps.json`` with the same ratchet.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from pai.common.enums.permission import RiskLevel
from pai.files.targeting import PATH_PARAMETERS
from pai.security.risk.registry import CAPABILITY_RISK_REGISTRY

PLUGINS = Path(__file__).resolve().parents[2] / "plugin_registry" / "plugins"


@dataclass(frozen=True)
class Entry:
    """One manifest of the registry (``<folder>/<version>/<platform>/manifest.json``)."""

    test_id: str
    raw: dict


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _newest_per_platform() -> list[Entry]:
    """The highest version of every ``<folder>/<platform>`` (platforms of one folder are versioned independently)."""
    newest: dict[tuple[str, str], Path] = {}
    for p in sorted(PLUGINS.glob("*/*/*/manifest.json")):
        folder, version, platform = p.parents[2].name, p.parents[1].name, p.parents[0].name
        held = newest.get((folder, platform))
        if held is None or _version_key(version) > _version_key(held.parents[1].name):
            newest[(folder, platform)] = p
    return [
        Entry(f"{p.parents[2].name}/{p.parents[1].name}/{p.parents[0].name}", json.loads(p.read_text()))
        for p in sorted(newest.values())
    ]


ENTRIES = _newest_per_platform()
ORDER = {RiskLevel.LOW.value: 0, RiskLevel.MEDIUM.value: 1, RiskLevel.HIGH.value: 2, RiskLevel.CRITICAL.value: 3}
ASKS_AT_OR_ABOVE = ORDER[RiskLevel.HIGH.value]


def _caps(e: Entry) -> list[tuple[str, dict]]:
    return [(c["id"], c) for c in e.raw["capabilities"]]


KNOWN_GAPS = Path(__file__).with_name("registry_risk_known_gaps.json")
KNOWN_REASON_GAPS = Path(__file__).with_name("registry_confirmation_reason_known_gaps.json")


def findings(e: Entry) -> set[str]:
    out: set[str] = set()
    for cid, cap in _caps(e):
        known = CAPABILITY_RISK_REGISTRY.get(cid)
        declared = cap.get("risk")
        if known is not None and declared is not None and ORDER[declared] < ORDER[known.value]:
            out.add(f"understated-risk {e.test_id} {cid}")
        levels = [ORDER[x] for x in (declared, known.value if known else None) if x is not None]
        if levels and max(levels) >= ASKS_AT_OR_ABOVE and cap.get("requireConfirmation") is not True:
            out.add(f"no-confirmation {e.test_id} {cid}")
        props = (cap.get("parameters") or {}).get("properties") or {}
        if any(n in PATH_PARAMETERS for n in props) and "filesystem" not in (
            cap.get("permissions") or e.raw.get("permissions") or []
        ):
            out.add(f"path-without-filesystem {e.test_id} {cid}")
    return out


def asks_without_reason(e: Entry) -> set[str]:
    """Capabilities that ask first (declared or by the risk registry) but carry no ``confirmationReason``."""
    out: set[str] = set()
    for cid, cap in _caps(e):
        known = CAPABILITY_RISK_REGISTRY.get(cid)
        levels = [ORDER[x] for x in (cap.get("risk"), known.value if known else None) if x is not None]
        asks = cap.get("requireConfirmation") is True or bool(levels and max(levels) >= ASKS_AT_OR_ABOVE)
        if asks and not str(cap.get("confirmationReason") or "").strip():
            out.add(f"{e.test_id} {cid}")
    return out


def _known() -> set[str]:
    return set(json.loads(KNOWN_GAPS.read_text(encoding="utf-8")))


@pytest.mark.parametrize("e", ENTRIES, ids=lambda e: e.test_id)
def test_no_new_gap_in_risk_confirmation_or_filesystem_permission(e: Entry) -> None:
    new = findings(e) - _known()
    assert not new, "new gap(s) (fix the manifest in a new version): " + "; ".join(sorted(new))


def test_every_known_gap_still_exists() -> None:
    live = set().union(*(findings(e) for e in ENTRIES))
    stale = _known() - live
    assert not stale, f"remove from registry_risk_known_gaps.json (fixed or gone): {sorted(stale)}"


def _known_reason_gaps() -> set[str]:
    return set(json.loads(KNOWN_REASON_GAPS.read_text(encoding="utf-8")))


def test_there_are_newest_manifests_to_check() -> None:
    assert len(ENTRIES) >= 15


@pytest.mark.parametrize("e", ENTRIES, ids=lambda e: e.test_id)
def test_every_capability_that_asks_first_says_why(e: Entry) -> None:
    new = asks_without_reason(e) - _known_reason_gaps()
    assert not new, "asks first without a confirmationReason (add one in a new version): " + "; ".join(sorted(new))


def test_every_known_missing_reason_still_exists() -> None:
    live = set().union(*(asks_without_reason(e) for e in ENTRIES))
    stale = _known_reason_gaps() - live
    assert not stale, f"remove from registry_confirmation_reason_known_gaps.json (fixed or gone): {sorted(stale)}"
