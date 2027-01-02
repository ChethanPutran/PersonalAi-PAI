"""What the user calls things, learned only after they say yes with a button (PAI-MEM-014 5.2, phase R4).

A value such as ``web-1`` came from a tool, so it is never memory by itself: PAI keeps it as a proposal for a day and
stores it as a name only when the signed-in owner confirms that exact pair. Nothing said in a chat can confirm it.
A name is a hint for the planner; it never counts as "named by the user" for an approval.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.common.enums.permission import RiskLevel
from pai.config.models.memory import LearningConfig
from pai.memory.safety.guard import MemoryGuard
from pai.memory.safety.models import MemorySource, Provenance
from pai.security.consent.binding import BOUND_PARAMETERS
from pai.security.risk.effects import CapabilityEffect, effect_of
from pai.security.risk.registry import classify_risk
from pai.storage.models import KnownNameModel
from pai.tasks.failure import FailureClass

PROPOSAL_LIFE = timedelta(hours=24)
MAX_VALUE_CHARS = 200
_MIN_PHRASE_CHARS = 2
_MAX_SOURCES = 50
_TOO_RISKY = (RiskLevel.HIGH, RiskLevel.CRITICAL)
_NOT_FOUND = (FailureClass.MISSING_DEPENDENCY, FailureClass.INVALID_INPUT)


class NameState(StrEnum):
    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    DECLINED = "declined"  # kept so that the same pair is never asked again


class KnownName(BaseModel):
    id: str
    phrase: str  # the user's own words
    value: str
    family: str  # "docker"
    parameter: str  # "container"
    device_id: str | None
    stale: bool


def may_name(capability: str, parameters: Mapping[str, Any]) -> bool:
    """Whether a value of this tool may ever be remembered: never for sending, deleting or high-risk actions."""
    from pai.planning.goal_decomposer import DESTRUCTIVE_PARAMETERS  # it imports this module

    return not (
        capability in BOUND_PARAMETERS
        or capability in DESTRUCTIVE_PARAMETERS
        or classify_risk(capability) in _TOO_RISKY
        or effect_of(capability, dict(parameters)) is CapabilityEffect.HARD_TO_UNDO
    )


def phrase_in(text: str, old: str, parameter: str) -> str | None:
    """The user's own words around ``old``: "web" in "show the web container" gives "the web container"."""
    if len(old.strip()) < _MIN_PHRASE_CHARS:
        return None
    found = re.search(
        rf"(?<![\w-])(?:(?:the|my) )?{re.escape(old.strip())}(?: {re.escape(parameter)})?(?![\w-])",
        text,
        re.IGNORECASE,
    )
    return found.group(0) if found else None


def device_names(devices: Iterable[Mapping[str, str]]) -> dict[str, str]:
    return {str(d.get("id")): str(d.get("name") or "") for d in devices}


def render_names(names: Sequence[KnownName], devices: Mapping[str, str]) -> str:
    """The lines a planner reads. ``devices``: id to name; a name of a device that is not listed is left out."""
    lines = []
    for name in names:
        if name.device_id is not None and name.device_id not in devices:
            continue
        where = f", on {devices[name.device_id]}" if name.device_id else ""
        lines.append(f'- KNOWN NAME: "{name.phrase}" = "{name.value}" ({name.family} {name.parameter}{where})')
    return "\n".join(lines)


