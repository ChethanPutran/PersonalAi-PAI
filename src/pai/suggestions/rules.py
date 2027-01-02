"""Pure rules: what is said and offered, and when PAI stays quiet (PAI-AGT-008 5.3, 5.5). No model, no I/O."""

from __future__ import annotations

import re
from datetime import datetime

from pai.agent.protocol import escape_boundaries
from pai.suggestions.models import QuietHours, SuggestionKind

MAX_NAME_CHARS = 60
_STRIP = re.compile(r"[\x00-\x1f\x7f\u2028\u2029\"'`\u201c\u201d]+")
#: Kinds that can carry an offer. ``work_waiting`` only tells: going on is the existing resume, not a new request.
OFFERS: dict[SuggestionKind, str] = {
    SuggestionKind.JOB_FAILED: (
        'Look at the log of the watched job "{name}" on {device} and tell me why it failed. Change nothing.'
    ),
    SuggestionKind.JOB_STUCK: 'Check whether the watched job "{name}" on {device} is still working. Change nothing.',
    SuggestionKind.DISK_FULL: "Show the largest files and folders in the allowed folders on {device}. Delete nothing.",
}
TITLES: dict[SuggestionKind, str] = {
    SuggestionKind.JOB_FAILED: "The job {name} failed on {device}",
    SuggestionKind.JOB_STUCK: "The job {name} looks stuck on {device}",
    SuggestionKind.DISK_FULL: "The disk of {device} is nearly full",
    SuggestionKind.WORK_WAITING: "A request stopped before it finished on {device}",
}


def clean(name: object) -> str:
    """A name others may have written, as one short line that cannot end a quote or fake a boundary."""
    line = " ".join(_STRIP.sub(" ", str(name or "")).split())
    return escape_boundaries(line)[:MAX_NAME_CHARS]


def title_of(kind: SuggestionKind, *, name: str = "", device: str = "") -> str:
    return TITLES[kind].format(name=clean(name), device=clean(device) or "a device")


def offer_of(kind: SuggestionKind, *, name: str = "", device: str = "") -> str:
    """The request text of the offer, "" for a kind that only tells."""
    template = OFFERS.get(kind, "")
    return template.format(name=clean(name), device=clean(device) or "the device")


def in_quiet_hours(quiet: QuietHours | None, local: datetime) -> bool:
    """Whether ``local`` (the user's time) is inside; the hours may pass midnight."""
    if quiet is None or quiet.start == quiet.end:
        return False
    if quiet.start < quiet.end:
        return quiet.start <= local.hour < quiet.end
    return local.hour >= quiet.start or local.hour < quiet.end
