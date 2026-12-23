"""The text of a file from a connected service, read by the code that reads the user's uploads."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

from pai.documents.formats import format_for

MAX_CHARS = 50_000
_PAGE = re.compile(r"\[page \d+\]")  # what the PDF reader puts above each page


def file_text(name: str, content: bytes) -> str:
    """The first ``MAX_CHARS`` characters. ``ValueError`` with a plain text when the file has none PAI can read."""
    ending = Path(name).suffix.lower().lstrip(".")
    with tempfile.TemporaryDirectory(prefix="pai-file-") as folder:
        path = Path(folder) / f"file.{ending if ending.isalnum() else 'txt'}"  # never the name from outside
        path.write_bytes(content)
        text = format_for(ending).text(path, ending, max_chars=MAX_CHARS + 1)
    if not _PAGE.sub("", text).strip():
        raise ValueError("This file has no text to read. It may be a scan.")
    return text if len(text) <= MAX_CHARS else f"{text[:MAX_CHARS]}\n[shortened: the file goes on]"
