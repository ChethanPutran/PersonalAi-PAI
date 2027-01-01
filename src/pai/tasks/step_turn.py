"""The places a running step takes up: one of its loop's, one of its plan's and one of its user's.

A step that only waits (for the user, or for the round before it) gives its places back. Otherwise a few open questions
would fill them, and the other steps of the plan could neither run nor ask.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from types import TracebackType
from typing import Any, Self

#: Makes what has to be entered to hold the places. Called each time they are taken: a user's own limit object is
#: forgotten as soon as nobody uses it, so an old one must not be kept.
Places = Callable[[], Sequence[AbstractAsyncContextManager[Any]]]


class StepTurn:
    """Holds the places of one step; ``async with`` takes them and gives back what is held at the end."""

    def __init__(self, places: Places, *, after: Sequence[asyncio.Event] = ()) -> None:
        """``after``: what has to be over before the step may act, whatever became of it. It may ask before that."""
        self.after = after
        self._places = places
        self._held: AsyncExitStack[bool | None] | None = None
        self._over = False

    @property
    def held(self) -> bool:
        """Whether the step has its places now."""
        return self._held is not None

    def _is_over(self) -> bool:
        return self._over

    async def take(self) -> None:
        """Wait for free places. Does nothing for a step that has them, or that is over already."""
        if self.held or self._is_over():
            return
        held: AsyncExitStack[bool | None] = AsyncExitStack()
        try:
            for place in self._places():
                await held.enter_async_context(place)
        except BaseException:
            await held.aclose()
            raise
        if self._is_over():  # it ended while this waited
            await held.aclose()
            return
        self._held = held

    async def give_back(self) -> None:
        """Let other steps have the places until ``take``."""
        held, self._held = self._held, None
        if held is not None:
            await held.aclose()

    async def __aenter__(self) -> Self:
        await self.take()
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self._over = True
        await self.give_back()


__all__ = ["Places", "StepTurn"]
