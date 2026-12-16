"""Files attached to a chat message (the user uploaded them first: ``POST /documents/uploads``).

A message may name up to ``MAX_ATTACHMENTS`` of the user's own uploads by id. Their text is read once, clipped, and handed to
the reply step as untrusted DATA (a spotlighted block, boundary tokens escaped by ``PromptGuard``). It is never put in
the instruction part of a prompt and never reaches the planner, so a file cannot choose which capability runs.
Images are not handled here (they need a vision model).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pai.documents.uploads import DocumentUploads, UploadError

MAX_ATTACHMENTS = 5
MAX_CHARS_PER_FILE = 12_000
MAX_CHARS_TOTAL = 30_000


@dataclass(frozen=True)
class Attachment:
    id: str
    name: str
    text: str
    truncated: bool
    size: int | None = None  # bytes of the upload (the file, not the text read from it)

    def public(self) -> dict[str, Any]:
        """What is stored with the message and shown to the user: never the text."""
        return {"id": self.id, "name": self.name, "truncated": self.truncated, "size": self.size}


async def load_attachments(uploads: DocumentUploads | None, user_id: str, ids: Sequence[str]) -> list[Attachment]:
    """Resolve ``ids`` to the user's own uploads. Raises ``UploadError`` (with a plain message and status) for an
    unknown / someone else's file, an unreadable one, or too many."""
    ids = list(dict.fromkeys(i for i in ids if i))
    if not ids:
        return []
    if uploads is None:
        raise UploadError("attachments are not available on this server", 503)
    if len(ids) > MAX_ATTACHMENTS:
        raise UploadError(f"attach at most {MAX_ATTACHMENTS} files to one message", 400)
    out: list[Attachment] = []
    budget = MAX_CHARS_TOTAL
    for doc_id in ids:
        limit = min(MAX_CHARS_PER_FILE, budget)
        if limit <= 0:
            raise UploadError("the attached files are too long to read together: attach fewer or shorter ones", 413)
        name, text, truncated = await uploads.read_text(user_id, doc_id, limit)
        budget -= len(text)
        size = uploads.get(user_id, doc_id).get("size")  # already known to be the user's own: read_text checked
        out.append(Attachment(doc_id, name, text, truncated, size if isinstance(size, int) else None))
    return out


def render_block(attachments: Sequence[Attachment]) -> str:
    """The text block for the prompt (empty when nothing is attached)."""
    parts = []
    for i, a in enumerate(attachments, 1):
        note = " (shortened: only the start is shown)" if a.truncated else ""
        parts.append(f"--- file {i}: {a.name}{note} ---\n{a.text}")
    return "\n\n".join(parts)
