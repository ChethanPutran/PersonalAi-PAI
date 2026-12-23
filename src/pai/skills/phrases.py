"""Phrases that start a skill ("weekly report"). The whole message has to be the phrase: running the wrong process is
worse than not running one, so nothing looser starts a run. Pure, no model."""

from __future__ import annotations

import re
from collections.abc import Iterable

from pai.common.enums.skills import SkillKind
from pai.orchestration.retry_request import is_retry_message, is_retry_yes
from pai.skills.models import Skill

MIN_WORDS = 2
MAX_PHRASE_CHARS = 120
_NOT_WORDS = re.compile(r"[^\w\s]+")


def normalise(text: str) -> str:
    """Case, punctuation and spacing do not matter."""
    return " ".join(_NOT_WORDS.sub(" ", text.casefold().replace("'", "").replace("’", "")).split())


def phrase_problem(phrase: str) -> str | None:
    """Why a phrase cannot start a skill, else None."""
    if len(normalise(phrase).split()) < MIN_WORDS:
        return f"The phrase {phrase!r} is too short: use at least {MIN_WORDS} words, so it is not said by accident."
    if is_retry_message(phrase) or is_retry_yes(phrase):
        return f"The phrase {phrase!r} already means something in chat."
    return None


def skill_for(message: str, skills: Iterable[Skill]) -> Skill | None:
    """The switched-on process whose phrase is exactly this message (the first one: the user's own come first)."""
    if not message.strip() or len(message) > MAX_PHRASE_CHARS + 20 or message.lstrip().startswith("/"):
        return None
    said = normalise(message)
    runnable = (s for s in skills if s.enabled and s.kind is SkillKind.PROCEDURE)
    return next((s for s in runnable if said in {normalise(t) for t in s.triggers}), None)
