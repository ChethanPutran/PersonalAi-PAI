"""The planner's view of files attached to a chat message: names and ids only, never their text (ISS-0421).

The text of an attachment goes to the reply step alone (``pai.documents.attachments``), so a file's content can never
choose a capability. The planner still has to know that a file IS attached, or it asks "which document?" or lists the
user's uploads for it. A name is text from the user's device (a downloaded file can be named anything), so it is
cleaned, cut and its boundary markers are broken before it is shown, and it is rendered inside a data boundary.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence

ATTACHMENTS_CONTEXT_KEY = "attachments"
MAX_NAMES = 5  # the chat route accepts at most 5 attachments (documents.attachments.MAX_ATTACHMENTS)
MAX_NAME_CHARS = 120
_UPLOAD_ID = re.compile(r"^doc_[0-9a-f]{8,64}$")


def _clean_name(raw: object) -> str:
    """One printable line: control/format characters dropped, whitespace collapsed, markers broken, length capped."""
    text = "".join(" " if ch.isspace() else ch for ch in str(raw or ""))  # a newline is a space, not glued words
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")
    text = " ".join(text.split())
    text = text.replace("<<<", "<\u200b<\u200b<").replace(">>>", ">\u200b>\u200b>")
    return text[:MAX_NAME_CHARS] or "(unnamed file)"


def attachment_names_block(items: Sequence[object] | None) -> str:
    """``- name (id doc_...)`` per attached file; empty when there is none. Text and anything else are ignored."""
    lines = []
    for item in list(items or [])[:MAX_NAMES]:
        if not isinstance(item, Mapping):
            continue
        name = _clean_name(item.get("name"))
        upload_id = str(item.get("id") or "")
        lines.append(f"- {name} (id {upload_id})" if _UPLOAD_ID.match(upload_id) else f"- {name}")
    return "\n".join(lines)
