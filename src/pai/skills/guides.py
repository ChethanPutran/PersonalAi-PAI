"""Which of a user's guides fit a request, and their text for a prompt (PAI-ORCH-023).

By words only, no model: this runs on every planned request, and a miss is cured by giving the guide a phrase. A guide is
advice. It is shown to the planner and to agents, and it changes nothing about what they may do.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field

from loguru import logger
from sqlalchemy.exc import SQLAlchemyError

from pai.common.enums.skills import SkillKind
from pai.config.models.skills import SkillsConfig
from pai.planning.capability_select import tokens
from pai.security.guards.llm_guard import BOUNDARY_ESCAPE_RE, BOUNDARY_REPLACEMENT
from pai.skills.models import Skill
from pai_trace.tracer import get_tracer

_PHRASE_SCORE = 10  # every word of a phrase is in the request
_NAME_SCORE = 2  # a word of the name or of a phrase
_DESCRIPTION_SCORE = 1
_MIN_SCORE = 2  # one word of the name, or two of the description
#: Words that say nothing about what a guide is for.
_GENERIC = frozenset(tokens("guide skill use used when want like how my way always never write writing make thing"))


@dataclass(frozen=True)
class GuideChoice:
    """The guides that fit a request, best first."""

    shown: list[Skill] = field(default_factory=list)
    unavailable: dict[str, list[str]] = field(default_factory=dict)  # name -> what it needs that the user does not have


def _score(goal: set[str], guide: Skill) -> int:
    phrases = [set(tokens(t)) for t in guide.triggers]
    if any(phrase and phrase <= goal for phrase in phrases):
        return _PHRASE_SCORE
    name = (set(tokens(guide.name)).union(*phrases)) - _GENERIC
    description = set(tokens(guide.description)) - _GENERIC - name
    return _NAME_SCORE * len(goal & name) + _DESCRIPTION_SCORE * len(goal & description)


def fitting(goal: str, skills: Iterable[Skill]) -> list[Skill]:
    """The switched-on guides that share enough words with ``goal``, best first (then in the given order)."""
    words = set(tokens(goal))
    scored = [(_score(words, s), s) for s in skills if s.enabled and s.kind is SkillKind.GUIDE]
    return [s for score, s in sorted(scored, key=lambda pair: -pair[0]) if score >= _MIN_SCORE]


def guides_text(guides: Iterable[Skill], max_chars: int) -> str:
    """Name and text of each guide. The first is cut to fit; a later one is shown whole or not at all."""
    text = ""
    for guide in guides:
        part = BOUNDARY_ESCAPE_RE.sub(BOUNDARY_REPLACEMENT, f"### {guide.name}\n{guide.body.strip()}")
        if not text:
            text = part[:max_chars]
        elif len(text) + len(part) + 2 <= max_chars:
            text += f"\n\n{part}"
    return text


class GuideSelector:
    """Picks the guides for a request."""

    def __init__(
        self,
        config: Callable[[], SkillsConfig],
        skills: Callable[[str], Awaitable[list[Skill]]],
        needs: Callable[[str, list[Skill]], Awaitable[Mapping[str, list[str]]]],
    ) -> None:
        self._config = config
        self._skills = skills
        self._needs = needs

    async def choose(self, user_id: str, goal: str) -> GuideChoice:
        """The guides for ``goal``. One whose plugin or service is missing is left out."""
        guides = fitting(goal, await self._skills(user_id))
        if not guides:
            return GuideChoice()
        needs = await self._needs(user_id, guides)
        return GuideChoice(
            shown=[g for g in guides if not needs[g.id]][: self._config().max_offered],
            unavailable={g.name: needs[g.id] for g in guides if needs[g.id]},
        )

    async def block_for(self, user_id: str, goal: str) -> str:
        """The text for a prompt; empty when no guide fits, and when they cannot be read: the request goes on."""
        config = self._config()
        if not config.enabled or config.max_offered == 0:
            return ""
        async with get_tracer().span("skills.guides") as span:
            try:
                choice = await self.choose(user_id, goal)
            except (SQLAlchemyError, OSError, RuntimeError, ValueError) as exc:
                logger.warning("skills: this request is planned without guides: {}", exc)
                span.set_attribute("error", type(exc).__name__)
                return ""
            text = guides_text(choice.shown, config.max_offered_chars)
            span.set_attribute("skills_offered", [g.name for g in choice.shown])
            span.set_attribute("skills_unavailable", choice.unavailable)
            span.set_attribute("skills_chars", len(text))
            return text
