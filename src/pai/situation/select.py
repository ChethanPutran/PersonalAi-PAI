"""Which parts of the situation a request needs, from its words and the tools shown (PAI-MEM-013 5.4).

No model call, English words, like ``AutoStrategy``. A wrong match is harmless: the picture is data, and a step that
acts still asks.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from pai.situation.models import SituationPart

# "is anything wrong?": the whole picture.
_EVERYTHING = re.compile(
    r"\b(?:is (?:there )?anything (?:wrong|broken|failing|waiting|stuck)|anything (?:wrong|waiting for me)"
    r"|what did i miss|what needs my attention|is everything (?:ok|okay|fine|all right|alright|working)"
    r"|what(?:'s| is) (?:going on|happening|running)(?:(?: right)? now| with my \w+| on my \w+)?(?=\s*(?:[?.!]|$)))\b",
    re.IGNORECASE,
)
_THING = r"(?:it|that|this|them|they|that one|the other one|the other|that job|the job)"
# Something running, pointed at without its name: "stop it", "how is the other one going?".
_POINTS = re.compile(
    rf"^\W*(?:(?:and|ok|okay|now|please|can you|could you)\W+)*"
    rf"(?:(?:stop|cancel|pause|resume|kill|abort|restart) {_THING}"
    rf"|how(?:'s| is| are| far is| far along is) {_THING}(?: (?:going|doing|coming(?: along)?|getting on|along))?"
    rf"|(?:is|are) {_THING} (?:done|finished|ready|stuck|(?:still )?(?:running|going))(?: yet)?"
    rf"|(?:what|how) about the other(?: one)?)"
    rf"(?:[\s,]+(?:now|please|for now|so far))?[\s?.!]*$",
    re.IGNORECASE,
)
#: What can be meant by "it": things that run, wait or have just failed.
POINTED_PARTS = frozenset(
    {
        SituationPart.WAITING,
        SituationPart.WORK,
        SituationPart.WATCHES,
        SituationPart.AGENTS,
        SituationPart.TRANSFERS,
        SituationPart.FAILURES,
    }
)
_PART_OF_FAMILY = {
    "watch": SituationPart.WATCHES,
    "transfer": SituationPart.TRANSFERS,
    "agent": SituationPart.AGENTS,
    "schedule": SituationPart.SCHEDULES,
    "todo": SituationPart.TODOS,
}


def asks_for_everything(goal: str) -> bool:
    return bool(_EVERYTHING.search(goal or ""))


def points_at_something(goal: str) -> bool:
    return bool(_POINTS.match(goal or ""))


def asks_about_now(goal: str) -> bool:
    """Whether only a look at what is going on can answer: never small talk."""
    return asks_for_everything(goal) or points_at_something(goal)


def wanted_parts(goal: str, families: Iterable[str] = ()) -> frozenset[SituationPart]:
    """The parts this request needs; empty means no picture at all. ``families``: of the tools shown."""
    if asks_for_everything(goal):
        return frozenset(SituationPart)
    parts = {part for family in families if (part := _PART_OF_FAMILY.get(family.rstrip(".")))}
    if points_at_something(goal):
        parts |= POINTED_PARTS
    return frozenset(parts)
