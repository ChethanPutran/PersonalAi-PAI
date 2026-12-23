"""Which actions an ADMIN's convenience pre-approval may cover (ISS-0438).

The plugin tester (`POST /devices/{id}/invoke`) and the app's local tester preflight let an admin skip the confirmation
prompt so testing a plugin is quick. That skip must never cover what PAI makes a person approve each time: HIGH or
CRITICAL risk actions (shell commands, stopping a process or container, writing or deleting files, transfers) and the
actions whose approval is pinned to exact parameters (`consent.binding.BOUND_PARAMETERS`). Otherwise one stolen admin
login token runs commands on the host's server device with no approval at all. Those actions go through the normal
confirmation gate: the task waits for the admin to approve it in the app.

The risk comes from the static registry and the plugin manifest only, never from the request.
"""

from __future__ import annotations

from pai.common.enums.permission import RiskLevel
from pai.security.consent.binding import BOUND_PARAMETERS
from pai.security.risk.registry import classify_risk

# Risk levels an admin's pre-approval never covers.
ALWAYS_ASK_LEVELS: frozenset[RiskLevel] = frozenset({RiskLevel.HIGH, RiskLevel.CRITICAL})


def _level(value: RiskLevel | str | None) -> RiskLevel | None:
    """A manifest risk as a `RiskLevel` (an unknown spelling counts as HIGH: fail closed)."""
    if value is None:
        return None
    try:
        return RiskLevel(str(getattr(value, "value", value)).lower())
    except ValueError:
        return RiskLevel.HIGH


def admin_pre_approval_covers(capability: str, manifest_risk: RiskLevel | str | None = None) -> bool:
    """True when an admin's pre-approval may skip the confirmation of this capability.

    ``manifest_risk``: the capability's declared ``risk`` in its plugin manifest (None for a built-in). The higher of
    the static registry level and the manifest level decides.
    """
    if capability in BOUND_PARAMETERS:
        return False
    if classify_risk(capability) in ALWAYS_ASK_LEVELS:
        return False
    return _level(manifest_risk) not in ALWAYS_ASK_LEVELS
