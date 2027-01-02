"""How large a value between two steps may be (PAI-ORCH-047, step 3).

A value is stored with its task, traced and sent to the app every time the task changes, so it stays small. A text that
ends up in a file, or that a model reads, may be longer: ``TaskManager`` keeps it apart (``pai.tasks.kept_values``) and
the task carries only its beginning.
"""

from __future__ import annotations

from collections.abc import Mapping

#: Text a plan writes into a file, note or document: capability -> the parameter with it. It must come from a task's
#: output, from words the user or the conversation contain, or be something the user asked to be composed. Anything else
#: is the model making up what the file says (``goal_decomposer``).
CONTENT_PARAMETERS: Mapping[str, str] = {
    "files.write": "content",
    "artifact.create": "content",
    "notes.create": "body",
    "notes.update": "body",
    "document.create": "content",
    "document.write": "content",
}
#: The tools that read a text with a model -> the parameter with the text.
READ_BY_MODEL: Mapping[str, str] = {"text.summarize": "text"}

MAX_INLINE_BYTES = 64 * 1024
#: Of a text that is kept apart. As JSON in one message to a device it is still below the 1 MiB a message may have.
MAX_KEPT_BYTES = 256 * 1024


def may_be_kept(capability: str | None, name: str) -> bool:
    """Whether this parameter is a text that may be kept apart from its task."""
    return name in (CONTENT_PARAMETERS.get(capability or ""), READ_BY_MODEL.get(capability or ""))


def largest_value(capability: str | None, name: str) -> int:
    """How many bytes a value for this parameter may have."""
    return MAX_KEPT_BYTES if may_be_kept(capability, name) else MAX_INLINE_BYTES


__all__ = [
    "CONTENT_PARAMETERS",
    "MAX_INLINE_BYTES",
    "MAX_KEPT_BYTES",
    "READ_BY_MODEL",
    "largest_value",
    "may_be_kept",
]
