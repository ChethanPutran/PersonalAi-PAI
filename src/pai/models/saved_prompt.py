"""API models for saved prompts: requests the user keeps to run again."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

#: Longest saved request, in characters (the same order of size as a chat message).
MAX_SAVED_PROMPT_CHARS = 4000
#: Longest title.
MAX_SAVED_PROMPT_TITLE_CHARS = 120
#: Most saved prompts one user can keep.
MAX_SAVED_PROMPTS_PER_USER = 100


class SavedPromptIn(BaseModel):
    """What the app sends to save a request. A blank title is filled from the text."""

    text: str = Field(..., min_length=1, max_length=MAX_SAVED_PROMPT_CHARS)
    title: str = Field("", max_length=MAX_SAVED_PROMPT_TITLE_CHARS)


class SavedPromptOut(BaseModel):
    """One saved request."""

    id: str
    title: str
    text: str
    created_at: datetime
    last_used_at: datetime | None = None


class SavedPromptsOut(BaseModel):
    """The caller's saved requests, most recently used first."""

    prompts: list[SavedPromptOut]
    count: int
