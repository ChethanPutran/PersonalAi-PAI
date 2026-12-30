"""Which device did the goal say the work happens ON? ("On my server, ...", "on my laptop ...").

The planner is asked to put a ``device`` on every task when the user names a device or a kind of device, but a small
model often forgets, and then the router picks the best device (the desktop that has no /data/pai) instead of the one
the user named. This is the deterministic backstop: the goal names a kind with ``on|in|at my|the <kind>`` (never
``to my phone``: that is a destination, not where the work runs), and exactly ONE online device is of that kind.
Pure module: no I/O, no model calls.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

#: word in the goal -> device types it can mean (the ``type`` shown in the DEVICES block).
_COMPUTER = frozenset({"desktop", "laptop"})  # one class: a laptop is often reported as "desktop" (and the reverse)
_PHONE = frozenset({"mobile", "phone", "android"})
_TABLET = frozenset({"mobile", "tablet"})
KINDS: dict[str, frozenset[str]] = {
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
_MIN_NAME_LENGTH = 3  # a one- or two-letter device name would match ordinary words
_WHERE = re.compile(
    r"\b(?:on|in|at|from)\s+(?:my|the)\s+(?:(?:cloud|remote|linux|home|work)\s+)?(" + "|".join(KINDS) + r")\b",
    re.IGNORECASE,
)


def device_named_in(goal: str, devices: list[dict[str, str]]) -> str | None:
    """Id of the one online device of the kind the goal says the work runs on, else None (nothing named, or not
    exactly one device of that kind: then the model's own choice, or the system's, stands)."""
    kinds = {m.group(1).lower() for m in _WHERE.finditer(goal or "")}
    if len(kinds) != 1:
        return None
    types = KINDS[next(iter(kinds))]
    matching = [d for d in devices if (d.get("type") or "").lower() in types]
    return matching[0]["id"] if len(matching) == 1 else None


def device_named_by_name(goal: str, devices: list[dict[str, str]]) -> str | None:
    """Id of the one online device whose own NAME the goal says the work happens on ("the Downloads of Amy Laptop",
    "on MobilePhone"), else None. Same rule as the kinds: ``on|in|at|from|of <name>``, never ``to <name>`` (a
    destination), and only when exactly one device matches."""
    text = " ".join((goal or "").split())
    hits = []
    for d in devices:
        name = " ".join((d.get("name") or "").split())
        if len(name) < _MIN_NAME_LENGTH:
            continue
        pattern = rf"\b(?:on|in|at|from|of)\s+(?:(?:my|the)\s+)?{re.escape(name)}(?![\w])"
        if re.search(pattern, text, re.IGNORECASE):
            hits.append(d["id"])
    return hits[0] if len(hits) == 1 else None


def devices_of_kind_named(goal: str, devices: list[dict[str, str]]) -> list[str]:
    """Ids of the online devices of the kind the goal says the work runs on, when it names one kind and MORE than one
    device is of that kind ("on my laptop" with two laptops). Empty otherwise: with one match ``device_named_in``
    already decides, and with no kind named the goal says nothing about where."""
    kinds = {m.group(1).lower() for m in _WHERE.finditer(goal or "")}
    if len(kinds) != 1:
        return []
    types = KINDS[next(iter(kinds))]
    matching = [d["id"] for d in devices if (d.get("type") or "").lower() in types]
    return matching if len(matching) > 1 else []


#: a parameter name that can only mean "run this on that device" (``device``, ``target_device``, ``device_name`` ...)
_DEVICE_PARAMETER = re.compile(r"^(?:\w+_)?device(?:_id|_name)?$")


def device_in_parameters(
    params: Mapping[str, Any], schema: Mapping[str, Any] | None, devices: list[dict[str, str]]
) -> tuple[str, dict[str, str]] | None:
    """(parameter, device) for a device the model wrote as a PARAMETER instead of the step's ``device`` field
    (``notifications.send`` with ``"device": "Amy Laptop"``, ISS-0350), else None.

    Only a parameter the capability's schema does NOT declare (a declared ``to_device`` is a real parameter), whose
    name says device, and whose whole value is exactly one online device's id or name (case and spacing aside). Nothing
    is guessed: an unknown or ambiguous value, or a schema without declared parameters, returns None."""
    props = (schema or {}).get("properties")
    if not isinstance(props, Mapping) or not props:
        return None
    for name, value in params.items():
        if name in props or not _DEVICE_PARAMETER.match(name) or not isinstance(value, str):
            continue
        wanted = " ".join(value.split())
        hits = [d for d in devices if d.get("id") == wanted] or [
            d for d in devices if " ".join((d.get("name") or "").split()).casefold() == wanted.casefold()
        ]
        if wanted and len(hits) == 1:
            return name, hits[0]
    return None


def source_device_name(params: Mapping[str, Any], named: str | None, devices: list[dict[str, str]]) -> str | None:
    """The ``from_device`` of a transfer that has none, when the goal says where the file is ("send it from my server
    to my phone"): the name of the device ``named`` (an id, see ``device_named_in``). None when the plan names a source,
    the goal names no single device, or that device is the destination. The user sees it in the approval (ISS-0481)."""
    if not named or str(params.get("from_device") or "").strip():
        return None
    device = next((d for d in devices if d.get("id") == named), None)
    to = " ".join(str(params.get("to_device") or "").split()).casefold()
    if device is None or to in {named.casefold(), " ".join((device.get("name") or "").split()).casefold()}:
        return None
    return device.get("name") or named


__all__ = [
    "KINDS",
    "device_in_parameters",
    "device_named_by_name",
    "device_named_in",
    "devices_of_kind_named",
    "source_device_name",
]
