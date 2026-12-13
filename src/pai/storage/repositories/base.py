"""BaseRepository: the common parent of the repositories; holds the async session they query through."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession


class BaseRepository[ModelT]:
    """
    Base repository.

    Repositories should contain database access logic only.
    Business logic belongs in the service/orchestration layer.
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
