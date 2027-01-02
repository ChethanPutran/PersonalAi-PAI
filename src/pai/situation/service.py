"""One look at what is going on for a user (PAI-MEM-013 5.3). Nothing is stored or cached."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from loguru import logger

from pai.config.models.situation import SituationConfig
from pai.situation.models import Situation, SituationLine, SituationPart
from pai.situation.sources import Asked, SituationSources, Source
from pai_trace.tracer import get_tracer

DEFAULT_MAX_LINES = 12
DEFAULT_MAX_CHARS = 1200
DEFAULT_TIMEOUT_SECONDS = 0.5
DEFAULT_RECENT = timedelta(minutes=60)
_NO_AGE = 10**12  # a line without an age sorts after the dated ones


def _utcnow() -> datetime:
    return datetime.now(UTC)


class SituationService:
    """Reads the parts asked for side by side, under one timeout."""

    enabled: bool = False
    in_planner: bool = False
    max_chars: int = DEFAULT_MAX_CHARS

    @classmethod
    def from_config(cls, sources: SituationSources, config: SituationConfig) -> SituationService:
        service = cls(sources)
        service.apply_config(config)
        return service

    def apply_config(self, config: SituationConfig) -> None:
        self.enabled = config.enabled
        self.in_planner = config.in_planner
        self.max_chars = config.max_chars
        self.max_lines = config.max_lines
        self.timeout_seconds = config.timeout_ms / 1000
        self.recent = timedelta(minutes=config.recent_minutes)

    def __init__(
        self,
        sources: SituationSources,
        *,
        max_lines: int = DEFAULT_MAX_LINES,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        recent: timedelta = DEFAULT_RECENT,
        now: Callable[[], datetime] = _utcnow,
    ) -> None:
        self.sources = sources
        self.max_lines = max_lines
        self.timeout_seconds = timeout_seconds
        self.recent = recent
        self._now = now

    async def snapshot(
        self, user_id: str, parts: frozenset[SituationPart] | None = None, *, request_id: str | None = None
    ) -> Situation:
        """What is going on for ``user_id``: what needs attention first, then the newest.

        A part that fails or is too slow is left out and named in ``missing``. ``request_id``: the request that asks.
        """
        if not user_id:
            raise ValueError("a situation is one user's: user_id is required")
        async with get_tracer().span("situation.snapshot", user_id=user_id) as span:
            asked = Asked(now=self._now(), recent=self.recent, request_id=request_id)
            wanted = {p: s for p, s in self.sources.all().items() if parts is None or p in parts}
            reading = {
                part: asyncio.ensure_future(self._read(source, user_id, asked)) for part, source in wanted.items()
            }
            if reading:
                _, late = await asyncio.wait(reading.values(), timeout=self.timeout_seconds)
                for task in late:
                    task.cancel()
            lines: list[SituationLine] = []
            missing: list[SituationPart] = []
            for part, task in reading.items():
                found = None if not task.done() or task.cancelled() else task.result()
                if found is None:
                    missing.append(part)
                else:
                    lines += found
            if missing:
                logger.warning("Situation: could not read {}", ", ".join(missing))
            lines.sort(key=lambda s: (not s.needs_attention, s.age_seconds if s.age_seconds is not None else _NO_AGE))
            # Counts only: a trace never holds a name.
            span.set_attribute("parts", [p.value for p in wanted])
            span.set_attribute("lines", len(lines))
            span.set_attribute("missing", [p.value for p in missing])
            return Situation(
                taken_at=asked.now,
                lines=lines[: self.max_lines],
                missing=missing,
                dropped=max(0, len(lines) - self.max_lines),
            )

    @staticmethod
    async def _read(source: Source, user_id: str, asked: Asked) -> list[SituationLine] | None:
        try:
            return await source(user_id, asked)
        except Exception as exc:  # noqa: BLE001 - one broken service must not take the picture with it
            logger.warning("Situation: a source failed: {}", type(exc).__name__)
            return None
