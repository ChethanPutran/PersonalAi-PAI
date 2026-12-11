"""Which device did the goal say the work happens ON? ("On my server, ...", "on my laptop ...").

The planner is asked to put a ``device`` on every task when the user names a device or a kind of device, but a small
model often forgets, and then the router picks the best device (the desktop that has no /data/pai) instead of the one
the user named. This is the deterministic backstop: the goal names a kind with ``on|in|at my|the <kind>`` (never
``to my phone``: that is a destination, not where the work runs), and exactly ONE online device is of that kind.
Pure module: no I/O, no model calls.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

#: word in the goal -> device types it can mean (the ``type`` shown in the DEVICES block).
_COMPUTER = frozenset({"desktop", "laptop"})        # one class: a laptop is often reported as "desktop" (and the reverse)
_PHONE = frozenset({"mobile", "phone", "android"})
_TABLET = frozenset({"mobile", "tablet"})
KINDS: Dict[str, frozenset] = {
    "server": frozenset({"server"}),
    "vps": frozenset({"server"}),
    "desktop": _COMPUTER,
    "laptop": _COMPUTER,
    "pc": _COMPUTER,
    "computer": _COMPUTER,
    "workstation": _COMPUTER,
    "phone": _PHONE,
    "mobile": _PHONE,
    "cellphone": _PHONE,
    "smartphone": _PHONE,
    "iphone": _PHONE,
    "android": _PHONE,
    "tablet": _TABLET,
    "ipad": _TABLET,
}
_WHERE = re.compile(r"\b(?:on|in|at|from)\s+(?:my|the)\s+(?:(?:cloud|remote|linux|home|work)\s+)?(" + "|".join(KINDS) + r")\b",
                    re.IGNORECASE)


def device_named_in(goal: str, devices: List[Dict[str, str]]) -> Optional[str]:
    """Id of the one online device of the kind the goal says the work runs on, else None (nothing named, or not
    exactly one device of that kind: then the model's own choice, or the system's, stands)."""
    kinds = {m.group(1).lower() for m in _WHERE.finditer(goal or "")}
    if len(kinds) != 1:
        return None
    types = KINDS[next(iter(kinds))]
    matching = [d for d in devices if (d.get("type") or "").lower() in types]
    return matching[0]["id"] if len(matching) == 1 else None


__all__ = ["device_named_in", "KINDS"]