class KnownNames:
    """The names and proposals of every user. Each read and write takes the user id."""

    def __init__(
        self,
        config: LearningConfig,
        sessions: async_sessionmaker[AsyncSession],
        guard: MemoryGuard,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.config = config
        self._sessions = sessions
        self._guard = guard
        self._clock = clock

    @property
    def enabled(self) -> bool:
        return self.config.known_names

    def apply_config(self, config: LearningConfig) -> None:
        self.config = config

    async def propose(
        self,
        user_id: str,
        *,
        goal: str,
        capability: str,
        before: Mapping[str, Any],
        after: Mapping[str, Any],
        device_id: str | None,
        session_id: str | None,
        request_id: str | None,
    ) -> KnownName | None:
        """After a repair: ask whether the user's word means the value that worked. One question per request."""
        _require(user_id)
        changed = [p for p in {*before, *after} if before.get(p) != after.get(p)]
        if not self.enabled or len(changed) != 1 or not may_name(capability, after):
            return None
        parameter = changed[0]
        old, new = before.get(parameter), after.get(parameter)
        if not isinstance(old, str) or not isinstance(new, str) or not self._storable(user_id, parameter, new):
            return None
        phrase = phrase_in(goal, old, parameter)
        if phrase is None or phrase.lower() == new.lower():
            return None
        family = capability.split(".")[0]
        now = self._clock()
        async with self._sessions() as db:
            rows = (await db.scalars(select(KnownNameModel).where(KnownNameModel.user_id == user_id))).all()
            for row in rows:
                if request_id and row.request_id == request_id:
                    return None
                if _same(row, phrase, family, parameter, device_id) and row.value == new and not row.stale:
                    return None  # already known, already asked or declined
            row = KnownNameModel(
                id=uuid.uuid4().hex,
                user_id=user_id,
                phrase=phrase,
                value=new,
                family=family,
                parameter=parameter,
                device_id=device_id,
                state=NameState.PROPOSED.value,
                stale=False,
                sources=[session_id] if session_id else [],
                request_id=request_id,
                created_at=now,
            )
            db.add(row)
            await db.commit()
            return _name(row)

    async def proposals(self, user_id: str) -> list[KnownName]:
        _require(user_id)
        if not self.enabled:
            return []
        since = self._clock() - PROPOSAL_LIFE
        return await self._list(user_id, NameState.PROPOSED, KnownNameModel.created_at >= since)

    async def names(self, user_id: str) -> list[KnownName]:
        """The confirmed names, stale ones included: the user sees and deletes them all."""
        _require(user_id)
        return await self._list(user_id, NameState.CONFIRMED)

    async def confirm(self, user_id: str, proposal_id: str) -> bool:
        """The owner pressed the button. The pair stored is the server's own copy, checked again."""
        _require(user_id)
        async with self._sessions() as db:
            row = await self._open(db, user_id, proposal_id)
            if row is None or not self._storable(user_id, row.parameter, row.value):
                return False
            others = (await db.scalars(select(KnownNameModel).where(KnownNameModel.user_id == user_id))).all()
            for other in others:  # a newer value replaces the older one
                if other.id != row.id and _same(other, row.phrase, row.family, row.parameter, row.device_id):
                    if other.state == NameState.CONFIRMED.value:
                        await db.delete(other)
            row.state = NameState.CONFIRMED.value
            await db.flush()
            await self._prune(db, user_id)
            await db.commit()
        return True

    async def decline(self, user_id: str, proposal_id: str) -> bool:
        _require(user_id)
        async with self._sessions() as db:
            row = await self._open(db, user_id, proposal_id)
            if row is None:
                return False
            row.state = NameState.DECLINED.value
            await db.commit()
        return True

    async def hints(self, user_id: str, goal: str, shown: Iterable[str]) -> list[KnownName]:
        """The names the goal uses, for tool families that are shown. A stale name is not used."""
        _require(user_id)
        if not self.enabled:
            return []
        families = {c.split(".")[0] for c in shown}
        return [
            n
            for n in await self.names(user_id)
            if not n.stale
            and n.family in families
            and re.search(rf"(?<![\w-]){re.escape(n.phrase)}(?![\w-])", goal, re.IGNORECASE)
        ]

    async def not_found(
        self, user_id: str, capability: str, parameters: Mapping[str, Any], failure_class: FailureClass
    ) -> None:
        """A step used a named value and it was not there: the name waits for a new yes. It is never replaced."""
        _require(user_id)
        if not self.enabled or failure_class not in _NOT_FOUND:
            return
        family = capability.split(".")[0]
        async with self._sessions() as db:
            rows = await db.scalars(
                select(KnownNameModel).where(
                    KnownNameModel.user_id == user_id,
                    KnownNameModel.family == family,
                    KnownNameModel.state == NameState.CONFIRMED.value,
                )
            )
            for row in rows.all():
                if parameters.get(row.parameter) == row.value:
                    row.stale = True
            await db.commit()

    async def forget(self, user_id: str, name_id: str) -> int:
        _require(user_id)
        async with self._sessions() as db:
            row = await db.get(KnownNameModel, name_id)
            if row is None or row.user_id != user_id:
                return 0
            await db.delete(row)
            await db.commit()
        return 1

    async def forget_session(self, user_id: str, session_id: str) -> int:
        """Take a deleted chat out of the sources; what no other chat taught is deleted."""
        _require(user_id)
        gone = 0
        async with self._sessions() as db:
            rows = await db.scalars(select(KnownNameModel).where(KnownNameModel.user_id == user_id))
            for row in rows.all():
                if session_id not in row.sources:
                    continue
                row.sources = [s for s in row.sources if s != session_id]
                if not row.sources:
                    await db.delete(row)
                    gone += 1
            await db.commit()
        return gone

    async def forget_user(self, user_id: str) -> int:
        _require(user_id)
        async with self._sessions() as db:
            result = await db.execute(delete(KnownNameModel).where(KnownNameModel.user_id == user_id))
            await db.commit()
        return int(getattr(result, "rowcount", 0) or 0)

    def _storable(self, user_id: str, parameter: str, value: str) -> bool:
        """One short printable line that the memory guard accepts (no secrets, no instructions)."""
        if not value or len(value) > MAX_VALUE_CHARS or not value.isprintable() or any(c in value for c in '"`<>'):
            return False
        provenance = Provenance(source=MemorySource.USER, user_id=user_id)
        verdict = self._guard.inspect_preference(f"name.{parameter.lower()}", value, provenance=provenance)
        return verdict.allowed and verdict.text == value  # a redacted secret is "allowed", but changed

    async def _open(self, db: AsyncSession, user_id: str, proposal_id: str) -> KnownNameModel | None:
        row = await db.get(KnownNameModel, proposal_id)
        if row is None or row.user_id != user_id or row.state != NameState.PROPOSED.value:
            return None
        created = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=UTC)
        return row if created >= self._clock() - PROPOSAL_LIFE else None

    async def _list(self, user_id: str, state: NameState, *where: Any) -> list[KnownName]:
        async with self._sessions() as db:
            rows = await db.scalars(
                select(KnownNameModel)
                .where(KnownNameModel.user_id == user_id, KnownNameModel.state == state.value, *where)
                .order_by(KnownNameModel.created_at)
            )
            return [_name(row) for row in rows.all()]

    async def _prune(self, db: AsyncSession, user_id: str) -> None:
        extra = await db.scalars(
            select(KnownNameModel)
            .where(KnownNameModel.user_id == user_id)
            .order_by(KnownNameModel.created_at.desc())
            .offset(self.config.max_per_user)
        )
        for row in extra.all():
            await db.delete(row)


def _require(user_id: str) -> None:
    if not user_id:
        raise ValueError("user_id is required")


def _same(row: KnownNameModel, phrase: str, family: str, parameter: str, device_id: str | None) -> bool:
    return (
        row.phrase.lower() == phrase.lower()
        and row.family == family
        and row.parameter == parameter
        and row.device_id == device_id
    )


def _name(row: KnownNameModel) -> KnownName:
    return KnownName(
        id=row.id,
        phrase=row.phrase,
        value=row.value,
        family=row.family,
        parameter=row.parameter,
        device_id=row.device_id,
        stale=row.stale,
    )


__all__ = ["KnownName", "KnownNames", "NameState", "may_name", "phrase_in", "render_names"]
