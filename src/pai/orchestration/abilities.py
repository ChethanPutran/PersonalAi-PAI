"""What the REPLY step is told about PAI's abilities.

The reply only puts finished results into words; it cannot run a capability. It needs to know what PAI can do for two
things: to answer "what can you do?", and never to claim it lacks a camera or access to a device. The second one takes a
line per family. The description of every capability (about 8,300 tokens for 172 of them) was most of the reply prompt
and most of the wait for the first word, so only a question about PAI's abilities gets it (ISS-0454).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from pai.planning.llm_capability_select import describe_family, group_by_family

_HEADER = (
    "YOUR LIVE CAPABILITIES — verified, currently installed and enabled for this user. You CAN use them on the user's "
    "devices:"
)
_ASKS_ABOUT_ABILITIES = re.compile(
    r"\bwhat\s+(?:all\s+|else\s+|things?\s+)?(?:can|could|do)\s+you\s+(?:do|offer|support)\b"
    r"|\bwhat\s+are\s+you\s+(?:able|capable)\b"
    r"|\bhow\s+can\s+you\s+help\b"
    r"|\b(?:your|pai'?s?)\s+(?:capabilit(?:y|ies)|abilit(?:y|ies)|features?|skills?|tools?|functions?)\b"
    r"|\b(?:what|which|list|show)\b.{0,40}\b(?:capabilities|abilities)\b",
    re.IGNORECASE,
)


class AbilityDetail(StrEnum):
    """How much of the capability list a reply is shown."""

    FAMILIES = "families"  # one line per family
    FULL = "full"  # every capability with its description


def ability_detail(goal: str) -> AbilityDetail:
    """FULL when the user asks what PAI can do. A question the words do not catch still gets every family."""
    return AbilityDetail.FULL if _ASKS_ABOUT_ABILITIES.search(goal or "") else AbilityDetail.FAMILIES


def abilities_block(capabilities: Mapping[str, Mapping[str, Any] | None], detail: AbilityDetail) -> str:
    """The reply prompt's list of what PAI can do for this user ("" when there is nothing)."""
    if not capabilities:
        return ""
    if detail is AbilityDetail.FAMILIES:
        lines = [f"- {name}: {describe_family(name, ids)}" for name, ids in group_by_family(capabilities).items()]
        return "\n".join([_HEADER, *lines])
    lines = []
    for cap_id in sorted(capabilities):
        description = str((capabilities[cap_id] or {}).get("description") or "").strip()
        lines.append(f"- {cap_id}: {description}" if description else f"- {cap_id}")
    return "\n".join([_HEADER, *lines])
